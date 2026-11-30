from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "import-classification-preflight.py"


def load_module() -> object:
    name = f"import_classification_preflight_test_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError("could not load preflight importer")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


PREFLIGHT = load_module()


class ImportClassificationPreflightTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = ROOT / "tests" / f".preflight-test-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.inventory = self.root / "inventory.tsv"
        self.classification = self.root / "classification.tsv"
        self.families = self.root / "families.tsv"
        self.hydration = self.root / "hydration.json"
        self.compiler_patch = self.root / "compiler.patch"
        self.database = self.root / "state.sqlite3"
        self.refs = (
            ("rust-v0.1.0", "1" * 40, "2" * 40, "0.1.0"),
            ("rust-v0.1.1", "3" * 40, "4" * 40, "0.1.1"),
        )
        with self.inventory.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(
                ["ref", "tag_object", "commit", "tag_date", "has_cargo_workspace"]
            )
            for index, (ref, tag, commit, _version) in enumerate(self.refs, 1):
                writer.writerow(
                    [ref, tag, commit, f"2026-01-0{index}T00:00:00Z", "true"]
                )
        with self.classification.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(
                [
                    "ref",
                    "tag_object",
                    "peeled_commit",
                    "workspace_version",
                    "classification_status",
                    "family_signature_sha256",
                ]
            )
            for ref, tag, commit, version in self.refs:
                writer.writerow([ref, tag, commit, version, "ok", "a" * 64])
        with self.families.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(
                ["family_id", "family_signature_sha256", "representative_ref"]
            )
            writer.writerow(["slf-01-aaaaaaaaaaaa", "a" * 64, "rust-v0.1.1"])
        inventory_hash = hashlib.sha256(self.inventory.read_bytes()).hexdigest()
        self.active_inventory_hash = inventory_hash
        self.hydration.write_text(
            json.dumps(
                {
                    "status": "complete",
                    "missing_blob_count": 0,
                    "inventory": {"sha256": inventory_hash},
                }
            ),
            encoding="utf-8",
        )
        self.compiler_patch.write_text("compiler patch fixture\n", encoding="utf-8")
        with PREFLIGHT.RELEASE_STATE.ReleaseState(self.database) as state:
            state.import_inventory(self.inventory)

    def tearDown(self) -> None:
        shutil.rmtree(self.root)

    def run_import(self, *, inventory: str | None = None) -> dict:
        rows, families, evidence = PREFLIGHT.load_inputs(
            self.classification,
            self.families,
            self.hydration,
            "5" * 40,
            self.compiler_patch,
        )
        return PREFLIGHT.import_preflight(
            database=self.database,
            classifications=rows,
            families=families,
            evidence=evidence,
            inventory=inventory,
        )

    def import_inactive_inventory(self) -> str:
        inactive = self.root / "inventory-next.tsv"
        with inactive.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(
                ["ref", "tag_object", "commit", "tag_date", "has_cargo_workspace"]
            )
            for index, (ref, tag, commit, _version) in enumerate(self.refs, 1):
                writer.writerow(
                    [ref, tag, commit, f"2026-02-0{index}T00:00:00Z", "true"]
                )
        with PREFLIGHT.RELEASE_STATE.ReleaseState(self.database) as state:
            imported = state.import_inventory(
                inactive,
                activate=False,
                carry_forward=False,
            )
        report = json.loads(self.hydration.read_text(encoding="utf-8"))
        report["inventory"]["sha256"] = imported["inventory_sha256"]
        self.hydration.write_text(json.dumps(report), encoding="utf-8")
        return imported["inventory_sha256"]

    def test_import_is_identity_bound_and_idempotent(self) -> None:
        first = self.run_import()
        self.assertEqual(first["configured"], 2)
        self.assertEqual(first["preflight_recorded"], 2)
        with PREFLIGHT.RELEASE_STATE.ReleaseState(self.database) as state:
            rows = state.list_refs()
        self.assertEqual({row["last_success"] for row in rows}, {"preflight"})
        self.assertEqual({row["next_stage"] for row in rows}, {"fetched"})

        second = self.run_import()
        self.assertEqual(second["configured"], 0)
        self.assertEqual(second["preflight_recorded"], 0)
        self.assertEqual(second["already_current"], 2)

    def test_global_report_file_changes_do_not_change_build_identity(self) -> None:
        self.run_import()
        with PREFLIGHT.RELEASE_STATE.ReleaseState(self.database) as state:
            before = {
                ref: state.get_build_inputs(ref)
                for ref, _tag, _commit, _version in self.refs
            }
        classification_lines = self.classification.read_text(
            encoding="utf-8"
        ).splitlines()
        self.classification.write_text(
            "\n".join(
                [classification_lines[0] + "\tnote"]
                + [line + f"\trow-{index}" for index, line in enumerate(classification_lines[1:], 1)]
            )
            + "\n",
            encoding="utf-8",
        )
        family_lines = self.families.read_text(encoding="utf-8").splitlines()
        self.families.write_text(
            "\n".join(
                [family_lines[0] + "\tnote"]
                + [line + "\treformatted" for line in family_lines[1:]]
            )
            + "\n",
            encoding="utf-8",
        )
        report = json.loads(self.hydration.read_text(encoding="utf-8"))
        self.hydration.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        result = self.run_import()
        self.assertEqual(result["configured"], 0)
        self.assertEqual(result["preflight_recorded"], 0)
        self.assertEqual(result["already_current"], 2)
        with PREFLIGHT.RELEASE_STATE.ReleaseState(self.database) as state:
            after = {
                ref: state.get_build_inputs(ref)
                for ref, _tag, _commit, _version in self.refs
            }
        self.assertEqual(before, after)
        for binding in after.values():
            self.assertNotIn("classification_sha256", binding["inputs"])
            self.assertNotIn("families_sha256", binding["inputs"])
            self.assertNotIn("hydration_sha256", binding["inputs"])
            self.assertNotIn("family_canary_ref", binding["inputs"])

    def test_preserves_recipe_inputs_and_legacy_provenance_keys(self) -> None:
        self.run_import()
        preserved = {
            "recipe_id": "family-01-test",
            "recipe_digest": "6" * 64,
            "builder_script_sha256": "7" * 64,
            "family_patch_sha256": "8" * 64,
            "crate_archive_sha256": "9" * 64,
            "classification_sha256": "b" * 64,
            "families_sha256": "c" * 64,
            "hydration_sha256": "d" * 64,
            "family_canary_ref": "rust-v0.1.0-legacy-canary",
        }
        generations: dict[str, int] = {}
        with PREFLIGHT.RELEASE_STATE.ReleaseState(self.database) as state:
            for ref, _tag, _commit, _version in self.refs:
                current = state.get_build_inputs(ref)
                merged = dict(current["inputs"])
                merged.update(preserved)
                changed = state.set_build_inputs(
                    ref,
                    merged,
                    expected_inputs_sha256=current["inputs_sha256"],
                    expected_generation=current["input_generation"],
                )
                generations[ref] = changed["input_generation"]

        family_text = self.families.read_text(encoding="utf-8")
        self.families.write_text(
            family_text.replace("rust-v0.1.1", "rust-v0.1.0"),
            encoding="utf-8",
        )
        result = self.run_import()
        self.assertEqual(result["configured"], 0)
        self.assertEqual(result["preflight_recorded"], 2)
        with PREFLIGHT.RELEASE_STATE.ReleaseState(self.database) as state:
            for ref, _tag, _commit, _version in self.refs:
                current = state.get_build_inputs(ref)
                self.assertEqual(current["input_generation"], generations[ref])
                for key, value in preserved.items():
                    self.assertEqual(current["inputs"][key], value)

    def test_failed_inactive_refresh_leaves_active_inventory_unchanged(self) -> None:
        self.run_import()
        inactive_sha = self.import_inactive_inventory()
        text = self.classification.read_text(encoding="utf-8")
        self.classification.write_text(
            text.replace("4" * 40, "9" * 40), encoding="utf-8"
        )

        with self.assertRaisesRegex(PREFLIGHT.PreflightImportError, "identity mismatch"):
            self.run_import(inventory=inactive_sha)
        with PREFLIGHT.RELEASE_STATE.ReleaseState(self.database) as state:
            self.assertEqual(
                {row["inventory_sha256"] for row in state.list_refs()},
                {self.active_inventory_hash},
            )
            inactive_rows = state.list_refs(inventory=inactive_sha)
        self.assertEqual(inactive_rows[0]["last_success"], "preflight")
        self.assertEqual(inactive_rows[1]["last_success"], "inventoried")

    def test_successful_inactive_refresh_activates_only_after_preflight(self) -> None:
        self.run_import()
        inactive_sha = self.import_inactive_inventory()
        with PREFLIGHT.RELEASE_STATE.ReleaseState(self.database) as state:
            with self.assertRaisesRegex(
                PREFLIGHT.RELEASE_STATE.ReleaseStateError,
                "current successful preflight",
            ):
                state.activate_inventory_after_preflight(inactive_sha)
            self.assertEqual(
                {row["inventory_sha256"] for row in state.list_refs()},
                {self.active_inventory_hash},
            )

        result = self.run_import(inventory=inactive_sha)
        self.assertTrue(result["activated"])
        self.assertEqual(result["previous_inventory_sha256"], self.active_inventory_hash)
        self.assertEqual(result["inventory_sha256"], inactive_sha)
        with PREFLIGHT.RELEASE_STATE.ReleaseState(self.database) as state:
            active_rows = state.list_refs()
        self.assertEqual(
            {row["inventory_sha256"] for row in active_rows}, {inactive_sha}
        )
        self.assertEqual({row["last_success"] for row in active_rows}, {"preflight"})
        self.assertEqual({row["next_stage"] for row in active_rows}, {"fetched"})

    def test_rejects_incomplete_hydration_and_identity_drift(self) -> None:
        report = json.loads(self.hydration.read_text(encoding="utf-8"))
        report["missing_blob_count"] = 1
        self.hydration.write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaisesRegex(PREFLIGHT.PreflightImportError, "not complete"):
            self.run_import()

        report["missing_blob_count"] = 0
        self.hydration.write_text(json.dumps(report), encoding="utf-8")
        text = self.classification.read_text(encoding="utf-8")
        self.classification.write_text(text.replace("2" * 40, "9" * 40), encoding="utf-8")
        with self.assertRaisesRegex(PREFLIGHT.PreflightImportError, "identity mismatch"):
            self.run_import()


if __name__ == "__main__":
    unittest.main()
