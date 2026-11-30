#!/usr/bin/env python3
"""Collapse classified physical releases into deterministic canary families."""

from __future__ import annotations

import argparse
import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Mapping


SCHEMA_VERSION = 1
SIGNATURE_RE = re.compile(r"^[0-9a-f]{64}$")
FAMILY_ID_RE = re.compile(r"^slf-([0-9]{2,})-([0-9a-f]{12})$")
IDENTITY_FIELDS = (
    "ring_versions",
    "aws_lc_sys_versions",
    "mio_versions",
    "tokio_versions",
    "serial2_versions",
    "has_exec_server_no_follow_unix",
    "has_rmcp_client_macos_stdio",
    "has_http_client_outbound_proxy_macos",
)
OUTPUT_FIELDS = (
    "schema_version",
    "family_id",
    "family_signature_sha256",
    "release_count",
    "first_ref",
    "first_tag_date",
    "last_ref",
    "last_tag_date",
    "representative_ref",
    "representative_tag_object",
    "representative_commit",
    "representative_workspace_version",
    *IDENTITY_FIELDS,
)


class SummaryError(RuntimeError):
    pass


def _timestamp(value: str, ref: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise SummaryError(f"{ref}: invalid tag_date {value!r}") from exc
    if parsed.tzinfo is None:
        raise SummaryError(f"{ref}: tag_date must include a UTC offset")
    return parsed


def _read_rows(path: Path) -> list[dict[str, str]]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            required = {
                "ref",
                "tag_object",
                "peeled_commit",
                "tag_date",
                "workspace_version",
                "classification_status",
                "family_signature_sha256",
                *IDENTITY_FIELDS,
            }
            if reader.fieldnames is None:
                raise SummaryError("classification has no header")
            missing = sorted(required.difference(reader.fieldnames))
            if missing:
                raise SummaryError(
                    "classification is missing columns: " + ", ".join(missing)
                )
            rows = [dict(row) for row in reader]
    except OSError as exc:
        raise SummaryError(f"cannot read classification: {exc}") from exc
    if not rows:
        raise SummaryError("classification has no rows")
    return rows


def _read_existing_ids(path: Path) -> dict[str, str]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream, delimiter="\t")
            required = {"family_id", "family_signature_sha256"}
            if reader.fieldnames is None or not required.issubset(reader.fieldnames):
                raise SummaryError("previous families file has no valid header")
            rows = list(reader)
    except OSError as exc:
        raise SummaryError(f"cannot read previous families: {exc}") from exc
    result: dict[str, str] = {}
    seen_ids: set[str] = set()
    for row in rows:
        signature = str(row["family_signature_sha256"]).lower()
        family_id = str(row["family_id"])
        match = FAMILY_ID_RE.fullmatch(family_id)
        if (
            not SIGNATURE_RE.fullmatch(signature)
            or match is None
            or match.group(2) != signature[:12]
            or signature in result
            or family_id in seen_ids
        ):
            raise SummaryError("previous families contain an invalid or duplicate identity")
        result[signature] = family_id
        seen_ids.add(family_id)
    return result


def summarize(
    rows: Iterable[Mapping[str, str]],
    existing_ids: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    groups: dict[str, list[Mapping[str, str]]] = {}
    seen_refs: set[str] = set()
    for row in rows:
        ref = row["ref"]
        if not ref or ref in seen_refs:
            raise SummaryError(f"duplicate or empty physical ref: {ref!r}")
        seen_refs.add(ref)
        status = row["classification_status"]
        if status != "ok":
            raise SummaryError(f"{ref}: classification_status is {status!r}")
        signature = row["family_signature_sha256"].lower()
        if not SIGNATURE_RE.fullmatch(signature):
            raise SummaryError(f"{ref}: invalid family signature")
        _timestamp(row["tag_date"], ref)
        groups.setdefault(signature, []).append(row)

    ordered_groups: list[tuple[datetime, str, list[Mapping[str, str]]]] = []
    for signature, members in groups.items():
        baseline = tuple(members[0][field] for field in IDENTITY_FIELDS)
        for member in members[1:]:
            if tuple(member[field] for field in IDENTITY_FIELDS) != baseline:
                raise SummaryError(
                    f"family signature collision or inconsistent data: {signature}"
                )
        members.sort(key=lambda row: (_timestamp(row["tag_date"], row["ref"]), row["ref"]))
        ordered_groups.append(
            (_timestamp(members[0]["tag_date"], members[0]["ref"]), signature, members)
        )

    ordered = sorted(ordered_groups, key=lambda item: (item[0], item[1]))
    stable_ids = dict(existing_ids or {})
    used_ordinals: set[int] = set()
    for signature, family_id in stable_ids.items():
        match = FAMILY_ID_RE.fullmatch(family_id)
        if (
            not SIGNATURE_RE.fullmatch(signature)
            or match is None
            or match.group(2) != signature[:12]
        ):
            raise SummaryError("existing family identity is invalid")
        ordinal = int(match.group(1))
        if ordinal in used_ordinals:
            raise SummaryError("existing family ordinals are not unique")
        used_ordinals.add(ordinal)
    next_ordinal = max(used_ordinals, default=0) + 1

    summaries: list[dict[str, Any]] = []
    for _first_date, signature, members in ordered:
        family_id = stable_ids.get(signature)
        if family_id is None:
            while next_ordinal in used_ordinals:
                next_ordinal += 1
            family_id = f"slf-{next_ordinal:02d}-{signature[:12]}"
            used_ordinals.add(next_ordinal)
            next_ordinal += 1
        first = members[0]
        representative = members[-1]
        summary: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "family_id": family_id,
            "family_signature_sha256": signature,
            "release_count": len(members),
            "first_ref": first["ref"],
            "first_tag_date": first["tag_date"],
            "last_ref": representative["ref"],
            "last_tag_date": representative["tag_date"],
            "representative_ref": representative["ref"],
            "representative_tag_object": representative["tag_object"],
            "representative_commit": representative["peeled_commit"],
            "representative_workspace_version": representative["workspace_version"],
        }
        summary.update({field: representative[field] for field in IDENTITY_FIELDS})
        summaries.append(summary)
    return summaries


