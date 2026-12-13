#!/usr/bin/env python3
"""Record what one release passed on the Mac and export its physical receipt.

``run-device-checks.sh`` leaves a directory with what each check returned and
with the digests the Mac computed for its own copies of the logs. This reads
that directory and the record of the build that was checked, writes the build
and the device evidence into the release-state database stage by stage, and
exports the receipt. ``import-physical-canary-gates.py`` turns the receipt of
a recipe's canary into that recipe's gate; the monitor's physical-receipt
import takes the same file.

The record of the build is the ledger row of a batch (``--ledger``) or the
build receipt of a release-monitor run (``--build-receipt``). The monitor
completes a release only with a receipt for the binary its own run built and
for the inventory it holds, so for that the database must have imported the
monitor's current ``inventory.tsv``.

Nothing is recorded unless everything agrees: the build was made with the
recipe the registry names today, the archived binary has the recorded digest,
the Mac checked a file with that same digest, the machine is the 32-bit
Mac OS X 10.6.8 one whose host key was verified, and every check passed. One
of the checks is a request to the API that the service itself refused: a run
without it says nothing about whether the binary can be used, and is not
recorded. A database that already holds a completed run of another build of
the release is left as it is.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_REPO_ROOT = SCRIPT_DIR.parents[1]
REF_RE = re.compile(r"rust-v([0-9]+\.[0-9]+\.[0-9]+)\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
# The checks a receipt is built from. Others that ran must have passed too.
REQUIRED_CHECKS = ("smoke", "tui", "reach", "completion")
# What the device run writes for a check the release has no subcommand for.
NOT_IN_RELEASE = "not-in-this-release"
# Only these may be absent from a release; the others exist in all of them.
MAY_BE_ABSENT = ("completion",)
VIRTUAL_HARDWARE = re.compile(r"vmware|virtualbox|parallels|qemu|kvm|xen|hyper-v", re.I)
VERIFICATION_METHOD = (
    "owner's PuTTY session to the host whose key has the pinned fingerprint "
    "(checked in PuTTY's cache and on the device); digests by shasum -a 256 on the device"
)


class RecordError(ValueError):
    """The records do not describe one verified physical run."""


def load(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


STATE = load(SCRIPT_DIR.parent / "release-state.py", "physical_canary_release_state")
MONITOR = load(SCRIPT_DIR / "release_monitor_state.py", "physical_canary_monitor_state")
ROUTER = load(SCRIPT_DIR / "route-release-recipes.py", "physical_canary_recipe_router")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_tsv(path: Path) -> list[dict[str, str]]:
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream, delimiter="\t"))
    except (OSError, UnicodeError, csv.Error) as exc:
        raise RecordError(f"cannot read {path}: {exc}") from exc


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RecordError(f"cannot read {path}: {exc}") from exc


def recipe_for(ref: str, registry_path: Path, repo_root: Path, recipe_id: str) -> dict[str, Any]:
    """The registry's recipe of that name, validated against the files it pins."""
    try:
        registry = json.loads(registry_path.read_text(encoding="utf-8"))
        entries = registry["recipes"]
    except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError) as exc:
        raise RecordError(f"cannot read the recipe registry: {exc}") from exc
    for index, raw in enumerate(entries):
        if isinstance(raw, dict) and raw.get("recipe_id") == recipe_id:
            try:
                recipe = ROUTER.validate_recipe(raw, repo_root, index)
            except (ROUTER.RouteError, OSError) as exc:
                raise RecordError(f"recipe {recipe_id} is not valid here: {exc}") from exc
            if ref not in recipe["supported_refs"] and not recipe["follows_family"]:
                raise RecordError(f"recipe {recipe_id} was not written for {ref}")
            manifest = json.loads((repo_root / recipe["manifest_path"]).read_text(encoding="utf-8"))
            return {**recipe, "manifest": manifest}
    raise RecordError(
        f"the registry has no recipe {recipe_id}: the build in the ledger was made "
        "with a recipe that has since changed"
    )


def built_row(ledger: Path, ref: str) -> dict[str, str]:
    """The latest build of the release in the ledger."""
    built = [row for row in read_tsv(ledger) if row.get("ref") == ref and row.get("result") == "built"]
    if not built:
        raise RecordError(f"the ledger has no build of {ref}")
    return built[-1]


