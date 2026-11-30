"""The latest-track recipe steps: toolchain choice, download, stage, build."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TOOLCHAINS = (
    "1.95.0=/toolchains/rust-1.95;"
    "1.99.1=/toolchains/rust-1.99,/toolchains/official/bin/cargo"
)


class LatestToolchainSelection(unittest.TestCase):
    def setUp(self) -> None:
        git_bash = Path("C:/Program Files/Git/bin/bash.exe")
        self.bash = str(git_bash) if os.name == "nt" and git_bash.is_file() else shutil.which("bash")
        if not self.bash:
            self.skipTest("Bash unavailable")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.checkout = Path(directory.name) / "codex"
        (self.checkout / "codex-rs").mkdir(parents=True)
        self.git("init", "-q")

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "commit.gpgSign=false", *arguments],
            cwd=self.checkout, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def commit_pin(self, text: str | None) -> str:
        pin = self.checkout / "codex-rs" / "rust-toolchain.toml"
        if text is None:
            pin.unlink(missing_ok=True)
            (self.checkout / "codex-rs" / "Cargo.toml").write_text("[workspace]\n", encoding="utf-8")
        else:
            pin.write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "pin")
        return self.git("rev-parse", "HEAD")

    def select(self, commit: str, toolchains: str | None) -> subprocess.CompletedProcess[str]:
        configure = "unset CODEX_SL_TOOLCHAINS" if toolchains is None else f"CODEX_SL_TOOLCHAINS='{toolchains}'"
        script = (
            'set -euo pipefail; source "$1"; '
            "export RUST_BUILD_ROOT=/callers/root CARGO_BIN=/callers/cargo; "
            f"{configure}; "
            'select_latest_toolchain "$2" "$3"; '
            'printf "%s|%s\\n" "$RUST_BUILD_ROOT" "${CARGO_BIN-unset}"'
        )
        return subprocess.run(
            [self.bash, "-c", script, "fixture",
             (SCRIPTS / "latest-toolchain.sh").as_posix(), self.checkout.as_posix(), commit],
            capture_output=True, text=True, check=False, timeout=30,
        )

    def test_selects_the_toolchain_that_matches_the_release_pin(self) -> None:
        old = self.commit_pin('[toolchain]\nchannel = "1.95.0"\n')
        result = self.select(old, TOOLCHAINS)
        self.assertEqual(result.returncode, 0, result.stderr)
        # This toolchain brings its own Cargo, so the caller's must not leak in.
        self.assertEqual(result.stdout.strip(), "/toolchains/rust-1.95|unset")

        new = self.commit_pin('[toolchain]\nchannel = "1.99.1"\ncomponents = ["clippy"]\n')
        result = self.select(new, TOOLCHAINS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.strip(), "/toolchains/rust-1.99|/toolchains/official/bin/cargo"
        )
        # The pin is read from the commit, not from the working tree.
        result = self.select(old, TOOLCHAINS)
        self.assertEqual(result.stdout.strip(), "/toolchains/rust-1.95|unset")

    def test_keeps_the_callers_toolchain_when_none_are_configured(self) -> None:
        commit = self.commit_pin('[toolchain]\nchannel = "1.99.1"\n')
        result = self.select(commit, None)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "/callers/root|/callers/cargo")

    def test_fails_closed_without_a_matching_or_valid_toolchain(self) -> None:
        unknown = self.commit_pin('[toolchain]\nchannel = "1.93.0"\n')
        result = self.select(unknown, TOOLCHAINS)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no patched toolchain is configured for Rust 1.93.0", result.stderr)
        self.assertEqual(result.stdout, "")

        relative = self.select(unknown, "1.93.0=toolchains/rust-1.93")
        self.assertNotEqual(relative.returncode, 0)
        self.assertIn("must use absolute paths", relative.stderr)

        for pin in ('[toolchain]\nchannel = "stable"\n', None):
            with self.subTest(pin=pin):
                commit = self.commit_pin(pin)
                result = self.select(commit, TOOLCHAINS)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("missing or ambiguous numeric Rust toolchain pin", result.stderr)


class LatestReleaseSteps(unittest.TestCase):
    def test_stage_downloads_in_a_throwaway_worktree_before_staging(self) -> None:
        stage = (SCRIPTS / "stage-latest-release.sh").read_text(encoding="utf-8")
        download = stage.index('fetch-latest-deps.sh" "$downloads"')
        verify = stage.index("lock-local-crates.py\" verify")
        removal = stage.rindex("remove_downloads\n")
        staging = stage.index('stage-latest-cross.sh" "$checkout"')
        self.assertLess(stage.index('worktree add --quiet --detach "$downloads"'), download)
        # The download is checked against the release lock, discarded, and
        # only then is the real checkout staged.
        self.assertLess(download, verify)
        self.assertLess(verify, removal)
        self.assertLess(removal, staging)
        self.assertIn("select_latest_toolchain", stage)
        self.assertNotIn("--no-verify", stage)

    def test_build_selects_the_toolchain_and_delegates(self) -> None:
        build = (SCRIPTS / "build-latest-release.sh").read_text(encoding="utf-8")
        self.assertLess(
            build.index("select_latest_toolchain"),
            build.index('exec bash "$script_root/scripts/build-latest-cross.sh" "$checkout"'),
        )

    def test_build_reuses_its_cache_and_finishes_after_a_memory_kill(self) -> None:
        build = (SCRIPTS / "build-latest-cross.sh").read_text(encoding="utf-8")
        first_build = build.index("if ! { build_binary codex-cli codex")
        retry = build.index("export CARGO_BUILD_JOBS=1")
        # File times are settled before Cargo first looks at an existing
        # target directory, and again before the one-job retry.
        self.assertLess(build.index("\nsettle_target_times\n"), first_build)
        self.assertLess(first_build, build.index("        settle_target_times\n"))
        self.assertLess(build.index("        settle_target_times\n"), retry)
        self.assertIn("grep -q 'signal: 9, SIGKILL' \"$build_log\"", build)
        # A compile error is not retried.
        self.assertIn('[[ "$build_jobs" -gt 1 ]] && grep -q', build)
        # Only file times are touched; nothing in the cache is deleted.
        self.assertIn('settle-target-times.py" "$cargo_target_dir"', build)
        # The times are rounded down, never set to the present: that would
        # hide a source file that changed since the cache was built.
        self.assertNotIn("date +%s", build)
        self.assertNotIn("cargo clean", build)
        self.assertNotIn('rm -rf -- "$cargo_target_dir"', build)

    def test_download_covers_the_target_and_the_build_host(self) -> None:
        fetch = (SCRIPTS / "fetch-latest-deps.sh").read_text(encoding="utf-8")
        self.assertIn("--target i686-apple-darwin", fetch)
        self.assertIn('--target "$host"', fetch)


if __name__ == "__main__":
    unittest.main()
