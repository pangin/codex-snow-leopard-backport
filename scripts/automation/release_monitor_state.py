#!/usr/bin/env python3
"""Reconcile build receipts and physical Snow Leopard completion receipts."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


OID_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
REF_RE = re.compile(r"rust-v[0-9A-Za-z._+/-]+\Z")
RECIPE_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}\Z")
STATUS_VALUES = frozenset(
    {"baselined", "pending", "review_pending", "awaiting_physical", "complete"}
)
# Routes that cannot be built yet.  A release parked for review leaves the
# build queue, so one unsupported ref cannot hold back the buildable ones.
REVIEW_ROUTE_STATUSES = frozenset(
    {
        "classification_failed",
        "unknown_family",
        "missing_recipe",
        "recipe_scope_mismatch",
        "canary_required",
    }
)
BUILD_RECEIPT_TYPE = "snow_leopard_build"
PHYSICAL_RECEIPT_TYPE = "snow_leopard_physical_completion"


class MonitorStateError(ValueError):
    """A durable state file or receipt is invalid."""


def valid_ref(ref: str) -> bool:
    components = ref.split("/")
    return bool(
        REF_RE.fullmatch(ref)
        and ".." not in ref
        and "@{" not in ref
        and "//" not in ref
        and not ref.endswith(("/", "."))
        and all(
            component
            and not component.startswith(".")
            and not component.endswith(".lock")
            for component in components
        )
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_sha256(value: Any) -> str:
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise MonitorStateError(f"cannot canonicalize receipt: {exc}") from exc
    return hashlib.sha256(encoded).hexdigest()


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _require_string(mapping: dict[str, Any], field: str, context: str) -> str:
    value = mapping.get(field)
    if not isinstance(value, str) or not value or any(c in value for c in "\r\n\0"):
        raise MonitorStateError(f"{context}: {field} must be a safe non-empty string")
    return value


def _require_mapping(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise MonitorStateError(f"{context}: expected an object")
    return value


def _require_positive_int(value: Any, context: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise MonitorStateError(f"{context}: expected a positive integer")
    return value


def _require_nonnegative_int(value: Any, context: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise MonitorStateError(f"{context}: expected a non-negative integer")
    return value


def _require_sha256(value: Any, context: str) -> str:
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise MonitorStateError(f"{context}: invalid SHA-256")
    return value


def _require_time(value: Any, context: str) -> str:
    if not isinstance(value, str) or not value:
        raise MonitorStateError(f"{context}: expected a timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise MonitorStateError(f"{context}: invalid timestamp") from exc
    if parsed.tzinfo is None:
        raise MonitorStateError(f"{context}: timestamp must include a timezone")
    return value


def _validate_identity(value: dict[str, Any], context: str) -> tuple[str, str, str]:
    ref = _require_string(value, "ref", context)
    tag_object = _require_string(value, "tag_object", context)
    commit = _require_string(value, "commit", context)
    if not valid_ref(ref):
        raise MonitorStateError(f"{context}: invalid physical tag {ref!r}")
    if not OID_RE.fullmatch(tag_object) or not OID_RE.fullmatch(commit):
        raise MonitorStateError(f"{context}: invalid immutable Git identity")
    return ref, tag_object, commit


def _validate_recipe(value: Any, context: str) -> dict[str, str]:
    recipe = _require_mapping(value, context)
    recipe_id = _require_string(recipe, "id", context)
    digest = _require_sha256(recipe.get("digest"), f"{context}.digest")
    if not RECIPE_ID_RE.fullmatch(recipe_id):
        raise MonitorStateError(f"{context}: invalid recipe id")
    return {"id": recipe_id, "digest": digest}


def validate_review(value: Any, context: str) -> dict[str, str]:
    review = _require_mapping(value, context)
    if set(review) != {"route_status", "registry_sha256"}:
        raise MonitorStateError(
            f"{context}: review must contain exactly route_status and registry_sha256"
        )
    route_status = _require_string(review, "route_status", context)
    if route_status not in REVIEW_ROUTE_STATUSES:
        raise MonitorStateError(f"{context}: invalid review route status {route_status!r}")
    return {
        "route_status": route_status,
        "registry_sha256": _require_sha256(
            review.get("registry_sha256"), f"{context}.registry_sha256"
        ),
    }


def validate_build_receipt(value: Any, context: str = "build receipt") -> dict[str, Any]:
    receipt = _require_mapping(value, context)
    if (
        receipt.get("schema_version") != 1
        or receipt.get("receipt_type") != BUILD_RECEIPT_TYPE
    ):
        raise MonitorStateError(f"{context}: unsupported build receipt schema")
    ref, tag_object, commit = _validate_identity(receipt, context)
    recipe = _validate_recipe(receipt.get("recipe"), f"{context}.recipe")
    binary = _require_mapping(receipt.get("binary"), f"{context}.binary")
    binary_sha256 = _require_sha256(binary.get("sha256"), f"{context}.binary.sha256")
    binary_size = _require_positive_int(binary.get("size"), f"{context}.binary.size")
    verification = _require_mapping(
        receipt.get("build_verification"), f"{context}.build_verification"
    )
    if verification.get("static_verified") is not True:
        raise MonitorStateError(f"{context}: static verification was not successful")
    run = _require_mapping(receipt.get("run"), f"{context}.run")
    run_id = _require_string(run, "id", f"{context}.run")
    run_attempt = _require_string(run, "attempt", f"{context}.run")
    created_at = _require_time(receipt.get("created_at"), f"{context}.created_at")
    return {
        "schema_version": 1,
        "receipt_type": BUILD_RECEIPT_TYPE,
        "ref": ref,
        "tag_object": tag_object,
        "commit": commit,
        "recipe": recipe,
        "binary": {"sha256": binary_sha256, "size": binary_size},
        "build_verification": {"static_verified": True},
        "created_at": created_at,
        "run": {"id": run_id, "attempt": run_attempt},
    }


def _validate_runtime_item(
    value: Any,
    name: str,
    inputs: dict[str, Any],
    binary_sha256: str,
) -> dict[str, Any]:
    context = f"physical receipt runtime_evidence.{name}"
    item = _require_mapping(value, context)
    attempt_id = _require_positive_int(item.get("attempt_id"), f"{context}.attempt_id")
    predecessor = item.get("predecessor_attempt_id")
    if predecessor is not None:
        _require_positive_int(predecessor, f"{context}.predecessor_attempt_id")
    item_inputs_sha = _require_sha256(item.get("inputs_sha256"), f"{context}.inputs_sha256")
    item_generation = _require_nonnegative_int(
        item.get("input_generation"), f"{context}.input_generation"
    )
    item_binary = _require_sha256(item.get("binary_sha256"), f"{context}.binary_sha256")
    artifact_evidence = _require_sha256(
        item.get("artifact_evidence_sha256"), f"{context}.artifact_evidence_sha256"
    )
    details_sha = _require_sha256(item.get("details_sha256"), f"{context}.details_sha256")
    logs = item.get("logs_sha256")
    if not isinstance(logs, list) or not logs:
        raise MonitorStateError(f"{context}.logs_sha256: expected a non-empty array")
    normalized_logs = [
        _require_sha256(log, f"{context}.logs_sha256[{index}]")
        for index, log in enumerate(logs)
    ]
    recorded_at = _require_time(item.get("recorded_at"), f"{context}.recorded_at")
    if item_inputs_sha != inputs["sha256"] or item_generation != inputs["generation"]:
        raise MonitorStateError(f"{context}: stale build inputs")
    if item_binary != binary_sha256:
        raise MonitorStateError(f"{context}: binary SHA-256 mismatch")
    return {
        "attempt_id": attempt_id,
        "predecessor_attempt_id": predecessor,
        "inputs_sha256": item_inputs_sha,
        "input_generation": item_generation,
        "binary_sha256": item_binary,
        "artifact_evidence_sha256": artifact_evidence,
        "details_sha256": details_sha,
        "logs_sha256": normalized_logs,
        "recorded_at": recorded_at,
    }


def validate_physical_receipt(
    value: Any, context: str = "physical receipt"
) -> dict[str, Any]:
    receipt = _require_mapping(value, context)
    if (
        receipt.get("schema_version") != 2
        or receipt.get("receipt_type") != PHYSICAL_RECEIPT_TYPE
    ):
        raise MonitorStateError(f"{context}: unsupported physical receipt schema")
    supplied_receipt_sha = _require_sha256(
        receipt.get("receipt_sha256"), f"{context}.receipt_sha256"
    )
    unhashed_receipt = dict(receipt)
    unhashed_receipt.pop("receipt_sha256", None)
    if canonical_sha256(unhashed_receipt) != supplied_receipt_sha:
        raise MonitorStateError(f"{context}: receipt SHA-256 mismatch")

    inventory_sha = _require_sha256(
        receipt.get("inventory_sha256"), f"{context}.inventory_sha256"
    )
    ref, tag_object, commit = _validate_identity(receipt, context)
    inputs_raw = _require_mapping(receipt.get("inputs"), f"{context}.inputs")
    inputs = {
        "generation": _require_nonnegative_int(
            inputs_raw.get("generation"), f"{context}.inputs.generation"
        ),
        "sha256": _require_sha256(
            inputs_raw.get("sha256"), f"{context}.inputs.sha256"
        ),
    }
    recipe = _validate_recipe(receipt.get("recipe"), f"{context}.recipe")
    binary_raw = _require_mapping(receipt.get("binary"), f"{context}.binary")
    binary_sha = _require_sha256(binary_raw.get("sha256"), f"{context}.binary.sha256")

    physical_raw = _require_mapping(
        receipt.get("physical_verification"), f"{context}.physical_verification"
    )
    supplied_evidence_sha = _require_sha256(
        physical_raw.get("evidence_sha256"),
        f"{context}.physical_verification.evidence_sha256",
    )
    unhashed_physical = dict(physical_raw)
    unhashed_physical.pop("evidence_sha256", None)
    if canonical_sha256(unhashed_physical) != supplied_evidence_sha:
        raise MonitorStateError(f"{context}: physical evidence SHA-256 mismatch")
    host = _require_mapping(
        physical_raw.get("host"), f"{context}.physical_verification.host"
    )
    required_host_fields = {
        "machine_id",
        "os_version",
        "os_build",
        "architecture",
        "physical",
        "authenticated",
    }
    if set(host) != required_host_fields:
        raise MonitorStateError(
            f"{context}: physical host fields must be exactly "
            f"{sorted(required_host_fields)}"
        )
    _require_string(host, "machine_id", f"{context}.physical_verification.host")
    if (
        host.get("os_version") != "10.6.8"
        or host.get("os_build") != "10K549"
        or host.get("architecture") != "i386"
        or host.get("physical") is not True
        or host.get("authenticated") is not True
    ):
        raise MonitorStateError(
            f"{context}: host must be authenticated physical i386 "
            "Mac OS X 10.6.8 (10K549) hardware"
        )

    runtime_raw = _require_mapping(
        physical_raw.get("runtime_evidence"),
        f"{context}.physical_verification.runtime_evidence",
    )
    required_runtime = ("runtime_version", "runtime_help", "functional")
    if set(runtime_raw) != set(required_runtime):
        raise MonitorStateError(
            f"{context}: runtime evidence must contain version, help, and functional stages"
        )
    runtime = {
        name: _validate_runtime_item(runtime_raw[name], name, inputs, binary_sha)
        for name in required_runtime
    }
    if (
        runtime["runtime_help"]["predecessor_attempt_id"]
        != runtime["runtime_version"]["attempt_id"]
    ):
        raise MonitorStateError(f"{context}: runtime evidence chain breaks at runtime_help")
    if (
        runtime["functional"]["predecessor_attempt_id"]
        != runtime["runtime_help"]["attempt_id"]
    ):
        raise MonitorStateError(f"{context}: runtime evidence chain breaks at functional")

    completion_raw = _require_mapping(receipt.get("completion"), f"{context}.completion")
    completion = {
        "attempt_id": _require_positive_int(
            completion_raw.get("attempt_id"), f"{context}.completion.attempt_id"
        ),
        "recorded_at": _require_time(
            completion_raw.get("recorded_at"), f"{context}.completion.recorded_at"
        ),
        "validated_at": _require_time(
            completion_raw.get("validated_at"), f"{context}.completion.validated_at"
        ),
    }
    if completion["attempt_id"] <= runtime["functional"]["attempt_id"]:
        raise MonitorStateError(
            f"{context}: completion attempt must follow functional evidence"
        )

    normalized = {
        "schema_version": 2,
        "receipt_type": PHYSICAL_RECEIPT_TYPE,
        "inventory_sha256": inventory_sha,
        "ref": ref,
        "tag_object": tag_object,
        "commit": commit,
        "inputs": inputs,
        "recipe": recipe,
        "binary": {"sha256": binary_sha},
        "physical_verification": {
            "host": host,
            "runtime_evidence": runtime,
            "evidence_sha256": supplied_evidence_sha,
        },
        "completion": completion,
        "receipt_sha256": supplied_receipt_sha,
    }
    normalized_body = {k: v for k, v in normalized.items() if k != "receipt_sha256"}
    if canonical_sha256(normalized_body) != supplied_receipt_sha:
        raise MonitorStateError(f"{context}: non-canonical or unsupported receipt fields")
    return normalized


def validate_legacy_completion(value: Any, context: str) -> dict[str, Any]:
    """Read old durable state, without accepting old receipts for new work."""
    receipt = _require_mapping(value, context)
    if receipt.get("schema_version") != 1 or receipt.get("receipt_type") is not None:
        raise MonitorStateError(f"{context}: unsupported legacy completion schema")
    ref, tag_object, commit = _validate_identity(receipt, context)
    binary_sha = _require_sha256(receipt.get("binary_sha256"), f"{context}.binary_sha256")
    binary_size = _require_positive_int(receipt.get("binary_size"), f"{context}.binary_size")
    completed_at = _require_time(receipt.get("completed_at"), f"{context}.completed_at")
    run_id = _require_string(receipt, "run_id", context)
    run_attempt = _require_string(receipt, "run_attempt", context)
    return {
        "schema_version": 1,
        "ref": ref,
        "tag_object": tag_object,
        "commit": commit,
        "binary_sha256": binary_sha,
        "binary_size": binary_size,
        "completed_at": completed_at,
        "run_id": run_id,
        "run_attempt": run_attempt,
    }


def validate_state(value: Any, context: str = "release state") -> dict[str, Any]:
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise MonitorStateError(f"{context}: unsupported state schema")
    inventory_sha256 = _require_sha256(
        value.get("inventory_sha256"), f"{context}.inventory_sha256"
    )
    releases = value.get("releases")
    if not isinstance(releases, list):
        raise MonitorStateError(f"{context}: releases must be an array")

    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw in enumerate(releases):
        item_context = f"{context} release {index}"
        item = _require_mapping(raw, item_context)
        ref, tag_object, commit = _validate_identity(item, item_context)
        status = _require_string(item, "status", item_context)
        if ref in seen:
            raise MonitorStateError(f"{item_context}: duplicate physical tag {ref!r}")
        seen.add(ref)
        if status not in STATUS_VALUES:
            raise MonitorStateError(f"{item_context}: invalid status {status!r}")
        entry: dict[str, Any] = {
            "ref": ref,
            "tag_object": tag_object,
            "commit": commit,
            "status": status,
        }
        build = item.get("build")
        completion = item.get("completion")
        review = item.get("review")
        if status == "review_pending":
            if review is None or build is not None or completion is not None:
                raise MonitorStateError(
                    f"{item_context}: review_pending requires only a review record"
                )
            entry["review"] = validate_review(review, f"{item_context} review")
        elif review is not None:
            raise MonitorStateError(
                f"{item_context}: only review_pending releases may contain review data"
            )
        if build is not None:
            validated_build = validate_build_receipt(build, f"{item_context} build")
            for field in ("ref", "tag_object", "commit"):
                if validated_build[field] != entry[field]:
                    raise MonitorStateError(f"{item_context}: build {field} does not match release")
            entry["build"] = validated_build
        if status == "awaiting_physical":
            if build is None or completion is not None:
                raise MonitorStateError(
                    f"{item_context}: awaiting_physical requires only a build receipt"
                )
        elif status == "complete":
            if completion is None:
                raise MonitorStateError(f"{item_context}: complete release lacks completion")
            if isinstance(completion, dict) and completion.get("schema_version") == 2:
                validated_completion = validate_physical_receipt(
                    completion, f"{item_context} completion"
                )
                if build is None:
                    raise MonitorStateError(
                        f"{item_context}: physical completion lacks its build receipt"
                    )
                for field in ("ref", "tag_object", "commit"):
                    if validated_completion[field] != entry[field]:
                        raise MonitorStateError(
                            f"{item_context}: completion {field} does not match release"
                        )
                if validated_completion["recipe"] != entry["build"]["recipe"]:
                    raise MonitorStateError(f"{item_context}: completion recipe mismatch")
                if (
                    validated_completion["binary"]["sha256"]
                    != entry["build"]["binary"]["sha256"]
                ):
                    raise MonitorStateError(f"{item_context}: completion binary mismatch")
            else:
                validated_completion = validate_legacy_completion(
                    completion, f"{item_context} completion"
                )
                for field in ("ref", "tag_object", "commit"):
                    if validated_completion[field] != entry[field]:
                        raise MonitorStateError(
                            f"{item_context}: completion {field} does not match release"
                        )
            entry["completion"] = validated_completion
        elif completion is not None:
            raise MonitorStateError(
                f"{item_context}: only complete releases may contain completion data"
            )
        elif build is not None and status != "awaiting_physical":
            raise MonitorStateError(
                f"{item_context}: build receipt requires awaiting_physical or complete"
            )
        normalized.append(entry)
    return {
        "schema_version": 1,
        "inventory_sha256": inventory_sha256,
        "releases": normalized,
    }


def read_state(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MonitorStateError(f"cannot read release state {path}: {exc}") from exc
    return validate_state(value, str(path))


def create_build_receipt(args: argparse.Namespace) -> int:
    if not valid_ref(args.ref):
        raise MonitorStateError(f"invalid physical tag {args.ref!r}")
    if not OID_RE.fullmatch(args.tag_object) or not OID_RE.fullmatch(args.commit):
        raise MonitorStateError("invalid immutable Git identity")
    if not RECIPE_ID_RE.fullmatch(args.recipe_id):
        raise MonitorStateError("invalid recipe id")
    _require_sha256(args.recipe_digest, "recipe digest")
    if not args.binary.is_file():
        raise MonitorStateError(f"binary does not exist: {args.binary}")
    receipt = {
        "schema_version": 1,
        "receipt_type": BUILD_RECEIPT_TYPE,
        "ref": args.ref,
        "tag_object": args.tag_object,
        "commit": args.commit,
        "recipe": {"id": args.recipe_id, "digest": args.recipe_digest},
        "binary": {
            "sha256": sha256_file(args.binary),
            "size": args.binary.stat().st_size,
        },
        "build_verification": {"static_verified": True},
        "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "run": {"id": args.run_id, "attempt": args.run_attempt},
    }
    atomic_write_json(args.output, validate_build_receipt(receipt))
    return 0


def _json_paths(path: Path | None) -> Iterable[Path]:
    if path is None or not path.exists():
        return ()
    if path.is_file():
        return (path,)
    if path.is_dir():
        return tuple(sorted(path.rglob("*.json")))
    raise MonitorStateError(f"receipt path is neither a file nor a directory: {path}")


def _read_receipts(
    path: Path | None,
    validator: Any,
    label: str,
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for receipt_path in _json_paths(path):
        try:
            raw = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise MonitorStateError(f"cannot read {label} {receipt_path}: {exc}") from exc
        receipt = validator(raw, str(receipt_path))
        ref = receipt["ref"]
        if ref in result:
            raise MonitorStateError(f"duplicate {label}s for {ref!r}")
        result[ref] = receipt
    return result


def _read_review(path: Path | None) -> dict[str, dict[str, Any]]:
    """Read the routing step's list of queued releases that have no ready recipe."""
    if path is None or not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise MonitorStateError(f"cannot read review list {path}: {exc}") from exc
    document = _require_mapping(raw, "review list")
    if document.get("schema_version") != 1 or not isinstance(document.get("review"), list):
        raise MonitorStateError("review list: unsupported schema")
    registry_sha256 = _require_sha256(
        document.get("registry_sha256"), "review list.registry_sha256"
    )
    result: dict[str, dict[str, Any]] = {}
    for index, entry in enumerate(document["review"]):
        context = f"review list entry {index}"
        item = _require_mapping(entry, context)
        ref, tag_object, commit = _validate_identity(item, context)
        if ref in result:
            raise MonitorStateError(f"{context}: duplicate release {ref!r}")
        result[ref] = {
            "ref": ref,
            "tag_object": tag_object,
            "commit": commit,
            "review": validate_review(
                {
                    "route_status": item.get("route_status"),
                    "registry_sha256": registry_sha256,
                },
                context,
            ),
        }
    return result


