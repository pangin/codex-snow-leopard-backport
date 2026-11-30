from __future__ import annotations

import csv
import importlib.util
import io
from pathlib import Path
import sys
import unittest
import uuid
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "summarize-release-families.py"


def load_module() -> object:
    name = f"summarize_release_families_test_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load family summarizer")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


SUMMARY = load_module()
IDENTITY = {
    "ring_versions": '["0.17.14"]',
    "aws_lc_sys_versions": "[]",
    "mio_versions": '["1.0.3"]',
    "tokio_versions": '["1.44.1"]',
    "serial2_versions": "[]",
    "has_exec_server_no_follow_unix": "false",
    "has_rmcp_client_macos_stdio": "false",
    "has_http_client_outbound_proxy_macos": "false",
}


class SummarizeReleaseFamiliesTests(unittest.TestCase):
    @staticmethod
    def row(ref: str, date: str, signature: str, version: str) -> dict[str, str]:
        return {
            "ref": ref,
            "tag_object": "1" * 40,
            "peeled_commit": "2" * 40,
            "tag_date": date,
            "workspace_version": version,
            "classification_status": "ok",
            "family_signature_sha256": signature,
            **IDENTITY,
        }

    def test_groups_by_signature_and_selects_newest_canary(self) -> None:
        rows = [
            self.row("rust-v0.2.0", "2026-02-01T00:00:00+00:00", "b" * 64, "0.2.0"),
            self.row("rust-v0.1.1", "2026-01-02T00:00:00+00:00", "a" * 64, "0.1.1"),
            self.row("rust-v0.1.0", "2026-01-01T00:00:00+00:00", "a" * 64, "0.1.0"),
        ]
        summaries = SUMMARY.summarize(rows)
        stream = io.StringIO()
        SUMMARY._write_tsv(summaries, stream)
        text = stream.getvalue()
        output = list(csv.DictReader(text.splitlines(), delimiter="\t"))
        self.assertEqual(len(output), 2)
        self.assertEqual(output[0]["release_count"], "2")
        self.assertEqual(output[0]["first_ref"], "rust-v0.1.0")
        self.assertEqual(output[0]["representative_ref"], "rust-v0.1.1")
        self.assertEqual(output[1]["representative_ref"], "rust-v0.2.0")

    def test_rejects_non_ok_rows_and_signature_inconsistency(self) -> None:
        failed = self.row("rust-v0.1.0", "2026-01-01T00:00:00Z", "a" * 64, "0.1.0")
        failed["classification_status"] = "missing_workspace"
        with self.assertRaisesRegex(SUMMARY.SummaryError, "classification_status"):
            SUMMARY.summarize([failed])

        one = self.row("rust-v0.1.0", "2026-01-01T00:00:00Z", "a" * 64, "0.1.0")
        two = self.row("rust-v0.1.1", "2026-01-02T00:00:00Z", "a" * 64, "0.1.1")
        two["mio_versions"] = '["1.2.0"]'
        with self.assertRaisesRegex(SUMMARY.SummaryError, "inconsistent data"):
            SUMMARY.summarize([one, two])

    def test_backdated_new_family_does_not_renumber_existing_signatures(self) -> None:
        rows = [
            self.row("rust-v0.0.1", "2025-01-01T00:00:00Z", "c" * 64, "0.0.1"),
            self.row("rust-v0.1.0", "2026-01-01T00:00:00Z", "a" * 64, "0.1.0"),
            self.row("rust-v0.2.0", "2026-02-01T00:00:00Z", "b" * 64, "0.2.0"),
        ]
        existing = {
            "a" * 64: "slf-01-aaaaaaaaaaaa",
            "b" * 64: "slf-02-bbbbbbbbbbbb",
        }
        summaries = SUMMARY.summarize(rows, existing)
        by_signature = {
            row["family_signature_sha256"]: row["family_id"] for row in summaries
        }
        self.assertEqual(by_signature["a" * 64], "slf-01-aaaaaaaaaaaa")
        self.assertEqual(by_signature["b" * 64], "slf-02-bbbbbbbbbbbb")
        self.assertEqual(by_signature["c" * 64], "slf-03-cccccccccccc")

    def test_markdown_records_source_hash_and_total(self) -> None:
        rows = [
            self.row("rust-v0.1.0", "2026-01-01T00:00:00Z", "a" * 64, "0.1.0")
        ]
        summaries = SUMMARY.summarize(rows)
        source = mock.Mock()
        source.name = "classification.tsv"
        source.read_bytes.return_value = b"fixture"
        stream = io.StringIO()
        SUMMARY._write_markdown(summaries, source, stream)
        text = stream.getvalue()
        self.assertIn("1 physical refs collapse into 1", text)
        self.assertIn("SHA-256", text)
        self.assertIn("`rust-v0.1.0`", text)
        self.assertIn("tracked separately in `RELEASE_MATRIX.md`", text)


if __name__ == "__main__":
    unittest.main()