def receipt_row(path: Path, ref: str) -> dict[str, str]:
    """The build a release-monitor run recorded, in the shape of a ledger row."""
    try:
        receipt = MONITOR.validate_build_receipt(json.loads(read_text(path)), path.name)
    except (json.JSONDecodeError, MONITOR.MonitorStateError) as exc:
        raise RecordError(f"not a build receipt of the release monitor: {exc}") from exc
    if receipt["ref"] != ref:
        raise RecordError(f"the build receipt is of {receipt['ref']}, not of {ref}")
    return {
        "ref": ref,
        "result": "built",
        "commit": receipt["commit"],
        "recipe_id": receipt["recipe"]["id"],
        "recipe_digest": receipt["recipe"]["digest"],
        "binary_sha256": receipt["binary"]["sha256"],
        "binary_bytes": str(receipt["binary"]["size"]),
        "workflow_run": f"{receipt['run']['id']}/{receipt['run']['attempt']}",
    }


def read_device(directory: Path) -> dict[str, Any]:
    identity: dict[str, str] = {}
    for line in read_text(directory / "device.txt").splitlines():
        key, separator, value = line.partition("=")
        if separator:
            identity[key] = value
    results = {row["check"]: row["status"] for row in read_tsv_with_header(
        directory / "results.tsv", ("check", "status"))}
    logs = {row["check"]: row for row in read_tsv(directory / "remote-logs.tsv")}
    return {"identity": identity, "results": results, "logs": logs, "directory": directory}


def read_tsv_with_header(path: Path, header: tuple[str, ...]) -> list[dict[str, str]]:
    """results.tsv has no header line: one check and its exit status per line."""
    rows = []
    for number, line in enumerate(read_text(path).splitlines(), start=1):
        fields = line.split("\t")
        if len(fields) != len(header):
            raise RecordError(f"{path}:{number}: expected {len(header)} fields")
        rows.append(dict(zip(header, fields)))
    return rows


def require_device(device: dict[str, Any], binary_sha256: str) -> dict[str, Any]:
    identity = device["identity"]
    for key in ("machine_id", "architecture", "os_version", "os_build", "hardware_model",
                "candidate_location", "candidate_sha256", "candidate_bytes", "host_key",
                "verified_at"):
        if not identity.get(key):
            raise RecordError(f"device record lacks {key}")
    if (identity["architecture"], identity["os_version"]) != ("i386", "10.6.8"):
        raise RecordError(
            "the checks did not run on 32-bit Mac OS X 10.6.8: "
            f"{identity['architecture']} {identity['os_version']}"
        )
    if VIRTUAL_HARDWARE.search(identity["hardware_model"]):
        raise RecordError(f"not physical hardware: {identity['hardware_model']}")
    if identity.get("host_key_on_device") != "match" or identity.get("host_key_in_putty_cache") != "match":
        raise RecordError(
            "the host was not verified against the pinned key both on the device "
            "and in PuTTY's cache"
        )
    if identity["candidate_sha256"] != binary_sha256:
        raise RecordError(
            "the Mac checked another file than the recorded build: "
            f"{identity['candidate_sha256']} != {binary_sha256}"
        )
    results = device["results"]
    for check in REQUIRED_CHECKS:
        if check not in results:
            raise RecordError(f"the {check} check did not run")
    failed = sorted(
        check for check, status in results.items()
        if status != "0" and not (status == NOT_IN_RELEASE and check in MAY_BE_ABSENT)
    )
    if failed:
        raise RecordError("device checks failed: " + ", ".join(failed))
    for check, status in results.items():
        if status == NOT_IN_RELEASE:
            continue
        log = device["logs"].get(check)
        if log is None or not SHA256_RE.fullmatch(log.get("sha256", "")) or not log.get("location"):
            raise RecordError(f"no digest from the device for the log of {check}")
    return identity


