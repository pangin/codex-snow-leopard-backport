from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "import-physical-canary-gates.py"
SPEC = importlib.util.spec_from_file_location("physical_canary_gate_importer", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
importer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(importer)


FAMILY_ID = "slf-02-52eca26f8470"
FAMILY_SIGNATURE = (
    "52eca26f847035b7199b01af631a5946c7f0156701c280699ae79da966b7f67e"
)
RECIPE_ID = "family-02-test"
CANARY_REF = "rust-v0.11.0"
TAG_OBJECT = "4d96c378cf72b73a388ae5a42cfbba4fc6f44a7f"
COMMIT = "c3e5de0e13a6013a5e4af25e853282065c74f2c1"
MACHINE_ID = "00000000-0000-1000-8000-0016CB91E972"


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class PhysicalCanaryGateImporterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.test_root = ROOT / "tests" / f".gate-import-test-{uuid.uuid4().hex}"
        self.repo = self.test_root / "repo"
        self.repo.mkdir(parents=True)
        self.registry = self.repo / "scripts" / "automation" / "backport-recipes.json"
        self.gates = self.repo / "scripts" / "automation" / "canary-gates.json"
        self.receipt_path = self.test_root / "physical-receipt.json"
        self.manifest, self.recipe = self.seed_recipe()
        self.write_json(
            self.registry, {"schema_version": 1, "recipes": [self.recipe]}
        )
        self.write_json(self.gates, {"schema_version": 1, "gates": []})
        self.initial_gate_bytes = self.gates.read_bytes()
        self.receipt = self.make_receipt()
        self.write_json(self.receipt_path, self.receipt)

    def tearDown(self) -> None:
        shutil.rmtree(self.test_root)

    @staticmethod
    def write_json(path: Path, value: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    def seed_recipe(self) -> tuple[dict[str, object], dict[str, object]]:
        recipe_dir = self.repo / "scripts" / "recipes" / RECIPE_ID
        recipe_dir.mkdir(parents=True)
        stage = recipe_dir / "stage.sh"
        build = recipe_dir / "build.sh"
        patch = self.repo / "patches" / "family-02.patch"
        patch.parent.mkdir(parents=True)
        stage.write_text("#!/bin/sh\necho stage\n", encoding="utf-8")
        build.write_text("#!/bin/sh\necho build\n", encoding="utf-8")
        patch.write_text("synthetic patch input\n", encoding="utf-8")

        manifest_path = recipe_dir / "recipe.json"
        manifest: dict[str, object] = {
            "schema": "codex-snow-leopard-recipe-v1",
            "recipe_id": RECIPE_ID,
            "family_id": FAMILY_ID,
            "family_signature_sha256": FAMILY_SIGNATURE,
            "canary": {
                "ref": CANARY_REF,
                "tag_object": TAG_OBJECT,
                "commit": COMMIT,
            },
            "target": {
                "triple": "i686-apple-darwin",
                "minimum_macos": "10.6",
                "compiler_commit": "5" * 40,
                "compiler_patch_sha256": "6" * 64,
            },
            "scripts": [
                {
                    "path": f"scripts/recipes/{RECIPE_ID}/build.sh",
                    "sha256": file_sha256(build),
                },
                {
                    "path": f"scripts/recipes/{RECIPE_ID}/stage.sh",
                    "sha256": file_sha256(stage),
                },
            ],
            "patches": [
                {
                    "path": "patches/family-02.patch",
                    "sha256": file_sha256(patch),
                }
            ],
            "patched_packages": ["ring@0.17.14"],
        }
        self.write_json(manifest_path, manifest)
        recipe: dict[str, object] = {
            "recipe_id": RECIPE_ID,
            "family_id": FAMILY_ID,
            "family_signature_sha256": FAMILY_SIGNATURE,
            "recipe_kind": "historical",
            "manifest_path": f"scripts/recipes/{RECIPE_ID}/recipe.json",
            "recipe_digest": file_sha256(manifest_path),
            "stage_script": f"scripts/recipes/{RECIPE_ID}/stage.sh",
            "build_script": f"scripts/recipes/{RECIPE_ID}/build.sh",
            "patched_packages": ["ring@0.17.14"],
            "canary_ref": CANARY_REF,
            "supported_refs": [CANARY_REF],
        }
        return manifest, recipe

    @staticmethod
    def make_runtime_item(
        attempt_id: int, predecessor: int, recorded_at: str
    ) -> dict[str, object]:
        return {
            "attempt_id": attempt_id,
            "predecessor_attempt_id": predecessor,
            "inputs_sha256": "1" * 64,
            "input_generation": 2,
            "binary_sha256": "2" * 64,
            "artifact_evidence_sha256": f"{attempt_id:064x}",
            "details_sha256": f"{attempt_id + 100:064x}",
            "logs_sha256": [f"{attempt_id + 200:064x}"],
            "recorded_at": recorded_at,
        }

    def make_receipt(self) -> dict[str, object]:
        physical: dict[str, object] = {
            "host": {
                "machine_id": MACHINE_ID,
                "os_version": "10.6.8",
                "os_build": "10K549",
                "architecture": "i386",
                "physical": True,
                "authenticated": True,
            },
            "runtime_evidence": {
                "runtime_version": self.make_runtime_item(
                    10, 9, "2026-09-25T01:00:00Z"
                ),
                "runtime_help": self.make_runtime_item(
                    11, 10, "2026-09-25T01:00:01Z"
                ),
                "functional": self.make_runtime_item(
                    12, 11, "2026-09-25T01:00:02Z"
                ),
            },
        }
        physical["evidence_sha256"] = importer.receipt_sha256(physical)
        receipt: dict[str, object] = {
            "schema_version": 2,
            "receipt_type": "snow_leopard_physical_completion",
            "inventory_sha256": "3" * 64,
            "ref": CANARY_REF,
            "tag_object": TAG_OBJECT,
            "commit": COMMIT,
            "inputs": {"generation": 2, "sha256": "1" * 64},
            "recipe": {
                "id": RECIPE_ID,
                "digest": self.recipe["recipe_digest"],
            },
            "binary": {"sha256": "2" * 64},
            "physical_verification": physical,
            "completion": {
                "attempt_id": 13,
                "recorded_at": "2026-09-25T01:00:03Z",
                "validated_at": "2026-09-25T01:00:04Z",
            },
        }
        receipt["receipt_sha256"] = importer.receipt_sha256(receipt)
        return receipt

    @staticmethod
    def rehash(receipt: dict[str, object], *, physical: bool = False) -> None:
        if physical:
            physical_value = receipt["physical_verification"]
            assert isinstance(physical_value, dict)
            physical_value.pop("evidence_sha256", None)
            physical_value["evidence_sha256"] = importer.receipt_sha256(
                physical_value
            )
        receipt.pop("receipt_sha256", None)
        receipt["receipt_sha256"] = importer.receipt_sha256(receipt)

    def run_import(self, *receipt_paths: Path) -> dict[str, object]:
        return importer.import_gates(
            repo_root=self.repo,
            registry_path=self.registry,
            gates_path=self.gates,
            receipt_paths=receipt_paths or (self.receipt_path,),
            output_path=self.gates,
        )

    def write_router_inputs(self) -> tuple[Path, Path]:
        families = self.test_root / "families.tsv"
        with families.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(
                (
                    "schema_version",
                    "family_id",
                    "family_signature_sha256",
                    "representative_ref",
                )
            )
            writer.writerow(("1", FAMILY_ID, FAMILY_SIGNATURE, CANARY_REF))
        classification = self.test_root / "classification.tsv"
        with classification.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(
                (
                    "ref",
                    "tag_object",
                    "peeled_commit",
                    "classification_status",
                    "family_signature_sha256",
                )
            )
            writer.writerow((CANARY_REF, TAG_OBJECT, COMMIT, "ok", FAMILY_SIGNATURE))
        return families, classification

    def test_imported_gate_is_accepted_end_to_end_by_router(self) -> None:
        result = self.run_import()
        self.assertEqual(result["imported_gate_count"], 1)
        output = json.loads(self.gates.read_text(encoding="utf-8"))
        self.assertEqual(len(output["gates"]), 1)
        gate = output["gates"][0]
        physical = self.receipt["physical_verification"]
        assert isinstance(physical, dict)
        self.assertEqual(
            gate["runtime_evidence_sha256"], physical["evidence_sha256"]
        )
        body = dict(gate)
        digest = body.pop("gate_digest")
        self.assertEqual(digest, importer.ROUTER.canonical_sha256(body))

        families, classification = self.write_router_inputs()
        routed = importer.ROUTER.route(
            argparse.Namespace(
                classification=classification,
                families=families,
                recipes=self.registry,
                gates=self.gates,
                repo_root=self.repo,
                output=self.test_root / "routes.json",
            )
        )
        self.assertEqual(routed["routes"][0]["route_status"], "ready")
        self.assertEqual(
            routed["routes"][0]["canary_gate_digest"], gate["gate_digest"]
        )

    def sibling_recipe(self, ref: str) -> dict[str, object]:
        """A second recipe of the same family, written for another release."""
        sibling_id = f"{RECIPE_ID}-sibling"
        manifest = dict(self.manifest)
        manifest["recipe_id"] = sibling_id
        manifest["canary"] = {"ref": ref, "tag_object": "7" * 40, "commit": "8" * 40}
        manifest_path = self.repo / "scripts" / "recipes" / sibling_id / "recipe.json"
        self.write_json(manifest_path, manifest)
        recipe = dict(self.recipe)
        recipe.update(
            recipe_id=sibling_id,
            manifest_path=f"scripts/recipes/{sibling_id}/recipe.json",
            recipe_digest=file_sha256(manifest_path),
            canary_ref=ref,
            supported_refs=[ref],
        )
        return recipe

    def test_a_family_may_have_several_recipes_for_different_releases(self) -> None:
        self.write_json(self.registry, {
            "schema_version": 1,
            "recipes": [self.recipe, self.sibling_recipe("rust-v0.12.0")],
        })
        result = self.run_import()
        self.assertEqual(result["imported_gate_count"], 1)
        gates = json.loads(self.gates.read_text(encoding="utf-8"))["gates"]
        # The gate unlocks the recipe whose canary ran, not its sibling.
        self.assertEqual([gate["recipe_id"] for gate in gates], [RECIPE_ID])

    def test_two_recipes_may_not_list_the_same_release(self) -> None:
        sibling = self.sibling_recipe("rust-v0.12.0")
        sibling["supported_refs"] = sorted([CANARY_REF, "rust-v0.12.0"])
        self.write_json(self.registry, {"schema_version": 1, "recipes": [self.recipe, sibling]})
        with self.assertRaisesRegex(importer.GateImportError, "overlapping supported_refs"):
            self.run_import()
        self.assertEqual(self.gates.read_bytes(), self.initial_gate_bytes)

    def test_replay_is_idempotent_and_output_is_byte_deterministic(self) -> None:
        first = self.run_import(self.receipt_path, self.receipt_path)
        first_bytes = self.gates.read_bytes()
        self.assertEqual(first["receipt_count"], 1)
        self.assertEqual(first["imported_gate_count"], 1)

        second = self.run_import(self.receipt_path)
        self.assertEqual(second["imported_gate_count"], 0)
        self.assertEqual(second["replayed_receipt_count"], 1)
        self.assertEqual(self.gates.read_bytes(), first_bytes)

    def test_carried_generation_zero_receipt_is_accepted(self) -> None:
        changed = json.loads(json.dumps(self.receipt))
        changed["inputs"]["generation"] = 0
        runtime = changed["physical_verification"]["runtime_evidence"]
        for item in runtime.values():
            item["input_generation"] = 0
        self.rehash(changed, physical=True)
        self.write_json(self.receipt_path, changed)
        result = self.run_import()
        self.assertEqual(result["imported_gate_count"], 1)

    def test_outer_and_nested_hash_tampering_is_rejected_atomically(self) -> None:
        tampered_outer = json.loads(json.dumps(self.receipt))
        tampered_outer["binary"]["sha256"] = "9" * 64
        self.write_json(self.receipt_path, tampered_outer)
        with self.assertRaisesRegex(importer.GateImportError, "receipt SHA-256 mismatch"):
            self.run_import()
        self.assertEqual(self.gates.read_bytes(), self.initial_gate_bytes)

        tampered_nested = json.loads(json.dumps(self.receipt))
        runtime = tampered_nested["physical_verification"]["runtime_evidence"]
        runtime["functional"]["logs_sha256"][0] = "8" * 64
        self.rehash(tampered_nested, physical=False)
        self.write_json(self.receipt_path, tampered_nested)
        with self.assertRaisesRegex(
            importer.GateImportError, "physical evidence SHA-256 mismatch"
        ):
            self.run_import()
        self.assertEqual(self.gates.read_bytes(), self.initial_gate_bytes)

    def test_recipe_canary_and_git_identity_are_exactly_bound(self) -> None:
        mutations = {
            "recipe digest": lambda value: value["recipe"].__setitem__(
                "digest", "9" * 64
            ),
            "recipe canary": lambda value: value.__setitem__("ref", "rust-v0.12.0"),
            "tag object": lambda value: value.__setitem__("tag_object", "a" * 40),
            "commit": lambda value: value.__setitem__("commit", "b" * 40),
        }
        for label, mutate in mutations.items():
            with self.subTest(label=label):
                changed = json.loads(json.dumps(self.receipt))
                mutate(changed)
                self.rehash(changed)
                self.write_json(self.receipt_path, changed)
                with self.assertRaises(importer.GateImportError):
                    self.run_import()
                self.assertEqual(self.gates.read_bytes(), self.initial_gate_bytes)

    def test_physical_host_and_runtime_chain_are_strict(self) -> None:
        def mark_virtual(value: dict[str, object]) -> None:
            value["physical_verification"]["host"]["physical"] = False

        def remove_architecture(value: dict[str, object]) -> None:
            del value["physical_verification"]["host"]["architecture"]

        def break_runtime_chain(value: dict[str, object]) -> None:
            evidence = value["physical_verification"]["runtime_evidence"]
            evidence["functional"]["predecessor_attempt_id"] = 10

        for label, mutate in (
            ("virtual host", mark_virtual),
            ("missing i386 architecture", remove_architecture),
            ("broken runtime chain", break_runtime_chain),
        ):
            with self.subTest(label=label):
                changed = json.loads(json.dumps(self.receipt))
                mutate(changed)
                self.rehash(changed, physical=True)
                self.write_json(self.receipt_path, changed)
                with self.assertRaises(importer.GateImportError):
                    self.run_import()
                self.assertEqual(self.gates.read_bytes(), self.initial_gate_bytes)

    def test_conflicting_valid_evidence_cannot_replace_an_existing_gate(self) -> None:
        self.run_import()
        established = self.gates.read_bytes()
        changed = json.loads(json.dumps(self.receipt))
        evidence = changed["physical_verification"]["runtime_evidence"]
        evidence["functional"]["logs_sha256"][0] = "8" * 64
        self.rehash(changed, physical=True)
        self.write_json(self.receipt_path, changed)
        with self.assertRaisesRegex(importer.GateImportError, "conflicting"):
            self.run_import()
        self.assertEqual(self.gates.read_bytes(), established)

    def test_registry_manifest_family_mismatch_is_rejected(self) -> None:
        registry = json.loads(self.registry.read_text(encoding="utf-8"))
        registry["recipes"][0]["family_id"] = "slf-03-aaaaaaaaaaaa"
        self.write_json(self.registry, registry)
        with self.assertRaisesRegex(importer.GateImportError, "family_id"):
            self.run_import()
        self.assertEqual(self.gates.read_bytes(), self.initial_gate_bytes)

    def test_duplicate_json_keys_are_rejected_before_hash_validation(self) -> None:
        encoded = json.dumps(self.receipt, sort_keys=True)
        needle = f'"ref": "{CANARY_REF}"'
        encoded = encoded.replace(needle, f'{needle}, {needle}', 1)
        self.receipt_path.write_text(encoded, encoding="utf-8")
        with self.assertRaisesRegex(importer.GateImportError, "duplicate JSON key"):
            self.run_import()
        self.assertEqual(self.gates.read_bytes(), self.initial_gate_bytes)


if __name__ == "__main__":
    unittest.main()
