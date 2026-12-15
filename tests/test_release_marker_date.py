import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "release-marker-date.py"
spec = importlib.util.spec_from_file_location("release_marker_date", SCRIPT)
marker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(marker)

RELEASES = [
    {"tag_name": "rust-v0.176.0", "created_at": "2026-12-09T00:03:11Z"},
    {"tag_name": "rust-v0.177.0", "created_at": "2026-12-10T00:03:13Z"},
    {"tag_name": "rust-v0.177.4", "created_at": "2026-12-12T00:03:16Z"},
    {"tag_name": "rust-v0.9.0", "created_at": "2025-08-01T00:00:10Z"},
    {"tag_name": "rust-v0.178.0-alpha.1", "created_at": "2027-01-01T00:00:00Z"},
]


class ReleaseMarkerDateTests(unittest.TestCase):
    def test_a_new_newest_release_keeps_its_upstream_date(self):
        date, warnings = marker.marker_date("rust-v0.178.0", "2026-12-15T18:20:05Z", RELEASES)
        self.assertEqual(date, "2026-12-15T18:20:05Z")
        self.assertEqual(warnings, [])

    def test_a_patch_published_after_a_newer_version_goes_just_before_it(self):
        date, _ = marker.marker_date("rust-v0.176.1", "2026-12-11T09:00:00Z", RELEASES)
        self.assertEqual(date, "2026-12-10T00:03:12Z")

    def test_a_date_before_the_previous_version_moves_after_it(self):
        date, _ = marker.marker_date("rust-v0.177.1", "2026-12-01T00:00:00Z", RELEASES)
        self.assertEqual(date, "2026-12-10T00:03:14Z")

    def test_its_own_earlier_release_is_ignored(self):
        date, warnings = marker.marker_date("rust-v0.177.0", "2026-12-10T00:03:13Z", RELEASES)
        self.assertEqual((date, warnings), ("2026-12-10T00:03:13Z", []))

    def test_no_room_between_neighbours_is_reported(self):
        _, warnings = marker.marker_date(
            "rust-v0.176.5",
            "2026-12-10T00:03:13Z",
            [
                {"tag_name": "rust-v0.176.4", "created_at": "2026-12-10T00:03:13Z"},
                {"tag_name": "rust-v0.177.0", "created_at": "2026-12-10T00:03:14Z"},
            ],
        )
        self.assertIn("no room", warnings[0])

    def test_a_same_day_name_order_that_disagrees_is_reported(self):
        _, warnings = marker.marker_date(
            "rust-v0.10.0",
            "2025-08-01T12:00:00Z",
            [{"tag_name": "rust-v0.9.0", "created_at": "2025-08-01T00:00:10Z"}],
        )
        self.assertIn("sort by name the wrong way", warnings[0])

    def test_only_final_refs_are_accepted(self):
        with self.assertRaises(ValueError):
            marker.marker_date("rust-v0.178.0-alpha.2", "2026-12-15T00:00:00Z", RELEASES)


if __name__ == "__main__":
    unittest.main()