def facts(device: dict[str, Any], version: str) -> dict[str, Any]:
    """What the local copies of the logs say the checks saw."""
    directory = device["directory"]
    smoke = read_text(directory / "smoke.log")
    has_completion = device["results"].get("completion") != NOT_IN_RELEASE
    completion = read_text(directory / "completion.log") if has_completion else ""
    tui = read_text(directory / "tui.log")
    reported = re.search(r"^(codex-cli \S+)\s*$", smoke, re.M)
    help_bytes = re.search(r"^help_bytes=([0-9]+)\s*$", smoke, re.M)
    completion_bytes = re.search(r"^completion_bytes=([0-9]+)\s*$", completion, re.M)
    if reported is None or version not in reported.group(1).split():
        raise RecordError(f"the smoke log does not show version {version}")
    if help_bytes is None or int(help_bytes.group(1)) <= 0 or "smoke-test-on-snow-leopard: PASS" not in smoke:
        raise RecordError("the smoke log does not show a passed help check")
    if has_completion and (
        completion_bytes is None or int(completion_bytes.group(1)) <= 0
        or "functional-probe:PASS" not in completion
    ):
        raise RecordError("the completion log does not show a passed functional probe")
    if "tui_first_screen=" not in tui or "test-tui-on-snow-leopard: PASS" not in tui:
        raise RecordError("the tui log does not show the terminal UI starting and leaving")
    reach = read_text(directory / "reach.log")
    reached = dict(
        line.split("=", 1) for line in reach.splitlines()
        if line.startswith(("key_given=", "request_seconds=", "https_answer=", "websocket_answer="))
    )
    if reached.get("https_answer") != "401" or "test-api-reach-on-snow-leopard: PASS" not in reach:
        raise RecordError(
            "the reach log does not show the service answering a request of the HTTPS client"
        )
    result: dict[str, Any] = {
        "version_output": reported.group(1),
        "help_bytes": int(help_bytes.group(1)),
        "completion_bytes": int(completion_bytes.group(1)) if has_completion else None,
        "tui": dict(
            line.split("=", 1) for line in tui.splitlines()
            if line.startswith(("tui_first_screen=", "tui_start_seconds=", "tui_device_code=",
                                "tui_exit_seconds=", "tui_exit_by="))
        ),
        "api_reach": reached,
    }
    if "login" in device["results"]:
        login = read_text(directory / "login.log")
        if "test-login-on-snow-leopard: PASS" not in login:
            raise RecordError("the login log does not show a passed sign-in check")
        result["login"] = dict(
            line.split("=", 1) for line in login.splitlines()
            if line.startswith(("login_status=", "api_key_login=", "api_key_file_mode=",
                                "browser_oauth=", "device_auth="))
        )
    result["other_checks"] = sorted(
        check for check in device["results"]
        if check not in ("smoke", "tui", "reach", "completion", "login")
    )
    return result


def remote_log(device: dict[str, Any], identity: dict[str, str], check: str) -> dict[str, Any]:
    log = device["logs"][check]
    return {
        "kind": "authenticated_remote",
        "authenticated": True,
        "path": "~/" + log["location"],
        "sha256": log["sha256"],
        "byte_count": int(log["bytes"]),
        "host": identity["machine_id"],
        "verification_method": VERIFICATION_METHOD,
        "verified_at": identity["verified_at"],
    }


