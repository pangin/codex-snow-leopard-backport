"""Releases whose mio wakes with a one-shot event are staged with the waker patch."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "stage-latest-waker-release.sh"
PATCH = ROOT / "patches" / "mio-waker" / "mio-wake-twice-snow-leopard.patch"
SELECTOR = "codex-rs/patches/mio/src/sys/unix/selector/kqueue.rs"
# Stands in for stage-latest-release.sh: it leaves a staged copy of mio.
FAKE_STAGE = """#!/usr/bin/env bash
set -euo pipefail
echo "staged $1" >> "$FAKE_STAGE_LOG"
if [[ "${FAKE_STAGE_STATUS:-0}" != 0 ]]; then
    exit "$FAKE_STAGE_STATUS"
fi
mkdir -p "$(dirname "$1/%s")"
cp "$FAKE_SELECTOR" "$1/%s"
""" % (SELECTOR, SELECTOR)


def images(patch: str) -> tuple[str, str]:
    """The lines a one-hunk patch expects to find, and the lines it leaves."""
    lines = patch.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("@@")) + 1
    before = [line[1:] for line in lines[start:] if line[:1] in (" ", "-")]
    after = [line[1:] for line in lines[start:] if line[:1] in (" ", "+")]
    return "\n".join(before) + "\n", "\n".join(after) + "\n"


class WakerPatch(unittest.TestCase):
    def test_the_patch_only_doubles_the_change_that_wakes(self) -> None:
        patch = PATCH.read_text(encoding="utf-8")
        self.assertEqual(patch.count("\n@@ "), 1)
        self.assertEqual(
            [line for line in patch.splitlines() if line.startswith(("--- ", "+++ "))],
            ["--- a/src/sys/unix/selector/kqueue.rs", "+++ b/src/sys/unix/selector/kqueue.rs"],
        )
        before, after = images(patch)
        # What it replaces is the one-shot wake sent as a single change ...
        self.assertIn("kevent.fflags = libc::NOTE_TRIGGER;", before)
        self.assertIn("syscall!(kevent(kq, &kevent, 1, ptr::null_mut(), 0, ptr::null()))?;", before)
        # ... and what it leaves sends that change twice in one call.
        self.assertIn("let changes = [kevent, kevent];", after)
        self.assertIn("changes.as_ptr(),", after)
        self.assertIn("changes.len() as Count,", after)
        self.assertNotIn("&kevent, 1,", after)


class WakerStage(unittest.TestCase):
    def setUp(self) -> None:
        git_bash = Path("C:/Program Files/Git/bin/bash.exe")
        self.bash = str(git_bash) if os.name == "nt" and git_bash.is_file() else shutil.which("bash")
        if not self.bash:
            self.skipTest("Bash unavailable")
        probe = subprocess.run([self.bash, "-c", "command -v patch"], capture_output=True, text=True)
        if probe.returncode != 0:
            self.skipTest("patch unavailable")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        self.kit = base / "kit"
        (self.kit / "scripts").mkdir(parents=True)
        (self.kit / "patches/mio-waker").mkdir(parents=True)
        shutil.copyfile(SCRIPT, self.kit / "scripts" / SCRIPT.name)
        shutil.copyfile(PATCH, self.kit / "patches/mio-waker" / PATCH.name)
        (self.kit / "scripts/stage-latest-release.sh").write_text(
            FAKE_STAGE, encoding="utf-8", newline="\n"
        )
        self.checkout = base / "checkout"
        self.checkout.mkdir()
        self.log = base / "stage.log"
        self.fixture = base / "kqueue.rs"
        self.before, self.after = images(PATCH.read_text(encoding="utf-8"))

    def stage(self, selector: str, status: int = 0) -> subprocess.CompletedProcess[str]:
        self.fixture.write_text(selector, encoding="utf-8", newline="\n")
        environment = dict(
            os.environ,
            CODEX_TAG="rust-v0.172.0",
            FAKE_SELECTOR=self.fixture.as_posix(),
            FAKE_STAGE_LOG=self.log.as_posix(),
            FAKE_STAGE_STATUS=str(status),
        )
        return subprocess.run(
            [self.bash, (self.kit / "scripts" / SCRIPT.name).as_posix(), self.checkout.as_posix()],
            capture_output=True, text=True, check=False, timeout=60, env=environment,
        )

    def staged(self) -> str:
        return (self.checkout / SELECTOR).read_bytes().decode("utf-8")

    def leftovers(self) -> list[str]:
        folder = (self.checkout / SELECTOR).parent
        return sorted(path.name for path in folder.iterdir() if path.name != "kqueue.rs")

    def test_the_staged_mio_sends_every_wake_twice(self) -> None:
        # The function sits further down in the real file; the lines above
        # it do not matter to the patch.
        padding = "// selector\n" * 40
        result = self.stage(padding + self.before + "// end\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.staged(), padding + self.after + "// end\n")
        self.assertIn("each wake is sent twice", result.stdout)
        self.assertEqual(self.leftovers(), [])
        # The release was staged the ordinary way first, once.
        self.assertEqual(len(self.log.read_text(encoding="utf-8").splitlines()), 1)

    def test_a_mio_that_wakes_another_way_is_refused_untouched(self) -> None:
        # mio up to 1.2.0: the event exists already and the wake asks for a receipt.
        other = self.before.replace(
            "syscall!(kevent(kq, &kevent, 1, ptr::null_mut(), 0, ptr::null()))?;",
            "syscall!(kevent(kq, &kevent, 1, &mut kevent, 1, ptr::null()))?;",
        )
        self.assertNotEqual(other, self.before)
        result = self.stage(other)
        self.assertEqual(result.returncode, 1)
        self.assertIn("the mio staged for rust-v0.172.0 does not have the one-shot wake", result.stderr)
        self.assertEqual(self.staged(), other)
        self.assertEqual(self.leftovers(), [])

    def test_a_patch_that_was_already_applied_is_refused(self) -> None:
        result = self.stage(self.after)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.staged(), self.after)

    def test_nothing_is_patched_when_staging_fails(self) -> None:
        result = self.stage(self.before, status=7)
        self.assertEqual(result.returncode, 7)
        self.assertFalse((self.checkout / SELECTOR).exists())
        self.assertNotIn("each wake is sent twice", result.stdout)

    def test_the_step_takes_exactly_one_checkout(self) -> None:
        result = subprocess.run(
            [self.bash, (self.kit / "scripts" / SCRIPT.name).as_posix()],
            capture_output=True, text=True, check=False, timeout=60,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)


if __name__ == "__main__":
    unittest.main()
