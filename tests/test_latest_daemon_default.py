"""The terminal UI must not need a background server that a single binary cannot install."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PATCH = ROOT / "patches" / "latest" / "codex-disable-daemon-auto-start-i686-macos.patch"
CODE_MODE_PATCH = ROOT / "patches" / "latest" / "codex-disable-code-mode-host-i686-macos.patch"
STAGE = ROOT / "scripts" / "stage-latest-cross.sh"
FEATURES = "codex-rs/features/src/lib.rs"
NARROWED = '!cfg!(all(target_os = "macos", target_arch = "x86"))'


def spec(name: str, key: str, default: str) -> str:
    return (
        "    FeatureSpec {\n"
        f"        id: Feature::{name},\n"
        f'        key: "{key}",\n'
        "        stage: Stage::Stable,\n"
        f"        default_enabled: {default},\n"
        "    },\n"
    )


def features(*, after: str) -> str:
    # The entry is followed by different features in different releases.
    return (
        "static FEATURES: &[FeatureSpec] = &[\n"
        + spec("ShellTool", "shell_tool", "true")
        + spec("CodeModeHost", "code_mode_host", "true")
        + spec("DaemonAutoStart", "daemon_auto_start", "true")
        + spec(after, after.lower(), "true")
        + "];\n"
    )


class DaemonDefault(unittest.TestCase):
    def test_the_patch_changes_one_default_and_nothing_else(self) -> None:
        patch = PATCH.read_text(encoding="utf-8")
        self.assertEqual(patch.count("\n@@ "), 1)
        self.assertEqual(
            [line for line in patch.splitlines() if line.startswith(("--- ", "+++ "))],
            [f"--- a/{FEATURES}", f"+++ b/{FEATURES}"],
        )
        removed = [line[1:].strip() for line in patch.splitlines()
                   if line.startswith("-") and not line.startswith("---")]
        added = [line[1:].strip() for line in patch.splitlines()
                 if line.startswith("+") and not line.startswith("+++")]
        self.assertEqual(removed, ["default_enabled: true,"])
        self.assertEqual([line for line in added if not line.startswith("//")],
                         [f"default_enabled: {NARROWED},"])
        self.assertIn("        id: Feature::DaemonAutoStart,", patch)

    def test_it_applies_whatever_feature_follows_and_after_the_code_mode_patch(self) -> None:
        git = shutil.which("git")
        if not git:
            self.skipTest("git unavailable")
        for after in ("TuiWorkspace", "RealtimeConversation"):
            with self.subTest(next_feature=after), tempfile.TemporaryDirectory() as directory:
                target = Path(directory) / FEATURES
                target.parent.mkdir(parents=True)
                target.write_bytes(features(after=after).encode("utf-8"))

                def run(*arguments: str) -> subprocess.CompletedProcess[str]:
                    return subprocess.run([git, "-c", "core.autocrlf=false", *arguments],
                                          cwd=directory, capture_output=True, text=True, check=False)

                self.assertEqual(run("init", "-q").returncode, 0)
                for patch in (CODE_MODE_PATCH, PATCH):
                    result = run("apply", str(patch))
                    self.assertEqual(result.returncode, 0, result.stderr)
                text = target.read_bytes().decode("utf-8")
                entry = text[text.index("id: Feature::DaemonAutoStart,"):]
                entry = entry[:entry.index("    },")]
                self.assertIn(f"default_enabled: {NARROWED},", entry)
                # Both defaults are narrowed, and only those two.
                self.assertEqual(text.count(NARROWED), 2)
                self.assertEqual(text.count("default_enabled: true,"), 2)
                # A default that is already off gives the patch nothing to apply to.
                self.assertNotEqual(run("apply", "--check", str(PATCH)).returncode, 0)

    def test_the_stage_step_applies_it_only_where_the_default_is_on(self) -> None:
        stage = STAGE.read_text(encoding="utf-8")
        self.assertIn("/id: Feature::DaemonAutoStart,/ { inside = 1; next }", stage)
        self.assertIn('"$script_root/patches/latest/codex-disable-daemon-auto-start-i686-macos.patch"', stage)
        # Chosen by the release's own default, and applied with the other source patches.
        selection = stage.index("daemon_auto_start=default-off")
        application = stage.index('"${daemon_patches[@]}" \\')
        self.assertLess(selection, application)
        self.assertIn("starts a background server that no known feature turns off", stage)
        self.assertIn("unsupported default for the background server", stage)


if __name__ == "__main__":
    unittest.main()
