#!/usr/bin/env python3
"""Route classified physical releases through trusted Snow Leopard recipes.

``recipe_digest`` always means the byte-for-byte SHA-256 of the recipe's
``recipe.json`` manifest. The manifest pins every local script and patch input,
so receipts and physical-canary gates share one complete recipe identity.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
from typing import Any, Iterable


SCHEMA_VERSION = 1
RECIPE_SCHEMA = "codex-snow-leopard-recipe-v1"
OID_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
FAMILY_RE = re.compile(r"slf-[0-9]{2}-[0-9a-f]{12}\Z")
RECIPE_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,63}\Z")
# A final release; its three numbers order it among its siblings.
STABLE_REF_RE = re.compile(r"rust-v([0-9]+)\.([0-9]+)\.([0-9]+)\Z")
ALLOWED_PREFIXES = ("compat/", "patches/", "scripts/")
ROUTE_STATUSES = (
    "ready",
    "classification_failed",
    "unknown_family",
    "missing_recipe",
    "recipe_scope_mismatch",
    "canary_required",
)


class RouteError(ValueError):
    """Trusted routing data or an input classification is malformed."""


def canonical_sha256(value: Any) -> str:
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise RouteError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def parse_json(text: str, context: str) -> Any:
    try:
        return json.loads(text, object_pairs_hook=reject_duplicate_keys)
    except (json.JSONDecodeError, RouteError) as exc:
        raise RouteError(f"cannot parse {context}: {exc}") from exc


def require_string(mapping: dict[str, Any], field: str, context: str) -> str:
    value = mapping.get(field)
    if not isinstance(value, str) or not value:
        raise RouteError(f"{context}: {field} must be a non-empty string")
    return value


def release_version(ref: str) -> tuple[int, int, int] | None:
    match = STABLE_REF_RE.fullmatch(ref)
    return tuple(int(part) for part in match.groups()) if match else None


def follows(ref: str, recipe: dict[str, Any]) -> bool:
    """Whether REF is a final release newer than everything RECIPE lists."""
    version = release_version(ref)
    return version is not None and version > max(
        release_version(listed) for listed in recipe["supported_refs"]
    )


def trusted_path(repo_root: Path, raw: str, kind: str, context: str) -> Path:
    if "\\" in raw or "\0" in raw:
        raise RouteError(f"{context}: unsafe recipe path {raw!r}")
    pure = PurePosixPath(raw)
    if (
        pure.is_absolute()
        or not pure.parts
        or any(part in ("", ".", "..") for part in pure.parts)
    ):
        raise RouteError(f"{context}: unsafe recipe path {raw!r}")
    if not raw.startswith(ALLOWED_PREFIXES):
        raise RouteError(
            f"{context}: recipe path is outside the allowlist: {raw!r}"
        )

    candidate = repo_root
    for part in pure.parts:
        candidate = candidate / part
        # A resolve/relative_to check alone permits an in-tree symlink whose
        # destination also happens to be in the checkout. Reject every symlink
        # component before resolving.
        if candidate.is_symlink():
            raise RouteError(f"{context}: recipe path may not use symlinks: {raw!r}")

    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise RouteError(f"{context}: recipe path does not exist: {raw!r}") from exc
    try:
        resolved.relative_to(repo_root)
    except ValueError as exc:
        raise RouteError(
            f"{context}: recipe path escapes the repository: {raw!r}"
        ) from exc
    if kind == "file" and not resolved.is_file():
        raise RouteError(f"{context}: recipe file does not exist: {raw!r}")
    if kind == "tree" and not resolved.is_dir():
        raise RouteError(f"{context}: recipe tree does not exist: {raw!r}")
    return resolved


def validate_input_list(
    raw: Any, repo_root: Path, label: str, context: str
) -> tuple[list[dict[str, str]], set[str]]:
    if not isinstance(raw, list) or not raw:
        raise RouteError(f"{context}: {label} must be a non-empty array")
    inputs: list[dict[str, str]] = []
    seen_paths: set[str] = set()
    for index, item in enumerate(raw):
        input_context = f"{context} {label} {index}"
        if not isinstance(item, dict):
            raise RouteError(f"{input_context}: entry must be an object")
        path = require_string(item, "path", input_context)
        expected = require_string(item, "sha256", input_context)
        if not SHA256_RE.fullmatch(expected):
            raise RouteError(f"{input_context}: invalid SHA-256")
        if path in seen_paths:
            raise RouteError(f"{context}: duplicate input path {path!r}")
        seen_paths.add(path)
        resolved = trusted_path(repo_root, path, "file", input_context)
        actual = file_sha256(resolved)
        if actual != expected:
            raise RouteError(
                f"{input_context}: digest mismatch for {path}: "
                f"{actual} != {expected}"
            )
        inputs.append({"path": path, "sha256": expected})
    return inputs, seen_paths


def validate_manifest(raw: Any, repo_root: Path, context: str) -> dict[str, Any]:
    if not isinstance(raw, dict) or raw.get("schema") != RECIPE_SCHEMA:
        raise RouteError(f"{context}: unsupported recipe manifest schema")

    recipe_id = require_string(raw, "recipe_id", context)
    family_id = require_string(raw, "family_id", context)
    signature = require_string(raw, "family_signature_sha256", context)
    if not RECIPE_ID_RE.fullmatch(recipe_id):
        raise RouteError(f"{context}: invalid recipe_id")
    if not FAMILY_RE.fullmatch(family_id):
        raise RouteError(f"{context}: invalid family_id")
    if not SHA256_RE.fullmatch(signature):
        raise RouteError(f"{context}: invalid family signature")

    canary = raw.get("canary")
    if not isinstance(canary, dict):
        raise RouteError(f"{context}: canary must be an object")
    canary_ref = require_string(canary, "ref", f"{context} canary")
    tag_object = require_string(canary, "tag_object", f"{context} canary")
    commit = require_string(canary, "commit", f"{context} canary")
    if not canary_ref.startswith("rust-v"):
        raise RouteError(f"{context}: invalid canary ref")
    if not OID_RE.fullmatch(tag_object) or not OID_RE.fullmatch(commit):
        raise RouteError(f"{context}: invalid canary Git identity")

    target = raw.get("target")
    if not isinstance(target, dict):
        raise RouteError(f"{context}: target must be an object")
    if target.get("triple") != "i686-apple-darwin":
        raise RouteError(f"{context}: target triple must be i686-apple-darwin")
    if target.get("minimum_macos") != "10.6":
        raise RouteError(f"{context}: minimum_macos must be 10.6")
    if not OID_RE.fullmatch(str(target.get("compiler_commit", ""))):
        raise RouteError(f"{context}: invalid compiler commit")
    if not SHA256_RE.fullmatch(str(target.get("compiler_patch_sha256", ""))):
        raise RouteError(f"{context}: invalid compiler patch SHA-256")

    scripts, script_paths = validate_input_list(
        raw.get("scripts"), repo_root, "scripts", context
    )
    patches, patch_paths = validate_input_list(
        raw.get("patches"), repo_root, "patches", context
    )
    duplicate_inputs = script_paths & patch_paths
    if duplicate_inputs:
        raise RouteError(
            f"{context}: duplicate input path across scripts and patches: "
            f"{sorted(duplicate_inputs)[0]!r}"
        )

    patched_packages = raw.get("patched_packages")
    if not isinstance(patched_packages, list) or not all(
        isinstance(item, str) and item for item in patched_packages
    ):
        raise RouteError(f"{context}: patched_packages must be an array of strings")
    if len(set(patched_packages)) != len(patched_packages):
        raise RouteError(f"{context}: duplicate patched package")

    return {
        "recipe_id": recipe_id,
        "family_id": family_id,
        "family_signature_sha256": signature,
        "canary_ref": canary_ref,
        "canary_tag_object": tag_object,
        "canary_commit": commit,
        "patched_packages": patched_packages,
        "scripts": scripts,
        "patches": patches,
        "script_paths": script_paths,
    }


def validate_recipe(raw: Any, repo_root: Path, index: int) -> dict[str, Any]:
    context = f"recipe {index}"
    if not isinstance(raw, dict):
        raise RouteError(f"{context}: entry must be an object")

    expected_fields = {
        field: require_string(raw, field, context)
        for field in (
            "recipe_id",
            "family_id",
            "family_signature_sha256",
            "recipe_kind",
            "manifest_path",
            "recipe_digest",
            "stage_script",
            "build_script",
            "canary_ref",
        )
    }
    if not RECIPE_ID_RE.fullmatch(expected_fields["recipe_id"]):
        raise RouteError(f"{context}: invalid recipe_id")
    if not FAMILY_RE.fullmatch(expected_fields["family_id"]):
        raise RouteError(f"{context}: invalid family_id")
    if not SHA256_RE.fullmatch(expected_fields["family_signature_sha256"]):
        raise RouteError(f"{context}: invalid family signature")
    if expected_fields["recipe_kind"] not in ("historical", "latest"):
        raise RouteError(f"{context}: recipe_kind must be historical or latest")
    if not SHA256_RE.fullmatch(expected_fields["recipe_digest"]):
        raise RouteError(f"{context}: invalid recipe_digest")
    if not expected_fields["canary_ref"].startswith("rust-v"):
        raise RouteError(f"{context}: invalid canary_ref")

    supported_refs = raw.get("supported_refs")
    if (
        not isinstance(supported_refs, list)
        or not supported_refs
        or not all(isinstance(ref, str) and ref.startswith("rust-v") for ref in supported_refs)
        or len(set(supported_refs)) != len(supported_refs)
        or supported_refs != sorted(supported_refs)
    ):
        raise RouteError(
            f"{context}: supported_refs must be a sorted, unique, non-empty ref array"
        )
    if expected_fields["canary_ref"] not in supported_refs:
        raise RouteError(f"{context}: supported_refs must include canary_ref")

    # A recipe that follows its family also takes final releases newer than
    # the ones it lists, as long as they classify into the same family.
    follows_family = raw.get("follows_family", False)
    if not isinstance(follows_family, bool):
        raise RouteError(f"{context}: follows_family must be a boolean")
    if follows_family:
        if expected_fields["recipe_kind"] != "latest":
            raise RouteError(f"{context}: only a latest recipe may follow its family")
        if not all(release_version(ref) for ref in supported_refs):
            raise RouteError(
                f"{context}: a recipe that follows its family must list final releases only"
            )

    patched_packages = raw.get("patched_packages")
    if not isinstance(patched_packages, list) or not all(
        isinstance(item, str) and item for item in patched_packages
    ):
        raise RouteError(f"{context}: patched_packages must be an array of strings")
    if len(set(patched_packages)) != len(patched_packages):
        raise RouteError(f"{context}: duplicate patched package")

    manifest_path = trusted_path(
        repo_root, expected_fields["manifest_path"], "file", f"{context} manifest"
    )
    actual_recipe_digest = file_sha256(manifest_path)
    if actual_recipe_digest != expected_fields["recipe_digest"]:
        raise RouteError(
            f"{context}: recipe digest mismatch for "
            f"{expected_fields['manifest_path']}: {actual_recipe_digest} != "
            f"{expected_fields['recipe_digest']}"
        )
    try:
        manifest_text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RouteError(f"{context}: cannot read recipe manifest: {exc}") from exc
    manifest = validate_manifest(
        parse_json(manifest_text, f"{context} manifest"),
        repo_root,
        f"{context} manifest",
    )

    for field in (
        "recipe_id",
        "family_id",
        "family_signature_sha256",
        "canary_ref",
    ):
        if expected_fields[field] != manifest[field]:
            raise RouteError(f"{context}: {field} does not match recipe manifest")
    if patched_packages != manifest["patched_packages"]:
        raise RouteError(f"{context}: patched_packages do not match recipe manifest")
    for role in ("stage_script", "build_script"):
        path = expected_fields[role]
        trusted_path(repo_root, path, "file", f"{context} {role}")
        if not path.startswith("scripts/") or path not in manifest["script_paths"]:
            raise RouteError(
                f"{context}: {role} must be a hashed script in the recipe manifest"
            )
    if expected_fields["stage_script"] == expected_fields["build_script"]:
        raise RouteError(f"{context}: stage_script and build_script must differ")

    return {
        **expected_fields,
        "supported_refs": supported_refs,
        "follows_family": follows_family,
        "patched_packages": patched_packages,
        "canary_tag_object": manifest["canary_tag_object"],
        "canary_commit": manifest["canary_commit"],
    }


def load_json(path: Path, label: str) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise RouteError(f"cannot read {label} {path}: {exc}") from exc
    value = parse_json(text, label)
    if not isinstance(value, dict) or value.get("schema_version") != SCHEMA_VERSION:
        raise RouteError(f"{label}: unsupported schema")
    return value


def load_families(path: Path) -> dict[str, dict[str, str]]:
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
    except (OSError, UnicodeError, csv.Error) as exc:
        raise RouteError(f"cannot read families {path}: {exc}") from exc
    result: dict[str, dict[str, str]] = {}
    for index, row in enumerate(rows, start=2):
        family_id = row.get("family_id", "")
        signature = row.get("family_signature_sha256", "")
        representative = row.get("representative_ref", "")
        if (
            row.get("schema_version") != "1"
            or not FAMILY_RE.fullmatch(family_id)
            or not SHA256_RE.fullmatch(signature)
            or not representative.startswith("rust-v")
        ):
            raise RouteError(f"families line {index}: invalid family identity")
        if signature in result or any(
            item["family_id"] == family_id for item in result.values()
        ):
            raise RouteError(f"families line {index}: duplicate family")
        result[signature] = {
            "family_id": family_id,
            "representative_ref": representative,
        }
    return result


def load_classification(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    try:
        if path.suffix == ".jsonl":
            for line_number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1
            ):
                if line.strip():
                    value = parse_json(line, f"classification line {line_number}")
                    if not isinstance(value, dict):
                        raise RouteError(
                            f"classification line {line_number}: expected object"
                        )
                    rows.append(value)
        else:
            with path.open(encoding="utf-8", newline="") as stream:
                rows.extend(csv.DictReader(stream, delimiter="\t"))
    except (OSError, UnicodeError, csv.Error) as exc:
        raise RouteError(f"cannot read classification {path}: {exc}") from exc
    return rows


def validate_gate(
    raw: Any, recipes: dict[str, dict[str, Any]], index: int
) -> dict[str, Any]:
    context = f"canary gate {index}"
    if not isinstance(raw, dict):
        raise RouteError(f"{context}: entry must be an object")
    gate_digest = require_string(raw, "gate_digest", context)
    body = dict(raw)
    body.pop("gate_digest", None)
    if not SHA256_RE.fullmatch(gate_digest) or canonical_sha256(body) != gate_digest:
        raise RouteError(f"{context}: gate digest mismatch")

    recipe_id = require_string(body, "recipe_id", context)
    recipe = recipes.get(recipe_id)
    if recipe is None:
        raise RouteError(f"{context}: unknown recipe_id")
    for field in (
        "family_id",
        "family_signature_sha256",
        "recipe_digest",
        "canary_ref",
    ):
        if body.get(field) != recipe[field]:
            raise RouteError(f"{context}: {field} does not match recipe")
    if body.get("tag_object") != recipe["canary_tag_object"]:
        raise RouteError(f"{context}: tag_object does not match recipe manifest")
    if body.get("commit") != recipe["canary_commit"]:
        raise RouteError(f"{context}: commit does not match recipe manifest")
    if body.get("status") != "ready":
        raise RouteError(f"{context}: status must be ready")
    if not SHA256_RE.fullmatch(str(body.get("binary_sha256", ""))) or not SHA256_RE.fullmatch(
        str(body.get("runtime_evidence_sha256", ""))
    ):
        raise RouteError(f"{context}: invalid evidence SHA-256")

    host = body.get("runtime_host")
    if (
        not isinstance(host, dict)
        or host.get("physical") is not True
        or host.get("authenticated") is not True
    ):
        raise RouteError(f"{context}: canary host must be physical and authenticated")
    if (
        host.get("os_version") != "10.6.8"
        or host.get("os_build") != "10K549"
        or host.get("architecture") != "i386"
        or not isinstance(host.get("machine_id"), str)
        or not host["machine_id"]
    ):
        raise RouteError(
            f"{context}: canary must run on identified i386 Mac OS X 10.6.8 hardware"
        )
    return body | {"gate_digest": gate_digest}


def route(args: argparse.Namespace) -> dict[str, Any]:
    repo_root = args.repo_root.resolve(strict=True)
    if not repo_root.is_dir():
        raise RouteError(f"repository root is not a directory: {repo_root}")

    registry = load_json(args.recipes, "recipe registry")
    raw_recipes = registry.get("recipes")
    if not isinstance(raw_recipes, list):
        raise RouteError("recipe registry: recipes must be an array")
    recipes: dict[str, dict[str, Any]] = {}
    by_signature: dict[str, list[dict[str, Any]]] = {}
    for index, raw in enumerate(raw_recipes):
        recipe = validate_recipe(raw, repo_root, index)
        if recipe["recipe_id"] in recipes:
            raise RouteError("recipe registry: duplicate recipe id")
        siblings = by_signature.setdefault(recipe["family_signature_sha256"], [])
        overlap = set(recipe["supported_refs"]).intersection(
            ref for sibling in siblings for ref in sibling["supported_refs"]
        )
        if overlap:
            raise RouteError(
                "recipe registry: overlapping supported_refs for family signature: "
                f"{sorted(overlap)}"
            )
        if recipe["follows_family"] and any(
            sibling["follows_family"] for sibling in siblings
        ):
            raise RouteError(
                "recipe registry: more than one recipe follows family signature "
                f"{recipe['family_signature_sha256']}"
            )
        recipes[recipe["recipe_id"]] = recipe
        siblings.append(recipe)

    families = load_families(args.families)
    for recipe in recipes.values():
        family = families.get(recipe["family_signature_sha256"])
        if family is None:
            raise RouteError(f"recipe {recipe['recipe_id']}: family registry mismatch")

    classification = load_classification(args.classification)
    classified_by_ref: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(classification, start=1):
        ref = str(row.get("ref", ""))
        if not ref.startswith("rust-v") or ref in classified_by_ref:
            raise RouteError(
                f"classification row {index}: invalid or duplicate physical ref"
            )
        classified_by_ref[ref] = row
    for recipe in recipes.values():
        canary = classified_by_ref.get(recipe["canary_ref"])
        if canary is None:
            raise RouteError(
                f"recipe {recipe['recipe_id']}: canary is absent from classification"
            )
        if (
            canary.get("classification_status") != "ok"
            or canary.get("family_signature_sha256")
            != recipe["family_signature_sha256"]
            or canary.get("tag_object", canary.get("inventory_tag_object"))
            != recipe["canary_tag_object"]
            or canary.get("peeled_commit", canary.get("inventory_commit"))
            != recipe["canary_commit"]
        ):
            raise RouteError(
                f"recipe {recipe['recipe_id']}: canary classification identity mismatch"
            )
        for supported_ref in recipe["supported_refs"]:
            supported = classified_by_ref.get(supported_ref)
            if (
                supported is None
                or supported.get("classification_status") != "ok"
                or supported.get("family_signature_sha256")
                != recipe["family_signature_sha256"]
            ):
                raise RouteError(
                    f"recipe {recipe['recipe_id']}: supported ref {supported_ref!r} "
                    "is absent, failed, or belongs to another family"
                )

    gate_file = load_json(args.gates, "canary gates")
    raw_gates = gate_file.get("gates")
    if not isinstance(raw_gates, list):
        raise RouteError("canary gates: gates must be an array")
    gates: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(raw_gates):
        gate = validate_gate(raw, recipes, index)
        if gate["recipe_id"] in gates:
            raise RouteError("canary gates: duplicate recipe gate")
        gates[gate["recipe_id"]] = gate

    selected_refs = getattr(args, "refs", None)
    if selected_refs:
        if len(set(selected_refs)) != len(selected_refs):
            raise RouteError("requested refs contain duplicates")
        missing_selected = sorted(set(selected_refs) - set(classified_by_ref))
        if missing_selected:
            raise RouteError(f"requested refs are absent from classification: {missing_selected}")
        selected_set = set(selected_refs)
    else:
        selected_set = set(classified_by_ref)

    routes: list[dict[str, Any]] = []
    seen_refs: set[str] = set()
    for index, row in enumerate(classification, start=1):
        ref = str(row.get("ref", ""))
        if ref not in selected_set:
            continue
        tag_object = str(row.get("tag_object", row.get("inventory_tag_object", "")))
        commit = str(row.get("peeled_commit", row.get("inventory_commit", "")))
        signature = str(row.get("family_signature_sha256", ""))
        if not ref.startswith("rust-v") or ref in seen_refs:
            raise RouteError(
                f"classification row {index}: invalid or duplicate physical ref"
            )
        seen_refs.add(ref)
        base = {
            "ref": ref,
            "tag_object": tag_object,
            "commit": commit,
            "family_signature_sha256": signature,
        }
        identity_mismatch = (
            row.get("inventory_tag_object") not in (None, "", tag_object)
            or row.get("inventory_commit") not in (None, "", commit)
        )
        if (
            row.get("classification_status") != "ok"
            or identity_mismatch
            or not SHA256_RE.fullmatch(signature)
            or not OID_RE.fullmatch(tag_object)
            or not OID_RE.fullmatch(commit)
        ):
            routes.append(base | {"route_status": "classification_failed"})
            continue
        family = families.get(signature)
        if family is None:
            routes.append(base | {"route_status": "unknown_family"})
            continue
        base["family_id"] = family["family_id"]
        family_recipes = by_signature.get(signature, [])
        if not family_recipes:
            routes.append(base | {"route_status": "missing_recipe"})
            continue
        applicable = [recipe for recipe in family_recipes if ref in recipe["supported_refs"]]
        recipe_scope = "listed"
        if not applicable:
            applicable = [
                recipe
                for recipe in family_recipes
                if recipe["follows_family"] and follows(ref, recipe)
            ]
            recipe_scope = "follows_family"
        if not applicable:
            routes.append(base | {"route_status": "recipe_scope_mismatch"})
            continue
        if len(applicable) != 1:
            raise RouteError(f"multiple recipes apply to {ref!r}")
        recipe = applicable[0]
        routed = base | {"family_id": recipe["family_id"], "recipe_scope": recipe_scope} | {
            field: recipe[field]
            for field in (
                "recipe_id",
                "recipe_kind",
                "manifest_path",
                "recipe_digest",
                "stage_script",
                "build_script",
                "patched_packages",
                "canary_ref",
            )
        }
        gate = gates.get(recipe["recipe_id"])
        if gate is None:
            routes.append(routed | {"route_status": "canary_required"})
        else:
            routes.append(
                routed
                | {
                    "route_status": "ready",
                    "canary_gate_digest": gate["gate_digest"],
                }
            )

    counts = {
        status: sum(item["route_status"] == status for item in routes)
        for status in ROUTE_STATUSES
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "routes": routes,
        "status_counts": counts,
    }


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--classification", required=True, type=Path)
    parser.add_argument("--families", required=True, type=Path)
    parser.add_argument("--recipes", required=True, type=Path)
    parser.add_argument("--gates", required=True, type=Path)
    parser.add_argument(
        "--ref",
        dest="refs",
        action="append",
        help="route only this ref while validating against the full classification",
    )
    parser.add_argument(
        "--repo-root", type=Path, default=Path(__file__).resolve().parents[2]
    )
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args(argv)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        result = route(args)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        temporary = args.output.with_suffix(args.output.suffix + ".tmp")
        temporary.write_text(
            json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        os.replace(temporary, args.output)
        print(json.dumps(result["status_counts"], sort_keys=True))
        return 0
    except (RouteError, OSError) as exc:
        print(f"release recipe routing failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