def plan(args: argparse.Namespace) -> dict[str, Any]:
    """Check every record against the others and lay out what to write."""
    match = REF_RE.fullmatch(args.ref)
    if match is None:
        raise RecordError(f"not a final release: {args.ref}")
    version = match.group(1)
    repo_root = args.repo_root.resolve(strict=True)
    if args.build_receipt is not None:
        row = receipt_row(args.build_receipt, args.ref)
        record_name = "build receipt"
    else:
        row = built_row(args.ledger, args.ref)
        record_name = "ledger"
    recipe = recipe_for(args.ref, args.recipes, repo_root, row["recipe_id"])
    if row["recipe_digest"] != recipe["recipe_digest"]:
        raise RecordError(
            f"the build in the {record_name} was made with another version of {row['recipe_id']}"
        )
    for path, what in ((args.artifact, "binary"), (args.build_log, "build log")):
        if not path.is_file():
            raise RecordError(f"missing {what}: {path}")
    binary_sha256 = sha256(args.artifact)
    if binary_sha256 != row["binary_sha256"]:
        raise RecordError(
            f"{args.artifact} is not the build in the {record_name}: "
            f"{binary_sha256} != {row['binary_sha256']}"
        )
    if args.artifact.stat().st_size != int(row["binary_bytes"]):
        raise RecordError(f"{args.artifact} does not have the size in the {record_name}")
    build_log = read_text(args.build_log)
    if "verify-snow-leopard-binary: PASS" not in build_log:
        raise RecordError("the build log does not show a passed static verification")

    device = read_device(args.device_logs)
    identity = require_device(device, binary_sha256)
    seen = facts(device, version)
    manifest = recipe["manifest"]
    host = {
        "machine_id": identity["machine_id"],
        "architecture": "i386",
        "os_version": identity["os_version"],
        "os_build": identity["os_build"],
        "physical": True,
        "authenticated": True,
    }
    remote_binary = {
        "kind": "authenticated_remote",
        "authenticated": True,
        "location": "~/" + identity["candidate_location"],
        "host": identity["machine_id"],
        "sha256": binary_sha256,
        "byte_count": int(identity["candidate_bytes"]),
        "verification_method": VERIFICATION_METHOD,
        "verified_at": identity["verified_at"],
    }
    inputs = {
        "source_version": version,
        "patch_family": recipe["family_id"],
        "family_signature_sha256": recipe["family_signature_sha256"],
        "family_canary_ref": recipe["canary_ref"],
        "recipe_id": recipe["recipe_id"],
        "recipe_digest": recipe["recipe_digest"],
        "recipe_manifest_path": recipe["manifest_path"],
        "stage_script": recipe["stage_script"],
        "build_script": recipe["build_script"],
        "patched_packages": recipe["patched_packages"],
        "target": manifest["target"]["triple"],
        "minimum_macos": manifest["target"]["minimum_macos"],
        "rust_pin": manifest["target"].get("rust_pin", ""),
        "compiler_commit": manifest["target"]["compiler_commit"],
        "compiler_patch_sha256": manifest["target"]["compiler_patch_sha256"],
    }
    local_log = [str(args.build_log)]
    functional = (
        "terminal UI started in a pseudo-terminal, showed its first screen "
        f"({seen['tui'].get('tui_first_screen', '?')}) and "
        + ("left when its terminal was closed (the sign-in screen of this release "
           "ignores Ctrl-C, upstream); "
           if seen["tui"].get("tui_exit_by") == "hangup" else "left when asked; ")
        + "a request to the API with a key that is not valid was refused by the service "
        "over HTTPS (401)"
    )
    if seen["completion_bytes"] is None:
        functional += "; this release has no completion subcommand"
    else:
        functional += (
            f"; isolated bash completion generation ({seen['completion_bytes']} bytes, "
            "marker present), process exited"
        )
    stages = [
        {"stage": "preflight", "message": "release routed to its committed recipe",
         "details": {"recipe_id": recipe["recipe_id"], "recipe_digest": recipe["recipe_digest"],
                     "family_id": recipe["family_id"], "route_scope": (
                         "supported_refs" if args.ref in recipe["supported_refs"] else "follows_family")}},
        {"stage": "fetched", "message": "official release commit checked out by the builder",
         "details": {"official_origin": "https://github.com/openai/codex.git",
                     "physical_ref": args.ref, "peeled_commit": row["commit"]}},
        {"stage": "staged", "message": "staged by the recipe's stage step", "logs": local_log,
         "details": {"stage_script": recipe["stage_script"],
                     "patch_selection": manifest.get("patch_selection", {}),
                     "patched_packages": recipe["patched_packages"]}},
        {"stage": "locked_build", "message": "locked offline release build by the recipe's build step",
         "logs": local_log, "artifact_path": str(args.artifact),
         "details": {"build_status": {"success": True, "target": "i686-apple-darwin",
                                      "profile": "release", "locked": True},
                     "build_script": recipe["build_script"],
                     **({"workflow_run": row["workflow_run"]} if "workflow_run" in row
                        else {"ledger_artifact_dir": row.get("artifact_dir", "")}),
                     "binary_bytes": int(row["binary_bytes"])}},
        {"stage": "static_verified", "message": "binary passes the i386 Snow Leopard verifier",
         "logs": local_log,
         "details": {"macho_status": {"success": True, "arch": "i386", "minimum_macos": "10.6",
                                      "forbidden_unresolved_symbols": []}}},
        {"stage": "runtime_version", "message": "version check on the physical Snow Leopard Mac",
         "logs": [remote_log(device, identity, "smoke")], "artifact_evidence": remote_binary,
         "details": {"runtime_host": host,
                     "hardware_model": identity["hardware_model"],
                     "version_status": {"success": True, "exit_code": 0, "matched_ref_version": True,
                                        "output": seen["version_output"]}}},
        {"stage": "runtime_help", "message": "help check on the physical Snow Leopard Mac",
         "logs": [remote_log(device, identity, "smoke")], "artifact_evidence": remote_binary,
         "details": {"runtime_host": host,
                     "help_status": {"success": True, "exit_code": 0, "nonempty": True,
                                     "output": f"help_bytes={seen['help_bytes']}; smoke-test-on-snow-leopard: PASS"}}},
        {"stage": "functional", "message": "functional checks on the physical Snow Leopard Mac",
         "logs": [remote_log(device, identity, check)
                  for check, status in sorted(device["results"].items())
                  if check != "smoke" and status != NOT_IN_RELEASE],
         "artifact_evidence": remote_binary,
         "details": {"runtime_host": host,
                     "functional_status": {"success": True, "exit_code": 0, "probe": functional},
                     "terminal_ui": seen["tui"],
                     "api_reach": seen["api_reach"],
                     "sign_in_checks": seen.get("login", {}),
                     "other_checks_passed": seen["other_checks"]}},
        {"stage": "complete", "message": "built, statically verified and run on the physical Mac",
         "artifact_evidence": remote_binary, "details": {}},
    ]
    return {"inputs": inputs, "stages": stages, "recipe": recipe, "binary_sha256": binary_sha256,
            "identity": identity, "facts": seen}


