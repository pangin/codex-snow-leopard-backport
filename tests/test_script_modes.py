"""Scripts that are executed must be executable in the repository itself.

The batches run from a copy of the kit on a Windows drive, where every file
looks executable, so a script committed without the bit builds there and
fails with "Permission denied" in the checkout of the self-hosted builder.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "scripts" / "automation" / "backport-recipes.json"
NUL = chr(0)


def index_modes() -> dict[str, str]:
    """Path to mode for every tracked file under scripts/, from the index."""
    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-s", "-z", "--", "scripts"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        return {}
    modes = {}
    for entry in result.stdout.split(NUL):
        if entry:
            meta, path = entry.split(chr(9), 1)
            modes[path] = meta.split()[0]
    return modes


MODES = index_modes()


@unittest.skipUnless(MODES, "needs the Git index of the kit, not an exported copy")
class ScriptModes(unittest.TestCase):
    def test_every_stage_and_build_step_of_the_registry_is_executable(self) -> None:
        registry = json.loads(REGISTRY.read_text(encoding="utf-8"))["recipes"]
        steps = sorted({recipe[key] for recipe in registry for key in ("stage_script", "build_script")})
        # The stage and the build step of the latest and of the older track,
        # the stage step of the older releases whose HTTP client is in
        # codex-client, that of 0.105.0 (security-framework 3), and that of
        # the latest releases from 0.173.
        self.assertEqual(len(steps), 7)
        self.assertIn("scripts/stage-older-release-codex-client.sh", steps)
        self.assertIn("scripts/stage-older-release-security-framework-3.sh", steps)
        self.assertIn("scripts/stage-latest-release-next.sh", steps)
        # run-backport-release.sh executes these, and the verifier, as programs.
        # The steps of the two reviewed family recipes are no longer named by
        # the registry and stay runnable as they were.
        for path in [*steps, "scripts/verify-snow-leopard-binary.sh",
                     "scripts/inventory-rust-releases.sh",
                     "scripts/stage-family-02-cross.sh", "scripts/build-family-cross.sh"]:
            with self.subTest(path=path):
                self.assertEqual(MODES.get(path), "100755")

    def test_every_script_with_an_interpreter_line_is_executable(self) -> None:
        checked = 0
        for path, mode in sorted(MODES.items()):
            if not path.endswith((".sh", ".py")):
                continue
            with (ROOT / path).open("rb") as stream:
                starts_as_program = stream.read(2) == b"#!"
            with self.subTest(path=path):
                # A file without the line is a library that others source or import.
                self.assertEqual(mode, "100755" if starts_as_program else "100644")
            checked += 1
        self.assertGreater(checked, 40)


class ShellsStartedByTests(unittest.TestCase):
    def test_no_test_starts_bash_by_its_bare_name(self) -> None:
        # On Windows the first "bash" a new process finds is System32's
        # launcher of the Windows Subsystem for Linux, which starts a
        # distribution instead of running the script. Tests name Git's shell
        # there, as test_runtime_probe.py does.
        bare = '["' + 'bash"'
        offenders = [
            path.name for path in sorted((ROOT / "tests").glob("test_*.py"))
            if bare in path.read_text(encoding="utf-8").replace(" ", "")
        ]
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
