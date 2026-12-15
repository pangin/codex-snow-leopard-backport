import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "device-check-notes.py"
spec = importlib.util.spec_from_file_location("device_check_notes", SCRIPT)
notes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notes)

REPO = "owner/kit"
BODY = """Codex CLI 0.178.0 for Mac OS X 10.6.

## Files

| File | SHA-256 |

<!-- snow-leopard-device-check: pending -->
## Not checked on a real Mac yet

Published automatically.
<!-- /snow-leopard-device-check -->

## Differences from upstream

- feed
"""
PASSED = [("smoke", "0"), ("tui", "0"), ("completion", "not-in-this-release")]


class DeviceCheckNotesTests(unittest.TestCase):
    def test_a_pass_replaces_the_pending_section_with_what_ran(self):
        text = notes.rewrite("passed", BODY, PASSED, older=False, repo=REPO)
        self.assertNotIn("pending", text)
        self.assertIn("<!-- snow-leopard-device-check: passed -->", text)
        self.assertIn("passed every device check: `smoke`, `tui`.", text)
        self.assertIn("does not have the feature: `completion`.", text)
        self.assertIn("Sign-in with a real account was not part of these checks.", text)
        self.assertIn("## Differences from upstream", text)
        self.assertNotIn("older release", text)

    def test_an_older_release_says_where_the_newest_is(self):
        text = notes.rewrite("passed", BODY, PASSED, older=True, repo=REPO)
        self.assertIn("This is an older release.", text)
        self.assertLess(text.index("older release"), text.index("## Files"))

    def test_a_pass_needs_every_check_passing(self):
        with self.assertRaises(ValueError):
            notes.rewrite("passed", BODY, PASSED + [("reach", "1")], older=False, repo=REPO)
        with self.assertRaises(ValueError):
            notes.rewrite("passed", BODY, [], older=False, repo=REPO)

    def test_a_failure_names_the_failing_checks_and_stays_marked(self):
        text = notes.rewrite("failed", BODY, PASSED + [("reach", "1")], older=False, repo=REPO)
        self.assertIn("<!-- snow-leopard-device-check: failed -->", text)
        self.assertIn("`reach` (1)", text)
        self.assertNotIn("<!-- snow-leopard-device-check: pending -->", text)

    def test_notes_without_a_pending_section_are_refused(self):
        with self.assertRaises(ValueError):
            notes.rewrite("passed", "no section here\n", PASSED, older=False, repo=REPO)


if __name__ == "__main__":
    unittest.main()
