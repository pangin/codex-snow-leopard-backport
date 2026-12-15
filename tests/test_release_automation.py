from __future__ import annotations

import csv
import hashlib
import json
import subprocess
import sys
import uuid
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "compare-release-inventories.py"
STATE_SCRIPT = ROOT / "scripts" / "automation" / "release_monitor_state.py"
RUNNER = ROOT / "scripts" / "automation" / "run-backport-release.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "codex-new-release.yml"
MATERIALIZE = ROOT / "scripts" / "automation" / "materialize-release-inventory.sh"
TEST_RECIPE_ID = "test-family-recipe"
TEST_RECIPE_DIGEST = "f" * 64
REGISTRY_A = "a" * 64
REGISTRY_B = "b" * 64


class ReleaseAutomationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = ROOT / "tests" / f".release-automation-{uuid.uuid4().hex}"
        self.root.mkdir(parents=True)
        self.sequence = 0

    def tearDown(self) -> None:
        for path in sorted(self.root.rglob("*"), reverse=True):
            if path.is_file():
                path.unlink()
            elif path.is_dir():
                path.rmdir()
        self.root.rmdir()

    def inventory(self, name: str, rows: list[tuple[str, str, str]]) -> Path:
        path = self.root / name
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(
                ("ref", "tag_object", "commit", "tag_date", "has_cargo_workspace")
            )
            for ref, tag_object, commit in rows:
                writer.writerow(
                    (ref, tag_object, commit, "2026-01-01T00:00:00Z", "true")
                )
        return path

    def run_compare(
        self,
        current: Path,
        previous: Path | None = None,
        previous_release_state: Path | None = None,
        *extra: str,
    ) -> tuple[
        subprocess.CompletedProcess[str], dict[str, object] | None, Path, Path
    ]:
        self.sequence += 1
        output_dir = self.root / f"compare-{self.sequence}"
        report = output_dir / "report.json"
        observed_state = output_dir / "inventory.tsv"
        release_state = output_dir / "release-status.json"
        command = [
            sys.executable,
            str(SCRIPT),
            "--current",
            str(current),
            "--report",
            str(report),
            "--state-out",
            str(observed_state),
            "--release-state-out",
            str(release_state),
        ]
        if previous:
            command.extend(("--previous", str(previous)))
        if previous_release_state:
            command.extend(("--previous-release-state", str(previous_release_state)))
        command.extend(extra)
        process = subprocess.run(command, text=True, capture_output=True, check=False)
        parsed = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else None
        return process, parsed, observed_state, release_state

    def finalize(
        self,
        inventory: Path,
        candidate: Path,
        receipt_refs: list[str],
        review: dict[str, str] | None = None,
        registry: str = REGISTRY_A,
    ) -> tuple[subprocess.CompletedProcess[str], Path, dict[str, object] | None]:
        self.sequence += 1
        output_dir = self.root / f"finalize-{self.sequence}"
        receipts = output_dir / "receipts"
        receipts.mkdir(parents=True)
        candidate_value = json.loads(candidate.read_text(encoding="utf-8"))
        by_ref = {row["ref"]: row for row in candidate_value["releases"]}
        review_args: list[str] = []
        if review is not None:
            review_path = output_dir / "review.json"
            review_path.write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "registry_sha256": registry,
                        "review": [
                            {
                                "ref": ref,
                                "tag_object": by_ref[ref]["tag_object"],
                                "commit": by_ref[ref]["commit"],
                                "route_status": route_status,
                            }
                            for ref, route_status in review.items()
                        ],
                    }
                ),
                encoding="utf-8",
            )
            review_args = ["--review", str(review_path)]
        for index, ref in enumerate(receipt_refs):
            binary = output_dir / f"binary-{index}"
            binary.write_bytes(f"verified binary for {ref}".encode())
            row = by_ref[ref]
            completed = subprocess.run(
                [
                    sys.executable,
                    str(STATE_SCRIPT),
                    "receipt",
                    "--ref",
                    ref,
                    "--tag-object",
                    row["tag_object"],
                    "--commit",
                    row["commit"],
                    "--recipe-id",
                    TEST_RECIPE_ID,
                    "--recipe-digest",
                    TEST_RECIPE_DIGEST,
                    "--binary",
                    str(binary),
                    "--run-id",
                    "1234",
                    "--run-attempt",
                    "1",
                    "--output",
                    str(receipts / f"receipt-{index}.json"),
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)

        final_state = output_dir / "release-status.json"
        report = output_dir / "report.json"
        process = subprocess.run(
            [
                sys.executable,
                str(STATE_SCRIPT),
                "finalize",
                "--state",
                str(candidate),
                "--inventory",
                str(inventory),
                "--receipts",
                str(receipts),
                *review_args,
                "--output",
                str(final_state),
                "--report",
                str(report),
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        parsed = json.loads(report.read_text(encoding="utf-8")) if report.is_file() else None
        return process, final_state, parsed

    @staticmethod
    def status_map(path: Path) -> dict[str, str]:
        value = json.loads(path.read_text(encoding="utf-8"))
        return {row["ref"]: row["status"] for row in value["releases"]}

    def test_bootstrap_baselines_history_without_false_builds(self) -> None:
        current = self.inventory(
            "current.tsv",
            [
                ("rust-v.0.0.2504291921", "c" * 40, "d" * 40),
                ("rust-v0.1.0", "a" * 40, "b" * 40),
            ],
        )
        process, report, observed, release_state = self.run_compare(current)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIsNotNone(report)
        self.assertTrue(report["bootstrap"])
        self.assertEqual(report["new_refs"], [])
        self.assertEqual(report["build_refs"], [])
        self.assertEqual(observed.read_bytes(), current.read_bytes())
        self.assertEqual(
            set(self.status_map(release_state).values()), {"baselined"}
        )

    def test_report_all_bootstrap_is_bounded_instead_of_fanning_out(self) -> None:
        rows = [
            (f"rust-v0.{index}.0", f"{index:040x}", f"{index + 1000:040x}")
            for index in range(1, 101)
        ]
        current = self.inventory("current.tsv", rows)
        process, report, _, release_state = self.run_compare(
            current,
            None,
            None,
            "--bootstrap-policy",
            "report-all",
            "--max-build-refs",
            "7",
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(len(report["new_refs"]), 100)
        self.assertEqual(len(report["pending_refs"]), 100)
        self.assertEqual(len(report["build_matrix"]["include"]), 7)
        self.assertEqual(len(report["deferred_refs"]), 93)
        self.assertEqual(set(self.status_map(release_state).values()), {"pending"})

    def test_failed_and_deferred_releases_are_retried_after_observation_advances(self) -> None:
        baseline_inventory = self.inventory(
            "baseline.tsv", [("rust-v0.1.0", "1" * 40, "a" * 40)]
        )
        process, _, observed, baseline_state = self.run_compare(baseline_inventory)
        self.assertEqual(process.returncode, 0, process.stderr)
        process, durable_baseline, _ = self.finalize(
            observed, baseline_state, receipt_refs=[]
        )
        self.assertEqual(process.returncode, 0, process.stderr)

        current = self.inventory(
            "current.tsv",
            [
                ("rust-v0.1.0", "1" * 40, "a" * 40),
                ("rust-v0.2.0", "2" * 40, "b" * 40),
                ("rust-v0.3.0", "3" * 40, "c" * 40),
                ("rust-v0.4.0", "4" * 40, "d" * 40),
            ],
        )
        process, first, observed_current, candidate = self.run_compare(
            current,
            observed,
            durable_baseline,
            "--max-build-refs",
            "2",
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(first["build_refs"], ["rust-v0.2.0", "rust-v0.3.0"])
        self.assertEqual(first["deferred_refs"], ["rust-v0.4.0"])

        # Simulate one successful build awaiting physical verification, one failed
        # job, and one release deferred by the cap.
        process, durable_current, final_report = self.finalize(
            observed_current, candidate, receipt_refs=["rust-v0.2.0"]
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(final_report["awaiting_physical_now"], ["rust-v0.2.0"])
        self.assertEqual(final_report["completed_now"], [])
        self.assertEqual(
            self.status_map(durable_current),
            {
                "rust-v0.1.0": "baselined",
                "rust-v0.2.0": "awaiting_physical",
                "rust-v0.3.0": "pending",
                "rust-v0.4.0": "pending",
            },
        )

        # The observed inventory is now identical, so new_refs is empty.  Durable
        # pending state must still schedule both the failed and deferred releases.
        process, second, _, _ = self.run_compare(
            current,
            observed_current,
            durable_current,
            "--max-build-refs",
            "2",
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(second["new_refs"], [])
        self.assertEqual(second["build_refs"], ["rust-v0.3.0", "rust-v0.4.0"])

    def test_manual_target_stays_exact_and_failed_baseline_becomes_retryable(self) -> None:
        current = self.inventory(
            "current.tsv",
            [
                ("rust-v0.1.0", "1" * 40, "a" * 40),
                ("rust-v0.2.0", "2" * 40, "b" * 40),
                ("rust-v0.3.0", "3" * 40, "c" * 40),
            ],
        )
        process, _, observed, baseline = self.run_compare(current)
        self.assertEqual(process.returncode, 0, process.stderr)
        process, report, _, candidate = self.run_compare(
            current,
            observed,
            baseline,
            "--requested-ref",
            "rust-v0.2.0",
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(report["build_refs"], ["rust-v0.2.0"])
        self.assertEqual(
            [row["ref"] for row in report["build_matrix"]["include"]],
            ["rust-v0.2.0"],
        )
        self.assertEqual(self.status_map(candidate)["rust-v0.2.0"], "pending")

        # With no success receipt, the next automatic run retries that exact ref.
        process, durable, _ = self.finalize(current, candidate, receipt_refs=[])
        self.assertEqual(process.returncode, 0, process.stderr)
        process, retry, _, _ = self.run_compare(current, current, durable)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(retry["build_refs"], ["rust-v0.2.0"])

    def parked_fixture(self) -> tuple[Path, Path, Path]:
        """One baselined ref, then two new ones: 0.2.0 unroutable, 0.3.0 built."""
        baseline_inventory = self.inventory(
            "baseline.tsv", [("rust-v0.1.0", "1" * 40, "a" * 40)]
        )
        process, _, observed, baseline_state = self.run_compare(baseline_inventory)
        self.assertEqual(process.returncode, 0, process.stderr)
        current = self.inventory(
            "current.tsv",
            [
                ("rust-v0.1.0", "1" * 40, "a" * 40),
                ("rust-v0.2.0", "2" * 40, "b" * 40),
                ("rust-v0.3.0", "3" * 40, "c" * 40),
            ],
        )
        process, queued, observed_current, candidate = self.run_compare(
            current, observed, baseline_state, "--recipe-registry-sha256", REGISTRY_A
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(queued["build_refs"], ["rust-v0.2.0", "rust-v0.3.0"])
        process, durable, report = self.finalize(
            observed_current,
            candidate,
            receipt_refs=["rust-v0.3.0"],
            review={"rust-v0.2.0": "missing_recipe"},
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(report["review_pending_now"], ["rust-v0.2.0"])
        self.assertEqual(report["awaiting_physical_now"], ["rust-v0.3.0"])
        return current, observed_current, durable

    def test_unroutable_release_is_parked_while_the_buildable_one_proceeds(self) -> None:
        current, observed, durable = self.parked_fixture()
        self.assertEqual(
            self.status_map(durable),
            {
                "rust-v0.1.0": "baselined",
                "rust-v0.2.0": "review_pending",
                "rust-v0.3.0": "awaiting_physical",
            },
        )
        parked = json.loads(durable.read_text(encoding="utf-8"))["releases"][1]
        self.assertEqual(
            parked["review"],
            {"route_status": "missing_recipe", "registry_sha256": REGISTRY_A},
        )

        # Under the same registry the parked release stays out of the queue.
        process, same, _, _ = self.run_compare(
            current, observed, durable, "--recipe-registry-sha256", REGISTRY_A
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(same["build_refs"], [])
        self.assertEqual(same["review_refs"], ["rust-v0.2.0"])

    def test_parked_release_is_queued_again_by_a_new_registry_or_a_manual_target(self) -> None:
        current, observed, durable = self.parked_fixture()
        process, changed, _, candidate = self.run_compare(
            current, observed, durable, "--recipe-registry-sha256", REGISTRY_B
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(changed["build_refs"], ["rust-v0.2.0"])
        self.assertEqual(changed["review_refs"], [])
        requeued = json.loads(candidate.read_text(encoding="utf-8"))["releases"][1]
        self.assertEqual(requeued["status"], "pending")
        self.assertNotIn("review", requeued)

        process, manual, _, _ = self.run_compare(
            current,
            observed,
            durable,
            "--recipe-registry-sha256",
            REGISTRY_A,
            "--requested-ref",
            "rust-v0.2.0",
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(manual["build_refs"], ["rust-v0.2.0"])

    def test_review_never_discards_a_build_and_rejects_malformed_entries(self) -> None:
        current, observed, durable = self.parked_fixture()
        process, _, observed_again, candidate = self.run_compare(
            current, observed, durable, "--recipe-registry-sha256", REGISTRY_A
        )
        self.assertEqual(process.returncode, 0, process.stderr)

        # A stale review entry for an already built release changes nothing.
        process, kept, report = self.finalize(
            observed_again,
            candidate,
            receipt_refs=[],
            review={"rust-v0.3.0": "missing_recipe"},
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(report["review_pending_now"], [])
        self.assertEqual(self.status_map(kept)["rust-v0.3.0"], "awaiting_physical")

        for review, receipts, message in (
            ({"rust-v0.2.0": "ready"}, [], "invalid review route status"),
            ({"rust-v0.2.0": "missing_recipe"}, ["rust-v0.2.0"], "both parked for review and built"),
        ):
            with self.subTest(message=message):
                process, output, _ = self.finalize(
                    observed_again, candidate, receipt_refs=receipts, review=review
                )
                self.assertEqual(process.returncode, 2)
                self.assertIn(message, process.stderr)
                self.assertFalse(output.exists())

    def test_stable_queue_policy_records_prereleases_without_building_them(self) -> None:
        first = self.inventory("first.tsv", [("rust-v0.171.0", "1" * 40, "2" * 40)])
        process, _, observed, state = self.run_compare(first)
        self.assertEqual(process.returncode, 0, process.stderr)
        second = self.inventory(
            "second.tsv",
            [
                ("rust-v0.171.0", "1" * 40, "2" * 40),
                ("rust-v0.172.0-alpha.3", "3" * 40, "4" * 40),
                ("rust-v0.172.0", "5" * 40, "6" * 40),
                ("rust-vv0.172.1", "7" * 40, "8" * 40),
            ],
        )
        process, report, observed_next, state_next = self.run_compare(
            second, observed, state, "--queue-policy", "stable"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        assert report is not None
        self.assertEqual(report["build_refs"], ["rust-v0.172.0"])
        self.assertCountEqual(
            report["unqueued_refs"], ["rust-v0.172.0-alpha.3", "rust-vv0.172.1"]
        )
        self.assertEqual(
            self.status_map(state_next),
            {
                "rust-v0.171.0": "baselined",
                "rust-v0.172.0-alpha.3": "baselined",
                "rust-v0.172.0": "pending",
                "rust-vv0.172.1": "baselined",
            },
        )

        # A prerelease is still built when it is asked for by name.
        process, report, _, _ = self.run_compare(
            second,
            observed_next,
            state_next,
            "--queue-policy",
            "stable",
            "--requested-ref",
            "rust-v0.172.0-alpha.3",
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        assert report is not None
        self.assertEqual(report["build_refs"], ["rust-v0.172.0-alpha.3"])

        # Without the policy every newly observed tag is queued, as before.
        process, report, _, _ = self.run_compare(second, observed, state)
        self.assertEqual(process.returncode, 0, process.stderr)
        assert report is not None
        self.assertCountEqual(
            report["build_refs"],
            ["rust-v0.172.0-alpha.3", "rust-v0.172.0", "rust-vv0.172.1"],
        )
        self.assertEqual(report["unqueued_refs"], [])

    def test_released_and_not_yet_upstream_releases_are_not_built(self) -> None:
        first = self.inventory("first.tsv", [("rust-v0.170.0", "1" * 40, "2" * 40)])
        process, _, observed, state = self.run_compare(first)
        self.assertEqual(process.returncode, 0, process.stderr)
        second = self.inventory(
            "second.tsv",
            [
                ("rust-v0.170.0", "1" * 40, "2" * 40),
                ("rust-v0.171.0", "3" * 40, "4" * 40),
                ("rust-v0.172.0", "5" * 40, "6" * 40),
                ("rust-v0.172.1", "7" * 40, "8" * 40),
            ],
        )
        released = self.root / "released.txt"
        released.write_text("rust-v0.171.0\n", encoding="utf-8")
        upstream = self.root / "upstream.txt"
        upstream.write_text("rust-v0.171.0\nrust-v0.172.0\n", encoding="utf-8")
        skip_args = ("--released-refs", str(released), "--upstream-release-refs", str(upstream))
        process, report, observed_next, state_next = self.run_compare(
            second, observed, state, *skip_args
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        assert report is not None
        self.assertEqual(report["build_refs"], ["rust-v0.172.0"])
        self.assertEqual(report["already_released_refs"], ["rust-v0.171.0"])
        self.assertEqual(report["awaiting_upstream_refs"], ["rust-v0.172.1"])
        self.assertEqual(report["deferred_refs"], [])
        # Both stay pending, so a later run looks at them again.
        self.assertEqual(self.status_map(state_next)["rust-v0.172.1"], "pending")

        # Once upstream publishes it, it is built.
        upstream.write_text("rust-v0.171.0\nrust-v0.172.0\nrust-v0.172.1\n", encoding="utf-8")
        process, report, _, _ = self.run_compare(second, observed_next, state_next, *skip_args)
        self.assertEqual(process.returncode, 0, process.stderr)
        assert report is not None
        self.assertEqual(report["build_refs"], ["rust-v0.172.0", "rust-v0.172.1"])

        # A release named as the target is built even if it was published.
        process, report, _, _ = self.run_compare(
            second, observed_next, state_next, *skip_args, "--requested-ref", "rust-v0.171.0"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        assert report is not None
        self.assertEqual(report["build_refs"], ["rust-v0.171.0"])

        bad = self.root / "bad.txt"
        bad.write_text("not a ref\n", encoding="utf-8")
        process, _, _, _ = self.run_compare(
            second, observed_next, state_next, "--released-refs", str(bad)
        )
        self.assertEqual(process.returncode, 2)

    def test_tag_object_rewrite_is_rejected_even_when_commit_is_unchanged(self) -> None:
        previous = self.inventory(
            "previous.tsv", [("rust-v0.1.0", "a" * 40, "c" * 40)]
        )
        process, _, _, previous_state = self.run_compare(previous)
        self.assertEqual(process.returncode, 0, process.stderr)
        current = self.inventory(
            "current.tsv", [("rust-v0.1.0", "b" * 40, "c" * 40)]
        )
        process, report, observed, state = self.run_compare(
            current, previous, previous_state
        )
        self.assertEqual(process.returncode, 3)
        self.assertFalse(report["accepted"])
        self.assertEqual(report["identity_conflicts"][0]["changed_fields"], ["tag_object"])
        self.assertEqual(observed.read_bytes(), previous.read_bytes())
        self.assertEqual(state.read_bytes(), previous_state.read_bytes())

    def test_dry_run_preserves_both_previous_state_files(self) -> None:
        previous = self.inventory(
            "previous.tsv", [("rust-v0.1.0", "a" * 40, "b" * 40)]
        )
        process, _, _, previous_state = self.run_compare(previous)
        self.assertEqual(process.returncode, 0, process.stderr)
        current = self.inventory(
            "current.tsv",
            [
                ("rust-v0.1.0", "a" * 40, "b" * 40),
                ("rust-v0.2.0", "c" * 40, "d" * 40),
            ],
        )
        process, report, observed, state = self.run_compare(
            current, previous, previous_state, "--dry-run"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertTrue(report["dry_run"])
        self.assertEqual(observed.read_bytes(), previous.read_bytes())
        self.assertEqual(state.read_bytes(), previous_state.read_bytes())

    def test_tampered_or_wrong_identity_receipt_cannot_complete_a_release(self) -> None:
        current = self.inventory(
            "current.tsv", [("rust-v0.1.0", "a" * 40, "b" * 40)]
        )
        process, _, observed, candidate = self.run_compare(
            current, None, None, "--bootstrap-policy", "report-all"
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        receipt_dir = self.root / "bad-receipts"
        receipt_dir.mkdir()
        bad = {
            "schema_version": 1,
            "receipt_type": "snow_leopard_build",
            "ref": "rust-v0.1.0",
            "tag_object": "c" * 40,
            "commit": "b" * 40,
            "recipe": {"id": TEST_RECIPE_ID, "digest": TEST_RECIPE_DIGEST},
            "binary": {
                "sha256": hashlib.sha256(b"binary").hexdigest(),
                "size": 6,
            },
            "build_verification": {"static_verified": True},
            "created_at": "2026-01-01T00:00:00Z",
            "run": {"id": "1", "attempt": "1"},
        }
        (receipt_dir / "bad.json").write_text(json.dumps(bad), encoding="utf-8")
        output = self.root / "must-not-exist.json"
        process = subprocess.run(
            [
                sys.executable,
                str(STATE_SCRIPT),
                "finalize",
                "--state",
                str(candidate),
                "--inventory",
                str(observed),
                "--receipts",
                str(receipt_dir),
                "--output",
                str(output),
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 2)
        self.assertIn("tag_object mismatch", process.stderr)
        self.assertFalse(output.exists())

    def test_release_state_is_cryptographically_bound_to_observed_inventory(self) -> None:
        previous = self.inventory(
            "previous.tsv", [("rust-v0.1.0", "a" * 40, "b" * 40)]
        )
        process, _, _, previous_state = self.run_compare(previous)
        self.assertEqual(process.returncode, 0, process.stderr)
        previous.write_text(previous.read_text() + "\n", encoding="utf-8")
        process, report, _, _ = self.run_compare(
            previous, previous, previous_state
        )
        self.assertEqual(process.returncode, 2)
        self.assertIsNone(report)
        self.assertIn("state is bound to inventory", process.stderr)

    def test_runner_verifies_tag_object_and_peeled_commit(self) -> None:
        runner = RUNNER.read_text(encoding="utf-8")
        self.assertIn("expected_tag_object=$2", runner)
        self.assertIn('rev-parse --verify "refs/tags/$release_ref"', runner)
        self.assertIn("local tag object mismatch", runner)
        self.assertIn("fetched tag object mismatch", runner)
        self.assertIn('rev-parse --verify "refs/tags/$release_ref^{}"', runner)

    def test_workflow_persists_pending_state_and_reconciles_failed_runs(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("schedule:", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("pull_request", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("actions: read", workflow)
        self.assertIn("persist-credentials: false", workflow)
        self.assertIn("runs-on: [self-hosted", workflow)
        self.assertIn("vars.CODEX_SL_RUNNER_LABEL", workflow)
        self.assertIn("github.event.repository.default_branch", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("status=completed", workflow)
        self.assertNotIn("status=success", workflow)
        self.assertIn("release-status.json", workflow)
        self.assertIn("codex-release-monitor-candidate-", workflow)
        self.assertIn("codex-release-receipt-", workflow)
        self.assertIn("release_monitor_state.py finalize", workflow)
        self.assertIn("fail-fast: false", workflow)
        self.assertIn("max-parallel: 1", workflow)
        self.assertIn("matrix.tag_object", workflow)
        self.assertIn("steps.backport.outputs.artifact_dir", workflow)
        self.assertNotIn("steps.backport.outputs.code_mode_host", workflow)
        self.assertIn("always() &&", workflow)
        # An unroutable release is parked instead of failing the whole batch.
        self.assertNotIn("failed closed", workflow)
        self.assertIn("_automation/routes/review.json", workflow)
        self.assertIn('--review "${reviews[0]}"', workflow)
        self.assertIn("--recipe-registry-sha256", workflow)
        self.assertIn("needs.detect.outputs.ready_count != '0'", workflow)
        self.assertLess(
            workflow.index("Upload build log and verified binaries"),
            workflow.index("Create identity-bound success receipt"),
        )
        self.assertIn(
            "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
            workflow,
        )
        self.assertIn(
            "actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",
            workflow,
        )

        materialize = MATERIALIZE.read_text(encoding="utf-8")
        self.assertIn("https://github.com/openai/codex.git", materialize)
        self.assertIn("--no-tags", materialize)
        self.assertNotRegex(materialize, r"(?m)^\s*git\b.*\bcheckout\b")


if __name__ == "__main__":
    unittest.main()
