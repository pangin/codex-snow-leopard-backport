from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import shutil
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release-state.py"
SPEC = importlib.util.spec_from_file_location("physical_receipt_release_state", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
release_state = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_state)


REF = "rust-v0.11.0"
TAG_OBJECT = "a" * 40
COMMIT = "b" * 40
COMPILER_COMMIT = "c" * 40
RECIPE_ID = "family-02-deadbeef"
RECIPE_DIGEST = "d" * 64
MACHINE_ID = "snow-leopard-52"


class PhysicalReceiptExportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path("tests") / f".physical-receipt-test-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.db_path = self.root / "state.sqlite3"
        self.inventory_path = self.root / "inventory.tsv"
        self.inventory_path.write_text(
            "ref\ttag_object\tcommit\ttag_date\thas_cargo_workspace\n"
            f"{REF}\t{TAG_OBJECT}\t{COMMIT}\t"
            "2026-01-01T00:00:00Z\ttrue\n",
            encoding="utf-8",
        )
        self.state = release_state.ReleaseState(self.db_path)
        self.imported = self.state.import_inventory(self.inventory_path)
        self.binary = self.root / "codex"
        self.binary.write_bytes(b"exact physical Snow Leopard binary")
        self.binary_sha256 = hashlib.sha256(self.binary.read_bytes()).hexdigest()
        current = self.state.list_refs()[0]
        self.configured = self.state.set_build_inputs(
            REF,
            {
                "source_version": "0.11.0",
                "patch_family": "slf-02-52eca26f8470",
                "compiler_commit": COMPILER_COMMIT,
                "recipe_id": RECIPE_ID,
                "recipe_digest": RECIPE_DIGEST,
            },
            expected_inputs_sha256=current["inputs_sha256"],
            expected_generation=current["input_generation"],
        )
        self._log_counter = 0

    def tearDown(self) -> None:
        self.state.close()
        shutil.rmtree(self.root)

    @staticmethod
    def runtime_host() -> dict[str, object]:
        return {
            "machine_id": MACHINE_ID,
            "architecture": "i386",
            "os_version": "10.6.8",
            "os_build": "10K549",
            "physical": True,
            "authenticated": True,
        }

    def details_for(self, stage: str) -> dict[str, object]:
        if stage == "locked_build":
            return {
                "build_status": {
                    "success": True,
                    "target": "i686-apple-darwin",
                    "profile": "release",
                    "locked": True,
                }
            }
        if stage == "static_verified":
            return {
                "macho_status": {
                    "passed": True,
                    "arch": "i386",
                    "minimum_macos": "10.6",
                    "forbidden_unresolved_symbols": [],
                }
            }
        if stage == "runtime_version":
            return {
                "runtime_host": self.runtime_host(),
                "version_status": {
                    "success": True,
                    "exit_code": 0,
                    "matched_ref_version": True,
                    "output": "codex-cli 0.11.0",
                },
            }
        if stage == "runtime_help":
            return {
                "runtime_host": self.runtime_host(),
                "help_status": {
                    "success": True,
                    "exit_code": 0,
                    "nonempty": True,
                    "output": "Usage: codex [OPTIONS]",
                },
            }
        if stage == "functional":
            return {
                "runtime_host": self.runtime_host(),
                "functional_status": {
                    "passed": True,
                    "exit_code": 0,
                    "probe": "completion generation",
                },
            }
        return {}

    def remote_artifact(self) -> dict[str, object]:
        return {
            "kind": "authenticated_remote",
            "location": "/Users/pangin/.local/bin/codex",
            "host": MACHINE_ID,
            "authenticated": True,
            "verification_method": "SSH host-key-pinned sha256",
            "sha256": self.binary_sha256,
        }

    def stage_logs(self, stage: str, *, remote_runtime: bool) -> list[object]:
        if stage not in release_state.LOG_REQUIRED_STAGES:
            return []
        self._log_counter += 1
        if remote_runtime and stage in release_state.PHYSICAL_RUNTIME_STAGES:
            return [
                {
                    "kind": "authenticated_remote",
                    "path": f"/var/tmp/{self._log_counter:02d}-{stage}.log",
                    "host": MACHINE_ID,
                    "authenticated": True,
                    "verification_method": "SSH host-key-pinned sha256",
                    "sha256": hashlib.sha256(stage.encode("utf-8")).hexdigest(),
                }
            ]
        log = self.root / f"{self._log_counter:02d}-{stage}.log"
        log.write_text(f"{stage} passed\n", encoding="utf-8")
        return [log]

    def record(self, stage: str, *, remote_runtime: bool = True) -> dict[str, object]:
        token = self.state.transition_token(REF, stage)
        kwargs: dict[str, object] = {}
        if stage in release_state.ARTIFACT_STAGES:
            if remote_runtime:
                kwargs["artifact_evidence"] = self.remote_artifact()
            elif stage == "locked_build":
                kwargs["artifact_path"] = self.binary
        return self.state.record_stage(
            REF,
            stage,
            "success",
            expected_inputs_sha256=token["inputs_sha256"],
            expected_generation=token["input_generation"],
            expected_predecessor_attempt_id=token["predecessor_attempt_id"],
            expected_current_attempt_id=token["current_attempt_id"],
            logs=self.stage_logs(stage, remote_runtime=remote_runtime),
            details=self.details_for(stage),
            **kwargs,
        )

    def advance(self, final_stage: str = "complete", *, remote_runtime: bool = True) -> None:
        for stage in release_state.STAGES[1:]:
            self.record(stage, remote_runtime=remote_runtime)
            if stage == final_stage:
                return

    def export(self) -> dict[str, object]:
        return self.state.export_physical_receipt(
            REF,
            recipe_id=RECIPE_ID,
            recipe_digest=RECIPE_DIGEST,
        )

    def test_schema_v2_receipt_binds_complete_physical_chain(self) -> None:
        self.advance()
        receipt = self.export()

        self.assertEqual(receipt["schema_version"], 2)
        self.assertEqual(
            receipt["receipt_type"], "snow_leopard_physical_completion"
        )
        self.assertEqual(receipt["inventory_sha256"], self.imported["inventory_sha256"])
        self.assertEqual(
            (receipt["ref"], receipt["tag_object"], receipt["commit"]),
            (REF, TAG_OBJECT, COMMIT),
        )
        self.assertEqual(
            receipt["inputs"],
            {
                "generation": self.configured["input_generation"],
                "sha256": self.configured["inputs_sha256"],
            },
        )
        self.assertEqual(
            receipt["recipe"], {"id": RECIPE_ID, "digest": RECIPE_DIGEST}
        )
        self.assertEqual(receipt["binary"], {"sha256": self.binary_sha256})

        physical = receipt["physical_verification"]
        self.assertEqual(physical["host"], self.runtime_host())
        self.assertEqual(
            set(physical["runtime_evidence"]),
            set(release_state.PHYSICAL_RUNTIME_STAGES),
        )
        for evidence in physical["runtime_evidence"].values():
            self.assertEqual(evidence["inputs_sha256"], self.configured["inputs_sha256"])
            self.assertEqual(
                evidence["input_generation"], self.configured["input_generation"]
            )
            self.assertEqual(evidence["binary_sha256"], self.binary_sha256)
            self.assertEqual(len(evidence["logs_sha256"]), 1)

        physical_body = dict(physical)
        physical_hash = physical_body.pop("evidence_sha256")
        self.assertEqual(physical_hash, release_state._json_hash(physical_body))
        receipt_body = dict(receipt)
        receipt_hash = receipt_body.pop("receipt_sha256")
        self.assertEqual(receipt_hash, release_state._json_hash(receipt_body))

    def test_export_rejects_incomplete_or_mismatched_recipe_chain(self) -> None:
        self.advance("functional")
        with self.assertRaisesRegex(
            release_state.ReleaseStateError, "successful complete"
        ):
            self.export()

        self.record("complete")
        with self.assertRaisesRegex(release_state.ReleaseStateError, "recipe_id"):
            self.state.export_physical_receipt(
                REF,
                recipe_id="family-99-wrong",
                recipe_digest=RECIPE_DIGEST,
            )
        with self.assertRaisesRegex(release_state.ReleaseStateError, "recipe_digest"):
            self.state.export_physical_receipt(
                REF,
                recipe_id=RECIPE_ID,
                recipe_digest="e" * 64,
            )

    def test_export_requires_authenticated_remote_runtime_evidence(self) -> None:
        self.advance(remote_runtime=False)
        self.assertTrue(self.state.validate_completion(REF)["valid"])
        with self.assertRaisesRegex(
            release_state.ReleaseStateError, "authenticated remote artifact evidence"
        ):
            self.export()

    def test_cli_atomically_writes_same_receipt_it_prints(self) -> None:
        self.advance()
        output = self.root / "nested" / "physical-receipt.json"
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            result = release_state.main(
                [
                    "export-physical-receipt",
                    "--db",
                    str(self.db_path),
                    "--ref",
                    REF,
                    "--recipe-id",
                    RECIPE_ID,
                    "--recipe-digest",
                    RECIPE_DIGEST,
                    "--output",
                    str(output),
                ]
            )
        self.assertEqual(result, 0)
        printed = json.loads(stdout.getvalue())
        written = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(written, printed)
        written_body = dict(written)
        written_hash = written_body.pop("receipt_sha256")
        self.assertEqual(written_hash, release_state._json_hash(written_body))
        self.assertEqual(list(output.parent.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
