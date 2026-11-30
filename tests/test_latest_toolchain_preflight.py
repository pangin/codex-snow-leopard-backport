from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build-latest-cross.sh"
HOST = "x86_64-unknown-linux-gnu"
TARGET = "i686-apple-darwin"


class LatestToolchainPreflight(unittest.TestCase):
    def setUp(self) -> None:
        git_bash = Path("C:/Program Files/Git/bin/bash.exe")
        self.bash = str(git_bash) if os.name == "nt" and git_bash.is_file() else shutil.which("bash")
        if not self.bash:
            self.skipTest("Bash unavailable")
        temp = tempfile.TemporaryDirectory(dir=ROOT / "tests")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.checkout = self.root / "codex"
        self.checkout.mkdir()
        self.rust = self.root / "rust build" / HOST
        self.libdir = self.rust / "stage1/lib/rustlib" / TARGET / "lib"
        self.libdir.mkdir(parents=True)
        (self.rust / "ci-llvm/lib").mkdir(parents=True)
        (self.checkout / "codex-rs").mkdir()
        (self.checkout / "codex-rs/Cargo.toml").write_text("[workspace]\n")
        self.pin = self.checkout / "codex-rs/rust-toolchain.toml"
        self.pin.write_text('[toolchain]\nchannel = "1.99.1"\n')
        for args in (["init", "-q"], ["add", "."], [
            "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-qm", "toolchain pin",
        ]):
            subprocess.run(["git", *args], cwd=self.checkout, check=True, capture_output=True)
        self.commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.checkout, text=True
        ).strip()
        (self.root / "sdk/SDK/MacOSX10.6.sdk").mkdir(parents=True)
        for tool in ["clang", "clang++", "ar"]:
            self.executable(self.root / "tools" / f"{TARGET}-{tool}", "exit 76")
        self.executable(self.root / "sdk/bin/i386-apple-darwin10-strip", "exit 76")
        self.rustc = self.rust / "stage1/bin/rustc"
        self.cargo = self.rust / "stage1-tools-bin/cargo"
        self.external_cargo = self.root / "official cargo/bin/cargo"
        self.make_tool(self.rustc, "1.99.1-dev", compiler=True)
        self.make_tool(self.cargo, "1.99.1-dev")
        self.make_tool(self.external_cargo, "1.99.1")
        self.host_libdir = self.rust / "stage1/lib/rustlib" / HOST / "lib"
        self.host_libdir.mkdir(parents=True)
        # Minimal ar magic + one member, sufficient for the header check.
        member = f"{'example/':<16}{0:<12}{0:<6}{0:<6}{'644':<8}{2:<10}`\n"
        archive = b"!<arch>\n" + member.encode("ascii") + b"ok"
        for crate in ("core", "std"):
            (self.libdir / f"lib{crate}-abcd.rlib").write_bytes(archive)
        for crate in ("core", "std", "proc_macro"):
            (self.host_libdir / f"lib{crate}-abcd.rlib").write_bytes(archive)

    @staticmethod
    def executable(path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("#!/usr/bin/env bash\n" + body + "\n").encode("utf-8"))
        path.chmod(0o755)

    def make_tool(self, path: Path, version: str, host: str = HOST, *, compiler: bool = False) -> None:
        body = (
            'if [[ "$*" == "-vV" ]]; then\n'
            f"    printf 'release: %s\\nhost: %s\\n' '{version}' '{host}'\n"
            '    exit 0\nfi\n'
        )
        for triple in (TARGET, HOST) if compiler else ():
            body += (
                f'if [[ "$*" == "--print target-libdir --target {triple}" ]]; then\n'
                f'    printf "%s\\n" "$RUST_BUILD_ROOT/{HOST}/stage1/lib/rustlib/{triple}/lib"\n'
                '    exit 0\nfi\n'
            )
        self.executable(path, body + 'echo "unexpected tool call: $*" >&2; exit 70')

    def run_check(self, cargo_override: bool = False) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env.pop("CARGO_BIN", None)
        env.update(CODEX_TAG="rust-v0.172.0", CODEX_COMMIT=self.commit)
        return subprocess.run(
            [
                self.bash, "-c",
                'base=$(pwd -P); export RUST_BUILD_ROOT="$base/rust build" '
                'OSXCROSS_TARGET_DIR="$base/sdk" SNOW_LEOPARD_TOOLS_DIR="$base/tools" '
                'CARGO_TARGET_DIR="$base/must-not-exist" CARGO_HOME="$base/no-cargo-home"; '
                'if [[ "$2" == override ]]; then export CARGO_BIN="$base/official cargo/bin/cargo"; fi; '
                'exec bash "$1" --toolchain-preflight ./codex',
                "fixture", SCRIPT.as_posix(), "override" if cargo_override else "default",
            ],
            cwd=self.root, env=env, capture_output=True, text=True, timeout=30,
        )

    def tearDown(self) -> None:
        if hasattr(self, "root"):
            self.assertFalse((self.root / "must-not-exist").exists())
            self.assertFalse((self.root / "no-cargo-home").exists())

    def test_accepts_exact_dev_pair_and_official_host_cargo(self) -> None:
        self.pin.write_text('[toolchain]\nchannel = "0.1.0"\n')
        local = self.run_check()
        self.assertEqual(local.returncode, 0, local.stderr)
        self.assertIn("stage1-tools-bin/cargo", local.stdout)
        self.cargo.unlink()
        external = self.run_check(cargo_override=True)
        self.assertEqual(external.returncode, 0, external.stderr)
        self.assertIn("official cargo/bin/cargo", external.stdout)

    def test_rejects_wrong_release_or_host(self) -> None:
        for tool, release, host, is_compiler in (
            (self.external_cargo, "1.99.10", HOST, False),
            (self.external_cargo, "1.99.1-nightly", HOST, False),
            (self.external_cargo, "1.99.1", "aarch64-apple-darwin", False),
            (self.rustc, "1.95.0-dev", HOST, True),
        ):
            with self.subTest(tool=tool.name, release=release, host=host):
                self.make_tool(self.external_cargo, "1.99.1")
                self.make_tool(tool, release, host, compiler=is_compiler)
                process = self.run_check(cargo_override=True)
                self.assertNotEqual(process.returncode, 0)
                self.assertIn("toolchain mismatch", process.stderr)

    def test_rejects_uninstalled_target_metadata_only_or_invalid_archive(self) -> None:
        std = self.libdir / "libstd-abcd.rlib"
        std.rename(std.with_suffix(".rmeta"))
        (self.libdir / "libstd_detect-abcd.rlib").write_bytes(b"!<arch>\n")
        process = self.run_check()
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("missing std rlib", process.stderr)
        std.with_suffix(".rmeta").rename(std)
        (self.libdir / "libcore-abcd.rlib").write_bytes(b"not an archive")
        process = self.run_check()
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("missing core rlib", process.stderr)

    def test_rejects_a_build_host_without_proc_macro(self) -> None:
        # `x.py build library/std` installs std for the host but not the
        # library that every procedural macro links against.
        (self.host_libdir / "libproc_macro-abcd.rlib").unlink()
        process = self.run_check()
        self.assertNotEqual(process.returncode, 0)
        self.assertIn(f"missing proc_macro rlib archive for {HOST}", process.stderr)


if __name__ == "__main__":
    unittest.main()
