#!/usr/bin/env python3
"""Drop the sub-second part of every file time below a Cargo target directory.

Cargo decides what is stale by comparing file times, and it sets some of them
itself: a build script's output, for example, is dated to the moment the
script started. A target directory on a Windows drive shared into a container
keeps the times a program sets to the whole second, but the times of ordinary
writes to the nanosecond. A build script compiled at 12:00:00.4 and run at
12:00:00.9 then has an output dated 12:00:00.0, older than the script itself,
and the next Cargo run rebuilds it and everything that depends on it, which
is nearly the whole graph.

Rounding every time down to the second restores the order: what was written
earlier is still not later. Nothing is made to look newer than it is, so a
source file that really changed is still noticed.

    settle-target-times.py TARGET_DIR
"""

from __future__ import annotations

import os
import sys


SECOND = 1_000_000_000
# Where a link's own time cannot be set, links are left alone.
NO_FOLLOW = {"follow_symlinks": False} if os.utime in os.supports_follow_symlinks else {}


def settle(root: str) -> int:
    changed = 0
    for directory, _subdirectories, files in os.walk(root):
        for name in files:
            path = os.path.join(directory, name)
            try:
                status = os.lstat(path)
                fraction = status.st_mtime_ns % SECOND
                if not fraction or (not NO_FOLLOW and os.path.islink(path)):
                    continue
                os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns - fraction), **NO_FOLLOW)
                changed += 1
            except FileNotFoundError:
                continue  # removed while walking
    return changed


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(f"usage: {argv[0]} TARGET_DIR", file=sys.stderr)
        return 2
    if not os.path.isdir(argv[1]):
        return 0  # nothing has been built yet
    settle(argv[1])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
