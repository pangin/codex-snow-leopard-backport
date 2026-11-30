#!/usr/bin/env python3
"""Bind classified release rows to the resumable state database as preflight."""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys
from typing import Any, Mapping


ROOT = Path(__file__).resolve().parents[1]
RELEASE_STATE_PATH = ROOT / "scripts" / "release-state.py"
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
OID_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")


class PreflightImportError(RuntimeError):
    pass


def _load_release_state() -> Any:
    spec = importlib.util.spec_from_file_location(
        "codex_snow_leopard_release_state", RELEASE_STATE_PATH
    )
    if spec is None or spec.loader is None:
        raise PreflightImportError("cannot load release-state.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


RELEASE_STATE = _load_release_state()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise PreflightImportError(f"cannot hash {path}: {exc}") from exc
    return digest.hexdigest()


def _read_tsv(path: Path, required: set[str]) -> list[dict[str, str]]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            if reader.fieldnames is None:
                raise PreflightImportError(f"{path} has no header")
            missing = sorted(required.difference(reader.fieldnames))
            if missing:
                raise PreflightImportError(
                    f"{path} is missing columns: {', '.join(missing)}"
                )
            rows = [dict(row) for row in reader]
    except OSError as exc:
        raise PreflightImportError(f"cannot read {path}: {exc}") from exc
    if not rows:
        raise PreflightImportError(f"{path} has no rows")
    return rows


def load_inputs(
    classification_path: Path,
    families_path: Path,
    hydration_path: Path,
    compiler_commit: str,
    compiler_patch_path: Path,
) -> tuple[list[dict[str, str]], dict[str, dict[str, str]], dict[str, str]]:
    compiler_commit = compiler_commit.lower()
    if not OID_RE.fullmatch(compiler_commit):
        raise PreflightImportError("compiler commit must be a Git object ID")
    classifications = _read_tsv(
        classification_path,
        {
            "ref",
            "tag_object",
            "peeled_commit",
            "workspace_version",
            "classification_status",
            "family_signature_sha256",
        },
    )
    families = _read_tsv(
        families_path,
        {
            "family_id",
            "family_signature_sha256",
            "representative_ref",
        },
    )
    by_signature: dict[str, dict[str, str]] = {}
    for family in families:
        signature = family["family_signature_sha256"].lower()
        if not SHA256_RE.fullmatch(signature) or signature in by_signature:
            raise PreflightImportError("invalid or duplicate family signature")
        by_signature[signature] = family

    try:
        hydration = json.loads(hydration_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PreflightImportError(f"cannot read hydration report: {exc}") from exc
    if hydration.get("status") != "complete" or hydration.get("missing_blob_count") != 0:
        raise PreflightImportError("hydration report is not complete")
    hydration_inventory = hydration.get("inventory")
    if not isinstance(hydration_inventory, Mapping):
        raise PreflightImportError("hydration report has no inventory identity")

    seen_refs: set[str] = set()
    for row in classifications:
        ref = row["ref"]
        if not ref or ref in seen_refs:
            raise PreflightImportError(f"duplicate or empty classified ref: {ref!r}")
        seen_refs.add(ref)
        if row["classification_status"] != "ok":
            raise PreflightImportError(f"{ref}: classification is not ok")
        signature = row["family_signature_sha256"].lower()
        if signature not in by_signature:
            raise PreflightImportError(f"{ref}: family signature has no family row")

    evidence = {
        "classification_sha256": _sha256(classification_path),
        "families_sha256": _sha256(families_path),
        "hydration_sha256": _sha256(hydration_path),
        "inventory_sha256": str(hydration_inventory.get("sha256", "")),
        "compiler_commit": compiler_commit,
        "compiler_patch_sha256": _sha256(compiler_patch_path),
    }
    if not SHA256_RE.fullmatch(evidence["inventory_sha256"]):
        raise PreflightImportError("hydration inventory SHA-256 is invalid")
    return classifications, by_signature, evidence


def import_preflight(
    *,
    database: Path,
    classifications: list[dict[str, str]],
    families: Mapping[str, dict[str, str]],
    evidence: Mapping[str, str],
    inventory: str | None = None,
) -> dict[str, Any]:
    configured = 0
    recorded = 0
    already_current = 0
    with RELEASE_STATE.ReleaseState(database) as state:
        target_selector = inventory or evidence["inventory_sha256"]
        target_rows = state.list_refs(inventory=target_selector)
        target_inventory_sha256 = target_rows[0]["inventory_sha256"]
        if target_inventory_sha256 != evidence["inventory_sha256"]:
            raise PreflightImportError(
                "target state inventory differs from hydration evidence"
            )
        listed = {row["ref"]: row for row in target_rows}
        if set(listed) != {row["ref"] for row in classifications}:
            raise PreflightImportError(
                "target state inventory and classification ref sets differ"
            )
        for row in classifications:
            ref = row["ref"]
            physical = state.get_ref(ref, inventory=target_inventory_sha256)
            if physical["inventory_sha256"] != evidence["inventory_sha256"]:
                raise PreflightImportError(
                    "target state inventory differs from hydration evidence"
                )
            if (
                physical["tag_object"] != row["tag_object"].lower()
                or physical["commit"] != row["peeled_commit"].lower()
            ):
                raise PreflightImportError(f"{ref}: classified identity mismatch")
            signature = row["family_signature_sha256"].lower()
            family = families[signature]
            current_inputs = state.get_build_inputs(
                ref, inventory=target_inventory_sha256
            )
            # Own only stable build-affecting fields.  Start from the current
            # document so recipe/patch/script/archive identities, custom keys,
            # and legacy provenance fields survive an inventory refresh.  File
            # hashes for global reports and the changing canary representative
            # belong in preflight evidence, not the build identity.
            inputs = dict(current_inputs["inputs"])
            inputs.update(
                {
                    "source_version": row["workspace_version"],
                    "patch_family": family["family_id"],
                    "compiler_commit": evidence["compiler_commit"],
                    "compiler_patch_sha256": evidence["compiler_patch_sha256"],
                    "family_signature_sha256": signature,
                    "target": "i686-apple-darwin",
                    "minimum_macos": "10.6",
                }
            )
            current = listed[ref]
            changed = state.set_build_inputs(
                ref,
                inputs,
                expected_inputs_sha256=current_inputs["inputs_sha256"],
                expected_generation=current_inputs["input_generation"],
                inventory=target_inventory_sha256,
            )
            configured += int(changed["changed"])
            if not changed["changed"] and current["next_stage"] != "preflight":
                already_current += 1
                continue
            token = state.transition_token(
                ref, "preflight", inventory=target_inventory_sha256
            )
            state.record_stage(
                ref,
                "preflight",
                "success",
                expected_inputs_sha256=token["inputs_sha256"],
                expected_generation=token["input_generation"],
                expected_predecessor_attempt_id=token["predecessor_attempt_id"],
                expected_current_attempt_id=token["current_attempt_id"],
                inventory=target_inventory_sha256,
                message="immutable source/dependency classification passed",
                details={
                    **evidence,
                    "classification_status": "ok",
                    "family_id": family["family_id"],
                    "family_signature_sha256": signature,
                    "family_canary_ref": family["representative_ref"],
                },
            )
            recorded += 1
        activation = state.activate_inventory_after_preflight(
            target_inventory_sha256
        )
    return {
        "already_current": already_current,
        "activated": activation["activated"],
        "configured": configured,
        "inventory_sha256": target_inventory_sha256,
        "preflight_recorded": recorded,
        "previous_inventory_sha256": activation["previous_inventory_sha256"],
        "row_count": len(classifications),
    }


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument(
        "--inventory",
        help=(
            "target an already imported inventory SHA/prefix; it is activated "
            "only after every ref has current successful preflight"
        ),
    )
    parser.add_argument("--classification", required=True, type=Path)
    parser.add_argument("--families", required=True, type=Path)
    parser.add_argument("--hydration-report", required=True, type=Path)
    parser.add_argument("--compiler-commit", required=True)
    parser.add_argument("--compiler-patch", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        classifications, families, evidence = load_inputs(
            args.classification,
            args.families,
            args.hydration_report,
            args.compiler_commit,
            args.compiler_patch,
        )
        result = import_preflight(
            database=args.db,
            classifications=classifications,
            families=families,
            evidence=evidence,
            inventory=args.inventory,
        )
    except (PreflightImportError, RELEASE_STATE.ReleaseStateError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return 0
if __name__ == "__main__":
    raise SystemExit(main())
