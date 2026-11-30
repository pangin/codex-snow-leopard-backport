from __future__ import annotations

import hashlib
import importlib.util
import json
import subprocess
import sys
import uuid
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
MONITOR_PATH = ROOT / "scripts" / "automation" / "release_monitor_state.py"
COMPARE_PATH = ROOT / "scripts" / "automation" / "compare-release-inventories.py"
RUNNER = ROOT / "scripts" / "automation" / "run-backport-release.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "codex-new-release.yml"

SPEC = importlib.util.spec_from_file_location("physical_bridge_monitor", MONITOR_PATH)
assert SPEC is not None and SPEC.loader is not None
MONITOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MONITOR)


class PhysicalAutomationBridgeTests(unittest.TestCase):
    REF = "rust-v0.11.0"
    TAG = "a" * 40
    COMMIT = "b" * 40
    RECIPE_ID = "family-02-2350987e"
    RECIPE_DIGEST = "c" * 64
    INPUTS_SHA = "d" * 64

    def setUp(self) -> None:
        self.root = ROOT / "tests" / f".physical-bridge-{uuid.uuid4().hex}"
        self.root.mkdir(parents=True)
        self.inventory = self.root / "inventory.tsv"
        self.inventory.write_text(
            "ref\ttag_object\tcommit\ttag_date\thas_cargo_workspace\n"
            f"{self.REF}\t{self.TAG}\t{self.COMMIT}\t"
            "2026-01-01T00:00:00Z\ttrue\n",
            encoding="utf-8",
        )
        self.inventory_sha = hashlib.sha256(self.inventory.read_bytes()).hexdigest()
        self.state = self.root / "state.json"
        self.state.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "inventory_sha256": self.inventory_sha,
                    "releases": [
                        {
                            "ref": self.REF,
                            "tag_object": self.TAG,
                            "commit": self.COMMIT,
                            "status": "pending",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.binary = self.root / "codex"
        self.binary.write_bytes(b"physical bridge test binary")
        self.binary_sha = hashlib.sha256(self.binary.read_bytes()).hexdigest()

    def tearDown(self) -> None:
        for path in sorted(self.root.rglob("*"), reverse=True):
            if path.is_file():
                path.unlink()
            elif path.is_dir():
                path.rmdir()
        self.root.rmdir()

    def run_monitor(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(MONITOR_PATH), *arguments],
            text=True,
            capture_output=True,
            check=False,
        )

    def build_receipt(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        output = directory / "build.json"
        process = self.run_monitor(
            "build-receipt",
            "--ref", self.REF,
            "--tag-object", self.TAG,
            "--commit", self.COMMIT,
            "--recipe-id", self.RECIPE_ID,
            "--recipe-digest", self.RECIPE_DIGEST,
            "--binary", str(self.binary),
            "--run-id", "123",
            "--run-attempt", "1",
            "--output", str(output),
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        return output

    def physical_receipt(
        self,
        *,
        recipe_digest: str | None = None,
        binary_sha: str | None = None,
        authenticated: bool = True,
        generation: int = 1,
    ) -> dict[str, object]:
        digest = recipe_digest or self.RECIPE_DIGEST
        binary = binary_sha or self.binary_sha
        host = {
            "machine_id": "00000000-0000-1000-8000-0016CB91E972",
            "os_version": "10.6.8",
            "os_build": "10K549",
            "architecture": "i386",
            "physical": True,
            "authenticated": authenticated,
        }
        stages: dict[str, object] = {}
        for name, attempt, predecessor in (
            ("runtime_version", 10, 9),
            ("runtime_help", 11, 10),
            ("functional", 12, 11),
        ):
            stages[name] = {
                "attempt_id": attempt,
                "predecessor_attempt_id": predecessor,
                "inputs_sha256": self.INPUTS_SHA,
                "input_generation": generation,
                "binary_sha256": binary,
                "artifact_evidence_sha256": hashlib.sha256(
                    f"artifact-{name}".encode()
                ).hexdigest(),
                "details_sha256": hashlib.sha256(f"details-{name}".encode()).hexdigest(),
                "logs_sha256": [hashlib.sha256(f"log-{name}".encode()).hexdigest()],
                "recorded_at": "2026-01-01T00:00:00Z",
            }
        physical = {"host": host, "runtime_evidence": stages}
        physical["evidence_sha256"] = MONITOR.canonical_sha256(physical)
        receipt: dict[str, object] = {
            "schema_version": 2,
            "receipt_type": "snow_leopard_physical_completion",
            "inventory_sha256": self.inventory_sha,
            "ref": self.REF,
            "tag_object": self.TAG,
            "commit": self.COMMIT,
            "inputs": {"generation": generation, "sha256": self.INPUTS_SHA},
            "recipe": {"id": self.RECIPE_ID, "digest": digest},
            "binary": {"sha256": binary},
            "physical_verification": physical,
            "completion": {
                "attempt_id": 13,
                "recorded_at": "2026-01-01T00:00:01Z",
                "validated_at": "2026-01-01T00:00:02Z",
            },
        }
        receipt["receipt_sha256"] = MONITOR.canonical_sha256(receipt)
        return receipt

    def finalize(
        self,
        state: Path,
        *,
        builds: Path | None = None,
        physical: Path | None = None,
        output_name: str = "final.json",
    ) -> tuple[subprocess.CompletedProcess[str], Path]:
        output = self.root / output_name
        command = [
            "finalize",
            "--state", str(state),
            "--inventory", str(self.inventory),
            "--output", str(output),
        ]
        if builds is not None:
            command.extend(("--build-receipts", str(builds)))
        if physical is not None:
            command.extend(("--physical-receipts", str(physical)))
        return self.run_monitor(*command), output

    def test_build_receipt_only_transitions_to_awaiting_physical(self) -> None:
        builds = self.root / "builds"
        receipt_path = self.build_receipt(builds)
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        self.assertEqual(receipt["receipt_type"], "snow_leopard_build")
        process, output = self.finalize(self.state, builds=builds)
        self.assertEqual(process.returncode, 0, process.stderr)
        release = json.loads(output.read_text(encoding="utf-8"))["releases"][0]
        self.assertEqual(release["status"], "awaiting_physical")
        self.assertIn("build", release)
        self.assertNotIn("completion", release)

    def test_matching_schema_v2_physical_receipt_is_required_for_completion(self) -> None:
        builds = self.root / "builds"
        self.build_receipt(builds)
        process, awaiting = self.finalize(
            self.state, builds=builds, output_name="awaiting.json"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        physical = self.root / "physical"
        physical.mkdir()
        (physical / "receipt.json").write_text(
            json.dumps(self.physical_receipt()), encoding="utf-8"
        )
        process, complete = self.finalize(
            awaiting, physical=physical, output_name="complete.json"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        release = json.loads(complete.read_text(encoding="utf-8"))["releases"][0]
        self.assertEqual(release["status"], "complete")
        self.assertEqual(release["completion"]["schema_version"], 2)

    def test_carried_generation_zero_physical_receipt_can_complete(self) -> None:
        builds = self.root / "builds"
        self.build_receipt(builds)
        process, awaiting = self.finalize(
            self.state, builds=builds, output_name="awaiting-zero.json"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        physical = self.root / "physical-zero"
        physical.mkdir()
        (physical / "receipt.json").write_text(
            json.dumps(self.physical_receipt(generation=0)), encoding="utf-8"
        )
        process, complete = self.finalize(
            awaiting, physical=physical, output_name="complete-zero.json"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        release = json.loads(complete.read_text(encoding="utf-8"))["releases"][0]
        self.assertEqual(release["status"], "complete")
        self.assertEqual(release["completion"]["inputs"]["generation"], 0)

    def test_physical_receipt_recipe_binary_and_host_are_fail_closed(self) -> None:
        builds = self.root / "builds"
        self.build_receipt(builds)
        process, awaiting = self.finalize(
            self.state, builds=builds, output_name="awaiting.json"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        cases = (
            ("recipe", self.physical_receipt(recipe_digest="e" * 64), "recipe mismatch"),
            ("binary", self.physical_receipt(binary_sha="f" * 64), "binary mismatch"),
            ("host", self.physical_receipt(authenticated=False), "authenticated physical"),
        )
        for name, receipt, expected in cases:
            with self.subTest(name=name):
                directory = self.root / f"physical-{name}"
                directory.mkdir()
                (directory / "receipt.json").write_text(
                    json.dumps(receipt), encoding="utf-8"
                )
                process, output = self.finalize(
                    awaiting,
                    physical=directory,
                    output_name=f"rejected-{name}.json",
                )
                self.assertEqual(process.returncode, 2)
                self.assertIn(expected, process.stderr)
                self.assertFalse(output.exists())

    def test_physical_receipt_hash_tampering_is_rejected(self) -> None:
        builds = self.root / "builds"
        self.build_receipt(builds)
        process, awaiting = self.finalize(
            self.state, builds=builds, output_name="awaiting.json"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        receipt = self.physical_receipt()
        receipt["commit"] = "f" * 40
        physical = self.root / "tampered"
        physical.mkdir()
        (physical / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
        process, output = self.finalize(
            awaiting, physical=physical, output_name="tampered-output.json"
        )
        self.assertEqual(process.returncode, 2)
        self.assertIn("receipt SHA-256 mismatch", process.stderr)
        self.assertFalse(output.exists())

    def test_physical_receipt_inventory_and_host_are_fail_closed(self) -> None:
        builds = self.root / "builds"
        self.build_receipt(builds)
        process, awaiting = self.finalize(
            self.state, builds=builds, output_name="awaiting.json"
        )
        self.assertEqual(process.returncode, 0, process.stderr)

        cases: list[tuple[str, dict[str, object], str]] = []
        wrong_inventory = self.physical_receipt()
        wrong_inventory["inventory_sha256"] = "e" * 64
        wrong_inventory["receipt_sha256"] = MONITOR.canonical_sha256(
            {k: v for k, v in wrong_inventory.items() if k != "receipt_sha256"}
        )
        cases.append(("inventory", wrong_inventory, "inventory mismatch"))

        for name, mutate in (
            (
                "missing-architecture",
                lambda host: host.pop("architecture"),
            ),
            (
                "wrong-build",
                lambda host: host.__setitem__("os_build", "10K548"),
            ),
        ):
            receipt = self.physical_receipt()
            physical = receipt["physical_verification"]
            mutate(physical["host"])
            physical["evidence_sha256"] = MONITOR.canonical_sha256(
                {k: v for k, v in physical.items() if k != "evidence_sha256"}
            )
            receipt["receipt_sha256"] = MONITOR.canonical_sha256(
                {k: v for k, v in receipt.items() if k != "receipt_sha256"}
            )
            cases.append((name, receipt, "physical host" if name.startswith("missing") else "authenticated physical i386"))

        for name, receipt, expected in cases:
            with self.subTest(name=name):
                directory = self.root / f"strict-{name}"
                directory.mkdir()
                (directory / "receipt.json").write_text(
                    json.dumps(receipt), encoding="utf-8"
                )
                process, output = self.finalize(
                    awaiting,
                    physical=directory,
                    output_name=f"strict-{name}.json",
                )
                self.assertEqual(process.returncode, 2)
                self.assertIn(expected, process.stderr)
                self.assertFalse(output.exists())

    def test_awaiting_physical_build_is_preserved_when_inventory_advances(self) -> None:
        builds = self.root / "builds"
        self.build_receipt(builds)
        process, awaiting = self.finalize(
            self.state, builds=builds, output_name="awaiting.json"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        current = self.root / "current.tsv"
        current.write_text(
            self.inventory.read_text(encoding="utf-8")
            + f"rust-v0.12.0\t{'e' * 40}\t{'f' * 40}\t"
            "2026-01-02T00:00:00Z\ttrue\n",
            encoding="utf-8",
        )
        output_dir = self.root / "compare"
        command = [
            sys.executable,
            str(COMPARE_PATH),
            "--current", str(current),
            "--previous", str(self.inventory),
            "--previous-release-state", str(awaiting),
            "--report", str(output_dir / "report.json"),
            "--state-out", str(output_dir / "inventory.tsv"),
            "--release-state-out", str(output_dir / "release-status.json"),
        ]
        process = subprocess.run(command, text=True, capture_output=True, check=False)
        self.assertEqual(process.returncode, 0, process.stderr)
        releases = {
            row["ref"]: row
            for row in json.loads(
                (output_dir / "release-status.json").read_text(encoding="utf-8")
            )["releases"]
        }
        self.assertEqual(releases[self.REF]["status"], "awaiting_physical")
        self.assertEqual(
            releases[self.REF]["build"]["binary"]["sha256"], self.binary_sha
        )
        self.assertEqual(releases["rust-v0.12.0"]["status"], "pending")

    def test_workflow_and_runner_use_exact_routing_and_manual_physical_import(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("route-release-recipes.py", workflow)
        self.assertIn("backport-recipes.json", workflow)
        self.assertIn("canary-gates.json", workflow)
        self.assertIn("route_status", workflow)
        self.assertIn("canary_required", (ROOT / "scripts" / "automation" / "route-release-recipes.py").read_text())
        self.assertIn("physical_receipt_base64", workflow)
        self.assertIn("--physical-receipts", workflow)
        self.assertIn("build-receipt", workflow)
        self.assertNotIn("stage-latest-cross.sh", workflow)
        self.assertNotIn("build-latest-cross.sh", workflow)

        runner = RUNNER.read_text(encoding="utf-8")
        self.assertIn("recipe_digest=$6", runner)
        self.assertIn("routed recipe manifest digest mismatch", runner)
        self.assertIn('"$script_root/$stage_script" "$checkout"', runner)
        self.assertIn('"$script_root/$build_script" "$checkout"', runner)
        self.assertNotIn("stage-latest-cross.sh", runner)
        self.assertNotIn("build-latest-cross.sh", runner)


if __name__ == "__main__":
    unittest.main()