def _write_tsv(rows: Iterable[Mapping[str, Any]], stream: Any) -> None:
    writer = csv.DictWriter(
        stream,
        fieldnames=OUTPUT_FIELDS,
        delimiter="\t",
        lineterminator="\n",
    )
    writer.writeheader()
    writer.writerows(rows)


def _compact_dependencies(row: Mapping[str, Any]) -> str:
    names = (
        ("ring", "ring_versions"),
        ("aws-lc", "aws_lc_sys_versions"),
        ("mio", "mio_versions"),
        ("tokio", "tokio_versions"),
        ("serial2", "serial2_versions"),
    )
    values: list[str] = []
    for label, field in names:
        try:
            versions = json.loads(str(row[field]))
        except json.JSONDecodeError as exc:
            raise SummaryError(f"{row['family_id']}: invalid {field}") from exc
        if versions:
            values.append(f"{label}={','.join(versions)}")
    return "; ".join(values) or "none"


def _write_markdown(
    rows: list[Mapping[str, Any]], source: Path, stream: Any
) -> None:
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    stream.write("# Snow Leopard backport canary families\n\n")
    stream.write(
        f"Generated from `{source.name}` (SHA-256 `{source_hash}`). "
        f"{sum(int(row['release_count']) for row in rows):,} physical refs collapse "
        f"into {len(rows)} compatibility-surface families. The newest ref in each "
        "family is a discovery-time representative; committed recipes pin their "
        "own immutable canaries. Passing a canary does not by itself "
        "mark the other physical refs complete. Current build and runtime evidence "
        "is tracked separately in `RELEASE_MATRIX.md`.\n\n"
    )
    stream.write("| Family | Refs | First | Canary | Dependency surface | macOS source surfaces |\n")
    stream.write("| --- | ---: | --- | --- | --- | --- |\n")
    for row in rows:
        surfaces = ", ".join(
            name
            for name, field in (
                ("no-follow", "has_exec_server_no_follow_unix"),
                ("rmcp-stdio", "has_rmcp_client_macos_stdio"),
                ("proxy", "has_http_client_outbound_proxy_macos"),
            )
            if str(row[field]).lower() == "true"
        ) or "none"
        stream.write(
            f"| `{row['family_id']}` | {row['release_count']} | "
            f"`{row['first_ref']}` | `{row['representative_ref']}` | "
            f"{_compact_dependencies(row)} | {surfaces} |\n"
        )


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--classification", required=True, type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--format", choices=("tsv", "markdown"), default="tsv")
    parser.add_argument(
        "--previous-families",
        type=Path,
        help="preserve committed signature-to-family-id assignments",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        existing_ids = (
            _read_existing_ids(args.previous_families)
            if args.previous_families is not None
            else None
        )
        rows = summarize(_read_rows(args.classification), existing_ids)
        output = sys.stdout if args.output is None else args.output.open(
            "w", encoding="utf-8", newline=""
        )
        try:
            if args.format == "tsv":
                _write_tsv(rows, output)
            else:
                _write_markdown(rows, args.classification, output)
        finally:
            if output is not sys.stdout:
                output.close()
    except (OSError, SummaryError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
