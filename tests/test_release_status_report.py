"""Every final release gets one status row, built only from its own records."""

from __future__ import annotations

import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "release-status-report.py"


def write_tsv(path: Path, header: tuple[str, ...], rows: list[tuple[str, ...]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    return path


def read_tsv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


class ReleaseStatusReport(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.catalog = write_tsv(
            self.root / "catalog.tsv",
            ("ref", "github_release", "published_at", "workspace_version", "family_id",
             "tag_object", "commit", "tag_date"),
            [
                ("rust-v0.172.0", "stable", "2026-11-24T10:00:00Z", "0.172.0", "slf-18-aaaaaaaaaaaa", "t1", "c1", ""),
                ("rust-v0.172.0-alpha.3", "prerelease", "2026-11-20T10:00:00Z", "", "slf-18-aaaaaaaaaaaa", "t2", "c2", ""),
                ("rust-v0.171.0", "stable", "2026-11-19T10:00:00Z", "0.171.0", "slf-18-aaaaaaaaaaaa", "t3", "c3", ""),
                ("rust-v0.148.0", "stable", "2026-08-01T10:00:00Z", "0.148.0", "slf-13-bbbbbbbbbbbb", "t4", "c4", ""),
                ("rust-v0.11.0", "stable", "2025-07-30T10:00:00Z", "0.11.0", "slf-02-cccccccccccc", "t5", "c5", ""),
                ("rust-v0.10.0", "stable", "2025-07-24T10:00:00Z", "0.10.0", "slf-02-cccccccccccc", "t6", "c6", ""),
                ("rust-v0.9.0-beta", "tag-only", "", "", "slf-02-cccccccccccc", "t7", "c7", ""),
            ],
        )
        self.routes = self.root / "routes.json"
        self.routes.write_text(
            json.dumps({"routes": [
                {"ref": "rust-v0.172.0", "route_status": "canary_required", "recipe_id": "latest-new"},
                {"ref": "rust-v0.171.0", "route_status": "canary_required", "recipe_id": "latest-new"},
                {"ref": "rust-v0.148.0", "route_status": "missing_recipe"},
                {"ref": "rust-v0.11.0", "route_status": "ready", "recipe_id": "family-02"},
                {"ref": "rust-v0.10.0", "route_status": "recipe_scope_mismatch"},
            ]}),
            encoding="utf-8",
        )
        self.survey = write_tsv(
            self.root / "survey.tsv",
            ("ref", "commit", "rust_pin", "stage_source", "detail"),
            [
                ("rust-v0.172.0", "c1", "1.99.1", "ok", ""),
                ("rust-v0.171.0", "c3", "1.99.1", "ok", ""),
                ("rust-v0.148.0", "c4", "1.95.0", "failed",
                 "error: codex-rs/exec-server/src/no_follow/unix.rs: No such file or directory"),
            ],
        )
        ledger_header = ("finished_utc", "ref", "commit", "family_id", "recipe_id", "recipe_digest",
                         "route_status", "result", "stage", "verification", "binary_sha256",
                         "binary_bytes", "artifact_dir", "seconds", "detail")
        self.ledger = write_tsv(
            self.root / "ledger.tsv", ledger_header,
            [
                # Built once with a recipe that has since been replaced.
                ("t", "rust-v0.172.0", "c1", "f", "latest-old", "d0", "canary_required", "built",
                 "archive", "static", "1" * 64, "1", "a", "9", "CLI only"),
                ("t", "rust-v0.172.0", "c1", "f", "latest-new", "d1", "canary_required", "built",
                 "archive", "static", "2" * 64, "1", "a", "9", "CLI only"),
                ("t", "rust-v0.171.0", "c3", "f", "latest-new", "d1", "canary_required", "failed",
                 "compile", "none", "", "", "", "9", "exit 101: error[E0425]: cannot find function"),
                ("t", "rust-v0.11.0", "c5", "f", "family-02", "d2", "ready", "built",
                 "archive", "static", "3" * 64, "1", "a", "9", ""),
            ],
        )
        self.physical = write_tsv(
            self.root / "physical.tsv", ("ref", "binary_sha256", "note"),
            [("rust-v0.11.0", "4" * 64, "checks on the Mac, 2026-09")],
        )
        self.output = self.root / "status.tsv"

    def report(self) -> dict[str, dict[str, str]]:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--catalog", str(self.catalog), "--routes", str(self.routes),
             "--survey", str(self.survey), "--ledger", str(self.ledger),
             "--physical", str(self.physical), "--output", str(self.output)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("5 final releases", result.stdout)
        with self.output.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        # Newest first, final releases only.
        self.assertEqual([row["ref"] for row in rows],
                         ["rust-v0.172.0", "rust-v0.171.0", "rust-v0.148.0", "rust-v0.11.0", "rust-v0.10.0"])
        return {row["ref"]: row for row in rows}

    def test_a_build_counts_only_for_the_recipe_the_registry_names_today(self) -> None:
        newest = self.report()["rust-v0.172.0"]
        self.assertEqual((newest["build"], newest["verification"]), ("built", "static"))
        self.assertEqual(newest["binary_sha256"], "2" * 64)
        self.assertEqual((newest["rust_pin"], newest["published"]), ("1.99.1", "2026-11-24"))

    def test_a_failure_keeps_its_step_and_first_error(self) -> None:
        failed = self.report()["rust-v0.171.0"]
        self.assertEqual(failed["build"], "failed at compile")
        self.assertEqual(failed["verification"], "none")
        self.assertIn("E0425", failed["detail"])

    def test_a_release_without_a_recipe_says_what_stops_it(self) -> None:
        rows = self.report()
        self.assertEqual(rows["rust-v0.148.0"]["build"], "not built")
        self.assertIn("no recipe for this family; staging stops at: ", rows["rust-v0.148.0"]["detail"])
        self.assertIn("no_follow/unix.rs", rows["rust-v0.148.0"]["detail"])
        self.assertIn("written for other releases", rows["rust-v0.10.0"]["detail"])

    def test_several_ledgers_and_surveys_are_read_in_the_order_given(self) -> None:
        # A second builder kept its own ledger, and a later survey of the same
        # release knows more than the first one did.
        second = write_tsv(
            self.root / "ledger-2.tsv", tuple(read_tsv(self.ledger)[0]),
            [("t", "rust-v0.171.0", "c3", "f", "latest-new", "d1", "canary_required", "built",
              "archive", "static", "6" * 64, "1", "a", "9", "CLI only")],
        )
        later = write_tsv(
            self.root / "survey-2.tsv", ("ref", "commit", "rust_pin", "stage_source", "detail"),
            [("rust-v0.148.0", "c4", "1.95.0", "failed", "unsupported: a newer reason")],
        )
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--catalog", str(self.catalog), "--routes", str(self.routes),
             "--survey", str(self.survey), "--survey", str(later),
             "--ledger", str(self.ledger), "--ledger", str(second),
             "--physical", str(self.physical), "--output", str(self.output)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = {row["ref"]: row for row in read_tsv(self.output)}
        self.assertEqual((report["rust-v0.171.0"]["build"], report["rust-v0.171.0"]["binary_sha256"]),
                         ("built", "6" * 64))
        self.assertIn("staging stops at: unsupported: a newer reason", report["rust-v0.148.0"]["detail"])
        self.assertNotIn("no_follow", report["rust-v0.148.0"]["detail"])

    def test_evidence_from_the_mac_belongs_to_the_exact_binary(self) -> None:
        # The rebuilt file is not the one that ran on the Mac.
        rebuilt = self.report()["rust-v0.11.0"]
        self.assertEqual((rebuilt["binary_sha256"], rebuilt["verification"]), ("3" * 64, "static"))
        self.assertIn("an earlier build 444444444444 is complete on the Mac", rebuilt["detail"])

        # Without a build of today's recipe, the verified binary is the
        # release's record, and the row says that it is an earlier one.
        write_tsv(self.physical, ("ref", "binary_sha256", "note"),
                  [("rust-v0.10.0", "5" * 64, "checks on the Mac"),
                   ("rust-v0.172.0", "2" * 64, "checks on the Mac, 2026-12")])
        rows = self.report()
        verified = rows["rust-v0.10.0"]
        self.assertEqual((verified["build"], verified["verification"], verified["binary_sha256"]),
                         ("built earlier", "physical", "5" * 64))
        # The build of today's recipe that ran on the Mac is simply built.
        current = rows["rust-v0.172.0"]
        self.assertEqual((current["build"], current["verification"], current["detail"]),
                         ("built", "physical", "checks on the Mac, 2026-12"))


if __name__ == "__main__":
    unittest.main()