def _match_identity(release: dict[str, Any], receipt: dict[str, Any], label: str) -> None:
    ref = release["ref"]
    for field in ("tag_object", "commit"):
        if receipt[field] != release[field]:
            raise MonitorStateError(
                f"{label} {field} mismatch for {ref!r}: "
                f"{receipt[field]} != {release[field]}"
            )


def finalize_state(args: argparse.Namespace) -> int:
    state = read_state(args.state)
    actual_inventory_sha256 = sha256_file(args.inventory)
    if state["inventory_sha256"] != actual_inventory_sha256:
        raise MonitorStateError(
            "candidate state is not bound to the supplied inventory: "
            f"{state['inventory_sha256']} != {actual_inventory_sha256}"
        )
    by_ref = {entry["ref"]: entry for entry in state["releases"]}
    build_path = args.build_receipts or args.receipts
    build_receipts = _read_receipts(
        build_path, validate_build_receipt, "build receipt"
    )
    physical_receipts = _read_receipts(
        args.physical_receipts, validate_physical_receipt, "physical receipt"
    )

    review_now: list[str] = []
    for ref, item in _read_review(args.review).items():
        if ref in build_receipts:
            raise MonitorStateError(
                f"release {ref!r} is both parked for review and built in one run"
            )
        release = by_ref.get(ref)
        if release is None:
            raise MonitorStateError(f"review references unobserved release {ref!r}")
        _match_identity(release, item, "review")
        # Parking never discards a build or a physical completion.
        if release["status"] in ("awaiting_physical", "complete"):
            continue
        release["status"] = "review_pending"
        release["review"] = item["review"]
        review_now.append(ref)

    awaiting_now: list[str] = []
    for ref, receipt in build_receipts.items():
        release = by_ref.get(ref)
        if release is None:
            raise MonitorStateError(f"build receipt references unobserved release {ref!r}")
        _match_identity(release, receipt, "build receipt")
        if release["status"] == "complete":
            existing = release.get("build")
            if existing is not None and existing != receipt:
                raise MonitorStateError(
                    f"build receipt attempts to replace completed release {ref!r}"
                )
            continue
        release["status"] = "awaiting_physical"
        release["build"] = receipt
        release.pop("completion", None)
        release.pop("review", None)
        awaiting_now.append(ref)

    completed_now: list[str] = []
    for ref, receipt in physical_receipts.items():
        release = by_ref.get(ref)
        if release is None:
            raise MonitorStateError(f"physical receipt references unobserved release {ref!r}")
        if receipt["inventory_sha256"] != state["inventory_sha256"]:
            raise MonitorStateError(
                f"physical receipt inventory mismatch for {ref!r}: "
                f"{receipt['inventory_sha256']} != {state['inventory_sha256']}"
            )
        _match_identity(release, receipt, "physical receipt")
        build = release.get("build")
        if build is None:
            raise MonitorStateError(
                f"physical receipt for {ref!r} has no matching build receipt"
            )
        if receipt["recipe"] != build["recipe"]:
            raise MonitorStateError(f"physical receipt recipe mismatch for {ref!r}")
        if receipt["binary"]["sha256"] != build["binary"]["sha256"]:
            raise MonitorStateError(f"physical receipt binary mismatch for {ref!r}")
        existing_completion = release.get("completion")
        if release["status"] == "complete":
            if existing_completion != receipt:
                raise MonitorStateError(
                    f"physical receipt attempts to replace completed release {ref!r}"
                )
            continue
        if release["status"] != "awaiting_physical":
            raise MonitorStateError(
                f"physical receipt for {ref!r} is not awaiting physical verification"
            )
        release["status"] = "complete"
        release["completion"] = receipt
        completed_now.append(ref)

    final_state = validate_state(state)
    atomic_write_json(args.output, final_state)
    counts = {
        status: sum(1 for release in final_state["releases"] if release["status"] == status)
        for status in sorted(STATUS_VALUES)
    }
    report = {
        "schema_version": 2,
        "awaiting_physical_now": sorted(awaiting_now),
        "completed_now": sorted(completed_now),
        "review_pending_now": sorted(review_now),
        "build_receipt_count": len(build_receipts),
        "physical_receipt_count": len(physical_receipts),
        "receipt_count": len(build_receipts) + len(physical_receipts),
        "status_counts": counts,
    }
    if args.report:
        atomic_write_json(args.report, report)
    print(json.dumps(report, sort_keys=True))
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    for command in ("build-receipt", "receipt"):
        receipt = subparsers.add_parser(command)
        receipt.add_argument("--ref", required=True)
        receipt.add_argument("--tag-object", required=True)
        receipt.add_argument("--commit", required=True)
        receipt.add_argument("--recipe-id", required=True)
        receipt.add_argument("--recipe-digest", required=True)
        receipt.add_argument("--binary", required=True, type=Path)
        receipt.add_argument("--run-id", required=True)
        receipt.add_argument("--run-attempt", required=True)
        receipt.add_argument("--output", required=True, type=Path)

    finalize = subparsers.add_parser("finalize")
    finalize.add_argument("--state", required=True, type=Path)
    finalize.add_argument("--inventory", required=True, type=Path)
    finalize.add_argument("--build-receipts", type=Path)
    finalize.add_argument(
        "--receipts", type=Path, help="deprecated alias for --build-receipts"
    )
    finalize.add_argument("--physical-receipts", type=Path)
    finalize.add_argument(
        "--review", type=Path, help="routing step's list of releases without a ready recipe"
    )
    finalize.add_argument("--output", required=True, type=Path)
    finalize.add_argument("--report", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        if args.command in ("build-receipt", "receipt"):
            return create_build_receipt(args)
        if args.build_receipts is not None and args.receipts is not None:
            raise MonitorStateError(
                "use only one of --build-receipts and deprecated --receipts"
            )
        return finalize_state(args)
    except MonitorStateError as exc:
        print(f"release monitor state failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
