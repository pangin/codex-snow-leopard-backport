#!/usr/bin/env python3
"""Make a crate treat 32-bit macOS as a platform without its native backend.

Some Codex crates bind macOS frameworks that have no 32-bit form. Their
sources select that code with ``target_os = "macos"``; narrowing every such
predicate, and the matching dependency table, to
``all(target_os = "macos", not(target_arch = "x86"))`` sends i686 builds down
the crate's existing "unsupported platform" path and leaves every other
target unchanged.

The edit is the same for each release, but the surrounding lines are not, so a
context patch has to be redone whenever upstream reshuffles a file. This
applies it by rule and fails if the crate does not look as expected.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


PREDICATE = 'target_os = "macos"'
NARROWED = 'all(target_os = "macos", not(target_arch = "x86"))'
DEPENDENCY_TABLE = "[target.'cfg(" + PREDICATE + ")'.dependencies]"


class RewriteError(ValueError):
    pass


def rewrite(crate: Path) -> list[tuple[Path, int]]:
    manifest = crate / "Cargo.toml"
    sources = sorted((crate / "src").rglob("*.rs"))
    if not manifest.is_file() or not sources:
        raise RewriteError(f"{crate}: not a crate with a Cargo.toml and src/*.rs")

    edits: list[tuple[Path, str, int]] = []
    for path in (manifest, *sources):
        text = path.read_bytes().decode("utf-8")
        if NARROWED in text or "target_arch" in text:
            raise RewriteError(f"{path}: already distinguishes architectures; review by hand")
        count = text.count(PREDICATE)
        if count:
            edits.append((path, text.replace(PREDICATE, NARROWED), count))

    manifest_text = manifest.read_bytes().decode("utf-8")
    if manifest_text.count(DEPENDENCY_TABLE) != 1 or manifest_text.count(PREDICATE) != 1:
        raise RewriteError(f"{manifest}: expected exactly one {DEPENDENCY_TABLE} table")
    if not any(path.suffix == ".rs" for path, _, _ in edits):
        raise RewriteError(f"{crate}: no source selects macOS code with {PREDICATE}")

    for path, text, _ in edits:
        path.write_bytes(text.encode("utf-8"))
    return [(path, count) for path, _, count in edits]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("crate", type=Path, help="crate directory, e.g. codex-rs/user-verification")
    args = parser.parse_args(argv)
    try:
        edits = rewrite(args.crate)
    except (RewriteError, OSError, UnicodeError) as exc:
        print(f"exclude-x86-from-macos-cfg: {exc}", file=sys.stderr)
        return 1
    for path, count in edits:
        print(f"{count:3d}  {path.relative_to(args.crate).as_posix()}")
    total = sum(count for _, count in edits)
    print(f"narrowed {total} macOS predicates in {len(edits)} files of {args.crate.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
