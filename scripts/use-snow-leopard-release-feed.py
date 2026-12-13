#!/usr/bin/env python3
"""Point the update check of a Snow Leopard build at this kit's own releases.

Codex asks GitHub for the latest release of openai/codex when the TUI starts
and in `codex doctor`, and its notice sends the reader to openai/codex for the
download. The builds published there do not run on Mac OS X 10.6, so a notice
that names them is wrong on this target. This rule rewrites the four places
that name them to the releases of the backport repository instead. Releases
there are tagged like upstream (`rust-vX.Y.Z`, the upstream version the build
was made from), so the release's own tag parsing and version comparison stay
as they are.

The rule knows each literal and how often it appears; a file that differs is
refused, and `--check` only reports whether every file is as expected.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

FEED_REPOSITORY = "pangin/codex-snow-leopard-backport"

UPSTREAM_API = '"https://api.github.com/repos/openai/codex/releases/latest"'
UPSTREAM_PAGE = '"https://github.com/openai/codex/releases/latest"'
UPSTREAM_HOME = '"https://github.com/openai/codex"'
UPSTREAM_HINT = '"See https://github.com/openai/codex for installation options."'

FEED_API = f'"https://api.github.com/repos/{FEED_REPOSITORY}/releases/latest"'
FEED_PAGE = f'"https://github.com/{FEED_REPOSITORY}/releases/latest"'
FEED_HINT = f'"See https://github.com/{FEED_REPOSITORY}/releases/latest for installation options."'

# file (relative to codex-rs) -> [(old, new, expected count)]
REWRITES: dict[str, list[tuple[str, str, int]]] = {
    "tui/src/updates.rs": [(UPSTREAM_API, FEED_API, 1)],
    "cli/src/doctor/updates.rs": [(UPSTREAM_API, FEED_API, 1)],
    "tui/src/update_prompt.rs": [(UPSTREAM_PAGE, FEED_PAGE, 1)],
    "tui/src/history_cell/notices.rs": [
        (UPSTREAM_PAGE, FEED_PAGE, 2),
        (UPSTREAM_HOME, FEED_PAGE, 1),
        (UPSTREAM_HINT, FEED_HINT, 1),
    ],
}


def plan(codex_rs: Path) -> dict[Path, bytes]:
    """Return the rewritten contents, or raise ValueError naming the first mismatch."""
    result: dict[Path, bytes] = {}
    for relative, rewrites in REWRITES.items():
        path = codex_rs / relative
        if not path.is_file():
            raise ValueError(f"missing {relative}")
        text = path.read_bytes().decode("utf-8")
        for old, new, expected in rewrites:
            found = text.count(old)
            if found != expected:
                raise ValueError(f"{relative} names {old} {found} times, expected {expected}")
            text = text.replace(old, new)
        # npm package names (@openai/codex) stay; no upstream release URL may.
        for leftover in ("repos/openai/codex", "github.com/openai/codex"):
            if leftover in text:
                raise ValueError(f"{relative} still names {leftover} after the rewrite")
        result[path] = text.encode("utf-8")
    return result


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only check that every file is as expected")
    parser.add_argument("codex_rs", type=Path, help="the codex-rs directory of a Codex checkout")
    args = parser.parse_args(argv)
    try:
        rewritten = plan(args.codex_rs)
    except ValueError as error:
        print(f"use-snow-leopard-release-feed: {error}", file=sys.stderr)
        return 1
    if args.check:
        print(f"release_feed={FEED_REPOSITORY}")
        return 0
    for path, content in rewritten.items():
        path.write_bytes(content)
    print(f"update check and notices point at {FEED_REPOSITORY} releases")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
