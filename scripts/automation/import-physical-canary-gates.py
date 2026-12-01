#!/usr/bin/env python3
"""Import verified physical Snow Leopard canary receipts into recipe gates.

The input is the schema-v2 ``snow_leopard_physical_completion`` receipt emitted
by ``scripts/release-state.py``.  A receipt only unlocks the exact immutable
recipe whose manifest names that receipt's ref as its canary.  Existing gates
are immutable: replaying the same receipt is a no-op, while any attempt to
replace a gate with different evidence is rejected.
"""

from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Iterable


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_REPO_ROOT = SCRIPT_DIR.parents[1]
SCHEMA_VERSION = 1
PHYSICAL_RECEIPT_SCHEMA_VERSION = 2
PHYSICAL_RECEIPT_TYPE = "snow_leopard_physical_completion"
REQUIRED_RUNTIME_STAGES = ("runtime_version", "runtime_help", "functional")
OID_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
REF_RE = re.compile(r"rust-v[0-9A-Za-z._+/-]+\Z")
RECIPE_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}\Z")
GATE_FIELDS = frozenset(
    {
        "recipe_id",
        "family_id",
        "family_signature_sha256",
        "recipe_digest",
        "canary_ref",
        "tag_object",
        "commit",
        "status",
        "binary_sha256",
        "runtime_evidence_sha256",
        "runtime_host",
        "gate_digest",
    }
)


class GateImportError(ValueError):
    """A receipt, recipe registry, or existing gate is not trustworthy."""


