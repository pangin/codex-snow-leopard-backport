"""A device run becomes release-state records, a receipt and a recipe gate."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "record-physical-canary.py"
IMPORTER = ROOT / "scripts" / "automation" / "import-physical-canary-gates.py"
ROWS = ROOT / "scripts" / "automation" / "physical-rows.py"
MONITOR = ROOT / "scripts" / "automation" / "release_monitor_state.py"
STATE_SCRIPT = ROOT / "scripts" / "release-state.py"

REF = "rust-v0.172.0"
TAG_OBJECT = "a" * 40
COMMIT = "b" * 40
FAMILY = "slf-18-3b4ffc69e815"
SIGNATURE = "3b4ffc69e815" + "0" * 52
MACHINE = "00000000-0000-1000-8000-0016CB91E972"
HOST_KEY = "SHA256:" + "k" * 43
LEDGER_HEADER = (
    "finished_utc", "ref", "commit", "family_id", "recipe_id", "recipe_digest", "route_status",
    "result", "stage", "verification", "binary_sha256", "binary_bytes", "artifact_dir",
    "seconds", "detail",
)


def load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release_state = load(STATE_SCRIPT, "record_canary_test_release_state")
importer = load(IMPORTER, "record_canary_test_gate_importer")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class RecordPhysicalCanary(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.repo = self.base / "kit"
        inputs = {}
        for raw in ("scripts/stage.sh", "scripts/build.sh", "patches/one.patch"):
            path = self.repo / raw
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"contents of {raw}\n", encoding="utf-8", newline="\n")
            inputs[raw] = digest(path)
        self.recipe_id = "latest-slf18-rust1.99.1-0badc0de"
        manifest = {
            "schema": "codex-snow-leopard-recipe-v1",
            "recipe_id": self.recipe_id,
            "family_id": FAMILY,
            "family_signature_sha256": SIGNATURE,
            "canary": {"ref": REF, "tag_object": TAG_OBJECT, "commit": COMMIT},
            "target": {"triple": "i686-apple-darwin", "minimum_macos": "10.6",
                       "rust_pin": "1.99.1", "compiler_commit": "c" * 40,
                       "compiler_patch_sha256": "d" * 64},
            "patch_selection": {"mio_waker_patch": "mio-wake-twice-snow-leopard.patch"},
            "scripts": [{"path": raw, "sha256": inputs[raw]}
                        for raw in ("scripts/build.sh", "scripts/stage.sh")],
            "patches": [{"path": "patches/one.patch", "sha256": inputs["patches/one.patch"]}],
            "patched_packages": ["mio@1.2.4"],
        }
        manifest_path = self.repo / "scripts/recipes" / self.recipe_id / "recipe.json"
        manifest_path.parent.mkdir(parents=True)
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
        self.recipe_digest = digest(manifest_path)
        automation = self.repo / "scripts/automation"
        automation.mkdir(parents=True)
        self.registry = automation / "backport-recipes.json"
        self.registry.write_text(json.dumps({"schema_version": 1, "recipes": [{
            "recipe_id": self.recipe_id, "family_id": FAMILY,
            "family_signature_sha256": SIGNATURE, "recipe_kind": "latest",
            "manifest_path": f"scripts/recipes/{self.recipe_id}/recipe.json",
            "recipe_digest": self.recipe_digest,
            "stage_script": "scripts/stage.sh", "build_script": "scripts/build.sh",
            "patched_packages": ["mio@1.2.4"], "canary_ref": REF,
            "supported_refs": ["rust-v0.171.0", REF], "follows_family": True,
        }]}, indent=2) + "\n", encoding="utf-8", newline="\n")
        self.gates = automation / "canary-gates.json"
        self.gates.write_text('{"schema_version": 1, "gates": []}\n', encoding="utf-8")

        self.db = self.base / "state.sqlite3"
        inventory = self.base / "inventory.tsv"
        inventory.write_text(
            "ref\ttag_object\tcommit\ttag_date\thas_cargo_workspace\n"
            f"{REF}\t{TAG_OBJECT}\t{COMMIT}\t2026-11-24T00:00:00Z\ttrue\n",
            encoding="utf-8",
        )
        with release_state.ReleaseState(self.db) as state:
            state.import_inventory(inventory)

        self.binary = self.base / "artifacts" / "codex"
        self.binary.parent.mkdir()
        self.binary.write_bytes(b"the binary that ran on the Mac")
        self.build_log = self.base / "build.log"
        self.build_log.write_text("...\nverify-snow-leopard-binary: PASS\n", encoding="utf-8")
        self.ledger = self.base / "ledger.tsv"
        self.write_ledger(self.recipe_digest, digest(self.binary))
        self.device = self.base / "device"
        self.device.mkdir()
        self.write_device()
        self.receipt = self.base / "receipts" / "physical.json"

    def write_ledger(self, recipe_digest: str, binary_sha256: str) -> None:
        row = ("2026-12-01T09:00:00Z", REF, COMMIT, FAMILY, self.recipe_id, recipe_digest,
               "canary_required", "built", "archive", "static", binary_sha256,
               str(self.binary.stat().st_size), "/work/artifacts/rust-v0.172.0-x", "3900", "")
        self.ledger.write_text(
            "\t".join(LEDGER_HEADER) + "\n" + "\t".join(row) + "\n", encoding="utf-8", newline="\n"
        )

    def write_device(self, *, identity: dict[str, str] | None = None,
                     results: dict[str, int] | None = None) -> None:
        values = {
            "machine_id": MACHINE, "architecture": "i386", "os_version": "10.6.8",
            "os_build": "10K549", "hardware_model": "MacBookPro1,1",
            "candidate_location": "codex-candidates/0.172.0-abc/codex",
            "candidate_sha256": digest(self.binary),
            "candidate_bytes": str(self.binary.stat().st_size),
            "host_key": HOST_KEY, "host_key_on_device": "match",
            "host_key_in_putty_cache": "match", "verified_at": "2026-12-01T09:30:00Z",
        }
        values.update(identity or {})
        (self.device / "device.txt").write_text(
            "".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8"
        )
        results = results or {"probe-compat-runtime-probe": 0, "smoke": 0, "tui": 0, "login": 0,
                              "reach": 0, "completion": 0}
        (self.device / "results.tsv").write_text(
            "".join(f"{check}\t{status}\n" for check, status in results.items()), encoding="utf-8"
        )
        logs = {
            "probe-compat-runtime-probe": "compat-runtime-probe: PASS\n",
            "smoke": "codex-cli 0.172.0\nhelp_bytes=6135\nsmoke-test-on-snow-leopard: PASS\n",
            "tui": ("tui_first_screen=sign-in\ntui_start_seconds=2\ntui_device_code=shown\n"
                    "tui_exit_seconds=0\n"
                    "tui_output_bytes=45873\ntest-tui-on-snow-leopard: PASS\n"),
            "login": ("version=0.172.0\nlogin_status=not-logged-in\napi_key_login=stored\n"
                      "api_key_file_mode=600\nbrowser_oauth=callback_waiting\n"
                      "device_auth=polling\ntest-login-on-snow-leopard: PASS\n"),
            "reach": ("version=0.172.0\nkey_given=stdin\nrequest_seconds=40\nrequest_ended=exited\n"
                      "https_answer=401\nwebsocket_answer=401\ntransport_error_lines=0\n"
                      "test-api-reach-on-snow-leopard: PASS\n"),
            "completion": ("completion_shell=bash\ncompletion_seconds=4\ncompletion_bytes=245321\n"
                           "completion_marker=present\nfunctional-probe:PASS\n"),
        }
        lines = ["check\tsha256\tbytes\tlocation\n"]
        for check in results:
            (self.device / f"{check}.log").write_text(logs[check], encoding="utf-8", newline="\n")
            lines.append(
                f"{check}\t{hashlib.sha256(logs[check].encode()).hexdigest()}\t{len(logs[check])}\t"
                f"codex-candidates/0.172.0-abc/logs/{check}.log\n"
            )
        (self.device / "remote-logs.tsv").write_text("".join(lines), encoding="utf-8")

    def run_tool(self, *extra: str, build_receipt: Path | None = None) -> subprocess.CompletedProcess[str]:
        built = ["--build-receipt", str(build_receipt)] if build_receipt else ["--ledger", str(self.ledger)]
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--ref", REF, *built,
             "--artifact", str(self.binary), "--build-log", str(self.build_log),
             "--device-logs", str(self.device), "--receipt", str(self.receipt),
             "--db", str(self.db), "--repo-root", str(self.repo), *extra],
            capture_output=True, text=True, check=False,
        )

    def run_monitor(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(MONITOR), *arguments], capture_output=True, text=True, check=False,
        )

    def monitor_build_receipt(self, **changed: str) -> Path:
        """What the release monitor's builder writes for the binary it built."""
        values = {"ref": REF, "tag-object": TAG_OBJECT, "commit": COMMIT,
                  "recipe-id": self.recipe_id, "recipe-digest": self.recipe_digest}
        values.update(changed)
        output = self.base / "monitor" / "build-receipts" / "build.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        arguments = [item for key, value in values.items() for item in (f"--{key}", value)]
        result = self.run_monitor(
            "build-receipt", *arguments, "--binary", str(self.binary),
            "--run-id", "46625865015", "--run-attempt", "1", "--output", str(output),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return output

    def stages(self) -> dict[str, dict[str, object]]:
        with release_state.ReleaseState(self.db) as state:
            return {attempt["stage"]: attempt for attempt in state.history(REF)
                    if attempt["status"] == "success"}

    def test_a_passed_run_is_recorded_and_unlocks_the_recipe(self) -> None:
        result = self.run_tool()
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertTrue(summary["recorded"])
        self.assertTrue(summary["is_recipe_canary"])
        self.assertEqual(summary["checks"]["login"]["device_auth"], "polling")

        receipt = json.loads(self.receipt.read_text(encoding="utf-8"))
        self.assertEqual(receipt["ref"], REF)
        self.assertEqual(receipt["binary"]["sha256"], digest(self.binary))
        self.assertEqual(receipt["recipe"], {"id": self.recipe_id, "digest": self.recipe_digest})
        host = receipt["physical_verification"]["host"]
        self.assertEqual((host["machine_id"], host["os_version"], host["architecture"]),
                         (MACHINE, "10.6.8", "i386"))

        stages = self.stages()
        self.assertEqual(stages["locked_build"]["artifact_evidence"]["kind"], "local")
        self.assertEqual(stages["runtime_version"]["artifact_evidence"]["kind"], "authenticated_remote")
        self.assertEqual(stages["runtime_version"]["details"]["version_status"]["output"],
                         "codex-cli 0.172.0")
        # Every check that ran is cited: the smoke log for version and help,
        # the others for the functional stage.
        self.assertEqual(
            sorted(log["path"].rsplit("/", 1)[-1] for log in stages["functional"]["logs"]),
            ["completion.log", "login.log", "probe-compat-runtime-probe.log", "reach.log", "tui.log"],
        )
        self.assertEqual(stages["functional"]["details"]["api_reach"]["https_answer"], "401")
        self.assertEqual(stages["functional"]["details"]["terminal_ui"]["tui_first_screen"], "sign-in")

        imported = importer.import_gates(
            repo_root=self.repo, registry_path=self.registry, gates_path=self.gates,
            receipt_paths=[self.receipt], output_path=self.gates,
        )
        self.assertEqual(imported["imported_gate_count"], 1)
        gate = json.loads(self.gates.read_text(encoding="utf-8"))["gates"][0]
        self.assertEqual((gate["recipe_id"], gate["canary_ref"], gate["status"]),
                         (self.recipe_id, REF, "ready"))
        self.assertEqual(gate["binary_sha256"], digest(self.binary))

        # Recording the same run again adds nothing, and its receipt is the same gate.
        again = self.run_tool()
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertFalse(json.loads(again.stdout)["recorded"])
        replay = importer.import_gates(
            repo_root=self.repo, registry_path=self.registry, gates_path=self.gates,
            receipt_paths=[self.receipt], output_path=self.gates,
        )
        self.assertEqual((replay["imported_gate_count"], replay["total_gate_count"]), (0, 1))

    def test_a_run_of_the_monitors_own_build_completes_the_release_in_the_monitor(self) -> None:
        build_receipt = self.monitor_build_receipt()
        result = self.run_tool(build_receipt=build_receipt)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["recorded"])
        self.assertEqual(self.stages()["locked_build"]["details"]["workflow_run"], "46625865015/1")

        # The monitor holds the same inventory and has seen nothing but the tag.
        inventory = self.base / "inventory.tsv"
        monitor = self.base / "monitor"
        state = monitor / "state.json"
        state.write_text(json.dumps({
            "schema_version": 1,
            "inventory_sha256": digest(inventory),
            "releases": [{"ref": REF, "tag_object": TAG_OBJECT, "commit": COMMIT,
                          "status": "pending"}],
        }), encoding="utf-8")
        built = monitor / "built.json"
        first = self.run_monitor(
            "finalize", "--state", str(state), "--inventory", str(inventory),
            "--build-receipts", str(build_receipt.parent), "--output", str(built),
        )
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(json.loads(first.stdout)["awaiting_physical_now"], [REF])

        # The receipt of the device run is what completes it there.
        final = monitor / "final.json"
        second = self.run_monitor(
            "finalize", "--state", str(built), "--inventory", str(inventory),
            "--physical-receipts", str(self.receipt.parent), "--output", str(final),
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout)["completed_now"], [REF])
        release = json.loads(final.read_text(encoding="utf-8"))["releases"][0]
        self.assertEqual(release["status"], "complete")
        self.assertEqual(release["completion"]["binary"]["sha256"], digest(self.binary))

    def test_a_build_receipt_of_another_release_or_recipe_version_is_refused(self) -> None:
        cases = {
            "the build receipt is of rust-v0.171.0": {"ref": "rust-v0.171.0"},
            "made with another version of": {"recipe-digest": "f" * 64},
        }
        for message, changed in cases.items():
            with self.subTest(message=message):
                result = self.run_tool(build_receipt=self.monitor_build_receipt(**changed))
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(message, result.stderr)
                self.assertFalse(self.receipt.exists())
        not_a_receipt = self.base / "monitor" / "other.json"
        not_a_receipt.write_text("{}", encoding="utf-8")
        result = self.run_tool(build_receipt=not_a_receipt)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("not a build receipt of the release monitor", result.stderr)

    def test_a_second_build_of_a_release_is_not_recorded_over_a_completed_run(self) -> None:
        first = self.run_tool()
        self.assertEqual(first.returncode, 0, first.stderr)
        first_receipt = self.receipt.read_bytes()
        first_binary = digest(self.binary)

        # The same release built again, as a batch and the monitor's builder
        # each do: another file in another place.
        self.binary = self.base / "artifacts-of-the-builder" / "codex"
        self.binary.parent.mkdir()
        self.binary.write_bytes(b"the same release, built a second time")
        self.write_ledger(self.recipe_digest, digest(self.binary))
        self.write_device()
        second = self.run_tool()
        self.assertEqual(second.returncode, 1, second.stdout)
        self.assertIn("already holds a completed run of another build", second.stderr)
        self.assertIn(first_binary, second.stderr)
        self.assertEqual(self.receipt.read_bytes(), first_receipt)
        with release_state.ReleaseState(self.db) as state:
            state.validate_completion(REF)
            kept = state.export_physical_receipt(
                REF, recipe_id=self.recipe_id, recipe_digest=self.recipe_digest)
        self.assertEqual(kept["binary"]["sha256"], first_binary)

    def test_the_physical_table_says_what_the_recorded_run_consisted_of(self) -> None:
        self.assertEqual(self.run_tool().returncode, 0)
        table = self.base / "physical.tsv"
        # Rows from before the API check are not carried over: neither one
        # written by hand nor one of an earlier binary of the same release.
        table.write_text("ref\tbinary_sha256\tnote\n"
                         f"rust-v0.11.0\t{'9' * 64}\tchecked by hand in 2026-09\n"
                         f"{REF}\t{'8' * 64}\tan earlier binary\n", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(ROWS), "--receipts", str(self.receipt.parent),
             "--db", str(self.db), "--table", str(table)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = table.read_text(encoding="utf-8").splitlines()
        self.assertEqual(rows[0], "ref\tbinary_sha256\tnote")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1].split("\t")[:2], [REF, digest(self.binary)])
        note = rows[1].split("\t")[2]
        self.assertEqual(
            note,
            "version; help; terminal UI (sign-in menu, device-code screen); completion; "
            "sign-in checks: status, API key, browser callback wait, device authorisation polling; "
            "API request answered over HTTPS and WebSocket; "
            "on the Mac, " + note[-10:],
        )
        self.assertRegex(note[-10:], r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

    def test_check_verifies_the_records_and_writes_nothing(self) -> None:
        result = self.run_tool("--check")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(json.loads(result.stdout)["recorded"])
        self.assertFalse(self.receipt.exists())
        self.assertEqual(sorted(self.stages()), ["inventoried"])

    def test_nothing_is_recorded_unless_the_records_agree(self) -> None:
        good = digest(self.binary)
        cases = {
            "the Mac checked another file": lambda: self.write_device(
                identity={"candidate_sha256": "e" * 64}),
            "device checks failed: completion": lambda: self.write_device(
                results={"smoke": 0, "tui": 0, "login": 0, "reach": 0, "completion": 1}),
            "the completion check did not run": lambda: self.write_device(
                results={"smoke": 0, "tui": 0, "reach": 0}),
            # A release whose terminal UI was never started is not complete.
            "the tui check did not run": lambda: self.write_device(
                results={"smoke": 0, "login": 0, "reach": 0, "completion": 0}),
            # Nor is one that was never seen to reach the service.
            "the reach check did not run": lambda: self.write_device(
                results={"smoke": 0, "tui": 0, "login": 0, "completion": 0}),
            "device checks failed: reach": lambda: self.write_device(
                results={"smoke": 0, "tui": 0, "login": 0, "reach": 1, "completion": 0}),
            "did not run on 32-bit Mac OS X 10.6.8": lambda: self.write_device(
                identity={"os_version": "10.7.5"}),
            "not physical hardware": lambda: self.write_device(
                identity={"hardware_model": "VMware7,1"}),
            "the host was not verified against the pinned key": lambda: self.write_device(
                identity={"host_key_in_putty_cache": "unchecked"}),
            "made with another version of": lambda: self.write_ledger("f" * 64, good),
            "is not the build in the ledger": lambda: self.write_ledger(self.recipe_digest, "1" * 64),
            "does not show a passed static verification": lambda: self.build_log.write_text(
                "verify-snow-leopard-binary: FAIL\n", encoding="utf-8"),
        }
        for message, spoil in cases.items():
            with self.subTest(message=message):
                self.write_ledger(self.recipe_digest, good)
                self.write_device()
                self.build_log.write_text("verify-snow-leopard-binary: PASS\n", encoding="utf-8")
                spoil()
                result = self.run_tool()
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(message, result.stderr)
                self.assertFalse(self.receipt.exists())
                self.assertEqual(sorted(self.stages()), ["inventoried"])

    def test_a_log_that_does_not_show_the_pass_is_not_taken_on_trust(self) -> None:
        cases = {
            "completion": ("completion bash did not exit within 120 seconds; it had written 245321 bytes\n",
                           "does not show a passed functional probe"),
            "tui": ("the terminal UI ended while it was starting\n",
                    "does not show the terminal UI starting and leaving"),
            # Answered on the WebSocket only: the HTTPS client never got through.
            "reach": ("https_answer=none\nwebsocket_answer=401\ntest-api-reach-on-snow-leopard: PASS\n",
                      "does not show the service answering a request of the HTTPS client"),
        }
        for check, (log, message) in cases.items():
            with self.subTest(check=check):
                self.write_device()
                (self.device / f"{check}.log").write_text(log, encoding="utf-8")
                result = self.run_tool()
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)


if __name__ == "__main__":
    unittest.main()
