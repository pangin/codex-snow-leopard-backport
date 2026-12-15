#!/usr/bin/env python3
"""Check, without a Mac, that a codex binary can load on Mac OS X 10.6.8 (i386).

This is the first of two checks before a release is published. It reads the
Mach-O file only, so it runs on any machine:

* the file is a 32-bit Intel executable whose minimum OS is at most 10.6;
* every load command that dyld must understand is one the 10.6 dyld knows
  (no LC_MAIN, no chained fixups, no exports trie);
* every library it links is present on 10.6.8, at a version at least as new
  as the one it was linked against;
* every symbol it imports is exported by the library that two-level
  namespace binds it to (or, for a flat lookup, by one of the libraries),
  unless the import is weak.

The libraries and their exports come from a real 10.6.8 MacBook Pro
(``snow-leopard-exports.json.gz``, made by ``collect-snow-leopard-exports.sh``).

What this cannot see is how the binary behaves when it runs: system calls the
10.6 kernel rejects, symbols looked up at run time with dlsym, TLS, the
terminal, memory. Those are what the device checks on the real Mac are for.

    check-snow-leopard-macho.py BINARY [--exports FILE] [--json REPORT]

Exit status: 0 when every check passes, 1 when one fails, 2 on bad input.
"""

from __future__ import annotations

import argparse
import gzip
import json
import struct
import sys
from pathlib import Path

DEFAULT_EXPORTS = Path(__file__).with_name("snow-leopard-exports.json.gz")

MH_MAGIC = 0xFEEDFACE
MH_CIGAM = 0xCEFAEDFE
FAT_MAGIC = 0xCAFEBABE
CPU_TYPE_I386 = 7
MH_EXECUTE = 2
LC_REQ_DYLD = 0x80000000

LC_SYMTAB = 0x2
LC_LOAD_DYLIB = 0xC
LC_LOAD_WEAK_DYLIB = 0x18 | LC_REQ_DYLD
LC_REEXPORT_DYLIB = 0x1F | LC_REQ_DYLD
LC_LAZY_LOAD_DYLIB = 0x20
LC_LOAD_UPWARD_DYLIB = 0x23 | LC_REQ_DYLD
LC_VERSION_MIN_MACOSX = 0x24
LC_BUILD_VERSION = 0x32
DYLIB_COMMANDS = {
    LC_LOAD_DYLIB: "LC_LOAD_DYLIB",
    LC_LOAD_WEAK_DYLIB: "LC_LOAD_WEAK_DYLIB",
    LC_REEXPORT_DYLIB: "LC_REEXPORT_DYLIB",
    LC_LAZY_LOAD_DYLIB: "LC_LAZY_LOAD_DYLIB",
    LC_LOAD_UPWARD_DYLIB: "LC_LOAD_UPWARD_DYLIB",
}

# Load commands that carry LC_REQ_DYLD and that the 10.6 dyld understands.
# Any other command with that bit makes dyld refuse the file.
KNOWN_REQUIRED_10_6 = {
    0x18 | LC_REQ_DYLD: "LC_LOAD_WEAK_DYLIB",
    0x1C | LC_REQ_DYLD: "LC_RPATH",
    0x1F | LC_REQ_DYLD: "LC_REEXPORT_DYLIB",
    0x22 | LC_REQ_DYLD: "LC_DYLD_INFO_ONLY",
}
# Named here so that a failure says what the command was.
NEWER_REQUIRED = {
    0x23 | LC_REQ_DYLD: "LC_LOAD_UPWARD_DYLIB (10.7)",
    0x28 | LC_REQ_DYLD: "LC_MAIN (10.8)",
    0x33 | LC_REQ_DYLD: "LC_DYLD_EXPORTS_TRIE (macOS 11)",
    0x34 | LC_REQ_DYLD: "LC_DYLD_CHAINED_FIXUPS (macOS 11)",
}

N_STAB = 0xE0
N_TYPE = 0x0E
N_EXT = 0x01
N_UNDF = 0x0
N_WEAK_REF = 0x0040
SELF_LIBRARY_ORDINAL = 0x0
DYNAMIC_LOOKUP_ORDINAL = 0xFE
EXECUTABLE_ORDINAL = 0xFF


class MachOError(Exception):
    pass


def version_text(packed: int) -> str:
    return f"{packed >> 16}.{(packed >> 8) & 0xFF}.{packed & 0xFF}"


