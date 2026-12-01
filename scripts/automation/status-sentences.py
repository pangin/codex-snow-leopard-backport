#!/usr/bin/env python3
"""Rewrite the sentences in README.md and RELEASE_MATRIX.md that count releases.

The batches build for days, and how many releases are built, run on the Mac
or gated changes with every one of them. Those counts are not typed into the
documents: they stand between markers,

    <!-- NAME:begin -->...<!-- NAME:end -->

and this writes them from the tables the other tools generate:

    rust-release-status.tsv              release-status-report.py
    rust-release-physical.tsv            physical-rows.py
    scripts/automation/canary-gates.json import-physical-canary-gates.py

    status-sentences.py [--root KIT] [--check]

With --check nothing is written; the exit status is 1 when a document does
not say what the tables say.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import re
import sys


FINAL = re.compile(r"rust-v([0-9]+)\.([0-9]+)\.([0-9]+)\Z")
NUMBER_WORDS = ("No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
                "Eleven", "Twelve")


class SentenceError(ValueError):
    """The tables or the documents are not what this tool was written for."""


def version(ref: str) -> tuple[int, ...]:
    match = FINAL.fullmatch(ref)
    if match is None:
        raise SentenceError(f"not a final release: {ref}")
    return tuple(int(part) for part in match.groups())


def short(ref: str) -> str:
    return ref[len("rust-v"):]


def read_tsv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def spans(members: list[str], everything: list[str]) -> str:
    """Name the members as stretches of the ordered list they belong to.

    "0.2.0 to 0.44.0" is said only when every release between the two is a
    member; a release in between that is not breaks the stretch.
    """
    wanted = set(members)
    ordered = sorted(everything, key=version)
    stretches: list[list[str]] = []
    previous_was_member = False
    for ref in ordered:
        if ref in wanted:
            if previous_was_member:
                stretches[-1].append(ref)
            else:
                stretches.append([ref])
        previous_was_member = ref in wanted
    return ", ".join(
        short(stretch[0]) if len(stretch) == 1 else f"{short(stretch[0])} to {short(stretch[-1])}"
        for stretch in stretches
    )


def listed(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def count_word(count: int) -> str:
    return NUMBER_WORDS[count] if count < len(NUMBER_WORDS) else str(count)


def progress(rows: list[dict[str, str]], qualifier: str) -> str:
    """How far one track's releases have come, from their status rows."""
    refs = [row["ref"] for row in rows]
    built = [row["ref"] for row in rows if row["build"] == "built"]
    ran = [row["ref"] for row in rows if row["build"] == "built" and row["verification"] == "physical"]
    failed = [row["ref"] for row in rows if row["build"].startswith("failed")]
    if not built:
        text = f"None is built{qualifier} yet."
    else:
        text = f"Built{qualifier}: {len(built)} of {len(rows)} ({spans(built, refs)})"
        if len(ran) == len(built):
            text += ", all of them run on the Mac." if len(built) > 1 else ", and run on the Mac."
        elif ran:
            text += f"; run on the Mac: {len(ran)} ({spans(ran, refs)})."
        else:
            text += "; none of them has run on the Mac yet."
    if failed:
        text += (
            f" {len(failed)} did not build ({spans(failed, refs)}): "
            "`rust-release-status.tsv` has the step and the first error."
        )
    return text


