#!/usr/bin/env python3
"""Rewrite a prerelease's notes once the device checks on the real Mac ran.

The notes publish-prerelease.sh writes carry a section between
``<!-- snow-leopard-device-check: pending -->`` and
``<!-- /snow-leopard-device-check -->``. This replaces it with what the device
checks found (RESULTS is run-device-checks.sh's results.tsv: a check name and
its status per line; 0 is a pass, ``not-in-this-release`` a check that does
not apply) and prints the new notes.

    device-check-notes.py passed BODY RESULTS [--older yes|no] --repo OWNER/NAME
    device-check-notes.py failed BODY RESULTS --repo OWNER/NAME
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SECTION_RE = re.compile(
    r"<!-- snow-leopard-device-check: pending -->\n.*?<!-- /snow-leopard-device-check -->",
    re.S,
)
OLDER_LINE = "This is an older release. The newest one is under [Latest](https://github.com/{repo}/releases/latest)."


def read_results(path: Path) -> list[tuple[str, str]]:
    rows = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            fields = line.rstrip("\r").split("\t")
            if len(fields) >= 2 and fields[0]:
                rows.append((fields[0], fields[1]))
    return rows


def names(rows: list[tuple[str, str]]) -> str:
    return ", ".join(f"`{name}`" for name, _ in rows)


def rewrite(outcome: str, body: str, rows: list[tuple[str, str]], older: bool, repo: str) -> str:
    body = body.replace("\r\n", "\n")
    if not SECTION_RE.search(body):
        raise ValueError("the notes have no pending device-check section")
    if outcome == "passed":
        ran = [row for row in rows if row[1] == "0"]
        absent = [row for row in rows if row[1] == "not-in-this-release"]
        other = [row for row in rows if row not in ran and row not in absent]
        if not ran or other:
            raise ValueError("results do not show every device check passing")
        text = (
            "On a 2006 MacBook Pro (i386, Mac OS X 10.6.8) this binary passed every "
            f"device check: {names(ran)}."
        )
        if absent:
            text += f" Not run, because this release does not have the feature: {names(absent)}."
        text += " Sign-in with a real account was not part of these checks."
        section = (
            "<!-- snow-leopard-device-check: passed -->\n"
            "## What was checked on a real Mac\n\n"
            f"{text}\n"
            "<!-- /snow-leopard-device-check -->"
        )
    else:
        bad = [row for row in rows if row[1] not in ("0", "not-in-this-release")]
        detail = (
            f"These checks failed: {', '.join(f'`{n}` ({s})' for n, s in bad)}."
            if bad
            else "The checks could not be completed."
        )
        section = (
            "<!-- snow-leopard-device-check: failed -->\n"
            "## Failed the device checks on a real Mac\n\n"
            "On a 2006 MacBook Pro (i386, Mac OS X 10.6.8) this build did not pass "
            f"the device checks, three times. {detail} It stays a prerelease; do not "
            "rely on it.\n"
            "<!-- /snow-leopard-device-check -->"
        )
    body = SECTION_RE.sub(lambda _: section, body, count=1)
    older_line = OLDER_LINE.format(repo=repo)
    if outcome == "passed" and older and older_line not in body:
        body = body.replace("\n## Files\n", f"\n{older_line}\n\n## Files\n", 1)
    return body.rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("outcome", choices=("passed", "failed"))
    parser.add_argument("body", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("--older", choices=("yes", "no"), default="no")
    parser.add_argument("--repo", required=True)
    args = parser.parse_args(argv)
    try:
        notes = rewrite(
            args.outcome,
            args.body.read_text(encoding="utf-8"),
            read_results(args.results),
            args.older == "yes",
            args.repo,
        )
    except (OSError, ValueError) as exc:
        print(f"device-check-notes: {exc}", file=sys.stderr)
        return 1
    sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