def cstring(data: bytes, start: int, limit: int | None = None) -> str:
    end = data.find(b"\0", start, limit)
    if end < 0:
        end = limit if limit is not None else len(data)
    return data[start:end].decode("utf-8", "replace")


def read_macho(path: Path) -> dict:
    data = path.read_bytes()
    if len(data) < 28:
        raise MachOError("file is too short to be a Mach-O binary")
    magic = struct.unpack_from(">I", data, 0)[0]
    if magic == FAT_MAGIC:
        raise MachOError("universal binary: the release must be a thin i386 executable")
    little = struct.unpack_from("<I", data, 0)[0]
    if little != MH_MAGIC:
        if little == MH_CIGAM:
            raise MachOError("big-endian Mach-O: not an Intel binary")
        raise MachOError(f"not a 32-bit Mach-O file (magic 0x{little:08x})")
    cputype, _subtype, filetype, ncmds, sizeofcmds, _flags = struct.unpack_from(
        "<iiIIII", data, 4
    )
    commands = []
    dylibs = []
    symtab = None
    min_os = None
    offset = 28
    end = offset + sizeofcmds
    if end > len(data):
        raise MachOError("load commands run past the end of the file")
    for _ in range(ncmds):
        if offset + 8 > end:
            raise MachOError("truncated load command")
        cmd, cmdsize = struct.unpack_from("<II", data, offset)
        if cmdsize < 8 or offset + cmdsize > end:
            raise MachOError(f"load command 0x{cmd:x} has a bad size")
        commands.append(cmd)
        if cmd in DYLIB_COMMANDS:
            name_offset, _timestamp, current, compat = struct.unpack_from(
                "<IIII", data, offset + 8
            )
            dylibs.append(
                {
                    "command": DYLIB_COMMANDS[cmd],
                    "path": cstring(data, offset + name_offset, offset + cmdsize),
                    "current_version": version_text(current),
                    "compatibility_version": version_text(compat),
                    "compat_packed": compat,
                    "weak": cmd == LC_LOAD_WEAK_DYLIB,
                }
            )
        elif cmd == LC_SYMTAB:
            symtab = struct.unpack_from("<IIII", data, offset + 8)
        elif cmd == LC_VERSION_MIN_MACOSX:
            min_os = version_text(struct.unpack_from("<I", data, offset + 8)[0])
        elif cmd == LC_BUILD_VERSION:
            platform, minos = struct.unpack_from("<II", data, offset + 8)
            if platform == 1 and min_os is None:
                min_os = version_text(minos)
        offset += cmdsize

    imports = []
    if symtab is not None:
        symoff, nsyms, stroff, strsize = symtab
        if symoff + nsyms * 12 > len(data) or stroff + strsize > len(data):
            raise MachOError("symbol table runs past the end of the file")
        for index in range(nsyms):
            strx, n_type, _sect, n_desc, _value = struct.unpack_from(
                "<IBBhI", data, symoff + index * 12
            )
            if n_type & N_STAB or (n_type & N_TYPE) != N_UNDF or not n_type & N_EXT:
                continue
            if strx >= strsize:
                raise MachOError("symbol name outside the string table")
            desc = n_desc & 0xFFFF
            imports.append(
                {
                    "name": cstring(data, stroff + strx, stroff + strsize),
                    "ordinal": (desc >> 8) & 0xFF,
                    "weak": bool(desc & N_WEAK_REF),
                }
            )
    return {
        "cputype": cputype,
        "filetype": filetype,
        "commands": commands,
        "dylibs": dylibs,
        "min_os": min_os,
        "imports": imports,
    }


def parse_version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def load_exports(path: Path) -> dict:
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        exports = json.load(stream)
    if exports.get("schema_version") != 1 or "libraries" not in exports:
        raise MachOError(f"{path}: not a schema-1 export list")
    return exports


def library_symbols(exports: dict, path: str, seen: set[str] | None = None) -> set[str]:
    """A library's own exports plus those of the libraries it re-exports."""
    seen = set() if seen is None else seen
    if path in seen:
        return set()
    seen.add(path)
    library = exports["libraries"].get(path)
    if library is None:
        return set()
    symbols = set(library["symbols"])
    for child in library.get("reexports", []):
        symbols |= library_symbols(exports, child, seen)
    return symbols


