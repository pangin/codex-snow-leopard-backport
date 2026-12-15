#!/usr/bin/env python3
"""Compare immutable physical Codex release inventories.

The current inventory must come from ``inventory-rust-releases.sh``.  A
previously observed physical tag may disappear temporarily, but it may never
be rebound to a different tag object or peeled commit without failing the
monitor.  This keeps a rewritten upstream tag from silently replacing build
history.  Observed inventory and successful backport state are separate: new
refs remain pending until a later reconciliation accepts a build receipt.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from release_monitor_state import (
    MonitorStateError,
    atomic_write_json,
    read_state,
    validate_state,
    valid_ref,
)


OID_RE = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
# A final release, as opposed to an alpha/beta tag or one of the early
# non-standard spellings.
STABLE_REF_RE = re.compile(r"rust-v[0-9]+\.[0-9]+\.[0-9]+\Z")
REQUIRED = ("ref", "tag_object", "commit", "tag_date", "has_cargo_workspace")


class InventoryError(ValueError):
    pass


def read_inventory(path: Path) -> tuple[list[str], dict[str, dict[str, str]]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        if reader.fieldnames is None:
            raise InventoryError(f"{path}: missing header")
        missing = [name for name in REQUIRED if name not in reader.fieldnames]
        if missing:
            raise InventoryError(f"{path}: missing columns: {', '.join(missing)}")
        order: list[str] = []
        rows: dict[str, dict[str, str]] = {}
        for line_number, raw in enumerate(reader, 2):
            if None in raw:
                raise InventoryError(f"{path}:{line_number}: too many fields")
            row = {key: value or "" for key, value in raw.items()}
            if not any(row.values()):
                continue
            ref = row["ref"]
            if not valid_ref(ref):
                raise InventoryError(f"{path}:{line_number}: invalid physical tag {ref!r}")
            if ref in rows:
                raise InventoryError(f"{path}:{line_number}: duplicate tag {ref!r}")
            for field in ("tag_object", "commit"):
                row[field] = row[field].lower()
                if not OID_RE.fullmatch(row[field]):
                    raise InventoryError(
                        f"{path}:{line_number}: invalid {field} {row[field]!r}"
                    )
            if row["has_cargo_workspace"].lower() not in {"true", "false"}:
                raise InventoryError(
                    f"{path}:{line_number}: has_cargo_workspace must be true or false"
                )
            order.append(ref)
            rows[ref] = row
    if not rows:
        raise InventoryError(f"{path}: inventory is empty")
    return order, rows


def version_key(ref: str) -> tuple[Any, ...]:
    parts = re.split(r"([0-9]+)", ref)
    return tuple((0, int(part)) if part.isdigit() else (1, part.lower()) for part in parts)


def write_json(path: Path, value: Any) -> None:
    atomic_write_json(path, value)


def requeued(release: dict[str, Any]) -> dict[str, Any]:
    """Return a baselined or parked release as a plain pending one."""
    return {
        "ref": release["ref"],
        "tag_object": release["tag_object"],
        "commit": release["commit"],
        "status": "pending",
    }


def sha256_path(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_bound_release_state(
    path: Path,
    inventory_path: Path,
    inventory: dict[str, dict[str, str]],
) -> dict[str, dict[str, Any]]:
    state = read_state(path)
    expected_sha256 = sha256_path(inventory_path)
    if state["inventory_sha256"] != expected_sha256:
        raise InventoryError(
            f"{path}: state is bound to inventory {state['inventory_sha256']}, "
            f"not {expected_sha256}"
        )
    releases = {release["ref"]: release for release in state["releases"]}
    missing = sorted(inventory.keys() - releases.keys(), key=version_key)
    extra = sorted(releases.keys() - inventory.keys(), key=version_key)
    if missing or extra:
        raise InventoryError(
            f"{path}: state/inventory ref set mismatch; missing={missing!r}, extra={extra!r}"
        )
    for ref, release in releases.items():
        row = inventory[ref]
        for field in ("tag_object", "commit"):
            if release[field] != row[field]:
                raise InventoryError(
                    f"{path}: {ref} {field} does not match its bound inventory"
                )
    return releases


def append_github_output(path: Path, values: dict[str, str]) -> None:
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        for key, value in values.items():
            if "\n" in value or "\r" in value:
                raise InventoryError(f"unsafe multiline GitHub output for {key}")
            stream.write(f"{key}={value}\n")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--current", required=True, type=Path)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--state-out", required=True, type=Path)
    parser.add_argument("--previous-release-state", type=Path)
    parser.add_argument("--release-state-out", required=True, type=Path)
    parser.add_argument("--github-output", type=Path)
    parser.add_argument("--requested-ref")
    parser.add_argument(
        "--bootstrap-policy", choices=("baseline", "report-all"), default="baseline"
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--max-build-refs", type=int, default=32)
    parser.add_argument(
        "--queue-policy",
        choices=("all", "stable"),
        default="all",
        help="which newly observed tags are queued: every tag, or only final "
        "rust-vX.Y.Z releases; the rest are recorded as baselined and can "
        "still be requested by name",
    )
    parser.add_argument(
        "--recipe-registry-sha256",
        help="digest of the current recipe registry; releases parked for review "
        "under a different registry are queued again",
    )
    parser.add_argument(
        "--released-refs",
        type=Path,
        help="file of refs this repository has already published, one per line; "
        "they are not built again",
    )
    parser.add_argument(
        "--upstream-release-refs",
        type=Path,
        help="file of refs upstream has published as final releases, one per "
        "line; a pending tag not in it waits until it is",
    )
    return parser.parse_args(argv)


def read_ref_list(path: Path | None) -> set[str] | None:
    if path is None:
        return None
    refs = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        ref = line.strip()
        if not ref:
            continue
        if not valid_ref(ref):
            raise InventoryError(f"{path}: not a release ref: {ref!r}")
        refs.add(ref)
    return refs


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        _, current = read_inventory(args.current)
        previous_exists = bool(args.previous and args.previous.is_file())
        if previous_exists:
            _, previous = read_inventory(args.previous)
        else:
            previous = {}
        if args.previous_release_state and not previous_exists:
            raise InventoryError("previous release state requires a previous inventory")
        if args.previous_release_state:
            if not args.previous_release_state.is_file():
                raise InventoryError(
                    f"previous release state does not exist: {args.previous_release_state}"
                )
            previous_releases = read_bound_release_state(
                args.previous_release_state, args.previous, previous
            )
        else:
            # Safe migration from the original inventory-only monitor: old refs are
            # explicitly baselined, while anything newly observed is queued.
            previous_releases = {
                ref: {
                    "ref": ref,
                    "tag_object": row["tag_object"],
                    "commit": row["commit"],
                    "status": "baselined",
                }
                for ref, row in previous.items()
            }

        conflicts = []
        for ref in sorted(current.keys() & previous.keys(), key=version_key):
            before = previous[ref]
            after = current[ref]
            changed = [
                field
                for field in ("tag_object", "commit")
                if before[field] != after[field]
            ]
            if changed:
                conflicts.append(
                    {
                        "ref": ref,
                        "changed_fields": changed,
                        "previous_tag_object": before["tag_object"],
                        "current_tag_object": after["tag_object"],
                        "previous_commit": before["commit"],
                        "current_commit": after["commit"],
                    }
                )

        removed = sorted(previous.keys() - current.keys(), key=version_key)
        added = sorted(current.keys() - previous.keys(), key=version_key)
        bootstrap = not previous_exists
        new_refs = (
            added
            if not bootstrap or args.bootstrap_policy == "report-all"
            else []
        )

        requested = args.requested_ref or ""
        if requested and (not valid_ref(requested) or requested not in current):
            raise InventoryError(
                f"requested ref is not a current physical release tag: {requested!r}"
            )

        if args.max_build_refs < 1 or args.max_build_refs > 256:
            raise InventoryError("max-build-refs must be between 1 and 256")
        registry_sha256 = args.recipe_registry_sha256 or ""
        if registry_sha256 and not SHA256_RE.fullmatch(registry_sha256):
            raise InventoryError("recipe-registry-sha256 must be a SHA-256 digest")

        releases: dict[str, dict[str, Any]] = {}
        unqueued_refs: list[str] = []
        for ref in sorted(current, key=version_key):
            row = current[ref]
            prior = previous_releases.get(ref)
            if prior is not None and all(
                prior[field] == row[field] for field in ("tag_object", "commit")
            ):
                release = dict(prior)
                # A release parked for review is routed again only once the
                # recipe registry has changed since it was parked.
                if (
                    release["status"] == "review_pending"
                    and registry_sha256
                    and release["review"]["registry_sha256"] != registry_sha256
                ):
                    release = requeued(release)
            else:
                queued = not bootstrap or args.bootstrap_policy == "report-all"
                if (
                    queued
                    and args.queue_policy == "stable"
                    and not STABLE_REF_RE.fullmatch(ref)
                ):
                    queued = False
                    unqueued_refs.append(ref)
                status = "pending" if queued else "baselined"
                release = {
                    "ref": ref,
                    "tag_object": row["tag_object"],
                    "commit": row["commit"],
                    "status": status,
                }
            releases[ref] = release

        # An explicit manual target is exactly one job.  Baselined or parked
        # history becomes pending before the attempt so a failed manual build is
        # retried later.
        if requested and releases[requested]["status"] in ("baselined", "review_pending"):
            releases[requested] = requeued(releases[requested])

        pending_refs = sorted(
            (ref for ref, release in releases.items() if release["status"] == "pending"),
            key=version_key,
        )
        review_refs = sorted(
            (
                ref
                for ref, release in releases.items()
                if release["status"] == "review_pending"
            ),
            key=version_key,
        )
        # A pending release that this repository already published (built by a
        # batch on the build host, say) is not built again, and a final tag
        # that upstream has not published as a release yet waits for it.
        # Both stay pending, so they are looked at again on every run; a
        # release named as the target is built regardless.
        released = read_ref_list(args.released_refs) or set()
        upstream_final = read_ref_list(args.upstream_release_refs)
        already_released_refs = [ref for ref in pending_refs if ref in released]
        awaiting_upstream_refs = [
            ref
            for ref in pending_refs
            if upstream_final is not None
            and ref not in upstream_final
            and ref not in released
        ]
        skipped = set(already_released_refs) | set(awaiting_upstream_refs)
        buildable_refs = [ref for ref in pending_refs if ref not in skipped]
        build_refs = [requested] if requested else buildable_refs[: args.max_build_refs]
        deferred_refs = [ref for ref in buildable_refs if ref not in set(build_refs)]
        build_matrix = {
            "include": [
                {
                    "ref": ref,
                    "tag_object": current[ref]["tag_object"],
                    "commit": current[ref]["commit"],
                    "artifact_key": hashlib.sha256(ref.encode("utf-8")).hexdigest()[:12],
                }
                for ref in build_refs
            ]
        }
        identity_accepted = not conflicts and not removed
        accepted = identity_accepted
        selected_ref = requested or (build_refs[-1] if build_refs else "")
        selected_commit = current[selected_ref]["commit"] if selected_ref else ""
        selected_tag_object = current[selected_ref]["tag_object"] if selected_ref else ""
        candidate_state = validate_state(
            {
                "schema_version": 1,
                "inventory_sha256": sha256_path(args.current),
                "releases": [releases[ref] for ref in sorted(releases, key=version_key)],
            }
        )
        report = {
            "schema_version": 2,
            "accepted": accepted,
            "dry_run": args.dry_run,
            "bootstrap": bootstrap,
            "bootstrap_policy": args.bootstrap_policy,
            "current_count": len(current),
            "previous_count": len(previous),
            "new_refs": new_refs,
            "removed_refs": removed,
            "identity_conflicts": conflicts,
            "identity_accepted": identity_accepted,
            "max_build_refs": args.max_build_refs,
            "queue_policy": args.queue_policy,
            "unqueued_refs": unqueued_refs,
            "pending_refs": pending_refs,
            "review_refs": review_refs,
            "deferred_refs": deferred_refs,
            "already_released_refs": already_released_refs,
            "awaiting_upstream_refs": awaiting_upstream_refs,
            "build_refs": build_refs,
            "build_matrix": build_matrix,
            "selected_ref": selected_ref,
            "selected_tag_object": selected_tag_object,
            "selected_commit": selected_commit,
        }
        write_json(args.report, report)

        if accepted and not args.dry_run:
            args.state_out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(args.current, args.state_out)
            write_json(args.release_state_out, candidate_state)
        elif previous_exists:
            args.state_out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(args.previous, args.state_out)
            if args.previous_release_state:
                args.release_state_out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(args.previous_release_state, args.release_state_out)

        persist_state = accepted and not args.dry_run
        outputs = {
            "accepted": str(accepted).lower(),
            "persist_state": str(persist_state).lower(),
            "has_new": str(bool(new_refs)).lower(),
            "new_count": str(len(new_refs)),
            "selected_ref": selected_ref,
            "selected_tag_object": selected_tag_object,
            "selected_commit": selected_commit,
            "bootstrap": str(bootstrap).lower(),
            "build_count": str(len(build_refs)),
            "pending_count": str(len(pending_refs)),
            "review_count": str(len(review_refs)),
            "deferred_count": str(len(deferred_refs)),
            "already_released_count": str(len(already_released_refs)),
            "awaiting_upstream_count": str(len(awaiting_upstream_refs)),
            "build_matrix": json.dumps(build_matrix, separators=(",", ":")),
        }
        if args.github_output:
            append_github_output(args.github_output, outputs)
        print(json.dumps(report, sort_keys=True))
        if not accepted:
            print(
                "refusing to advance state: upstream tag identity drift or removal",
                file=sys.stderr,
            )
            return 3
        return 0
    except (
        InventoryError,
        MonitorStateError,
        OSError,
        csv.Error,
        json.JSONDecodeError,
    ) as exc:
        print(f"release inventory comparison failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
