"""mio's one-shot Darwin wake is sent twice, because Mac OS X 10.6 loses every other one."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches" / "latest" / "mio-wake-twice-snow-leopard.patch"
DESCRIPTOR_PATCH = ROOT / "patches" / "latest" / "mio-fdupfd-snow-leopard.patch"
STAGE = ROOT / "scripts" / "stage-latest-cross.sh"
PROBE = ROOT / "tests" / "kqueue-wake-probe.c"
SELECTOR = "src/sys/unix/selector/kqueue.rs"


def images(patch: str) -> tuple[str, str]:
    """The lines a one-hunk patch expects to find, and the lines it leaves."""
    lines = patch.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith("@@")) + 1
    before = [line[1:] for line in lines[start:] if line[:1] in (" ", "-")]
    after = [line[1:] for line in lines[start:] if line[:1] in (" ", "+")]
    return "\n".join(before) + "\n", "\n".join(after) + "\n"


class MioWakerPatch(unittest.TestCase):
    def test_the_patch_only_doubles_the_change_that_wakes(self) -> None:
        patch = PATCH.read_text(encoding="utf-8")
        self.assertEqual(patch.count("\n@@ "), 1)
        self.assertEqual(
            [line for line in patch.splitlines() if line.startswith(("--- ", "+++ "))],
            [f"--- a/{SELECTOR}", f"+++ b/{SELECTOR}"],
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

    def test_it_applies_without_fuzz_and_not_to_the_older_wake(self) -> None:
        if not shutil.which("patch"):
            self.skipTest("patch unavailable")
        before, after = images(PATCH.read_text(encoding="utf-8"))
        # mio up to 1.2.0: the event exists already and the wake asks for a receipt.
        older = before.replace(
            "syscall!(kevent(kq, &kevent, 1, ptr::null_mut(), 0, ptr::null()))?;",
            "syscall!(kevent(kq, &kevent, 1, &mut kevent, 1, ptr::null()))",
        )
        self.assertNotEqual(older, before)
        padding = "// selector\n" * 40
        for name, source, status, expected in (
            ("one-shot", padding + before, 0, padding + after),
            ("set-up", padding + older, 1, padding + older),
            ("already patched", padding + after, 1, padding + after),
        ):
            with self.subTest(wake=name), tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / SELECTOR
                target.parent.mkdir(parents=True)
                target.write_bytes(source.encode("utf-8"))
                with PATCH.open("rb") as stream:
                    result = subprocess.run(
                        ["patch", "--fuzz=0", "--no-backup-if-mismatch", "--forward", "--batch",
                         "--reject-file=-", "-d", directory, "-p1"],
                        stdin=stream, capture_output=True, check=False,
                    )
                self.assertEqual(result.returncode, status, result.stdout)
                self.assertEqual(target.read_bytes().decode("utf-8"), expected)

    def test_the_stage_step_patches_the_one_shot_wake_and_proves_the_other(self) -> None:
        stage = STAGE.read_text(encoding="utf-8")
        descriptor = stage.index('patches/latest/mio-fdupfd-snow-leopard.patch"')
        waker = stage.index('patches/latest/mio-wake-twice-snow-leopard.patch"')
        refusal = stage.index("wakes with a one-shot event, which Mac OS X 10.6 loses every other time")
        self.assertLess(descriptor, waker)
        self.assertLess(waker, refusal)
        self.assertIn('if [[ "$mio_waker" == wake-twice ]]; then\n'
                      '    patch --fuzz=0 --no-backup-if-mismatch -d "$codex_rs/patches/mio" -p1', stage)
        # A copy selected as waking the old way is checked, not trusted.
        self.assertIn("elif grep -Fq 'libc::EV_ADD | libc::EV_ONESHOT'", stage)
        self.assertIn("1.2.0) mio_waker=none ;;", stage)
        self.assertIn("1.2.4) mio_waker=wake-twice ;;", stage)

    def test_both_mio_patches_touch_the_same_file_in_different_places(self) -> None:
        descriptor = DESCRIPTOR_PATCH.read_text(encoding="utf-8")
        self.assertIn(f"+++ b/{SELECTOR}", descriptor)
        self.assertIn("pub fn try_clone", descriptor)
        self.assertNotIn("NOTE_TRIGGER", descriptor)

    def test_the_probe_measures_the_three_ways_of_waking(self) -> None:
        probe = PROBE.read_text(encoding="utf-8")
        for form in ("PUBLISHED", "TWICE", "SETUP"):
            self.assertIn(form, probe)
        self.assertIn("EV_ADD | EV_ONESHOT, NOTE_TRIGGER", probe)
        self.assertIn("kqueue-wake-probe: PASS", probe)


if __name__ == "__main__":
    unittest.main()
