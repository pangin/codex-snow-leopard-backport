from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import shutil
import sqlite3
import unittest
import uuid
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "release-state.py"
SPEC = importlib.util.spec_from_file_location("release_state", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
release_state = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_state)


COMMIT = "1" * 40
TAG_OBJECT_A = "a" * 40
TAG_OBJECT_B = "b" * 40
COMPILER_COMMIT = "c" * 40


class ReleaseStateTests(unittest.TestCase):
    def setUp(self) -> None:
        # tempfile.mkdtemp applies a Windows ACL that some restricted runners
        # cannot write through. A uniquely named normal directory is portable.
        self.root = Path("tests") / f".release-state-test-{uuid.uuid4().hex}"
        self.root.mkdir()
        self.db_path = self.root / "state.sqlite3"
        self.inventory_path = self.root / "inventory.tsv"
        self.inventory_bytes = (
            "ref\ttag_object\tcommit\ttag_date\thas_cargo_workspace\n"
            f"rust-v0.1.0\t{TAG_OBJECT_A}\t{COMMIT}\t"
            "2024-01-01T00:00:00Z\ttrue\n"
            f"rust-v0.1.0-alias\t{TAG_OBJECT_B}\t{COMMIT}\t"
            "2024-01-02T00:00:00Z\tfalse\n"
        ).encode("utf-8")
        self.inventory_path.write_bytes(self.inventory_bytes)
        self.state = release_state.ReleaseState(self.db_path)
        self.imported = self.state.import_inventory(self.inventory_path)
        self.artifact = self.root / "codex"
        self.artifact.write_bytes(b"one exact i386 Mach-O test artifact")
        self._log_counter = 0

    def tearDown(self) -> None:
        self.state.close()
        shutil.rmtree(self.root)

    @staticmethod
    def build_inputs(
        *, source_version: str = "0.1.0", patch_family: str = "snow-leopard-v1"
    ) -> dict[str, str]:
        return {
            "compiler_commit": COMPILER_COMMIT,
            "patch_family": patch_family,
            "source_version": source_version,
        }

    def row(self, ref: str = "rust-v0.1.0", **kwargs: object) -> dict:
        return next(
            item
            for item in self.state.list_refs(**kwargs)
            if item["ref"] == ref
        )

    def configure(
        self,
        ref: str = "rust-v0.1.0",
        *,
        inputs: dict[str, str] | None = None,
        invalidate_from: str = "preflight",
        inventory: str | None = None,
    ) -> dict:
        current = self.row(ref, inventory=inventory)
        return self.state.set_build_inputs(
            ref,
            inputs or self.build_inputs(),
            expected_inputs_sha256=current["inputs_sha256"],
            expected_generation=current["input_generation"],
            inventory=inventory,
            invalidate_from=invalidate_from,
        )

    @staticmethod
    def runtime_host(machine_id: str = "snow-leopard-52") -> dict[str, object]:
        return {
            "machine_id": machine_id,
            "os_version": "10.6.8",
            "os_build": "10K549",
            "physical": True,
            "authenticated": True,
        }

    def details_for(
        self,
        stage: str,
        *,
        source_version: str = "0.1.0",
        machine_id: str = "snow-leopard-52",
    ) -> dict:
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
                "runtime_host": self.runtime_host(machine_id),
                "version_status": {
                    "success": True,
                    "exit_code": 0,
                    "matched_ref_version": True,
                    "output": f"codex-cli {source_version}",
                },
            }
        if stage == "runtime_help":
            return {
                "runtime_host": self.runtime_host(machine_id),
                "help_status": {
                    "success": True,
                    "exit_code": 0,
                    "nonempty": True,
                    "output": "Usage: codex [OPTIONS]",
                },
            }
        if stage == "functional":
            return {
                "runtime_host": self.runtime_host(machine_id),
                "functional_status": {
                    "passed": True,
                    "exit_code": 0,
                    "probe": "version-appropriate noninteractive smoke test",
                },
            }
        return {}

    def make_log(self, stage: str) -> Path:
        self._log_counter += 1
        log = self.root / f"{self._log_counter:03d}-{stage}.log"
        log.write_text(f"{stage} passed\n", encoding="utf-8")
        return log

    def record(
        self,
        stage: str,
        *,
        ref: str = "rust-v0.1.0",
        status: str = "success",
        inventory: str | None = None,
        details: dict | None = None,
        machine_id: str = "snow-leopard-52",
        artifact: Path | None = None,
        artifact_evidence: dict | None = None,
        logs: list | None = None,
        expected_inputs_sha256: str | None = None,
        expected_predecessor_attempt_id: int | None = None,
        expected_current_attempt_id: int | None | object = ...,
    ) -> dict:
        token = self.state.transition_token(ref, stage, inventory=inventory)
        if expected_inputs_sha256 is None:
            expected_inputs_sha256 = token["inputs_sha256"]
        if expected_predecessor_attempt_id is None:
            expected_predecessor_attempt_id = token["predecessor_attempt_id"]
        if expected_current_attempt_id is ...:
            expected_current_attempt_id = token["current_attempt_id"]
        if logs is None and stage in release_state.LOG_REQUIRED_STAGES and status == "success":
            logs = [self.make_log(stage)]
        kwargs: dict[str, object] = {}
        if (
            stage == "locked_build"
            and status == "success"
            and artifact_evidence is None
        ):
            kwargs["artifact_path"] = artifact or self.artifact
        elif artifact is not None:
            kwargs["artifact_path"] = artifact
        if artifact_evidence is not None:
            kwargs["artifact_evidence"] = artifact_evidence
        return self.state.record_stage(
            ref,
            stage,
            status,
            expected_inputs_sha256=expected_inputs_sha256,
            expected_generation=token["input_generation"],
            expected_predecessor_attempt_id=expected_predecessor_attempt_id,
            expected_current_attempt_id=expected_current_attempt_id,
            inventory=inventory,
            logs=logs,
            details=(
                details
                if details is not None
                else self.details_for(stage, machine_id=machine_id)
            ),
            **kwargs,
        )

    def advance_to(
        self,
        final_stage: str,
        *,
        ref: str = "rust-v0.1.0",
        inventory: str | None = None,
        machine_id: str = "snow-leopard-52",
    ) -> None:
        for stage in release_state.STAGES[1:]:
            self.record(
                stage,
                ref=ref,
                inventory=inventory,
                machine_id=machine_id,
            )
            if stage == final_stage:
                break

    def test_import_hash_duplicate_commits_and_strict_inventory_selectors(self) -> None:
        self.assertEqual(
            self.imported["inventory_sha256"],
            hashlib.sha256(self.inventory_bytes).hexdigest(),
        )
        self.assertEqual(self.imported["row_count"], 2)
        self.assertTrue(self.imported["created"])

        rows = self.state.list_refs()
        self.assertEqual(
            [row["ref"] for row in rows],
            ["rust-v0.1.0", "rust-v0.1.0-alias"],
        )
        self.assertEqual(rows[0]["commit"], rows[1]["commit"])
        self.assertTrue(rows[0]["workspace_metadata"]["has_cargo_workspace"])
        self.assertFalse(rows[1]["workspace_metadata"]["has_cargo_workspace"])
        self.assertEqual(rows[0]["last_success"], "inventoried")
        self.assertEqual(rows[0]["next_stage"], "preflight")
        self.assertIsInstance(rows[0]["next_predecessor_attempt_id"], int)

        repeated = self.state.import_inventory(self.inventory_path)
        self.assertFalse(repeated["created"])
        self.assertEqual(len(self.state.list_refs()), 2)

        for selector in ("abcd_ef0", "abcdef%", "zzzzzzzz", "a" * 65, "1234567"):
            with self.subTest(selector=selector):
                with self.assertRaises(release_state.ReleaseStateError):
                    self.state.list_refs(inventory=selector)

        with self.assertRaises(sqlite3.IntegrityError):
            self.state._db.execute(
                "UPDATE inventories SET row_count = 9 WHERE sha256 = ?",
                (self.imported["inventory_sha256"],),
            )

    def test_schema_version_is_checked_before_any_ddl(self) -> None:
        bad = self.root / "future.sqlite3"
        db = sqlite3.connect(bad)
        db.execute("CREATE TABLE schema_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT INTO schema_meta VALUES('schema_version', '999')")
        db.execute("CREATE TABLE sentinel(value TEXT)")
        db.commit()
        db.close()

        with self.assertRaises(release_state.ReleaseStateError):
            release_state.ReleaseState(bad)
        check = sqlite3.connect(bad)
        tables = {
            row[0]
            for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        check.close()
        self.assertEqual(tables, {"schema_meta", "sentinel"})

        unowned = self.root / "unowned.sqlite3"
        db = sqlite3.connect(unowned)
        db.execute("CREATE TABLE user_data(value TEXT)")
        db.commit()
        db.close()
        with self.assertRaises(release_state.ReleaseStateError):
            release_state.ReleaseState(unowned)
        check = sqlite3.connect(unowned)
        tables = {
            row[0]
            for row in check.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        check.close()
        self.assertEqual(tables, {"user_data"})

    def test_transactional_cas_rejects_stale_inputs_predecessor_and_stage(self) -> None:
        before = self.row()
        configured = self.configure()
        with self.assertRaises(release_state.ReleaseStateError):
            self.state.set_build_inputs(
                "rust-v0.1.0",
                self.build_inputs(patch_family="other"),
                expected_inputs_sha256=before["inputs_sha256"],
            )

        token = self.state.transition_token("rust-v0.1.0", "preflight")
        with self.assertRaises(release_state.ReleaseStateError):
            self.state.record_stage(
                "rust-v0.1.0",
                "preflight",
                "success",
                expected_inputs_sha256="0" * 64,
                expected_predecessor_attempt_id=token["predecessor_attempt_id"],
            )

        preflight = self.record("preflight")
        with self.assertRaises(release_state.ReleaseStateError):
            self.state.record_stage(
                "rust-v0.1.0",
                "preflight",
                "success",
                expected_inputs_sha256=configured["inputs_sha256"],
                expected_predecessor_attempt_id=preflight["predecessor_attempt_id"],
                # None asserts that no current preflight attempt exists.
                expected_current_attempt_id=None,
            )

        fetched_token = self.state.transition_token("rust-v0.1.0", "fetched")
        with self.assertRaises(release_state.ReleaseStateError):
            self.state.record_stage(
                "rust-v0.1.0",
                "fetched",
                "success",
                expected_inputs_sha256=fetched_token["inputs_sha256"],
                expected_predecessor_attempt_id=preflight["predecessor_attempt_id"],
            )
        fetched = self.record("fetched")
        self.assertEqual(fetched["predecessor_attempt_id"], preflight["attempt_id"])

    def test_stage_schemas_artifact_binding_and_completion_validator(self) -> None:
        self.configure()
        self.record("preflight")
        self.record("fetched")
        self.record("staged")

        with self.assertRaises(release_state.ReleaseStateError):
            self.record("locked_build", details={})
        bad_build = self.details_for("locked_build")
        bad_build["build_status"]["target"] = "x86_64-apple-darwin"
        with self.assertRaises(release_state.ReleaseStateError):
            self.record("locked_build", details=bad_build)

        build = self.record("locked_build")
        expected_hash = hashlib.sha256(self.artifact.read_bytes()).hexdigest()
        self.assertEqual(build["artifact_sha256"], expected_hash)

        bad_macho = self.details_for("static_verified")
        bad_macho["macho_status"]["forbidden_unresolved_symbols"] = ["_getentropy"]
        with self.assertRaises(release_state.ReleaseStateError):
            self.record("static_verified", details=bad_macho)
        self.record("static_verified")
        self.record("runtime_version")
        self.record("runtime_help")
        self.record("functional")
        self.record("complete")

        validation = self.state.validate_completion("rust-v0.1.0")
        self.assertTrue(validation["valid"])
        self.assertEqual(validation["artifact_sha256"], expected_hash)
        self.assertEqual(self.row()["state"], "complete")

        self.artifact.write_bytes(b"tampered after completion")
        with self.assertRaises(release_state.ReleaseStateError):
            self.state.validate_completion("rust-v0.1.0")

    def test_runtime_evidence_requires_consistent_authenticated_physical_host(self) -> None:
        self.configure()
        self.advance_to("runtime_version")
        self.record("runtime_help", machine_id="different-machine")
        self.record("functional")
        with self.assertRaises(release_state.ReleaseStateError):
            self.record("complete")
        self.assertEqual(self.row()["next_stage"], "complete")

    def test_local_or_authenticated_remote_artifact_is_required_each_stage(self) -> None:
        self.configure()
        self.advance_to("staged")
        digest = hashlib.sha256(self.artifact.read_bytes()).hexdigest()
        token = self.state.transition_token("rust-v0.1.0", "locked_build")
        with self.assertRaises(release_state.ReleaseStateError):
            self.state.record_stage(
                "rust-v0.1.0",
                "locked_build",
                "success",
                expected_inputs_sha256=token["inputs_sha256"],
                expected_predecessor_attempt_id=token["predecessor_attempt_id"],
                logs=[self.make_log("locked_build-bare")],
                artifact_sha256=digest,
                details=self.details_for("locked_build"),
            )

        remote = {
            "kind": "authenticated_remote",
            "location": "/Users/pangin/bin/codex",
            "host": "snow-leopard-52",
            "authenticated": True,
            "verification_method": "SSH host-key-pinned sha256",
            "sha256": digest,
        }
        self.record("locked_build", artifact_evidence=remote)
        with self.assertRaises(release_state.ReleaseStateError):
            # A prior remote claim is not silently reused as a new verification.
            self.record("static_verified")

        mismatch = dict(remote, sha256="0" * 64)
        with self.assertRaises(release_state.ReleaseStateError):
            self.record("static_verified", artifact_evidence=mismatch)
        verified = self.record("static_verified", artifact_evidence=remote)
        self.assertEqual(verified["artifact_sha256"], digest)

    def test_changed_inputs_force_preflight_invalidation_and_preserve_audit(self) -> None:
        initial = self.configure()
        self.advance_to("static_verified")
        old_history = self.state.history("rust-v0.1.0")
        old_build = next(
            item
            for item in old_history
            if item["stage"] == "locked_build" and item["status"] == "success"
        )

        current = self.row()
        changed = self.state.set_build_inputs(
            "rust-v0.1.0",
            self.build_inputs(patch_family="snow-leopard-v2"),
            expected_inputs_sha256=current["inputs_sha256"],
            expected_generation=current["input_generation"],
            invalidate_from="functional",
        )
        self.assertTrue(changed["changed"])
        self.assertNotEqual(changed["inputs_sha256"], initial["inputs_sha256"])
        self.assertEqual(changed["effective_invalidate_from"], "preflight")
        self.assertEqual(
            changed["invalidated"],
            ["preflight", "fetched", "staged", "locked_build", "static_verified"],
        )
        self.assertEqual(self.row()["next_stage"], "preflight")
        self.assertEqual(self.row()["current_status"], "invalidated")

        history = self.state.history("rust-v0.1.0")
        build_attempts = [item for item in history if item["stage"] == "locked_build"]
        self.assertEqual(build_attempts[0]["attempt_id"], old_build["attempt_id"])
        self.assertEqual(build_attempts[0]["status"], "success")
        self.assertEqual(build_attempts[1]["status"], "invalidated")

        with self.assertRaises(release_state.ReleaseStateError):
            self.state.set_build_inputs(
                "rust-v0.1.0",
                self.build_inputs(patch_family="snow-leopard-v3"),
                expected_inputs_sha256=current["inputs_sha256"],
            )

    def test_carry_forward_requires_exact_physical_identity_and_unchanged_inputs(self) -> None:
        self.configure()
        self.advance_to("complete")
        old_hash = self.imported["inventory_sha256"]

        second = self.root / "inventory-2.tsv"
        second.write_text(
            "ref\ttag_object\tcommit\ttag_date\thas_cargo_workspace\tsource_version\n"
            f"rust-v0.1.0\t{TAG_OBJECT_A}\t{COMMIT}\t"
            "2026-01-01T00:00:00Z\ttrue\t0.1.0\n"
            f"rust-v0.2.0\t{'e' * 40}\t{'f' * 40}\t"
            "2026-01-02T00:00:00Z\ttrue\t0.2.0\n",
            encoding="utf-8",
        )
        imported = self.state.import_inventory(second)
        self.assertEqual(imported["carried_refs"], 1)
        self.assertEqual(imported["carried_attempts"], len(release_state.STAGES) - 1)
        carried = self.row("rust-v0.1.0")
        self.assertEqual(carried["state"], "complete")
        self.assertNotEqual(carried["inputs_sha256"], self.row(
            "rust-v0.1.0", inventory=old_hash
        )["inputs_sha256"])
        audit = self.state.carry_forward_history("rust-v0.1.0")
        self.assertEqual(len(audit), len(release_state.STAGES) - 1)
        self.assertTrue(all(event["source_inventory_sha256"] == old_hash for event in audit))
        self.assertTrue(
            all(
                event["physical_identity_sha256"] == audit[0]["physical_identity_sha256"]
                for event in audit
            )
        )
        self.assertTrue(self.state.validate_completion("rust-v0.1.0")["valid"])

        third = self.root / "inventory-3.tsv"
        third.write_text(
            "ref\ttag_object\tcommit\ttag_date\thas_cargo_workspace\tsource_version\n"
            f"rust-v0.1.0\t{TAG_OBJECT_B}\t{COMMIT}\t"
            "2026-02-01T00:00:00Z\ttrue\t0.1.0\n",
            encoding="utf-8",
        )
        changed_object = self.state.import_inventory(third)
        self.assertEqual(changed_object["carried_attempts"], 0)
        self.assertEqual(self.row()["next_stage"], "preflight")

        fourth = self.root / "inventory-4.tsv"
        fourth.write_text(
            "ref\ttag_object\tcommit\ttag_date\thas_cargo_workspace\tsource_version\n"
            f"rust-v0.1.0\t{TAG_OBJECT_A}\t{COMMIT}\t"
            "2026-03-01T00:00:00Z\ttrue\t9.9.9\n",
            encoding="utf-8",
        )
        changed_inputs = self.state.import_inventory(fourth)
        self.assertEqual(changed_inputs["carried_attempts"], 0)
        self.assertEqual(self.row()["next_stage"], "preflight")

    def test_failures_are_audited_and_resume_retries_with_current_token(self) -> None:
        self.configure()
        failure = self.record("preflight", status="failure")
        self.assertEqual(failure["status"], "failure")
        failed = self.state.list_refs(state="failed")
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["next_stage"], "preflight")

        resumable = self.state.resume_refs()
        self.assertEqual(
            [row["ref"] for row in resumable],
            ["rust-v0.1.0", "rust-v0.1.0-alias"],
        )
        self.record("preflight")
        history = self.state.history("rust-v0.1.0")
        self.assertEqual(
            [item["status"] for item in history if item["stage"] == "preflight"],
            ["failure", "success"],
        )

    def test_cli_list_resume_and_validate_are_machine_readable(self) -> None:
        output = self.root / "cli.sqlite3"
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(
                release_state.main(
                    ["import", "--db", str(output), str(self.inventory_path)]
                ),
                0,
            )
        imported = json.loads(stdout.getvalue())
        self.assertEqual(imported["row_count"], 2)

        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(
                release_state.main(["resume", "--db", str(output), "--json"]),
                0,
            )
        rows = json.loads(stdout.getvalue())
        self.assertEqual(len(rows), 2)
        self.assertIn("next_predecessor_attempt_id", rows[0])

        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(
                release_state.main(
                    [
                        "list",
                        "--db",
                        str(output),
                        "--inventory",
                        "not_hex!!",
                    ]
                ),
                2,
            )
        self.assertIn("hexadecimal", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
