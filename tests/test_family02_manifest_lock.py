from __future__ import annotations

from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
FAMILY = ROOT / "patches" / "families" / "slf-02-52eca26f8470"
MANIFEST_PATCH = FAMILY / "manifest-local-crates.patch"
LOCK_PATCH = FAMILY / "lock-local-crates.patch"

LOCAL_CRATES = {
    "ring": "0.17.14",
    "security-framework": "2.11.1",
    "mio": "1.0.4",
    "tokio": "1.46.1",
}

WORKSPACE_PACKAGES = {
    "codex-ansi-escape",
    "codex-apply-patch",
    "codex-arg0",
    "codex-chatgpt",
    "codex-cli",
    "codex-common",
    "codex-core",
    "codex-exec",
    "codex-execpolicy",
    "codex-file-search",
    "codex-linux-sandbox",
    "codex-login",
    "codex-mcp-client",
    "codex-mcp-server",
    "codex-tui",
    "core_test_support",
    "mcp-types",
    "mcp_test_support",
}


def changed_lines(patch: str) -> tuple[list[str], list[str]]:
    removed: list[str] = []
    added: list[str] = []
    for line in patch.splitlines():
        if line.startswith("---") or line.startswith("+++"):
            continue
        if line.startswith("-"):
            removed.append(line[1:])
        elif line.startswith("+"):
            added.append(line[1:])
    return removed, added


class Family02ManifestLockTests(unittest.TestCase):
    def test_manifest_preserves_ratatui_and_adds_only_four_local_crates(self) -> None:
        patch = MANIFEST_PATCH.read_text(encoding="utf-8")
        removed, added = changed_lines(patch)

        self.assertEqual(removed, [])
        self.assertEqual(
            added,
            [
                'ring = { path = "patches/ring" }',
                'security-framework = { path = "patches/security-framework" }',
                'mio = { path = "patches/mio" }',
                'tokio = { path = "patches/tokio" }',
            ],
        )
        self.assertIn(
            'ratatui = { git = "https://github.com/nornagon/ratatui", '
            'branch = "nornagon-v0.29.0-patch" }',
            patch,
        )

        process = subprocess.run(
            ["git", "apply", "--numstat", "--", str(MANIFEST_PATCH)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout.strip(), "4\t0\tcodex-rs/Cargo.toml")

    def test_lock_patch_changes_only_workspace_versions_and_local_sources(self) -> None:
        patch = LOCK_PATCH.read_text(encoding="utf-8")
        removed, added = changed_lines(patch)

        self.assertEqual(added, ['version = "0.11.0"'] * 18)
        self.assertEqual(removed.count('version = "0.0.0"'), 18)

        expected_removed_metadata = {
            'source = "registry+https://github.com/rust-lang/crates.io-index"',
            'checksum = "78bed444cc8a2160f01cbcf811ef18cac863ad68ae8ca62092e8db51d51c761c"',
            'checksum = "a4689e6c2294d81e88dc6261c768b63bc4fcdb852be6d1352498b114f61383b7"',
            'checksum = "897b2245f0b511c87893af39b033e5ca9cce68824c4d7e7630b5a1d339658d02"',
            'checksum = "0cc3a2344dafbe23a245241fe8b09735b521110d30fcefbbd5feb1797ca35d17"',
        }
        self.assertEqual(
            set(removed) - {'version = "0.0.0"'}, expected_removed_metadata
        )
        self.assertEqual(
            removed.count(
                'source = "registry+https://github.com/rust-lang/crates.io-index"'
            ),
            4,
        )
        self.assertEqual(len(removed), 26)

        for package in WORKSPACE_PACKAGES:
            self.assertIn(f'name = "{package}"', patch)
        for package, version in LOCAL_CRATES.items():
            self.assertIn(f'name = "{package}"', patch)
            self.assertIn(f'version = "{version}"', patch)
        self.assertNotIn('name = "ratatui"\n-version', patch)
        self.assertFalse(any(line.startswith(' "') for line in removed + added))

        process = subprocess.run(
            ["git", "apply", "--numstat", "--", str(LOCK_PATCH)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stdout.strip(), "18\t26\tcodex-rs/Cargo.lock")


if __name__ == "__main__":
    unittest.main()
