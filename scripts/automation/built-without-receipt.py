#!/usr/bin/env python3
"""List the builds of a ledger that have not been run on the Mac yet.

    built-without-receipt.py KIT_ROOT LEDGER [REF ...]

Prints "ref<TAB>binary sha256<TAB>artifact directory" for the latest build of
each release that was made with the recipe the registry names today and has no
receipt in KIT_ROOT/artifacts/receipts, oldest release first. Builds made with
an earlier version of a recipe are history and are not listed: the recorder
would refuse them. With REFs, only those releases are considered.

A receipt is the receipt of one binary. The one a release has from a build
made with an earlier version of its recipe says nothing about the build of
today, which is listed until it has its own.
"""
import csv
import json
import pathlib
import sys


def version(ref):
    return tuple(int(part) for part in ref[len("rust-v"):].split("."))


def receipt_binary(path):
    """The digest of the binary a receipt is for, or nothing."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))["binary"]["sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def main(argv):
    if len(argv) < 3:
        print(__doc__, file=sys.stderr)
        return 2
    kit = pathlib.Path(argv[1])
    ledger = pathlib.Path(argv[2])
    wanted = set(argv[3:])
    registry = json.loads((kit / "scripts/automation/backport-recipes.json").read_text(encoding="utf-8"))
    current = {recipe["recipe_id"]: recipe["recipe_digest"] for recipe in registry["recipes"]}
    latest = {}
    with ledger.open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            if row.get("result") != "built":
                continue
            if current.get(row.get("recipe_id", "")) != row.get("recipe_digest"):
                continue
            latest[row["ref"]] = row
    for ref in sorted(latest, key=version):
        if wanted and ref not in wanted:
            continue
        row = latest[ref]
        if receipt_binary(kit / "artifacts" / "receipts" / f"{ref}-physical.json") == row["binary_sha256"]:
            continue
        print(f"{ref}\t{row['binary_sha256']}\t{row['artifact_dir']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