def record(state: Any, ref: str, planned: dict[str, Any]) -> dict[str, Any]:
    current = state.get_build_inputs(ref)
    merged = dict(current["inputs"])
    merged.update(planned["inputs"])
    configured = state.set_build_inputs(
        ref, merged,
        expected_inputs_sha256=current["inputs_sha256"],
        expected_generation=current["input_generation"],
    )
    if not configured["changed"]:
        try:
            state.validate_completion(ref)
        except STATE.ReleaseStateError:
            pass  # an unfinished chain: record it again from its first stage
        else:
            recorded = state.export_physical_receipt(
                ref,
                recipe_id=planned["recipe"]["recipe_id"],
                recipe_digest=planned["recipe"]["recipe_digest"],
            )["binary"]["sha256"]
            if recorded != planned["binary_sha256"]:
                # Two builds of one release are two files. The run on record
                # is evidence for the other one and stays as it is.
                raise RecordError(
                    f"this database already holds a completed run of another build of {ref} "
                    f"({recorded}); this build is {planned['binary_sha256']}. "
                    "Record it in a database of its own (--db)"
                )
            return {"recorded": False, "inputs": configured}
    attempts = {}
    for stage in planned["stages"]:
        token = state.transition_token(ref, stage["stage"])
        result = state.record_stage(
            ref, stage["stage"], "success",
            expected_inputs_sha256=configured["inputs_sha256"],
            expected_generation=configured["input_generation"],
            expected_predecessor_attempt_id=token["predecessor_attempt_id"],
            expected_current_attempt_id=token["current_attempt_id"],
            logs=stage.get("logs"),
            artifact_path=stage.get("artifact_path"),
            artifact_evidence=stage.get("artifact_evidence"),
            message=stage["message"],
            details=stage["details"],
        )
        attempts[stage["stage"]] = result["attempt_id"]
    return {"recorded": True, "inputs": configured, "attempts": attempts}


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True, help="the release that was checked, rust-vX.Y.Z")
    built = parser.add_mutually_exclusive_group(required=True)
    built.add_argument("--ledger", type=Path, help="backport-batch.py ledger with the build")
    built.add_argument("--build-receipt", type=Path,
                       help="build receipt of the release-monitor run that made the build")
    parser.add_argument("--artifact", required=True, type=Path, help="the archived binary")
    parser.add_argument("--build-log", required=True, type=Path, help="log of that build")
    parser.add_argument("--device-logs", required=True, type=Path,
                        help="LOG_DIR of run-device-checks.sh")
    parser.add_argument("--receipt", required=True, type=Path, help="where to write the receipt")
    parser.add_argument("--db", type=Path, help="release-state database")
    parser.add_argument("--repo-root", type=Path, default=DEFAULT_REPO_ROOT)
    parser.add_argument("--recipes", type=Path)
    parser.add_argument("--check", action="store_true", help="verify the records, write nothing")
    args = parser.parse_args(argv)
    root = args.repo_root
    args.recipes = args.recipes or root / "scripts/automation/backport-recipes.json"
    args.db = args.db or root / "artifacts/release-state.sqlite3"
    try:
        planned = plan(args)
        summary = {
            "ref": args.ref,
            "recipe_id": planned["recipe"]["recipe_id"],
            "is_recipe_canary": planned["recipe"]["canary_ref"] == args.ref,
            "binary_sha256": planned["binary_sha256"],
            "machine_id": planned["identity"]["machine_id"],
            "hardware_model": planned["identity"]["hardware_model"],
            "checks": planned["facts"],
        }
        if args.check:
            print(json.dumps(summary | {"recorded": False}, indent=2, sort_keys=True))
            return 0
        if not args.db.is_file():
            raise RecordError(f"missing release-state database: {args.db}")
        with STATE.ReleaseState(args.db) as state:
            outcome = record(state, args.ref, planned)
            receipt = state.export_physical_receipt(
                args.ref,
                recipe_id=planned["recipe"]["recipe_id"],
                recipe_digest=planned["recipe"]["recipe_digest"],
            )
        write_json(args.receipt, receipt)
    except (RecordError, STATE.ReleaseStateError, OSError, KeyError, ValueError) as exc:
        print(f"record-physical-canary: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary | {
        "recorded": outcome["recorded"],
        "receipt": str(args.receipt),
        "receipt_sha256": receipt["receipt_sha256"],
    }, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
