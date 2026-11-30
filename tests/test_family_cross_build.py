from __future__ import annotations

from pathlib import Path
import hashlib
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / "scripts" / "stage-family-01-cross.sh"
BUILD = ROOT / "scripts" / "build-family-cross.sh"
FAMILY_01_ARCHIVED_BUILD = (
    ROOT
    / "scripts"
    / "recipes"
    / "family-01-e7c88edb"
    / "build-family-cross.sh"
)
MANIFEST_PATCH = (
    ROOT
    / "patches"
    / "families"
    / "slf-01-ab6914c92c1f"
    / "manifest-local-crates.patch"
)
LOCK_PATCH = (
    ROOT
    / "patches"
    / "families"
    / "slf-01-ab6914c92c1f"
    / "lock-local-crates.patch"
)


class FamilyCrossBuildTests(unittest.TestCase):
    def test_family_01_stages_exact_dependency_versions(self) -> None:
        stage = STAGE.read_text(encoding="utf-8")
        for identity in (
            "ring-0.17.14",
            "security-framework-2.11.1",
            "mio-1.0.3",
            "tokio-1.44.2",
        ):
            self.assertIn(identity, stage)
        self.assertIn("ring-i686-apple-darwin.patch", stage)
        self.assertIn("patches/mio/kqueue.rs", stage)
        self.assertIn("patches/tokio/signal.rs", stage)
        self.assertIn("git -C \"$codex_root\" apply --check", stage)
        self.assertIn("lock-local-crates.patch", stage)
        self.assertIn(
            "cargo_home=${CARGO_HOME:-/home/pangin/codex-backports/cargo-home}",
            stage,
        )

    def test_manifest_redirects_all_mutated_crates_to_checkout_copies(self) -> None:
        process = subprocess.run(
            ["git", "apply", "--numstat", "--", str(MANIFEST_PATCH)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        patch = MANIFEST_PATCH.read_text(encoding="utf-8")
        for name in ("ring", "security-framework", "mio", "tokio"):
            self.assertIn(f'{name} = {{ path = "patches/{name}" }}', patch)

    def test_family_lock_patch_is_minimal_and_deterministic(self) -> None:
        process = subprocess.run(
            ["git", "apply", "--numstat", "--", str(LOCK_PATCH)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout.strip(), "14\t22\tcodex-rs/Cargo.lock")
        patch = LOCK_PATCH.read_text(encoding="utf-8")
        for name, version in (
            ("ring", "0.17.14"),
            ("security-framework", "2.11.1"),
            ("mio", "1.0.3"),
            ("tokio", "1.44.2"),
        ):
            self.assertIn(f'name = "{name}"', patch)
            self.assertIn(f'version = "{version}"', patch)
        self.assertEqual(patch.count('-source = "registry+'), 4)
        self.assertEqual(patch.count("-checksum = "), 4)
        self.assertEqual(patch.count('-version = "0.0.0"'), 14)
        self.assertEqual(patch.count('+version = "0.4.0"'), 14)

    def test_generic_builder_is_identity_bound_locked_and_offline(self) -> None:
        build = BUILD.read_text(encoding="utf-8")
        self.assertIn('[[ "$actual_commit" != "$CODEX_COMMIT" ]]', build)
        self.assertIn("CARGO_NET_OFFLINE=true", build)
        self.assertNotIn(" update --offline ", build)
        self.assertIn("verify_local_lock_package", build)
        self.assertIn('rust_objcopy="$postprocess_bin_dir/rust-objcopy"', build)
        self.assertIn('ln -sfn -- "$llvm_objcopy" "$rust_objcopy"', build)
        self.assertIn('export PATH="$postprocess_bin_dir:$PATH"', build)
        self.assertEqual(
            build.count("metadata --locked --offline --format-version 1 --no-deps"),
            2,
        )
        self.assertIn("--release --locked --offline", build)
        self.assertIn('echo "source-commit=$actual_commit"', build)
        self.assertIn('echo "staged-lock-sha256=$(file_sha256', build)
        self.assertIn('echo "overlay-tree-sha256=$overlay_tree_sha256"', build)
        self.assertIn('echo "build-script-sha256=$(file_sha256', build)
        self.assertIn('echo "lock-patch-sha256=$(file_sha256', build)
        self.assertIn("stage-family-${family_number}-cross.sh", build)
        self.assertIn("CODEX_SL_STAGE_SCRIPT", build)
        self.assertIn("--target i686-apple-darwin", build)
        self.assertIn("target-cpu=yonah", build)
        self.assertIn("code-mode-host-status=", build)

    def test_completed_family_01_builder_is_content_addressed(self) -> None:
        self.assertEqual(
            hashlib.sha256(FAMILY_01_ARCHIVED_BUILD.read_bytes()).hexdigest(),
            "e7c88edbbd8c2fd0c61ecaa5361669cd726c4e841cd5bf75d27d5a9e8616a61f",
        )


if __name__ == "__main__":
    unittest.main()
