import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "use-snow-leopard-release-feed.py"
STAGE = ROOT / "scripts" / "stage-latest-cross-next.sh"
MAKER = ROOT / "scripts" / "automation" / "make-latest-recipes.py"

API = '"https://api.github.com/repos/openai/codex/releases/latest"'
PAGE = '"https://github.com/openai/codex/releases/latest"'

# The literals as 0.173.0 to 0.177.3 have them, in shortened files.
FILES = {
    "tui/src/updates.rs": f"const LATEST_RELEASE_URL: &str = {API};\n",
    "cli/src/doctor/updates.rs": (
        f"const GITHUB_LATEST_RELEASE_URL: &str = {API};\n"
        'InstallMethod::Npm => "npm install -g @openai/codex",\n'
    ),
    "tui/src/update_prompt.rs": f"const RELEASE_NOTES_URL: &str = {PAGE};\n",
    "tui/src/history_cell/notices.rs": (
        '"See ",\n"https://github.com/openai/codex"\n.underlined(),\n'
        f"{PAGE}\n.underlined(),\n"
        '"See https://github.com/openai/codex for installation options.".to_string()\n'
        f"Line::from({PAGE}),\n"
    ),
}


def write_tree(root: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))


class ReleaseFeedRuleTest(unittest.TestCase):
    def run_rule(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SCRIPT), *args],
                              capture_output=True, text=True, check=False)

    def test_every_upstream_release_url_points_at_the_kit_releases(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            write_tree(root, FILES)
            check = self.run_rule("--check", str(root))
            self.assertEqual(check.returncode, 0, check.stderr)
            self.assertEqual(check.stdout.strip(),
                             "release_feed=pangin/codex-snow-leopard-backport")
            self.assertEqual((root / "tui/src/updates.rs").read_text(encoding="utf-8"),
                             FILES["tui/src/updates.rs"], "--check must not write")

            result = self.run_rule(str(root))
            self.assertEqual(result.returncode, 0, result.stderr)
            for relative in FILES:
                text = (root / relative).read_text(encoding="utf-8")
                self.assertNotIn("github.com/openai/codex", text, relative)
                self.assertNotIn("repos/openai/codex", text, relative)
                self.assertIn("pangin/codex-snow-leopard-backport/releases/latest", text, relative)
            self.assertIn(
                '"https://api.github.com/repos/pangin/codex-snow-leopard-backport/releases/latest"',
                (root / "tui/src/updates.rs").read_text(encoding="utf-8"))
            self.assertIn("@openai/codex",
                          (root / "cli/src/doctor/updates.rs").read_text(encoding="utf-8"),
                          "npm package names are not release URLs")
            notices = (root / "tui/src/history_cell/notices.rs").read_text(encoding="utf-8")
            self.assertEqual(notices.count("pangin/codex-snow-leopard-backport/releases/latest"), 4)

            again = self.run_rule(str(root))
            self.assertEqual(again.returncode, 1, "a rewritten checkout is refused")

    def test_a_file_that_differs_is_refused_and_nothing_is_written(self) -> None:
        for relative in FILES:
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as raw:
                root = Path(raw)
                changed = dict(FILES)
                changed[relative] = FILES[relative] + FILES[relative]
                write_tree(root, changed)
                result = self.run_rule(str(root))
                self.assertEqual(result.returncode, 1)
                self.assertIn(relative, result.stderr)
                self.assertEqual((root / "tui/src/updates.rs").read_text(encoding="utf-8"),
                                 changed["tui/src/updates.rs"])

    def test_a_missing_file_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            files = dict(FILES)
            del files["cli/src/doctor/updates.rs"]
            write_tree(root, files)
            result = self.run_rule("--check", str(root))
            self.assertEqual(result.returncode, 1)
            self.assertIn("missing cli/src/doctor/updates.rs", result.stderr)


class ReleaseFeedStagingTest(unittest.TestCase):
    def test_the_next_track_checks_first_and_rewrites_after_the_patches(self) -> None:
        source = STAGE.read_text(encoding="utf-8")
        check = source.index('use-snow-leopard-release-feed.py" --check')
        selection_end = source.index('if [[ "$mode" == "--print-patch-selection" ]]')
        self.assertLess(check, selection_end, "checked while choosing the patches")
        rewrite = source.index('use-snow-leopard-release-feed.py" "$codex_rs"')
        self.assertLess(source.index('use-rustls-by-default.py" "$codex_rs/http-client"'), rewrite)
        self.assertLess(rewrite, source.index('select_compatibility_patches "$codex_rs"\nif'))
        older = (ROOT / "scripts" / "stage-latest-cross.sh").read_text(encoding="utf-8")
        self.assertNotIn("use-snow-leopard-release-feed", older,
                         "the recipes before 0.173 keep their inputs")

    def test_only_the_next_track_recipes_pin_the_rule(self) -> None:
        spec = importlib.util.spec_from_file_location("make_latest_recipes", MAKER)
        maker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(maker)
        self.assertIn("scripts/use-snow-leopard-release-feed.py", maker.NEXT_SCRIPTS)
        self.assertNotIn("scripts/use-snow-leopard-release-feed.py", maker.SCRIPTS)


if __name__ == "__main__":
    unittest.main()
