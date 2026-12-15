import gzip
import importlib.util
import json
import struct
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "check-snow-leopard-macho.py"
spec = importlib.util.spec_from_file_location("check_snow_leopard_macho", SCRIPT)
macho = importlib.util.module_from_spec(spec)
spec.loader.exec_module(macho)

LIBSYSTEM = "/usr/lib/libSystem.B.dylib"
SECURITY = "/System/Library/Frameworks/Security.framework/Versions/A/Security"
UMBRELLA = "/System/Library/Frameworks/CoreServices.framework/Versions/A/CoreServices"
CARBON = UMBRELLA.rsplit("/", 3)[0] + "/A/Frameworks/CarbonCore.framework/Versions/A/CarbonCore"


def packed(text):
    major, minor, patch = (int(part) for part in text.split("."))
    return (major << 16) | (minor << 8) | patch


def dylib_command(path, compat="1.0.0", cmd=macho.LC_LOAD_DYLIB):
    name = path.encode() + b"\0"
    size = (24 + len(name) + 3) // 4 * 4
    body = struct.pack("<IIIIII", cmd, size, 24, 2, packed("1.0.0"), packed(compat))
    return body + name.ljust(size - 24, b"\0")


def build(libraries, imports, min_os="10.6.0", extra_commands=(), cputype=7):
    """A small 32-bit Mach-O executable importing (name, ordinal, weak)."""
    commands = [dylib_command(*lib) if isinstance(lib, tuple) else dylib_command(lib)
                for lib in libraries]
    commands.append(struct.pack("<IIII", macho.LC_VERSION_MIN_MACOSX, 16, packed(min_os), 0))
    commands.extend(struct.pack("<II", cmd, 8) for cmd in extra_commands)
    symtab_size = 24
    header_size = 28
    commands_size = sum(len(c) for c in commands) + symtab_size
    symoff = header_size + commands_size
    strings = b"\0"
    entries = b""
    for name, ordinal, weak in imports:
        strx = len(strings)
        strings += name.encode() + b"\0"
        desc = (ordinal << 8) | (macho.N_WEAK_REF if weak else 0)
        entries += struct.pack("<IBBHI", strx, macho.N_EXT, 0, desc, 0)
    stroff = symoff + len(entries)
    symtab = struct.pack(
        "<IIIIII", macho.LC_SYMTAB, symtab_size, symoff, len(imports), stroff, len(strings)
    )
    header = struct.pack(
        "<IiiIIII", macho.MH_MAGIC, cputype, 3, macho.MH_EXECUTE,
        len(commands) + 1, commands_size, 0,
    )
    return header + b"".join(commands) + symtab + entries + strings


EXPORTS = {
    "schema_version": 1,
    "source": {"os_version": "10.6.8", "os_build": "10K549", "architecture": "i386"},
    "libraries": {
        LIBSYSTEM: {"current_version": "125.2.11", "reexports": [], "symbols": ["_read", "_dlsym"]},
        SECURITY: {"current_version": "55002.0.0", "reexports": [], "symbols": ["_SSLHandshake"]},
        UMBRELLA: {"current_version": "44.0.0", "reexports": [CARBON], "symbols": []},
        CARBON: {"current_version": "861.39.0", "reexports": [], "symbols": ["_FSPathMakeRef"]},
    },
}


class SnowLeopardMachOTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def check(self, data):
        path = self.dir / "codex"
        path.write_bytes(data)
        return macho.check(path, EXPORTS)

    def test_a_binary_that_only_uses_what_10_6_exports_passes(self):
        report = self.check(build(
            [LIBSYSTEM, SECURITY, UMBRELLA],
            [("_read", 1, False), ("_SSLHandshake", 2, False), ("_FSPathMakeRef", 3, False)],
        ))
        self.assertEqual(report["failures"], [])
        self.assertTrue(report["passed"])
        self.assertEqual(report["imports_checked"], 3)

    def test_an_import_10_6_does_not_export_fails(self):
        report = self.check(build([LIBSYSTEM, SECURITY], [("_SSLCreateContext", 2, False)]))
        self.assertFalse(report["passed"])
        self.assertIn("_SSLCreateContext (from " + SECURITY + ")", report["failures"][0])

    def test_the_import_is_looked_up_in_the_library_its_ordinal_names(self):
        report = self.check(build([LIBSYSTEM, SECURITY], [("_read", 2, False)]))
        self.assertFalse(report["passed"])

    def test_a_weak_import_may_be_missing(self):
        report = self.check(build([LIBSYSTEM], [("_readlinkat", 1, True)]))
        self.assertTrue(report["passed"])
        self.assertEqual(report["weak_imports"], 1)

    def test_a_flat_lookup_may_come_from_any_linked_library(self):
        ok = self.check(build([LIBSYSTEM, SECURITY], [("_SSLHandshake", 0xFE, False)]))
        self.assertTrue(ok["passed"])
        missing = self.check(build([LIBSYSTEM], [("_SSLHandshake", 0xFE, False)]))
        self.assertIn("_SSLHandshake (flat lookup)", missing["failures"][0])

    def test_a_library_10_6_does_not_have_fails_unless_weakly_linked(self):
        newer = "/usr/lib/libnetwork.dylib"
        self.assertFalse(self.check(build([LIBSYSTEM, newer], []))["passed"])
        weak = (newer, "1.0.0", macho.LC_LOAD_WEAK_DYLIB)
        self.assertTrue(self.check(build([LIBSYSTEM, weak], []))["passed"])

    def test_a_library_linked_at_a_newer_compatibility_version_fails(self):
        report = self.check(build([(LIBSYSTEM, "1281.0.0")], []))
        self.assertIn("compatibility version 1281.0.0", report["failures"][0])

    def test_a_minimum_os_newer_than_10_6_8_fails(self):
        report = self.check(build([LIBSYSTEM], [], min_os="10.7.0"))
        self.assertIn("minimum macOS is 10.7.0", report["failures"][0])

    def test_load_commands_the_10_6_dyld_does_not_know_fail(self):
        for cmd, name in ((0x28 | macho.LC_REQ_DYLD, "LC_MAIN"),
                          (0x34 | macho.LC_REQ_DYLD, "LC_DYLD_CHAINED_FIXUPS")):
            report = self.check(build([LIBSYSTEM], [], extra_commands=[cmd]))
            self.assertIn(name, report["failures"][0])

    def test_a_non_i386_binary_fails(self):
        report = self.check(build([LIBSYSTEM], [], cputype=18))
        self.assertIn("is not i386", report["failures"][0])

    def test_a_universal_or_foreign_file_is_bad_input(self):
        path = self.dir / "fat"
        path.write_bytes(struct.pack(">I", macho.FAT_MAGIC) + b"\0" * 64)
        self.assertEqual(macho.main([str(path), "--exports", str(self.write_exports())]), 2)

    def test_the_command_line_writes_a_report_and_exits_by_result(self):
        exports = self.write_exports()
        good = self.dir / "good"
        good.write_bytes(build([LIBSYSTEM], [("_read", 1, False)]))
        bad = self.dir / "bad"
        bad.write_bytes(build([LIBSYSTEM], [("_openat", 1, False)]))
        report = self.dir / "report.json"
        self.assertEqual(macho.main([str(good), "--exports", str(exports), "--json", str(report)]), 0)
        self.assertTrue(json.loads(report.read_text())["passed"])
        self.assertEqual(macho.main([str(bad), "--exports", str(exports)]), 1)

    def test_the_recorded_exports_come_from_10_6_8(self):
        exports = macho.load_exports(macho.DEFAULT_EXPORTS)
        self.assertEqual(exports["source"]["os_version"], "10.6.8")
        self.assertIn("_SSLHandshake", exports["libraries"][SECURITY]["symbols"])
        self.assertNotIn("_SSLCreateContext", exports["libraries"][SECURITY]["symbols"])

    def write_exports(self):
        path = self.dir / "exports.json.gz"
        with gzip.open(path, "wt", encoding="utf-8") as stream:
            json.dump(EXPORTS, stream)
        return path


if __name__ == "__main__":
    unittest.main()
