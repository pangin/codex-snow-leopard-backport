"""Which builds of a ledger still have to be run on the Mac."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "built-without-receipt.py"
HEADER = (
    "finished_utc", "ref", "commit", "family_id", "recipe_id", "recipe_digest", "route_status",
    "result", "stage", "verification", "binary_sha256", "binary_bytes", "artifact_dir",
    "seconds", "detail",
)
TAB = chr(9)
NEWLINE = chr(10)


class BuiltWithoutReceipt(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.kit = self.base / "kit"
        (self.kit / "scripts/automation").mkdir(parents=True)
        (self.kit / "artifacts/receipts").mkdir(parents=True)
        (self.kit / "scripts/automation/backport-recipes.json").write_text(json.dumps({
            "schema_version": 1,
            "recipes": [
                {"recipe_id": "latest-new", "recipe_digest": "a" * 64},
                {"recipe_id": "older-one", "recipe_digest": "b" * 64},
            ],
        }), encoding="utf-8")
        self.ledger = self.base / "ledger.tsv"
        self.rows: list[tuple[str, ...]] = []

    def add(self, ref: str, recipe: str, digest: str, result: str = "built", sha: str = "1") -> None:
        self.rows.append((
            "2026-12-01T00:00:00Z", ref, "c" * 40, "slf-00-000000000000", recipe, digest, "ready",
            result, "archive", "static", sha * 64, "100", f"/work/artifacts/{ref}-{len(self.rows)}",
            "60", "",
        ))

    def listed(self, *refs: str) -> list[list[str]]:
        self.ledger.write_text(
            NEWLINE.join(TAB.join(row) for row in [HEADER, *self.rows]) + NEWLINE, encoding="utf-8"
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(self.kit), str(self.ledger), *refs],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return [line.split(TAB) for line in result.stdout.splitlines()]

    def test_builds_with_todays_recipe_and_no_receipt_are_listed_oldest_first(self) -> None:
        self.add("rust-v0.172.0", "latest-new", "a" * 64, sha="2")
        self.add("rust-v0.9.0", "older-one", "b" * 64, sha="3")
        self.add("rust-v0.10.0", "older-one", "b" * 64, sha="4")
        self.assertEqual(
            self.listed(),
            [["rust-v0.9.0", "3" * 64, "/work/artifacts/rust-v0.9.0-1"],
             ["rust-v0.10.0", "4" * 64, "/work/artifacts/rust-v0.10.0-2"],
             ["rust-v0.172.0", "2" * 64, "/work/artifacts/rust-v0.172.0-0"]],
        )

    def test_a_build_made_with_an_earlier_version_of_the_recipe_is_history(self) -> None:
        self.add("rust-v0.171.0", "latest-new", "9" * 64)
        self.add("rust-v0.170.0", "latest-gone", "a" * 64)
        self.assertEqual(self.listed(), [])
        # Built again with the recipe of today, it is the later build that counts.
        self.add("rust-v0.171.0", "latest-new", "a" * 64, sha="5")
        self.assertEqual([row[:2] for row in self.listed()], [["rust-v0.171.0", "5" * 64]])

    def receipt(self, ref: str, sha: str) -> None:
        (self.kit / f"artifacts/receipts/{ref}-physical.json").write_text(
            json.dumps({"ref": ref, "binary": {"sha256": sha}}), encoding="utf-8")

    def test_failed_builds_and_releases_with_a_receipt_are_left_out(self) -> None:
        self.add("rust-v0.9.0", "older-one", "b" * 64, result="failed")
        self.add("rust-v0.10.0", "older-one", "b" * 64, sha="4")
        self.receipt("rust-v0.10.0", "4" * 64)
        self.assertEqual(self.listed(), [])

    def test_the_receipt_of_another_binary_does_not_count(self) -> None:
        # The release ran on the Mac when its recipe was another; the build
        # of today is a different file and has not.
        self.add("rust-v0.44.0", "older-one", "b" * 64, sha="7")
        self.receipt("rust-v0.44.0", "6" * 64)
        self.assertEqual([row[:2] for row in self.listed()], [["rust-v0.44.0", "7" * 64]])
        # A receipt that cannot be read is no receipt either.
        (self.kit / "artifacts/receipts/rust-v0.44.0-physical.json").write_text("{}", encoding="utf-8")
        self.assertEqual([row[0] for row in self.listed()], ["rust-v0.44.0"])
        self.receipt("rust-v0.44.0", "7" * 64)
        self.assertEqual(self.listed(), [])

    def test_named_releases_narrow_the_list(self) -> None:
        self.add("rust-v0.9.0", "older-one", "b" * 64)
        self.add("rust-v0.10.0", "older-one", "b" * 64)
        self.assertEqual([row[0] for row in self.listed("rust-v0.10.0")], ["rust-v0.10.0"])


if __name__ == "__main__":
    unittest.main()
