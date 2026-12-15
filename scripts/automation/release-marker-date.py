#!/usr/bin/env python3
"""Pick the date of the marker commit a new release tag points at.

GitHub lists this repository's releases by the date of the commit each tag
points at, and releases of the same day by tag name. So that the list stays
in version order, every release tag points at a "release marker" commit of
its own, dated by the day upstream published that version. A version
published upstream after a newer one (a patch to an older line) is dated
just inside the gap between its neighbours instead.

    release-marker-date.py REF UPSTREAM_DATE RELEASES_JSON

RELEASES_JSON is this repository's releases, a JSON list of objects with
``tag_name`` and ``created_at`` (``gh api --paginate .../releases``, merged).
Prints the date as YYYY-MM-DDTHH:MM:SSZ; warns on stderr when the neighbours
leave no room, or when same-day name order would disagree with versions.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timedelta, timezone

REF_RE = re.compile(r"rust-v([0-9]+)\.([0-9]+)\.([0-9]+)\Z")
SECOND = timedelta(seconds=1)


def version(ref: str) -> tuple[int, int, int] | None:
    match = REF_RE.fullmatch(ref)
    return tuple(int(part) for part in match.groups()) if match else None  # type: ignore[return-value]


def parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc)


def text(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def marker_date(ref: str, upstream: str, releases: list[dict]) -> tuple[str, list[str]]:
    wanted = version(ref)
    if wanted is None:
        raise ValueError(f"not a final release ref: {ref!r}")
    warnings: list[str] = []
    lower: tuple[datetime, str] | None = None
    upper: tuple[datetime, str] | None = None
    for release in releases:
        other = version(release["tag_name"])
        if other is None or other == wanted:
            continue
        created = parse(release["created_at"])
        if other < wanted and (lower is None or created > lower[0]):
            lower = (created, release["tag_name"])
        if other > wanted and (upper is None or created < upper[0]):
            upper = (created, release["tag_name"])
    date = parse(upstream).replace(microsecond=0)
    if lower and date <= lower[0]:
        date = lower[0] + SECOND
    if upper and date >= upper[0]:
        date = upper[0] - SECOND
        if lower and date <= lower[0]:
            warnings.append(
                f"no room between {lower[1]} and {upper[1]}: the list will be out of order"
            )
            date = lower[0] + SECOND
    for neighbour in (lower, upper):
        if neighbour and neighbour[0].date() == date.date():
            older, newer = (neighbour[1], ref) if neighbour is lower else (ref, neighbour[1])
            if not newer > older:
                warnings.append(
                    f"{older} and {newer} fall on the same day and sort by name the wrong way"
                )
    return text(date), warnings


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    ref, upstream, path = args
    try:
        with open(path, encoding="utf-8") as stream:
            releases = json.load(stream)
        date, warnings = marker_date(ref, upstream, releases)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(f"release-marker-date: {exc}", file=sys.stderr)
        return 2
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    print(date)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
