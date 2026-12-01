"""The older track builds every release with its one patched compiler."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
TOOLCHAINS = (
    "1.95.0=/toolchains/rust-1.95;"
    "1.99.1=/toolchains/rust-1.99,/toolchains/official/bin/cargo"
)


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        git_bash = Path("C:/Program Files/Git/bin/bash.exe")
        self.bash = str(git_bash) if os.name == "nt" and git_bash.is_file() else shutil.which("bash")
        if not self.bash:
            self.skipTest("Bash unavailable")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.checkout = self.root / "codex"
        (self.checkout / "codex-rs").mkdir(parents=True)
        shims = self.root / "shims"
        shims.mkdir()
        (shims / "python3").write_text(
            f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n', encoding="utf-8", newline="\n"
        )
        (shims / "python3").chmod(0o755)
        self.path = shims.as_posix() + os.pathsep + os.environ["PATH"]
        self.git("init", "-q")

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "commit.gpgSign=false", "-c", "core.autocrlf=false", *arguments],
            cwd=self.checkout, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def commit_pin(self, text: str | None) -> str:
        pin = self.checkout / "codex-rs" / "rust-toolchain.toml"
        if text is None:
            pin.unlink(missing_ok=True)
        else:
            pin.write_bytes(text.encode())
        marker = self.checkout / "codex-rs" / "marker"
        marker.write_text(f"{text}\n{marker.exists()}\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-qm", "pin")
        return self.git("rev-parse", "HEAD")


class OlderToolchainSelection(Fixture):
    def select(self, commit: str, toolchains: str | None) -> subprocess.CompletedProcess[str]:
        configure = "unset CODEX_SL_TOOLCHAINS" if toolchains is None else f"CODEX_SL_TOOLCHAINS='{toolchains}'"
        script = (
            'set -euo pipefail; source "$1"; '
            "export RUST_BUILD_ROOT=/callers/root CARGO_BIN=/callers/cargo; "
            f"{configure}; "
            'select_older_toolchain "$2" "$3"; '
            'printf "%s|%s|%s\\n" "$RUST_BUILD_ROOT" "${CARGO_BIN-unset}" '
            '"$(older_release_rust_pin "$2" "$3")"'
        )
        return subprocess.run(
            [self.bash, "-c", script, "fixture",
             (SCRIPTS / "older-toolchain.sh").as_posix(), self.checkout.as_posix(), commit],
            capture_output=True, text=True, check=False, timeout=30,
        )

    def test_every_older_pin_gets_the_tracks_one_compiler(self) -> None:
        for pin in ('[toolchain]\nchannel = "1.88.0"\n',
                    '[toolchain]\nchannel = "1.93.0"\ncomponents = ["clippy"]\n',
                    '[toolchain]\nchannel = "1.95.0"\n'):
            with self.subTest(pin=pin):
                result = self.select(self.commit_pin(pin), TOOLCHAINS)
                self.assertEqual(result.returncode, 0, result.stderr)
                root, cargo, release_pin = result.stdout.strip().split("|")
                # The 1.95 entry brings its own Cargo; the caller's must not leak in.
                self.assertEqual((root, cargo), ("/toolchains/rust-1.95", "unset"))
                self.assertIn(release_pin, pin)

    def test_a_release_without_a_toolchain_file_is_built_too(self) -> None:
        result = self.select(self.commit_pin(None), TOOLCHAINS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "/toolchains/rust-1.95|unset|")

    def test_keeps_the_callers_toolchain_when_none_are_configured(self) -> None:
        result = self.select(self.commit_pin('[toolchain]\nchannel = "1.90.0"\n'), None)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "/callers/root|/callers/cargo|1.90.0")

    def test_fails_closed(self) -> None:
        newer = self.select(self.commit_pin('[toolchain]\nchannel = "1.99.1"\n'), TOOLCHAINS)
        self.assertNotEqual(newer.returncode, 0)
        self.assertIn("pins Rust 1.99.1, newer than the older track's 1.95.0", newer.stderr)

        old = self.commit_pin('[toolchain]\nchannel = "1.90.0"\n')
        absent = self.select(old, "1.99.1=/toolchains/rust-1.99")
        self.assertNotEqual(absent.returncode, 0)
        self.assertIn("no patched toolchain is configured for Rust 1.95.0", absent.stderr)
        relative = self.select(old, "1.95.0=toolchains/rust-1.95")
        self.assertNotEqual(relative.returncode, 0)
        self.assertIn("must use absolute paths", relative.stderr)

        named = self.select(self.commit_pin('[toolchain]\nchannel = "stable"\n'), TOOLCHAINS)
        self.assertNotEqual(named.returncode, 0)
        self.assertIn("missing or ambiguous numeric Rust toolchain pin", named.stderr)
        self.assertEqual(named.stdout, "")


class OlderBuildStep(Fixture):
    def staged(self, crates: dict[str, str]) -> str:
        rs = self.checkout / "codex-rs"
        entries = "".join(f'{name} = {{ path = "patches/{name}" }}\n' for name in crates)
        (rs / "Cargo.toml").write_bytes(f"[workspace]\n\n[patch.crates-io]\n{entries}".encode())
        for name, version in crates.items():
            (rs / "patches" / name).mkdir(parents=True)
            (rs / "patches" / name / "Cargo.toml").write_bytes(
                f'[package]\nname = "{name}"\nversion = "{version}"\n'.encode()
            )
        return self.commit_pin('[toolchain]\nchannel = "1.90.0"\n')

    def build(self, commit: str, packages: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.bash, (SCRIPTS / "build-older-cross.sh").as_posix(), self.checkout.as_posix()],
            env=os.environ | {
                "PATH": self.path, "CODEX_TAG": "rust-v0.50.0", "CODEX_COMMIT": commit,
                "CODEX_SL_PATCHED_PACKAGES": packages,
                # Paths the script itself insists are absolute are given the
                # way Bash spells them, also under Git for Windows.
                "RUST_BUILD_ROOT": "/nonexistent/rust",
                "OSXCROSS_TARGET_DIR": "/nonexistent/osxcross",
                "CARGO_HOME": "/nonexistent/cargo-home",
                "CARGO_TARGET_DIR": "/nonexistent/target",
            },
            capture_output=True, text=True, check=False, timeout=60,
        )

    def test_builds_only_what_the_routed_recipe_was_staged_with(self) -> None:
        commit = self.staged({"mio": "1.0.4", "ring": "0.17.14"})
        differs = self.build(commit, "mio@1.0.4,ring@0.17.14,tokio@1.47.1")
        self.assertEqual(differs.returncode, 1)
        self.assertIn("staged local crates (mio@1.0.4,ring@0.17.14) differ from the routed recipe",
                      differs.stderr)
        # With the right crates the next thing it wants is the toolchain.
        agrees = self.build(commit, "mio@1.0.4,ring@0.17.14")
        self.assertEqual(agrees.returncode, 1)
        self.assertIn("missing build input:", agrees.stderr)
        self.assertNotIn("differ from the routed recipe", agrees.stderr)

    def test_refuses_a_checkout_at_another_commit(self) -> None:
        first = self.staged({"mio": "1.0.4"})
        self.commit_pin('[toolchain]\nchannel = "1.92.0"\n')
        result = self.build(first, "mio@1.0.4")
        self.assertEqual(result.returncode, 1)
        self.assertIn("expected rust-v0.50.0 commit", result.stderr)

    def test_declared_lock_edges_are_the_only_ones_a_build_accepts(self) -> None:
        build = (SCRIPTS / "build-older-cross.sh").read_text(encoding="utf-8")
        stage = (SCRIPTS / "stage-older-cross.sh").read_text(encoding="utf-8")
        # Staging writes them where the build reads them.
        self.assertIn('printf \'%s\\n\' "$declared_edges" > "$codex_rs/patches/declared-lock-edges.txt"', stage)
        self.assertIn('if [[ -f "$codex_rs/patches/declared-lock-edges.txt" ]]; then', build)
        # The lock Cargo is held to is derived from the release's own, before
        # anything is bound to the local crates.
        release = build.index('git -C "$codex_root" show "${CODEX_COMMIT}:codex-rs/Cargo.lock" > "$release_lock"')
        expect = build.index('python3 "$edges_tool" expect --release-lock "$release_lock"')
        rewrite = build.index('python3 "$lock_tool" rewrite --release-lock "$release_lock"')
        self.assertLess(release, expect)
        self.assertLess(expect, rewrite)
        self.assertIn('release_lock="$compat_build_dir/expected-Cargo.lock"', build)
        # Every later check also proves that each declared edge is there.
        check = build[build.index("check_lock() {"):build.index("python3 \"$lock_tool\" rewrite")]
        self.assertIn('python3 "$lock_tool" verify --release-lock "$release_lock"', check)
        self.assertIn('python3 "$edges_tool" check --lock "$codex_rs/Cargo.lock" "${declared_edges[@]}" >&2',
                      check)
        self.assertIn("resolve_graph --locked", check)

    def test_the_build_is_the_latest_tracks_with_what_older_releases_need(self) -> None:
        build = (SCRIPTS / "build-older-cross.sh").read_text(encoding="utf-8")
        latest = (SCRIPTS / "build-latest-cross.sh").read_text(encoding="utf-8")
        # One compiler for the whole track, checked against what is installed.
        self.assertIn('select_older_toolchain "$codex_root" "$CODEX_COMMIT"', build)
        self.assertIn('"$release" != "$OLDER_TRACK_RUST" && "$release" != "$OLDER_TRACK_RUST-dev"', build)
        self.assertIn("require_rlibs x86_64-unknown-linux-gnu core std proc_macro", build)
        # rustc must not strip with a tool the cross toolchain lacks.
        self.assertIn("export CARGO_PROFILE_RELEASE_STRIP=none", build)
        self.assertIn('"$strip" -x "$deploy_binary.tmp"', build)
        self.assertIn("--cap-lints warn", build)
        # Everything else that decides the binary is shared with the latest track.
        for shared in (
            "export CARGO_PROFILE_RELEASE_OPT_LEVEL=2",
            "export CARGO_PROFILE_RELEASE_LTO=false",
            "export CARGO_PROFILE_RELEASE_CODEGEN_UNITS=8",
            "export CARGO_PROFILE_RELEASE_DEBUG=0",
            "export MACOSX_DEPLOYMENT_TARGET=10.6",
            "-C target-cpu=yonah -C link-arg=$compat_archive",
        ):
            self.assertIn(shared, build)
            self.assertIn(shared, latest)
        # The same compatibility entry points, and one more for a function
        # only older releases call.
        self.assertIn("for compat_source in getentropy at_family acl_permset_mask; do", latest)
        self.assertIn("for compat_source in getentropy at_family acl_permset_mask sec_trust_ocsp; do", build)
        shim = (ROOT / "compat/sec_trust_ocsp.c").read_text(encoding="utf-8")
        self.assertIn("int32_t SecTrustSetOCSPResponse(void *trust, const void *response_data) {", shim)
        # It accepts the call; it must never be turned into a way to skip the evaluation.
        self.assertIn("return 0; /* errSecSuccess */", shim)
        self.assertNotIn("SecTrustEvaluate", shim.split("*/", 1)[1])
        # The latest track's manifest patch for aws-lc-sys, as a Cargo setting.
        self.assertIn('aws_lc_profile=(--config "profile.release.package.aws-lc-sys.opt-level=0")', build)
        self.assertIn('"$cargo" rustc "${aws_lc_profile[@]}" --release --locked --offline', build)
        self.assertIn("[profile.release.package.aws-lc-sys]\n+opt-level = 0",
                      (ROOT / "patches/latest/aws-lc-no-asm-profile.patch").read_text(encoding="utf-8"))
        # The lock is bound to the local crates and proven before and after.
        self.assertIn('rewrite --release-lock "$release_lock"', build)
        self.assertEqual(build.count("\ncheck_lock\n"), 2)
        self.assertIn("--locked --offline", build)
        self.assertIn('python3 "$script_root/scripts/memory-governor.py" -- \\\n', build)
        # --check type-checks the same graph and stops before anything links.
        check = build[build.index('if [[ "$check_only" == true ]]; then'):]
        self.assertLess(
            check.index('"$cargo" check "${aws_lc_profile[@]}" --keep-going --release --locked --offline'),
            check.index("exit 0"),
        )
        self.assertLess(check.index("exit 0"), check.index("if ! { build_binary 2>&1"))

    def test_the_stage_step_refuses_before_it_downloads(self) -> None:
        stage = (SCRIPTS / "stage-older-release.sh").read_text(encoding="utf-8")
        refuse = stage.index('stage-older-cross.sh" --print-selection "$checkout"')
        download = stage.index('fetch-latest-deps.sh" "$downloads"')
        verify = stage.index('lock-local-crates.py" verify')
        apply = stage.index('stage-older-cross.sh" "$checkout"')
        self.assertLess(refuse, download)
        self.assertLess(download, verify)
        self.assertLess(verify, apply)
        # Downloading rewrites the lock, so it happens in a second worktree.
        self.assertIn('downloads="$checkout.deps"', stage)
        self.assertIn('worktree add --quiet --detach "$downloads" "$CODEX_COMMIT"', stage)
        self.assertIn("trap remove_downloads EXIT", stage)


if __name__ == "__main__":
    unittest.main()
