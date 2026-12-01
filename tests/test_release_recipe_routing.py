from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
import unittest
from unittest import mock
import uuid


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "codex-new-release.yml"
SCRIPT = ROOT / "scripts" / "automation" / "route-release-recipes.py"
REGISTRY = ROOT / "scripts" / "automation" / "backport-recipes.json"
GATES = ROOT / "scripts" / "automation" / "canary-gates.json"

SPEC = importlib.util.spec_from_file_location("release_recipe_router", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
router = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(router)


FAMILY_ID = "slf-02-52eca26f8470"
FAMILY_SIGNATURE = (
    "52eca26f847035b7199b01af631a5946c7f0156701c280699ae79da966b7f67e"
)
CANARY_REF = "rust-v0.11.0"
TAG_OBJECT = "4d96c378cf72b73a388ae5a42cfbba4fc6f44a7f"
COMMIT = "c3e5de0e13a6013a5e4af25e853282065c74f2c1"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class ReleaseRecipeRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.test_root = ROOT / "tests" / f".route-test-{uuid.uuid4().hex}"
        self.repo = self.test_root / "repo"
        self.repo.mkdir(parents=True)
        self.classification = self.repo / "classification.tsv"
        self.families = self.repo / "families.tsv"
        self.registry = self.repo / "recipes.json"
        self.gates = self.repo / "gates.json"

    def tearDown(self) -> None:
        shutil.rmtree(self.test_root)

    @staticmethod
    def write_json(path: Path, value: object) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    def write_families(
        self, rows: list[tuple[str, str, str]] | None = None
    ) -> None:
        rows = rows or [(FAMILY_ID, FAMILY_SIGNATURE, CANARY_REF)]
        with self.families.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(
                (
                    "schema_version",
                    "family_id",
                    "family_signature_sha256",
                    "representative_ref",
                )
            )
            for family_id, signature, representative in rows:
                writer.writerow(("1", family_id, signature, representative))

    def write_classification(
        self,
        rows: list[tuple[str, str, str, str, str]] | None = None,
    ) -> None:
        rows = rows or [
            (CANARY_REF, TAG_OBJECT, COMMIT, "ok", FAMILY_SIGNATURE)
        ]
        with self.classification.open(
            "w", encoding="utf-8", newline=""
        ) as stream:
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
            writer.writerows(rows)

    def seed_recipe(self) -> tuple[dict[str, object], dict[str, object]]:
        recipe_dir = self.repo / "scripts" / "recipes" / "family-02-test"
        recipe_dir.mkdir(parents=True)
        stage = recipe_dir / "stage.sh"
        build = recipe_dir / "build.sh"
        patch = self.repo / "patches" / "family-02.patch"
        patch.parent.mkdir(parents=True)
        stage.write_text("#!/bin/sh\necho stage\n", encoding="utf-8")
        build.write_text("#!/bin/sh\necho build\n", encoding="utf-8")
        patch.write_text("synthetic patch input\n", encoding="utf-8")

        manifest_path = recipe_dir / "recipe.json"
        manifest = {
            "schema": "codex-snow-leopard-recipe-v1",
            "recipe_id": "family-02-test",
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
                    "path": "scripts/recipes/family-02-test/build.sh",
                    "sha256": sha256(build),
                },
                {
                    "path": "scripts/recipes/family-02-test/stage.sh",
                    "sha256": sha256(stage),
                },
            ],
            "patches": [
                {
                    "path": "patches/family-02.patch",
                    "sha256": sha256(patch),
                }
            ],
            "patched_packages": ["ring@0.17.14"],
        }
        self.write_json(manifest_path, manifest)
        entry: dict[str, object] = {
            "recipe_id": "family-02-test",
            "family_id": FAMILY_ID,
            "family_signature_sha256": FAMILY_SIGNATURE,
            "recipe_kind": "historical",
            "manifest_path": "scripts/recipes/family-02-test/recipe.json",
            "recipe_digest": sha256(manifest_path),
            "stage_script": "scripts/recipes/family-02-test/stage.sh",
            "build_script": "scripts/recipes/family-02-test/build.sh",
            "patched_packages": ["ring@0.17.14"],
            "canary_ref": CANARY_REF,
            "supported_refs": [CANARY_REF],
        }
        return manifest, entry

    def write_registry(self, entries: list[dict[str, object]]) -> None:
        self.write_json(
            self.registry, {"schema_version": 1, "recipes": entries}
        )

    def make_gate(self, entry: dict[str, object]) -> dict[str, object]:
        body: dict[str, object] = {
            "recipe_id": entry["recipe_id"],
            "family_id": entry["family_id"],
            "family_signature_sha256": entry["family_signature_sha256"],
            "recipe_digest": entry["recipe_digest"],
            "canary_ref": entry["canary_ref"],
            "tag_object": TAG_OBJECT,
            "commit": COMMIT,
            "status": "ready",
            "binary_sha256": "7" * 64,
            "runtime_evidence_sha256": "8" * 64,
            "runtime_host": {
                "physical": True,
                "authenticated": True,
                "machine_id": "00000000-0000-1000-8000-0016CB91E972",
                "os_version": "10.6.8",
                "os_build": "10K549",
                "architecture": "i386",
            },
        }
        return body | {"gate_digest": router.canonical_sha256(body)}

    def write_gates(self, gates: list[dict[str, object]]) -> None:
        self.write_json(self.gates, {"schema_version": 1, "gates": gates})

    def arguments(self) -> argparse.Namespace:
        return argparse.Namespace(
            classification=self.classification,
            families=self.families,
            recipes=self.registry,
            gates=self.gates,
            repo_root=self.repo,
            output=self.repo / "routes.json",
        )

    def prepare(self, with_gate: bool = False) -> dict[str, object]:
        self.write_families()
        self.write_classification()
        _, entry = self.seed_recipe()
        self.write_registry([entry])
        self.write_gates([self.make_gate(entry)] if with_gate else [])
        return entry

    def test_matching_physical_canary_gate_routes_exact_recipe(self) -> None:
        entry = self.prepare(with_gate=True)
        result = router.route(self.arguments())
        self.assertEqual(
            result["status_counts"],
            {
                "ready": 1,
                "classification_failed": 0,
                "unknown_family": 0,
                "missing_recipe": 0,
                "recipe_scope_mismatch": 0,
                "canary_required": 0,
            },
        )
        route = result["routes"][0]
        self.assertEqual(route["route_status"], "ready")
        self.assertEqual(route["recipe_digest"], entry["recipe_digest"])
        self.assertEqual(route["manifest_path"], entry["manifest_path"])
        self.assertEqual(
            route["canary_gate_digest"], self.make_gate(entry)["gate_digest"]
        )

    def run_workflow_route_step(
        self, queued: list[dict[str, str]]
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
        """Run the workflow's inline routing script in a workspace laid out like CI."""
        automation = self.repo / "scripts" / "automation"
        automation.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SCRIPT, automation / SCRIPT.name)
        shutil.copyfile(self.registry, automation / "backport-recipes.json")
        shutil.copyfile(self.gates, automation / "canary-gates.json")
        shutil.copyfile(self.families, self.repo / "rust-release-families.tsv")
        current = self.repo / "_automation" / "current"
        current.mkdir(parents=True)
        # The step's shell preamble creates this before the inline script runs.
        (self.repo / "_automation" / "routes").mkdir()
        with self.classification.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        (current / "classification.jsonl").write_text(
            "".join(
                json.dumps(
                    row
                    | {
                        "inventory_tag_object": row["tag_object"],
                        "inventory_commit": row["peeled_commit"],
                    }
                )
                + "\n"
                for row in rows
            ),
            encoding="utf-8",
        )
        workflow = WORKFLOW.read_text(encoding="utf-8")
        step = workflow[workflow.index("- name: Route every queued ref") :]
        begin = step.index("python3 - <<'PY'\n") + len("python3 - <<'PY'\n")
        script = textwrap.dedent(step[begin : step.index("\n          PY\n", begin)])
        output = self.repo / "github-output.txt"
        process = subprocess.run(
            [sys.executable, "-c", script],
            cwd=self.repo,
            env=os.environ
            | {
                "COMPARE_BUILD_MATRIX": json.dumps({"include": queued}),
                "REGISTRY_SHA256": "a" * 64,
                "PHYSICAL_IMPORT_ONLY": "false",
                "GITHUB_OUTPUT": str(output),
            },
            text=True,
            capture_output=True,
            check=False,
        )
        outputs = (
            dict(line.split("=", 1) for line in output.read_text().splitlines())
            if output.is_file()
            else {}
        )
        return process, outputs

    def test_workflow_parks_unroutable_refs_and_still_builds_the_ready_one(self) -> None:
        other_signature = "a" * 64
        unknown_signature = "b" * 64
        self.write_families(
            [
                (FAMILY_ID, FAMILY_SIGNATURE, CANARY_REF),
                ("slf-03-aaaaaaaaaaaa", other_signature, "rust-v0.12.0"),
            ]
        )
        identities = {
            CANARY_REF: (TAG_OBJECT, COMMIT, FAMILY_SIGNATURE),
            "rust-v0.12.0": ("1" * 40, "2" * 40, other_signature),
            "rust-v0.99.0": ("3" * 40, "4" * 40, unknown_signature),
        }
        self.write_classification(
            [
                (ref, tag_object, commit, "ok", signature)
                for ref, (tag_object, commit, signature) in identities.items()
            ]
        )
        _, entry = self.seed_recipe()
        self.write_registry([entry])
        self.write_gates([self.make_gate(entry)])

        process, outputs = self.run_workflow_route_step(
            [
                {"ref": ref, "tag_object": tag_object, "commit": commit}
                for ref, (tag_object, commit, _) in identities.items()
            ]
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(outputs["routing_accepted"], "true")
        self.assertEqual(outputs["ready_count"], "1")
        self.assertEqual(outputs["review_count"], "2")
        matrix = json.loads(outputs["build_matrix"])["include"]
        self.assertEqual([item["ref"] for item in matrix], [CANARY_REF])
        self.assertEqual(matrix[0]["recipe_id"], entry["recipe_id"])
        review = json.loads(
            (self.repo / "_automation" / "routes" / "review.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(review["registry_sha256"], "a" * 64)
        self.assertEqual(
            {item["ref"]: item["route_status"] for item in review["review"]},
            {
                "rust-v0.12.0": "missing_recipe",
                "rust-v0.99.0": "unknown_family",
            },
        )

    def test_classification_failure_is_not_routed(self) -> None:
        self.write_families()
        self.write_classification(
            [(CANARY_REF, TAG_OBJECT, COMMIT, "failed", FAMILY_SIGNATURE)]
        )
        self.write_registry([])
        self.write_gates([])
        result = router.route(self.arguments())
        self.assertEqual(result["routes"][0]["route_status"], "classification_failed")
        self.assertNotIn("recipe_id", result["routes"][0])

    def test_unknown_family_is_not_treated_as_a_recipe_match(self) -> None:
        self.write_families()
        unknown_signature = "9" * 64
        self.write_classification(
            [("rust-v9.9.9", "a" * 40, "b" * 40, "ok", unknown_signature)]
        )
        self.write_registry([])
        self.write_gates([])
        result = router.route(self.arguments())
        self.assertEqual(result["routes"][0]["route_status"], "unknown_family")

    def test_known_family_without_recipe_is_missing_recipe(self) -> None:
        self.write_families()
        self.write_classification()
        self.write_registry([])
        self.write_gates([])
        result = router.route(self.arguments())
        self.assertEqual(result["routes"][0]["route_status"], "missing_recipe")

    def test_recipe_without_physical_canary_gate_is_not_ready(self) -> None:
        self.prepare(with_gate=False)
        result = router.route(self.arguments())
        self.assertEqual(result["routes"][0]["route_status"], "canary_required")
        self.assertNotIn("canary_gate_digest", result["routes"][0])

    def test_recipe_is_fail_closed_outside_explicit_ref_scope(self) -> None:
        other_ref = "rust-v0.10.0"
        other_tag = "8" * 40
        other_commit = "9" * 40
        self.write_families()
        self.write_classification(
            [
                (CANARY_REF, TAG_OBJECT, COMMIT, "ok", FAMILY_SIGNATURE),
                (other_ref, other_tag, other_commit, "ok", FAMILY_SIGNATURE),
            ]
        )
        _, entry = self.seed_recipe()
        self.write_registry([entry])
        self.write_gates([self.make_gate(entry)])
        result = router.route(self.arguments())
        routes = {row["ref"]: row for row in result["routes"]}
        self.assertEqual(routes[CANARY_REF]["route_status"], "ready")
        self.assertEqual(routes[other_ref]["route_status"], "recipe_scope_mismatch")

    def test_recipe_canary_remains_valid_when_representative_changes(self) -> None:
        newer_ref = "rust-v0.12.0"
        self.write_families(rows=[(FAMILY_ID, FAMILY_SIGNATURE, newer_ref)])
        self.write_classification(
            [
                (CANARY_REF, TAG_OBJECT, COMMIT, "ok", FAMILY_SIGNATURE),
                (newer_ref, "8" * 40, "9" * 40, "ok", FAMILY_SIGNATURE),
            ]
        )
        _, entry = self.seed_recipe()
        self.write_registry([entry])
        self.write_gates([self.make_gate(entry)])
        result = router.route(self.arguments())
        route = next(row for row in result["routes"] if row["ref"] == CANARY_REF)
        self.assertEqual(route["route_status"], "ready")

    def test_path_traversal_in_recipe_registry_is_rejected(self) -> None:
        entry = self.prepare()
        entry["manifest_path"] = "scripts/../outside.json"
        self.write_registry([entry])
        with self.assertRaisesRegex(router.RouteError, "unsafe recipe path"):
            router.route(self.arguments())

    def test_symlinked_recipe_path_is_rejected(self) -> None:
        entry = self.prepare()
        target = self.repo / str(entry["manifest_path"])
        link = target.with_name("linked-recipe.json")
        entry["manifest_path"] = link.relative_to(self.repo).as_posix()
        self.write_registry([entry])
        try:
            os.symlink(target.name, link)
        except OSError:
            path_type = type(self.repo)
            original = path_type.is_symlink

            def pretend_link(path: Path) -> bool:
                return path == link or original(path)

            with mock.patch.object(path_type, "is_symlink", pretend_link):
                with self.assertRaisesRegex(router.RouteError, "symlinks"):
                    router.route(self.arguments())
        else:
            with self.assertRaisesRegex(router.RouteError, "symlinks"):
                router.route(self.arguments())

    def test_changed_recipe_input_is_rejected_even_when_manifest_is_unchanged(self) -> None:
        self.prepare()
        (self.repo / "patches" / "family-02.patch").write_text(
            "tampered patch input\n", encoding="utf-8"
        )
        with self.assertRaisesRegex(router.RouteError, "digest mismatch"):
            router.route(self.arguments())

    def test_recipe_digest_is_raw_manifest_sha_and_mismatch_is_rejected(self) -> None:
        entry = self.prepare()
        manifest = self.repo / str(entry["manifest_path"])
        self.assertEqual(entry["recipe_digest"], sha256(manifest))
        entry["recipe_digest"] = "f" * 64
        self.write_registry([entry])
        with self.assertRaisesRegex(router.RouteError, "recipe digest mismatch"):
            router.route(self.arguments())

    def test_gate_bound_to_a_different_recipe_digest_is_rejected(self) -> None:
        entry = self.prepare()
        gate = self.make_gate(entry)
        gate["recipe_digest"] = "f" * 64
        body = dict(gate)
        body.pop("gate_digest")
        gate["gate_digest"] = router.canonical_sha256(body)
        self.write_gates([gate])
        with self.assertRaisesRegex(
            router.RouteError, "recipe_digest does not match recipe"
        ):
            router.route(self.arguments())

    def test_gate_digest_tampering_is_rejected(self) -> None:
        entry = self.prepare()
        gate = self.make_gate(entry)
        gate["gate_digest"] = "0" * 64
        self.write_gates([gate])
        with self.assertRaisesRegex(router.RouteError, "gate digest mismatch"):
            router.route(self.arguments())

    def prepare_following_recipe(self) -> dict[str, object]:
        other_signature = "a" * 64
        self.write_families(
            [
                (FAMILY_ID, FAMILY_SIGNATURE, CANARY_REF),
                ("slf-03-aaaaaaaaaaaa", other_signature, "rust-v0.12.0"),
            ]
        )
        self.write_classification(
            [
                ("rust-v0.10.0", "1" * 40, "2" * 40, "ok", FAMILY_SIGNATURE),
                (CANARY_REF, TAG_OBJECT, COMMIT, "ok", FAMILY_SIGNATURE),
                ("rust-v0.11.1", "3" * 40, "4" * 40, "ok", FAMILY_SIGNATURE),
                ("rust-v0.12.0-alpha.1", "5" * 40, "6" * 40, "ok", FAMILY_SIGNATURE),
                ("rust-v0.12.0", "7" * 40, "8" * 40, "ok", other_signature),
            ]
        )
        _, entry = self.seed_recipe()
        entry["recipe_kind"] = "latest"
        entry["follows_family"] = True
        self.write_registry([entry])
        self.write_gates([self.make_gate(entry)])
        return entry

    def test_latest_recipe_follows_newer_final_releases_of_its_family(self) -> None:
        entry = self.prepare_following_recipe()
        routes = {
            route["ref"]: route for route in router.route(self.arguments())["routes"]
        }
        self.assertEqual(routes[CANARY_REF]["route_status"], "ready")
        self.assertEqual(routes[CANARY_REF]["recipe_scope"], "listed")
        newer = routes["rust-v0.11.1"]
        self.assertEqual(newer["route_status"], "ready")
        self.assertEqual(newer["recipe_scope"], "follows_family")
        self.assertEqual(newer["recipe_id"], entry["recipe_id"])
        self.assertEqual(newer["recipe_digest"], entry["recipe_digest"])
        # Older releases and prereleases of the family are not covered by a
        # canary taken on a newer final release.
        for ref in ("rust-v0.10.0", "rust-v0.12.0-alpha.1"):
            self.assertEqual(routes[ref]["route_status"], "recipe_scope_mismatch", ref)
        # A newer release in another family never borrows the recipe.
        self.assertEqual(routes["rust-v0.12.0"]["route_status"], "missing_recipe")

    def test_following_a_family_still_needs_the_physical_canary(self) -> None:
        self.prepare_following_recipe()
        self.write_gates([])
        routes = {
            route["ref"]: route for route in router.route(self.arguments())["routes"]
        }
        self.assertEqual(routes["rust-v0.11.1"]["route_status"], "canary_required")

    def test_only_a_latest_recipe_listing_final_releases_may_follow(self) -> None:
        cases = {
            "only a latest recipe may follow its family": {"recipe_kind": "historical"},
            "follows_family must be a boolean": {"follows_family": "yes"},
        }
        for message, change in cases.items():
            with self.subTest(message=message):
                shutil.rmtree(self.repo)
                self.repo.mkdir()
                entry = self.prepare_following_recipe()
                self.write_registry([entry | change])
                with self.assertRaisesRegex(router.RouteError, message):
                    router.route(self.arguments())

    def test_committed_registry_pins_its_manifests_and_routes_by_its_gates(self) -> None:
        registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
        gates = json.loads(GATES.read_text(encoding="utf-8"))
        gate_of = {row["recipe_id"]: row for row in gates["gates"]}
        arguments = argparse.Namespace(
            classification=ROOT / "rust-release-classification.tsv",
            families=ROOT / "rust-release-families.tsv",
            recipes=REGISTRY,
            gates=GATES,
            repo_root=ROOT,
            output=self.repo / "unused.json",
        )
        routes = {item["ref"]: item for item in router.route(arguments)["routes"]}
        for entry in registry["recipes"]:
            with self.subTest(recipe=entry["recipe_id"]):
                self.assertEqual(entry["recipe_digest"], sha256(ROOT / entry["manifest_path"]))
                # A recipe's canary is built by that recipe, and has a gate
                # only once it has run on the Mac and reached the service.
                row = routes[entry["canary_ref"]]
                self.assertEqual(row["recipe_id"], entry["recipe_id"])
                self.assertEqual(row["recipe_digest"], entry["recipe_digest"])
                gate = gate_of.get(entry["recipe_id"])
                if gate is None:
                    self.assertEqual(row["route_status"], "canary_required")
                else:
                    self.assertEqual(row["route_status"], "ready")
                    self.assertEqual(row["canary_gate_digest"], gate["gate_digest"])
        # The first release that was backported is built like its neighbours
        # now: its reviewed recipe had no TLS that Mac OS X 10.6 can still use.
        self.assertTrue(routes[CANARY_REF]["recipe_id"].startswith("older-"))
        self.assertNotIn("family-02-2350987e", {entry["recipe_id"] for entry in registry["recipes"]})
        # Every gate on record belongs to a recipe the registry still has.
        known = {recipe["recipe_id"]: recipe["recipe_digest"] for recipe in registry["recipes"]}
        for row in gates["gates"]:
            self.assertEqual(known.get(row["recipe_id"]), row["recipe_digest"])

if __name__ == "__main__":
    unittest.main()
