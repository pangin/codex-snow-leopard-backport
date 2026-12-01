"""What the builder removes after a build, and what it leaves."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "clean-backport-work.sh"
DRIVER = ROOT / "scripts" / "automation" / "run-backport-release.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "codex-new-release.yml"
REF = "rust-v0.4.0"
RUN = ("46644500788", "1")
# On Windows a bare "bash" is the launcher of the Windows Subsystem for Linux
# in System32, which starts a distribution: only Git's shell is used there.
GIT_BASH = Path("C:/Program Files/Git/bin/bash.exe")
if os.name == "nt":
    BASH = str(GIT_BASH) if GIT_BASH.is_file() else None
else:
    BASH = shutil.which("bash")


class CleanupPlacement(unittest.TestCase):
    def test_the_workflow_cleans_up_last_and_after_a_failed_build_too(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        job = workflow[workflow.index("  backport:"):workflow.index("  finalize:")]
        step = job.index("- name: Remove the checkout and the intermediate objects")
        # The receipt is made from the binary in the target directory, and the
        # upload takes the log: both come first.
        for earlier in ("- name: Upload build log and verified binaries",
                        "- name: Create identity-bound success receipt (build-only)",
                        "- name: Upload build receipt awaiting physical verification"):
            self.assertLess(job.index(earlier), step)
        body = job[step:]
        self.assertIn("if: always()", body.split("run:", 1)[0])
        self.assertIn(
            'scripts/automation/clean-backport-work.sh "$RELEASE_REF" "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT"',
            body,
        )
        for variable in ("CODEX_SL_UPSTREAM_REPO", "CODEX_SL_WORK_ROOT", "CODEX_SL_TARGET_ROOT"):
            self.assertIn(f"{variable}: ${{{{ vars.{variable} }}}}", body)

    def test_it_removes_the_paths_the_driver_makes(self) -> None:
        driver = DRIVER.read_text(encoding="utf-8")
        script = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('checkout="$work_root/$release_ref-$run_suffix"', driver)
        self.assertIn("run_suffix=${GITHUB_RUN_ID:-manual}-${GITHUB_RUN_ATTEMPT:-1}", driver)
        self.assertIn('checkout="$work_root/$release_ref-$run_id-$run_attempt"', script)
        self.assertIn('export CARGO_TARGET_DIR="$CODEX_SL_TARGET_ROOT/$release_ref"', driver)
        self.assertIn('target="$target_root/$release_ref"', script)
        # The archive is never named in it.
        self.assertNotIn("artifacts", script)


@unittest.skipUnless(BASH and shutil.which("git"), "needs bash and git")
class CleanupBehaviour(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.upstream = self.base / "upstream"
        self.work = self.base / "work"
        self.target = self.base / "target"
        for path in (self.upstream, self.work, self.target):
            path.mkdir()
        self.git("init", "-q")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid",
                 "commit", "-q", "--allow-empty", "-m", "release")
        self.checkout = self.work / f"{REF}-{RUN[0]}-{RUN[1]}"
        self.git("worktree", "add", "-q", "--detach", self.checkout.as_posix())
        (self.checkout / "built.o").write_text("object", encoding="utf-8")
        self.objects = self.target / REF
        (self.objects / "release").mkdir(parents=True)
        (self.objects / "release" / "codex").write_text("binary", encoding="utf-8")
        self.archive = self.work / "artifacts" / self.checkout.name
        self.archive.mkdir(parents=True)
        (self.archive / "codex").write_text("binary", encoding="utf-8")
        (self.work / "logs").mkdir()
        (self.work / "logs" / "build.log").write_text("log", encoding="utf-8")

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-C", self.upstream.as_posix(), *arguments],
            capture_output=True, text=True, check=True,
        ).stdout

    def clean(self, *arguments: str, **changed: str) -> subprocess.CompletedProcess[str]:
        env = os.environ | {
            "CODEX_SL_UPSTREAM_REPO": self.upstream.as_posix(),
            "CODEX_SL_WORK_ROOT": self.work.as_posix(),
            "CODEX_SL_TARGET_ROOT": self.target.as_posix(),
        } | changed
        return subprocess.run(
            [BASH, SCRIPT.as_posix(), *(arguments or (REF, *RUN))],
            env=env, capture_output=True, text=True, check=False,
        )

    def test_the_checkout_and_the_objects_go_and_the_archive_stays(self) -> None:
        result = self.clean()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.checkout.exists())
        self.assertFalse(self.objects.exists())
        self.assertEqual((self.archive / "codex").read_text(encoding="utf-8"), "binary")
        self.assertTrue((self.work / "logs" / "build.log").is_file())
        self.assertNotIn(self.checkout.name, self.git("worktree", "list"))
        # Nothing is left to do a second time, and that is not an error.
        again = self.clean()
        self.assertEqual((again.returncode, again.stdout), (0, ""))

    def test_a_download_checkout_left_by_a_killed_stage_step_goes_too(self) -> None:
        downloads = Path(self.checkout.as_posix() + ".deps")
        self.git("worktree", "add", "-q", "--detach", downloads.as_posix())
        result = self.clean()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(downloads.exists())
        self.assertFalse(self.checkout.exists())

    def test_other_builds_are_not_touched(self) -> None:
        other_checkout = self.work / f"{REF}-46652157631-1"
        self.git("worktree", "add", "-q", "--detach", other_checkout.as_posix())
        other_objects = self.target / "rust-v0.172.0"
        other_objects.mkdir()
        self.assertEqual(self.clean().returncode, 0)
        self.assertTrue(other_checkout.is_dir())
        self.assertTrue(other_objects.is_dir())

    def test_names_that_could_reach_outside_are_refused(self) -> None:
        for arguments in (("rust-v0.4.0/../..", *RUN), ("../work", *RUN), ("rust-v", *RUN),
                          (REF, "../x", "1"), (REF, RUN[0], "1/..")):
            with self.subTest(arguments=arguments):
                result = self.clean(*arguments)
                self.assertEqual(result.returncode, 2, result.stdout)
                self.assertIn("refusing to clean up", result.stderr)
        self.assertTrue(self.checkout.is_dir())
        self.assertTrue(self.objects.is_dir())

    def test_a_target_root_that_is_the_work_root_is_refused(self) -> None:
        result = self.clean(CODEX_SL_TARGET_ROOT=self.work.as_posix())
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("unsafe target root", result.stderr)
        self.assertTrue(self.archive.is_dir())


if __name__ == "__main__":
    unittest.main()
