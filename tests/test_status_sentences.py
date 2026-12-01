"""The counts in the documents are written from the tables, and agree with them."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "status-sentences.py"
SPEC = importlib.util.spec_from_file_location("status_sentences_under_test", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

STATUS_FIELDS = ("ref", "published", "commit", "family", "rust_pin", "route", "recipe",
                 "build", "binary_sha256", "verification", "detail")
TAB = chr(9)
NEWLINE = chr(10)


def ref(version: str) -> str:
    return f"rust-v{version}"


class Stretches(unittest.TestCase):
    everything = [ref(v) for v in ("0.2.0", "0.3.0", "0.4.0", "0.5.0", "0.9.0", "0.10.0")]

    def test_a_stretch_is_named_only_when_nothing_in_between_is_missing(self) -> None:
        self.assertEqual(tool.spans([ref("0.2.0"), ref("0.3.0"), ref("0.4.0")], self.everything), "0.2.0 to 0.4.0")
        # 0.4.0 is a release and is not among them: two stretches.
        self.assertEqual(
            tool.spans([ref("0.2.0"), ref("0.3.0"), ref("0.5.0"), ref("0.9.0")], self.everything),
            "0.2.0 to 0.3.0, 0.5.0 to 0.9.0",
        )
        self.assertEqual(tool.spans([ref("0.10.0")], self.everything), "0.10.0")
        self.assertEqual(tool.spans([], self.everything), "")

    def test_versions_are_ordered_as_numbers(self) -> None:
        self.assertEqual(tool.spans([ref("0.10.0"), ref("0.9.0")], self.everything), "0.9.0 to 0.10.0")


class Progress(unittest.TestCase):
    def rows(self, *states: tuple[str, str, str]) -> list[dict[str, str]]:
        return [{"ref": ref(version), "build": build, "verification": verification}
                for version, build, verification in states]

    def test_nothing_built(self) -> None:
        rows = self.rows(("0.2.0", "not built", "none"))
        self.assertEqual(tool.progress(rows, ""), "None is built yet.")

    def test_built_and_all_run(self) -> None:
        rows = self.rows(("0.2.0", "built", "physical"), ("0.3.0", "built", "physical"),
                         ("0.4.0", "not built", "none"))
        self.assertEqual(tool.progress(rows, ""), "Built: 2 of 3 (0.2.0 to 0.3.0), all of them run on the Mac.")

    def test_built_and_some_run(self) -> None:
        rows = self.rows(("0.2.0", "built", "physical"), ("0.3.0", "built", "static"),
                         ("0.4.0", "built", "static"))
        self.assertEqual(
            tool.progress(rows, " with the current recipes"),
            "Built with the current recipes: 3 of 3 (0.2.0 to 0.4.0); run on the Mac: 1 (0.2.0).",
        )

    def test_an_earlier_binary_is_not_a_build_of_the_track(self) -> None:
        rows = self.rows(("0.2.0", "built earlier", "physical"), ("0.3.0", "built", "static"))
        self.assertEqual(tool.progress(rows, ""), "Built: 1 of 2 (0.3.0); none of them has run on the Mac yet.")

    def test_failures_are_counted_and_point_at_the_table(self) -> None:
        rows = self.rows(("0.2.0", "built", "physical"), ("0.3.0", "failed at compile", "none"))
        text = tool.progress(rows, "")
        self.assertIn("Built: 1 of 2 (0.2.0), and run on the Mac.", text)
        self.assertIn("1 did not build (0.3.0): `rust-release-status.tsv` has the step and the first error.", text)


class Documents(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "scripts/automation").mkdir(parents=True)
        status = [
            (ref("0.172.0"), "latest-new", "built", "a" * 64, "physical", "ready"),
            (ref("0.171.0"), "latest-new", "built", "b" * 64, "static", "ready"),
            (ref("0.155.1"), "latest-old", "built earlier", "c" * 64, "physical", "canary_required"),
            (ref("0.11.0"), "family-02", "built", "d" * 64, "static", "ready"),
            (ref("0.4.0"), "older-one", "built", "e" * 64, "physical", "ready"),
            (ref("0.3.0"), "older-one", "not built", "", "none", "ready"),
        ]
        lines = [TAB.join(STATUS_FIELDS)] + [
            TAB.join((name, "2026-01-01", "0" * 40, "f", "1.95.0", route, recipe, build, sha, verification, ""))
            for name, recipe, build, sha, verification, route in status
        ]
        (self.root / "rust-release-status.tsv").write_text(NEWLINE.join(lines) + NEWLINE, encoding="utf-8")
        physical = [(ref("0.172.0"), "a" * 64), (ref("0.155.1"), "c" * 64),
                    (ref("0.11.0"), "9" * 64), (ref("0.4.0"), "e" * 64)]
        (self.root / "rust-release-physical.tsv").write_text(
            NEWLINE.join([TAB.join(("ref", "binary_sha256", "note"))]
                         + [TAB.join((name, sha, "checks")) for name, sha in physical]) + NEWLINE,
            encoding="utf-8",
        )
        (self.root / "scripts/automation/canary-gates.json").write_text(json.dumps({"gates": [
            {"canary_ref": ref("0.172.0")}, {"canary_ref": ref("0.4.0")},
        ]}), encoding="utf-8")
        (self.root / "README.md").write_text(
            "- <!-- device-runs:begin -->old<!-- device-runs:end --> and more." + NEWLINE, encoding="utf-8")
        (self.root / "RELEASE_MATRIX.md").write_text(
            "<!-- gates:begin -->old<!-- gates:end -->" + NEWLINE
            + "| 42 | <!-- latest-progress:begin -->old<!-- latest-progress:end --> |" + NEWLINE
            + "| 144 | <!-- older-progress:begin -->old<!-- older-progress:end --> |" + NEWLINE,
            encoding="utf-8",
        )

    def run_tool(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--root", str(self.root), *arguments],
            capture_output=True, text=True, check=False,
        )

    def test_the_sentences_say_what_the_tables_say(self) -> None:
        stale = self.run_tool("--check")
        self.assertEqual(stale.returncode, 1, stale.stderr)
        self.assertIn("stale: README.md, RELEASE_MATRIX.md", stale.stderr)
        self.assertIn("old", (self.root / "README.md").read_text(encoding="utf-8"))

        written = self.run_tool()
        self.assertEqual(written.returncode, 0, written.stderr)
        readme = (self.root / "README.md").read_text(encoding="utf-8")
        # The rebuilt 0.11.0 is not the file that ran, and 0.155.1 has no
        # build of today's recipe: both runs are of earlier binaries.
        self.assertIn(
            "- <!-- device-runs:begin -->**4 releases have run on the Mac and reached the service**: "
            "1 of the latest track built "
            "with the current recipes (0.172.0), 1 of the older track (0.4.0) and earlier binaries of "
            "0.11.0 and 0.155.1.<!-- device-runs:end --> and more.",
            readme,
        )
        matrix = (self.root / "RELEASE_MATRIX.md").read_text(encoding="utf-8")
        self.assertIn("Two recipes have a physical canary and route their 5 releases as `ready`; "
                      "the canaries are `rust-v0.4.0` and `rust-v0.172.0`.", matrix)
        self.assertIn("Built with the current recipes: 2 of 3 (0.171.0 to 0.172.0); run on the Mac: 1 (0.172.0).",
                      matrix)
        self.assertIn("Built: 1 of 2 (0.4.0), and run on the Mac.", matrix)
        self.assertEqual(self.run_tool("--check").returncode, 0)

    def test_nothing_run_and_nothing_gated_is_said_plainly(self) -> None:
        (self.root / "rust-release-physical.tsv").write_text(
            TAB.join(("ref", "binary_sha256", "note")) + NEWLINE, encoding="utf-8")
        (self.root / "scripts/automation/canary-gates.json").write_text(
            json.dumps({"gates": []}), encoding="utf-8")
        self.assertEqual(self.run_tool().returncode, 0)
        readme = (self.root / "README.md").read_text(encoding="utf-8")
        self.assertIn("**No release has yet run on the Mac with the request to the API**", readme)
        matrix = (self.root / "RELEASE_MATRIX.md").read_text(encoding="utf-8")
        self.assertIn("No recipe has a physical canary yet, so every release routes as `canary_required`", matrix)

    def test_one_gate_reads_as_one(self) -> None:
        (self.root / "scripts/automation/canary-gates.json").write_text(
            json.dumps({"gates": [{"canary_ref": ref("0.172.0")}]}), encoding="utf-8")
        self.assertEqual(self.run_tool().returncode, 0)
        matrix = (self.root / "RELEASE_MATRIX.md").read_text(encoding="utf-8")
        self.assertIn("One recipe has a physical canary and routes its 5 releases as `ready`; "
                      "the canary is `rust-v0.172.0`.", matrix)

    def test_a_document_without_its_markers_is_an_error(self) -> None:
        (self.root / "README.md").write_text("no markers here" + NEWLINE, encoding="utf-8")
        result = self.run_tool()
        self.assertEqual(result.returncode, 2)
        self.assertIn("README.md: expected one <!-- device-runs:begin -->", result.stderr)


class TheKitsOwnDocuments(unittest.TestCase):
    def test_readme_and_matrix_agree_with_the_committed_tables(self) -> None:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
