"""File times in a reused target directory are rounded down, never forward."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "settle-target-times.py"
SECOND = 1_000_000_000
BASE = 1_700_000_000 * SECOND


class SettleTargetTimes(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.target = Path(directory.name) / "target"

    def make(self, name: str, mtime_ns: int) -> Path:
        path = self.target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        os.utime(path, ns=(mtime_ns, mtime_ns))
        return path

    def settle(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *arguments],
            capture_output=True, text=True, check=False,
        )

    def test_a_build_script_is_no_longer_newer_than_its_own_output(self) -> None:
        # Compiled at .4, run at .9; Cargo dated the output to the start of
        # the run and the shared drive kept only the second.
        script = self.make("release/build/libc-1/build_script_build", BASE + 400_000_000)
        output = self.make("release/build/libc-2/output", BASE)
        library = self.make("release/deps/liblibc.rlib", BASE + 2 * SECOND + 700_000_000)
        self.assertGreater(script.stat().st_mtime_ns, output.stat().st_mtime_ns)

        result = self.settle(str(self.target))
        self.assertEqual(result.returncode, 0, result.stderr)
        times = [path.stat().st_mtime_ns for path in (script, output, library)]
        self.assertEqual(times, [BASE, BASE, BASE + 2 * SECOND])
        # What Cargo tests is "the dependency is newer", and it no longer is.
        self.assertFalse(script.stat().st_mtime_ns > output.stat().st_mtime_ns)

    def test_nothing_is_made_newer_so_a_changed_source_is_still_seen(self) -> None:
        dep_info = self.make("release/.fingerprint/codex-1/dep-lib-codex", BASE + 900_000_000)
        before = dep_info.stat().st_mtime_ns
        self.assertEqual(self.settle(str(self.target)).returncode, 0)
        after = dep_info.stat().st_mtime_ns
        self.assertLessEqual(after, before)
        # A source edited later in the very same second still compares newer.
        source_edited_at = BASE + 950_000_000
        self.assertGreater(source_edited_at, after)

    def test_is_idempotent_and_accepts_a_directory_that_does_not_exist_yet(self) -> None:
        whole = self.make("release/whole", BASE + 5 * SECOND)
        self.assertEqual(self.settle(str(self.target)).returncode, 0)
        self.assertEqual(self.settle(str(self.target)).returncode, 0)
        self.assertEqual(whole.stat().st_mtime_ns, BASE + 5 * SECOND)
        self.assertEqual(self.settle(str(self.target / "absent")).returncode, 0)
        self.assertEqual(self.settle().returncode, 2)


if __name__ == "__main__":
    unittest.main()
