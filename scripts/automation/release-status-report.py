#!/usr/bin/env python3
"""Write one status row for every final release.

The row says, from the records that exist, how far a release has come: the
commit it is, the recipe the registry routes it to, whether it was built and
what the binary's digest is, how far it was verified, or what stands in the
way. Nothing is inferred from a neighbouring release.

Sources:
  --catalog   rust-release-catalog.tsv (which tags are final releases)
  --routes    output of route-release-recipes.py for the whole classification
  --survey    survey-latest-stageability.sh or survey-older-stageability.sh
              results, any number; for a release in several, the last one wins
  --ledger    backport-batch.py ledgers, any number, read in the order given
  --physical  releases completed on the Mac, optional (ref, binary_sha256, note)

build is "built" for a build made with the recipe the registry names today,
"built earlier" where the only binary on record is one that ran on the Mac
before the recipe changed, "failed at STEP", or "not built".
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import re
import sys


FIELDS = (
    "ref", "published", "commit", "family", "rust_pin", "route", "recipe",
    "build", "binary_sha256", "verification", "detail",
)
FINAL = re.compile(r"rust-v([0-9]+)\.([0-9]+)\.([0-9]+)\Z")
NO_RECIPE = {
    "missing_recipe": "no recipe for this family",
    "recipe_scope_mismatch": "the family's recipe was written for other releases",
    "unknown_family": "family not in the committed table",
    "classification_failed": "classification failed",
}


def rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def version(ref: str) -> tuple[int, ...]:
    match = FINAL.fullmatch(ref)
    return tuple(int(part) for part in match.groups()) if match else (0, 0, 0)


def build_report(args: argparse.Namespace) -> list[dict[str, str]]:
    releases = [row for row in rows(args.catalog) if row["github_release"] == "stable"]
    routes = {
        route["ref"]: route
        for route in json.loads(args.routes.read_text(encoding="utf-8"))["routes"]
    }
    survey: dict[str, dict[str, str]] = {}
    for path in args.survey:
        survey.update({row["ref"]: row for row in rows(path)})
    ledger: dict[str, list[dict[str, str]]] = {}
    for path in args.ledger:
        if path.is_file():
            for row in rows(path):
                ledger.setdefault(row["ref"], []).append(row)
    physical = {row["ref"]: row for row in rows(args.physical)} if args.physical else {}

    report = []
    for release in sorted(releases, key=lambda row: version(row["ref"]), reverse=True):
        ref = release["ref"]
        route = routes.get(ref, {})
        status = route.get("route_status", "not routed")
        recipe = route.get("recipe_id", "")
        surveyed = survey.get(ref, {})
        # The build that counts is the latest one made with the recipe the
        # registry names today; an older recipe's build is history.
        attempts = [row for row in ledger.get(ref, []) if row["recipe_id"] == recipe]
        built = [row for row in attempts if row["result"] == "built"]
        last = (built or attempts or [None])[-1]

        row = {
            "ref": ref,
            "published": release["published_at"][:10],
            "commit": release["commit"],
            "family": release["family_id"],
            "rust_pin": surveyed.get("rust_pin", ""),
            "route": status,
            "recipe": recipe,
            "build": "not built",
            "binary_sha256": "",
            "verification": "none",
            "detail": "",
        }
        if last is not None and last["result"] == "built":
            row.update(build="built", binary_sha256=last["binary_sha256"],
                       verification="static", detail=last["detail"])
        elif last is not None:
            row.update(build=f"failed at {last['stage']}", detail=last["detail"])
        elif status in NO_RECIPE:
            obstacle = surveyed.get("detail", "").strip()
            row["detail"] = NO_RECIPE[status] + (
                f"; staging stops at: {obstacle}" if obstacle else ""
            )
        else:
            row["detail"] = "recipe exists; not built yet"

        done = physical.get(ref)
        if done:
            if row["binary_sha256"] == done["binary_sha256"]:
                row.update(verification="physical", detail=done["note"])
            elif not row["binary_sha256"]:
                # No build with today's recipe is in the ledgers: the binary
                # that ran on the Mac was made before the recipe changed.
                row.update(binary_sha256=done["binary_sha256"], verification="physical",
                           build="built earlier", detail=done["note"])
            else:
                row["detail"] = (
                    f"{row['detail']}; an earlier build {done['binary_sha256'][:12]} "
                    f"is complete on the Mac ({done['note']})"
                ).lstrip("; ")
        report.append(row)
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--routes", required=True, type=Path)
    parser.add_argument("--survey", action="append", default=[], type=Path)
    parser.add_argument("--ledger", action="append", default=[], type=Path)
    parser.add_argument("--physical", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = build_report(args)
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        print(f"release-status-report: {exc}", file=sys.stderr)
        return 1
    with args.output.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, FIELDS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(report)
    counts: dict[str, int] = {}
    for row in report:
        key = f"{row['build']}, {row['verification']}"
        counts[key] = counts.get(key, 0) + 1
    print(f"{len(report)} final releases")
    for key in sorted(counts):
        print(f"  {counts[key]:3d}  {key}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