def sentences(root: Path) -> dict[str, str]:
    status = read_tsv(root / "rust-release-status.tsv")
    physical = read_tsv(root / "rust-release-physical.tsv")
    gates = json.loads((root / "scripts/automation/canary-gates.json").read_text(encoding="utf-8"))["gates"]
    by_ref = {row["ref"]: row for row in status}
    tracks: dict[str, list[dict[str, str]]] = {"latest": [], "older": [], "family": []}
    for row in status:
        track = row["recipe"].split("-", 1)[0]
        if track not in tracks:
            raise SentenceError(f"{row['ref']}: no track for recipe {row['recipe']!r}")
        tracks[track].append(row)

    # A device run counts for the build of today's recipe only when the status
    # row says so; any other row of the physical table is an earlier binary.
    current: dict[str, list[str]] = {name: [] for name in tracks}
    earlier: list[str] = []
    for row in physical:
        ref = row["ref"]
        state = by_ref.get(ref)
        if state is None:
            raise SentenceError(f"{ref} has a device run and no status row")
        if (state["build"], state["verification"], state["binary_sha256"]) == (
                "built", "physical", row["binary_sha256"]):
            current[state["recipe"].split("-", 1)[0]].append(ref)
        else:
            earlier.append(ref)
    parts = []
    if current["latest"]:
        parts.append(
            f"{len(current['latest'])} of the latest track built with the current recipes "
            f"({spans(current['latest'], [row['ref'] for row in tracks['latest']])})"
        )
    if current["older"]:
        parts.append(
            f"{len(current['older'])} of the older track "
            f"({spans(current['older'], [row['ref'] for row in tracks['older']])})"
        )
    if current["family"]:
        parts.append(listed([f"`{ref}`" for ref in sorted(current["family"], key=version)]))
    if earlier:
        parts.append(
            ("an earlier binary of " if len(earlier) == 1 else "earlier binaries of ")
            + listed([short(ref) for ref in sorted(earlier, key=version)])
        )
    if physical:
        device_runs = (
            f"**{len(physical)} release{'s have' if len(physical) > 1 else ' has'} run on the Mac "
            "and reached the service**: " + listed(parts) + "."
        )
    else:
        device_runs = (
            "**No release has yet run on the Mac with the request to the API** "
            "that the device checks now include."
        )

    canaries = sorted((gate["canary_ref"] for gate in gates), key=version)
    ready = sum(1 for row in status if row["route"] == "ready")
    if gates:
        gate_sentence = (
            f"{count_word(len(gates))} recipe{'s have' if len(gates) > 1 else ' has'} a physical "
            f"canary and route{'' if len(gates) > 1 else 's'} {'their' if len(gates) > 1 else 'its'} "
            f"{ready} release{'s' if ready != 1 else ''} as `ready`; "
            f"the {'canaries are' if len(gates) > 1 else 'canary is'} "
            f"{listed([f'`{ref}`' for ref in canaries])}."
        )
    else:
        gate_sentence = (
            "No recipe has a physical canary yet, so every release routes as `canary_required`: "
            "a canary counts only when its run on the Mac included a request that the service answered."
        )
    return {
        "device-runs": device_runs,
        "gates": gate_sentence,
        "latest-progress": progress(tracks["latest"], " with the current recipes"),
        "older-progress": progress(tracks["older"], ""),
    }


def rewrite(text: str, name: str, sentence: str, path: Path) -> str:
    begin, end = f"<!-- {name}:begin -->", f"<!-- {name}:end -->"
    if text.count(begin) != 1 or text.count(end) != 1 or text.index(begin) > text.index(end):
        raise SentenceError(f"{path.name}: expected one {begin} ... {end}")
    head, rest = text.split(begin, 1)
    _, tail = rest.split(end, 1)
    return f"{head}{begin}{sentence}{end}{tail}"


PLACES = {
    "README.md": ("device-runs",),
    "RELEASE_MATRIX.md": ("gates", "latest-progress", "older-progress"),
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--check", action="store_true", help="write nothing; fail when a document is stale")
    args = parser.parse_args(argv)
    try:
        written = sentences(args.root)
        stale = []
        for name, markers in PLACES.items():
            path = args.root / name
            before = path.read_bytes().decode("utf-8")
            after = before
            for marker in markers:
                after = rewrite(after, marker, written[marker], path)
            if after != before:
                stale.append(name)
                if not args.check:
                    path.write_bytes(after.encode("utf-8"))
    except (SentenceError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f"status-sentences: {exc}", file=sys.stderr)
        return 2
    for marker in sorted(written):
        print(f"{marker}: {written[marker]}")
    if stale and args.check:
        print("stale: " + ", ".join(stale) + " (run status-sentences.py)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
