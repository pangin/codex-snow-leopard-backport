"""Large builds take turns: the lock that run-backport-release.sh takes."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts" / "automation" / "build-slot.sh"
DRIVER = ROOT / "scripts" / "automation" / "run-backport-release.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "codex-new-release.yml"
BASH = shutil.which("bash")
HAS_FLOCK = BASH is not None and shutil.which("flock") is not None and os.name == "posix"


class BuildSlotPlacementTests(unittest.TestCase):
    def test_the_driver_waits_for_its_turn_before_it_stages_and_compiles(self) -> None:
        driver = DRIVER.read_text(encoding="utf-8")
        take = driver.index("take_build_slot")
        self.assertLess(driver.index('. "$script_root/scripts/automation/build-slot.sh"'), take)
        # The worktree is added first: Git may leave a housekeeping process
        # behind, and that must not inherit the lock.
        self.assertLess(driver.index("worktree add --detach"), take)
        self.assertLess(take, driver.index('"$script_root/$stage_script" "$checkout"'))
        self.assertLess(take, driver.index('"$script_root/$build_script" "$checkout"'))

    def test_the_workflow_hands_the_builder_the_lock_of_its_machine(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertEqual(
            workflow.count("CODEX_SL_BUILD_SLOT_LOCK: ${{ vars.CODEX_SL_BUILD_SLOT_LOCK }}"), 1
        )

    def test_nothing_is_locked_without_the_variable(self) -> None:
        helper = HELPER.read_text(encoding="utf-8")
        body = helper[helper.index("take_build_slot() {"):]
        guard = body.index('if [[ -z "$lock" ]]; then')
        self.assertLess(guard, body.index("flock"))
        self.assertIn("return 0", body[guard:body.index("flock")])


@unittest.skipUnless(HAS_FLOCK, "needs bash and flock on a POSIX system")
class BuildSlotBehaviourTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.lock = Path(self.directory.name) / "locks" / "slot.lock"

    def shell(self, script: str, lock: str | None, **popen: object) -> subprocess.Popen[str]:
        env = dict(os.environ)
        env.pop("CODEX_SL_BUILD_SLOT_LOCK", None)
        if lock is not None:
            env["CODEX_SL_BUILD_SLOT_LOCK"] = lock
        return subprocess.Popen(
            [BASH, "-c", f'set -euo pipefail; . "{HELPER}"; take_build_slot; {script}'],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            **popen,
        )

    def free(self) -> bool:
        return subprocess.run(
            ["flock", "--nonblock", str(self.lock), "true"], check=False
        ).returncode == 0

    def wait_until_held(self) -> None:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.lock.exists() and not self.free():
                return
            time.sleep(0.05)
        self.fail("the lock was never taken")

    def test_without_the_variable_the_build_just_runs(self) -> None:
        process = self.shell("echo built", None)
        out, err = process.communicate(timeout=20)
        self.assertEqual((process.returncode, out.strip(), err), (0, "built", ""))
        self.assertFalse(self.lock.exists())

    def test_the_lock_is_held_for_the_whole_build_and_by_what_it_starts(self) -> None:
        # The build itself is a child process, as cargo is of the driver.
        process = self.shell("bash -c 'read -r line'; echo built", str(self.lock), stdin=subprocess.PIPE)
        try:
            self.wait_until_held()
            self.assertFalse(self.free())
        finally:
            out, err = process.communicate("go" + chr(10), timeout=20)
        self.assertEqual((process.returncode, out.strip()), (0, "built"))
        self.assertIn(f"build slot taken: {self.lock}", err)
        self.assertTrue(self.free())

    def test_a_second_build_waits_and_says_so(self) -> None:
        first = self.shell("read -r line", str(self.lock), stdin=subprocess.PIPE)
        self.wait_until_held()
        second = self.shell("echo second built", str(self.lock))
        try:
            time.sleep(1.5)
            self.assertIsNone(second.poll(), "the second build did not wait")
        finally:
            first.communicate("go" + chr(10), timeout=20)
        out, err = second.communicate(timeout=20)
        self.assertEqual((second.returncode, out.strip()), (0, "second built"))
        self.assertIn(f"waiting for the build slot: {self.lock}", err)
        self.assertRegex(err, r"build slot taken after waiting [0-9]+ seconds")

    def test_a_killed_build_leaves_the_slot_free(self) -> None:
        process = self.shell("read -r line", str(self.lock), stdin=subprocess.PIPE)
        self.wait_until_held()
        process.kill()
        process.communicate(timeout=20)
        self.assertTrue(self.free())

    def test_a_failed_build_leaves_the_slot_free(self) -> None:
        process = self.shell("exit 7", str(self.lock))
        process.communicate(timeout=20)
        self.assertEqual(process.returncode, 7)
        self.assertTrue(self.free())

    def test_a_relative_lock_path_is_refused(self) -> None:
        process = self.shell("echo built", "locks/slot.lock")
        out, err = process.communicate(timeout=20)
        self.assertEqual((process.returncode, out), (2, ""))
        self.assertIn("must be an absolute path", err)


if __name__ == "__main__":
    unittest.main()