def _load_router() -> Any:
    path = SCRIPT_DIR / "route-release-recipes.py"
    spec = importlib.util.spec_from_file_location("physical_gate_recipe_router", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load recipe router from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ROUTER = _load_router()


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise GateImportError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _read_json(path: Path, context: str) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
        return json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except (OSError, UnicodeError, json.JSONDecodeError, GateImportError) as exc:
        raise GateImportError(f"cannot read {context} {path}: {exc}") from exc


def _canonical_sha256(value: Any, *, ascii_only: bool) -> str:
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=ascii_only,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise GateImportError(f"cannot canonicalize JSON evidence: {exc}") from exc
    return hashlib.sha256(encoded).hexdigest()


def receipt_sha256(value: Any) -> str:
    """Use the exact canonicalization used by ``scripts/release-state.py``."""

    return _canonical_sha256(value, ascii_only=False)


def gate_sha256(value: Any) -> str:
    """Use the exact canonicalization required by the recipe router."""

    return _canonical_sha256(value, ascii_only=True)


def _require_exact_fields(
    value: dict[str, Any], expected: set[str] | frozenset[str], context: str
) -> None:
    actual = set(value)
    if actual != set(expected):
        missing = sorted(set(expected) - actual)
        extra = sorted(actual - set(expected))
        raise GateImportError(
            f"{context}: unsupported fields (missing={missing}, extra={extra})"
        )


def _require_mapping(value: Any, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise GateImportError(f"{context}: expected an object")
    return value


def _require_safe_string(value: Any, context: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or any(character in value for character in "\r\n\0")
    ):
        raise GateImportError(f"{context}: expected a safe non-empty string")
    return value


def _require_positive_int(value: Any, context: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise GateImportError(f"{context}: expected a positive integer")
    return value


def _require_nonnegative_int(value: Any, context: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise GateImportError(f"{context}: expected a non-negative integer")
    return value


def _require_sha256(value: Any, context: str) -> str:
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise GateImportError(f"{context}: invalid SHA-256")
    return value


def _require_timestamp(value: Any, context: str) -> tuple[str, datetime]:
    text = _require_safe_string(value, context)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise GateImportError(f"{context}: invalid timestamp") from exc
    if parsed.tzinfo is None:
        raise GateImportError(f"{context}: timestamp must include a timezone")
    return text, parsed


def _valid_ref(value: str) -> bool:
    components = value.split("/")
    return bool(
        REF_RE.fullmatch(value)
        and ".." not in value
        and "@{" not in value
        and "//" not in value
        and not value.endswith(("/", "."))
        and all(
            component
            and not component.startswith(".")
            and not component.endswith(".lock")
            for component in components
        )
    )


def _validate_runtime_item(
    value: Any,
    stage: str,
    inputs: dict[str, Any],
    binary_sha256: str,
) -> tuple[dict[str, Any], datetime]:
    context = f"physical receipt runtime_evidence.{stage}"
    item = _require_mapping(value, context)
    _require_exact_fields(
        item,
        {
            "attempt_id",
            "predecessor_attempt_id",
            "inputs_sha256",
            "input_generation",
            "binary_sha256",
            "artifact_evidence_sha256",
            "details_sha256",
            "logs_sha256",
            "recorded_at",
        },
        context,
    )
    attempt_id = _require_positive_int(item["attempt_id"], f"{context}.attempt_id")
    predecessor = _require_positive_int(
        item["predecessor_attempt_id"], f"{context}.predecessor_attempt_id"
    )
    if predecessor >= attempt_id:
        raise GateImportError(f"{context}: predecessor must precede attempt")
    item_inputs_sha = _require_sha256(
        item["inputs_sha256"], f"{context}.inputs_sha256"
    )
    item_generation = _require_nonnegative_int(
        item["input_generation"], f"{context}.input_generation"
    )
    item_binary_sha = _require_sha256(
        item["binary_sha256"], f"{context}.binary_sha256"
    )
    artifact_sha = _require_sha256(
        item["artifact_evidence_sha256"],
        f"{context}.artifact_evidence_sha256",
    )
    details_sha = _require_sha256(
        item["details_sha256"], f"{context}.details_sha256"
    )
    logs = item["logs_sha256"]
    if not isinstance(logs, list) or not logs:
        raise GateImportError(f"{context}.logs_sha256: expected a non-empty array")
    normalized_logs = [
        _require_sha256(log, f"{context}.logs_sha256[{index}]")
        for index, log in enumerate(logs)
    ]
    recorded_at, parsed_time = _require_timestamp(
        item["recorded_at"], f"{context}.recorded_at"
    )
    if (
        item_inputs_sha != inputs["sha256"]
        or item_generation != inputs["generation"]
    ):
        raise GateImportError(f"{context}: stale build inputs")
    if item_binary_sha != binary_sha256:
        raise GateImportError(f"{context}: binary SHA-256 mismatch")
    return (
        {
            "attempt_id": attempt_id,
            "predecessor_attempt_id": predecessor,
            "inputs_sha256": item_inputs_sha,
            "input_generation": item_generation,
            "binary_sha256": item_binary_sha,
            "artifact_evidence_sha256": artifact_sha,
            "details_sha256": details_sha,
            "logs_sha256": normalized_logs,
            "recorded_at": recorded_at,
        },
        parsed_time,
    )


def validate_physical_receipt(
    value: Any, context: str = "physical receipt"
) -> dict[str, Any]:
    receipt = _require_mapping(value, context)
    _require_exact_fields(
        receipt,
        {
            "schema_version",
            "receipt_type",
            "inventory_sha256",
            "ref",
            "tag_object",
            "commit",
            "inputs",
            "recipe",
            "binary",
            "physical_verification",
            "completion",
            "receipt_sha256",
        },
        context,
    )
    if (
        receipt["schema_version"] != PHYSICAL_RECEIPT_SCHEMA_VERSION
        or receipt["receipt_type"] != PHYSICAL_RECEIPT_TYPE
    ):
        raise GateImportError(f"{context}: unsupported physical receipt schema")

    supplied_receipt_sha = _require_sha256(
        receipt["receipt_sha256"], f"{context}.receipt_sha256"
    )
    unhashed_receipt = dict(receipt)
    unhashed_receipt.pop("receipt_sha256")
    if receipt_sha256(unhashed_receipt) != supplied_receipt_sha:
        raise GateImportError(f"{context}: receipt SHA-256 mismatch")

    inventory_sha = _require_sha256(
        receipt["inventory_sha256"], f"{context}.inventory_sha256"
    )
    ref = _require_safe_string(receipt["ref"], f"{context}.ref")
    tag_object = _require_safe_string(
        receipt["tag_object"], f"{context}.tag_object"
    )
    commit = _require_safe_string(receipt["commit"], f"{context}.commit")
    if not _valid_ref(ref):
        raise GateImportError(f"{context}: invalid physical tag {ref!r}")
    if not OID_RE.fullmatch(tag_object) or not OID_RE.fullmatch(commit):
        raise GateImportError(f"{context}: invalid immutable Git identity")

    inputs_raw = _require_mapping(receipt["inputs"], f"{context}.inputs")
    _require_exact_fields(inputs_raw, {"generation", "sha256"}, f"{context}.inputs")
    inputs = {
        "generation": _require_nonnegative_int(
            inputs_raw["generation"], f"{context}.inputs.generation"
        ),
        "sha256": _require_sha256(
            inputs_raw["sha256"], f"{context}.inputs.sha256"
        ),
    }

    recipe_raw = _require_mapping(receipt["recipe"], f"{context}.recipe")
    _require_exact_fields(recipe_raw, {"id", "digest"}, f"{context}.recipe")
    recipe_id = _require_safe_string(recipe_raw["id"], f"{context}.recipe.id")
    if not RECIPE_ID_RE.fullmatch(recipe_id):
        raise GateImportError(f"{context}.recipe.id: invalid recipe id")
    recipe = {
        "id": recipe_id,
        "digest": _require_sha256(
            recipe_raw["digest"], f"{context}.recipe.digest"
        ),
    }

    binary_raw = _require_mapping(receipt["binary"], f"{context}.binary")
    _require_exact_fields(binary_raw, {"sha256"}, f"{context}.binary")
    binary_sha = _require_sha256(
        binary_raw["sha256"], f"{context}.binary.sha256"
    )

    physical_raw = _require_mapping(
        receipt["physical_verification"], f"{context}.physical_verification"
    )
    _require_exact_fields(
        physical_raw,
        {"host", "runtime_evidence", "evidence_sha256"},
        f"{context}.physical_verification",
    )
    supplied_evidence_sha = _require_sha256(
        physical_raw["evidence_sha256"],
        f"{context}.physical_verification.evidence_sha256",
    )
    unhashed_physical = dict(physical_raw)
    unhashed_physical.pop("evidence_sha256")
    if receipt_sha256(unhashed_physical) != supplied_evidence_sha:
        raise GateImportError(f"{context}: physical evidence SHA-256 mismatch")

    host_raw = _require_mapping(
        physical_raw["host"], f"{context}.physical_verification.host"
    )
    _require_exact_fields(
        host_raw,
        {
            "machine_id",
            "os_version",
            "os_build",
            "architecture",
            "physical",
            "authenticated",
        },
        f"{context}.physical_verification.host",
    )
    machine_id = _require_safe_string(
        host_raw["machine_id"], f"{context}.physical_verification.host.machine_id"
    )
    if (
        host_raw["os_version"] != "10.6.8"
        or host_raw["os_build"] != "10K549"
        or host_raw["architecture"] != "i386"
        or host_raw["physical"] is not True
        or host_raw["authenticated"] is not True
    ):
        raise GateImportError(
            f"{context}: canary must run on authenticated physical i386 "
            "Mac OS X 10.6.8 (10K549) hardware"
        )
    host = {
        "machine_id": machine_id,
        "os_version": "10.6.8",
        "os_build": "10K549",
        "architecture": "i386",
        "physical": True,
        "authenticated": True,
    }

    runtime_raw = _require_mapping(
        physical_raw["runtime_evidence"],
        f"{context}.physical_verification.runtime_evidence",
    )
    if set(runtime_raw) != set(REQUIRED_RUNTIME_STAGES):
        raise GateImportError(
            f"{context}: runtime evidence must contain version, help, and "
            "functional stages"
        )
    runtime: dict[str, dict[str, Any]] = {}
    runtime_times: dict[str, datetime] = {}
    for stage in REQUIRED_RUNTIME_STAGES:
        runtime[stage], runtime_times[stage] = _validate_runtime_item(
            runtime_raw[stage], stage, inputs, binary_sha
        )
    if (
        runtime["runtime_help"]["predecessor_attempt_id"]
        != runtime["runtime_version"]["attempt_id"]
    ):
        raise GateImportError(f"{context}: runtime chain breaks at runtime_help")
    if (
        runtime["functional"]["predecessor_attempt_id"]
        != runtime["runtime_help"]["attempt_id"]
    ):
        raise GateImportError(f"{context}: runtime chain breaks at functional")
    runtime_attempts = [runtime[stage]["attempt_id"] for stage in REQUIRED_RUNTIME_STAGES]
    if runtime_attempts != sorted(runtime_attempts) or len(set(runtime_attempts)) != 3:
        raise GateImportError(f"{context}: runtime attempt IDs are not monotonic")
    runtime_order = [runtime_times[stage] for stage in REQUIRED_RUNTIME_STAGES]
    if runtime_order != sorted(runtime_order):
        raise GateImportError(f"{context}: runtime timestamps are not monotonic")

    completion_raw = _require_mapping(receipt["completion"], f"{context}.completion")
    _require_exact_fields(
        completion_raw,
        {"attempt_id", "recorded_at", "validated_at"},
        f"{context}.completion",
    )
    completion_attempt = _require_positive_int(
        completion_raw["attempt_id"], f"{context}.completion.attempt_id"
    )
    recorded_at, recorded_time = _require_timestamp(
        completion_raw["recorded_at"], f"{context}.completion.recorded_at"
    )
    validated_at, validated_time = _require_timestamp(
        completion_raw["validated_at"], f"{context}.completion.validated_at"
    )
    if completion_attempt <= runtime["functional"]["attempt_id"]:
        raise GateImportError(
            f"{context}: complete attempt must follow functional evidence"
        )
    if recorded_time < runtime_times["functional"] or validated_time < recorded_time:
        raise GateImportError(f"{context}: completion timestamps are not monotonic")

    return {
        "schema_version": PHYSICAL_RECEIPT_SCHEMA_VERSION,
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
        "completion": {
            "attempt_id": completion_attempt,
            "recorded_at": recorded_at,
            "validated_at": validated_at,
        },
        "receipt_sha256": supplied_receipt_sha,
    }


def load_recipes(registry_path: Path, repo_root: Path) -> dict[str, dict[str, Any]]:
    raw = _require_mapping(_read_json(registry_path, "recipe registry"), "recipe registry")
    _require_exact_fields(raw, {"schema_version", "recipes"}, "recipe registry")
    if raw["schema_version"] != SCHEMA_VERSION or not isinstance(raw["recipes"], list):
        raise GateImportError("recipe registry: unsupported schema")

    # The registry's own rule, as the router applies it: a family may have
    # several recipes as long as no release is listed by two of them. Each
    # recipe's canary is one of its releases, so canaries are then distinct.
    recipes: dict[str, dict[str, Any]] = {}
    listed_refs: dict[str, set[str]] = {}
    canary_refs: set[str] = set()
    for index, item in enumerate(raw["recipes"]):
        try:
            recipe = ROUTER.validate_recipe(item, repo_root, index)
        except (ROUTER.RouteError, OSError) as exc:
            raise GateImportError(f"recipe registry: {exc}") from exc
        if recipe["recipe_id"] in recipes:
            raise GateImportError("recipe registry: duplicate recipe_id")
        family_refs = listed_refs.setdefault(recipe["family_signature_sha256"], set())
        overlap = family_refs.intersection(recipe["supported_refs"])
        if overlap:
            raise GateImportError(
                "recipe registry: overlapping supported_refs for family signature: "
                f"{sorted(overlap)}"
            )
        family_refs.update(recipe["supported_refs"])
        if recipe["canary_ref"] in canary_refs:
            raise GateImportError("recipe registry: duplicate canary ref")
        recipes[recipe["recipe_id"]] = recipe
        canary_refs.add(recipe["canary_ref"])
    return recipes


def load_existing_gates(
    gates_path: Path, recipes: dict[str, dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    raw = _require_mapping(_read_json(gates_path, "canary gates"), "canary gates")
    _require_exact_fields(raw, {"schema_version", "gates"}, "canary gates")
    if raw["schema_version"] != SCHEMA_VERSION or not isinstance(raw["gates"], list):
        raise GateImportError("canary gates: unsupported schema")
    gates: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(raw["gates"]):
        gate = _require_mapping(item, f"canary gate {index}")
        _require_exact_fields(gate, GATE_FIELDS, f"canary gate {index}")
        try:
            validated = ROUTER.validate_gate(gate, recipes, index)
        except (ROUTER.RouteError, OSError) as exc:
            raise GateImportError(f"canary gates: {exc}") from exc
        recipe_id = validated["recipe_id"]
        if recipe_id in gates:
            raise GateImportError("canary gates: duplicate recipe gate")
        gates[recipe_id] = validated
    return gates


def gate_from_receipt(
    receipt: dict[str, Any], recipes: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    recipe_id = receipt["recipe"]["id"]
    recipe = recipes.get(recipe_id)
    if recipe is None:
        raise GateImportError(f"physical receipt: unknown recipe_id {recipe_id!r}")
    if receipt["recipe"]["digest"] != recipe["recipe_digest"]:
        raise GateImportError("physical receipt: recipe digest does not match registry")
    if receipt["ref"] != recipe["canary_ref"]:
        raise GateImportError("physical receipt: ref is not the recipe canary")
    if receipt["tag_object"] != recipe["canary_tag_object"]:
        raise GateImportError("physical receipt: tag object does not match recipe manifest")
    if receipt["commit"] != recipe["canary_commit"]:
        raise GateImportError("physical receipt: commit does not match recipe manifest")

    body: dict[str, Any] = {
        "recipe_id": recipe["recipe_id"],
        "family_id": recipe["family_id"],
        "family_signature_sha256": recipe["family_signature_sha256"],
        "recipe_digest": recipe["recipe_digest"],
        "canary_ref": recipe["canary_ref"],
        "tag_object": receipt["tag_object"],
        "commit": receipt["commit"],
        "status": "ready",
        "binary_sha256": receipt["binary"]["sha256"],
        # This nested receipt hash covers both the physical host identity and all
        # three runtime stages, so it is stronger than hashing the stage map alone.
        "runtime_evidence_sha256": receipt["physical_verification"][
            "evidence_sha256"
        ],
        "runtime_host": receipt["physical_verification"]["host"],
    }
    gate = body | {"gate_digest": gate_sha256(body)}
    try:
        validated = ROUTER.validate_gate(gate, recipes, 0)
    except (ROUTER.RouteError, OSError) as exc:
        raise GateImportError(f"generated gate was rejected by recipe router: {exc}") from exc
    if validated != gate:
        raise GateImportError("recipe router changed the generated gate")
    return gate


def _collect_receipt_paths(paths: Iterable[Path]) -> list[Path]:
    collected: dict[Path, None] = {}
    for raw_path in paths:
        if raw_path.is_symlink():
            raise GateImportError(f"receipt path may not be a symlink: {raw_path}")
        try:
            path = raw_path.resolve(strict=True)
        except OSError as exc:
            raise GateImportError(f"receipt path does not exist: {raw_path}") from exc
        if path.is_file():
            candidates = [path]
        elif path.is_dir():
            candidates = sorted(path.rglob("*.json"))
            if not candidates:
                raise GateImportError(f"receipt directory contains no JSON files: {path}")
        else:
            raise GateImportError(f"receipt path is not a file or directory: {path}")
        for candidate in candidates:
            if candidate.is_symlink() or not candidate.is_file():
                raise GateImportError(f"receipt file must be a regular file: {candidate}")
            collected[candidate.resolve(strict=True)] = None
    if not collected:
        raise GateImportError("at least one physical receipt is required")
    return sorted(collected)


def _atomic_write_json(path: Path, value: Any) -> None:
    if path.is_symlink():
        raise GateImportError(f"output may not be a symlink: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (
        json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
        + "\n"
    )
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def import_gates(
    *,
    repo_root: Path,
    registry_path: Path,
    gates_path: Path,
    receipt_paths: Iterable[Path],
    output_path: Path,
) -> dict[str, Any]:
    try:
        root = repo_root.resolve(strict=True)
    except OSError as exc:
        raise GateImportError(f"repository root does not exist: {repo_root}") from exc
    if not root.is_dir():
        raise GateImportError(f"repository root is not a directory: {root}")
    if gates_path.is_symlink():
        raise GateImportError(f"canary gates may not be a symlink: {gates_path}")

    recipes = load_recipes(registry_path, root)
    gates = load_existing_gates(gates_path, recipes)
    original_count = len(gates)
    imported_count = 0
    replayed_count = 0
    seen_receipt_hashes: set[str] = set()

    for receipt_path in _collect_receipt_paths(receipt_paths):
        raw = _read_json(receipt_path, "physical receipt")
        receipt = validate_physical_receipt(raw, str(receipt_path))
        receipt_hash = receipt["receipt_sha256"]
        if receipt_hash in seen_receipt_hashes:
            replayed_count += 1
            continue
        seen_receipt_hashes.add(receipt_hash)
        gate = gate_from_receipt(receipt, recipes)
        recipe_id = gate["recipe_id"]
        existing = gates.get(recipe_id)
        if existing is None:
            gates[recipe_id] = gate
            imported_count += 1
        elif existing == gate:
            replayed_count += 1
        else:
            raise GateImportError(
                f"conflicting physical canary gate for recipe {recipe_id!r}"
            )

    output = {
        "schema_version": SCHEMA_VERSION,
        "gates": [gates[recipe_id] for recipe_id in sorted(gates)],
    }
    # Revalidate the complete result before the only mutating operation.
    for index, gate in enumerate(output["gates"]):
        try:
            ROUTER.validate_gate(gate, recipes, index)
        except (ROUTER.RouteError, OSError) as exc:
            raise GateImportError(f"merged canary gates were rejected: {exc}") from exc
    _atomic_write_json(output_path, output)
    return {
        "schema_version": SCHEMA_VERSION,
        "receipt_count": len(seen_receipt_hashes),
        "existing_gate_count": original_count,
        "imported_gate_count": imported_count,
        "replayed_receipt_count": replayed_count,
        "total_gate_count": len(gates),
        "output": str(output_path),
    }


def _repo_relative(path: Path, repo_root: Path) -> Path:
    return path if path.is_absolute() else repo_root / path


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipts", nargs="*", type=Path)
    parser.add_argument(
        "--receipt",
        action="append",
        default=[],
        dest="receipt_options",
        type=Path,
        help="physical receipt file or directory (repeatable)",
    )
    parser.add_argument("--repo-root", type=Path, default=DEFAULT_REPO_ROOT)
    parser.add_argument(
        "--recipes",
        type=Path,
        default=Path("scripts/automation/backport-recipes.json"),
    )
    parser.add_argument(
        "--gates",
        type=Path,
        default=Path("scripts/automation/canary-gates.json"),
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="output gate file (defaults to --gates)",
    )
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        root = args.repo_root.resolve(strict=True)
        registry = _repo_relative(args.recipes, root)
        gates = _repo_relative(args.gates, root)
        output = _repo_relative(args.output, root) if args.output else gates
        receipt_paths = [*args.receipts, *args.receipt_options]
        result = import_gates(
            repo_root=root,
            registry_path=registry,
            gates_path=gates,
            receipt_paths=receipt_paths,
            output_path=output,
        )
        print(json.dumps(result, sort_keys=True))
        return 0
    except (GateImportError, OSError) as exc:
        print(f"physical canary gate import failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