def check(binary: Path, exports: dict) -> dict:
    image = read_macho(binary)
    failures: list[str] = []
    if image["cputype"] != CPU_TYPE_I386:
        failures.append(f"CPU type {image['cputype']} is not i386 (7)")
    if image["filetype"] != MH_EXECUTE:
        failures.append(f"file type {image['filetype']} is not an executable (2)")
    if image["min_os"] is None:
        failures.append("no minimum macOS version in the load commands")
    elif parse_version(image["min_os"]) > (10, 6, 8):
        failures.append(f"minimum macOS is {image['min_os']}, newer than 10.6.8")
    for cmd in image["commands"]:
        if cmd & LC_REQ_DYLD and cmd not in KNOWN_REQUIRED_10_6:
            name = NEWER_REQUIRED.get(cmd, f"0x{cmd:08x}")
            failures.append(f"load command {name} is not understood by the 10.6 dyld")

    libraries = exports["libraries"]
    for dylib in image["dylibs"]:
        installed = libraries.get(dylib["path"])
        if installed is None:
            if not dylib["weak"]:
                failures.append(f"links {dylib['path']}, which 10.6.8 does not have")
            continue
        if dylib["compat_packed"] > parse_packed(installed["current_version"]):
            failures.append(
                f"links {dylib['path']} at compatibility version "
                f"{dylib['compatibility_version']}, but 10.6.8 has "
                f"{installed['current_version']}"
            )

    ordinal_symbols: dict[int, set[str]] = {}
    all_symbols: set[str] | None = None
    missing: list[str] = []
    for item in image["imports"]:
        if item["weak"]:
            continue
        ordinal = item["ordinal"]
        if ordinal in (SELF_LIBRARY_ORDINAL, EXECUTABLE_ORDINAL):
            continue
        if ordinal == DYNAMIC_LOOKUP_ORDINAL:
            if all_symbols is None:
                all_symbols = set()
                for dylib in image["dylibs"]:
                    all_symbols |= library_symbols(exports, dylib["path"])
            if item["name"] not in all_symbols:
                missing.append(f"{item['name']} (flat lookup)")
            continue
        if ordinal > len(image["dylibs"]):
            failures.append(f"{item['name']} names library #{ordinal}, which is not linked")
            continue
        dylib = image["dylibs"][ordinal - 1]
        if dylib["path"] not in libraries:
            continue  # already reported, or a weak library that may be absent
        if ordinal not in ordinal_symbols:
            ordinal_symbols[ordinal] = library_symbols(exports, dylib["path"])
        if item["name"] not in ordinal_symbols[ordinal]:
            missing.append(f"{item['name']} (from {dylib['path']})")
    for name in sorted(missing):
        failures.append(f"imports {name}, which 10.6.8 does not export")

    return {
        "binary": str(binary),
        "passed": not failures,
        "min_os": image["min_os"],
        "libraries": [d["path"] for d in image["dylibs"]],
        "imports_checked": sum(1 for i in image["imports"] if not i["weak"]),
        "weak_imports": sum(1 for i in image["imports"] if i["weak"]),
        "exports_from": exports.get("source", {}),
        "failures": failures,
    }


def parse_packed(text: str) -> int:
    major, minor, patch = (list(parse_version(text)) + [0, 0])[:3]
    return (major << 16) | (minor << 8) | patch


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("binary", type=Path)
    parser.add_argument("--exports", type=Path, default=DEFAULT_EXPORTS)
    parser.add_argument("--json", type=Path, help="also write the report here")
    parser.add_argument(
        "--list-libraries",
        action="store_true",
        help="only print the libraries the binary links, one per line",
    )
    args = parser.parse_args(argv)
    try:
        if args.list_libraries:
            for dylib in read_macho(args.binary)["dylibs"]:
                print(dylib["path"])
            return 0
        report = check(args.binary, load_exports(args.exports))
    except (MachOError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"{args.binary}: {exc}", file=sys.stderr)
        return 2
    if args.json:
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for failure in report["failures"]:
        print(f"FAIL: {failure}")
    print(
        f"{'passed' if report['passed'] else 'failed'}: minimum macOS {report['min_os']}, "
        f"{len(report['libraries'])} libraries, {report['imports_checked']} imports "
        f"checked against 10.6.8 ({report['weak_imports']} weak)"
    )
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
