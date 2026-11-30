"""32-bit macOS must take a crate's existing "unsupported platform" path."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "exclude-x86-from-macos-cfg.py"
STAGE = ROOT / "scripts" / "stage-latest-cross.sh"
NARROWED = 'all(target_os = "macos", not(target_arch = "x86"))'

MANIFEST = """[package]
name = "codex-user-verification"

[dependencies]
sha2 = { workspace = true }

[target.'cfg(target_os = "macos")'.dependencies]
block2 = "0.6.2"
objc2 = "0.6.3"
"""
LIB = """#[cfg(any(target_os = "macos", test))]
mod platform_macos;
#[cfg(not(target_os = "macos"))]
mod unsupported;

pub fn platform_supported() -> bool {
    cfg!(target_os = "macos")
}
"""
MODULE = """#[cfg(target_os = "macos")]
mod provider;
"""
HARDWARE_TEST = '#![cfg(target_os = "macos")]\n'


class ExcludeX86FromMacosCfgTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.crate = Path(directory.name) / "user-verification"
        self.write("Cargo.toml", MANIFEST)
        self.write("src/lib.rs", LIB)
        self.write("src/platform_macos.rs", MODULE)
        self.write("src/unsupported.rs", "pub struct UnsupportedProvider;\n")
        self.write("tests/hardware.rs", HARDWARE_TEST)

    def write(self, name: str, text: str) -> None:
        path = self.crate / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def read(self, name: str) -> str:
        return (self.crate / name).read_bytes().decode("utf-8")

    def snapshot(self) -> dict[str, bytes]:
        return {
            path.relative_to(self.crate).as_posix(): path.read_bytes()
            for path in self.crate.rglob("*")
            if path.is_file()
        }

    def run_tool(self, crate: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(TOOL), str(crate or self.crate)],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_narrows_every_predicate_in_the_manifest_and_sources(self) -> None:
        result = self.run_tool()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            self.read("Cargo.toml"),
            MANIFEST.replace(
                "[target.'cfg(target_os = \"macos\")'.dependencies]",
                f"[target.'cfg({NARROWED})'.dependencies]",
            ),
        )
        self.assertEqual(
            self.read("src/lib.rs"),
            f"#[cfg(any({NARROWED}, test))]\n"
            "mod platform_macos;\n"
            f"#[cfg(not({NARROWED}))]\n"
            "mod unsupported;\n\n"
            "pub fn platform_supported() -> bool {\n"
            f"    cfg!({NARROWED})\n"
            "}\n",
        )
        self.assertEqual(self.read("src/platform_macos.rs"), f"#[cfg({NARROWED})]\nmod provider;\n")
        # Integration tests are not part of the shipped binary.
        self.assertEqual(self.read("tests/hardware.rs"), HARDWARE_TEST)
        self.assertIn("  3  src/lib.rs", result.stdout)
        self.assertIn("narrowed 5 macOS predicates in 3 files of user-verification", result.stdout)
        self.assertNotIn(b"\r", (self.crate / "src/lib.rs").read_bytes())

    def test_refuses_a_crate_that_was_already_rewritten(self) -> None:
        self.assertEqual(self.run_tool().returncode, 0)
        rewritten = self.snapshot()
        again = self.run_tool()
        self.assertEqual(again.returncode, 1)
        self.assertIn("already distinguishes architectures", again.stderr)
        self.assertEqual(self.snapshot(), rewritten)

    def test_refuses_a_crate_that_does_not_look_as_expected(self) -> None:
        cases = {
            "expected exactly one": ("Cargo.toml", '[package]\nname = "plain"\n'),
            "no source selects macOS code": ("src/lib.rs", "mod unsupported;\n"),
            "already distinguishes architectures": (
                "src/lib.rs",
                '#[cfg(target_arch = "aarch64")]\nmod platform_macos;\n',
            ),
        }
        for message, (name, text) in cases.items():
            with self.subTest(message=message):
                self.setUp()
                self.write(name, text)
                if name == "src/lib.rs":
                    self.write("src/platform_macos.rs", "mod provider;\n")
                before = self.snapshot()
                result = self.run_tool()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(message, result.stderr)
                # A refusal must not leave the crate half rewritten.
                self.assertEqual(self.snapshot(), before)

        missing = self.run_tool(self.crate / "absent")
        self.assertEqual(missing.returncode, 1)
        self.assertIn("not a crate", missing.stderr)

    def test_staging_uses_the_rule_between_the_two_patched_layouts(self) -> None:
        stage = STAGE.read_text(encoding="utf-8")
        self.assertIn("verification_rewrite=true", stage)
        self.assertIn(
            'python3 "$script_root/scripts/exclude-x86-from-macos-cfg.py"', stage
        )
        # The verified layouts keep their reviewed context patches.
        self.assertIn("codex-snow-leopard-user-verification-i686.patch", stage)
        self.assertIn("codex-snow-leopard-user-verification-modules.patch", stage)

    def test_staging_takes_local_crate_versions_from_the_release_lock(self) -> None:
        stage = STAGE.read_text(encoding="utf-8")
        self.assertNotIn('"rust-v0.172.0"', stage)
        self.assertIn('show "${expected_commit}:codex-rs/Cargo.lock"', stage)
        self.assertIn("mio_version=$(locked_versions mio)", stage)
        for crate, version in (
            ("ring", "0.17.14"),
            ("security-framework", "2.11.1"),
            ("tokio", "1.52.3"),
            ("serial2", "0.2.33"),
            ("webbrowser", "1.2.4"),
        ):
            with self.subTest(crate=crate):
                self.assertIn(f"require_locked {crate} {version}", stage)
        for staged in (
            "stage_crate ring-0.17.14 ring",
            "stage_crate tokio-1.52.3 tokio",
            'stage_crate "mio-$mio_version" mio',
        ):
            self.assertIn(staged, stage)


if __name__ == "__main__":
    unittest.main()
