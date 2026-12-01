#!/usr/bin/env python3
"""Send 32-bit macOS down the "other platform" path of single source files.

Some Codex sources ask macOS a question through AppKit or Foundation and
have a fallback for platforms they cannot ask. On Mac OS X 10.6 the question
itself can end the process: ``-[NSWorkspace
accessibilityDisplayShouldReduceMotion]`` and ``isVoiceOverEnabled`` do not
exist there, and sending an unknown selector raises an Objective-C exception
that nothing catches. Narrowing every ``target_os = "macos"`` predicate of
such a file to ``all(target_os = "macos", not(target_arch = "x86"))`` makes
the i686 build take the file's own fallback and leaves every other target
unchanged.

Unlike exclude-x86-from-macos-cfg.py this touches only the named files of a
crate, not its manifest: the crate keeps its other macOS code. A file is
refused unless it has such a fallback, because without one the narrowed
build would have nothing to compile.

    exclude-x86-from-macos-files.py CRATE src/a.rs [src/b.rs ...]
"""

from __future__ import annotations

import argparse
from pathlib import Path, PurePosixPath
import re
import sys


PREDICATE = 'target_os = "macos"'
NARROWED = 'all(target_os = "macos", not(target_arch = "x86"))'
# An item compiled where none of the listed platforms is the target.
FALLBACK = re.compile(r"#\[cfg\(not\(any\((?P<platforms>[^\[\]]*?)\)\)\)\]")


class RewriteError(ValueError):
    pass


def narrowed(path: Path) -> tuple[str, int]:
    text = path.read_bytes().decode("utf-8")
    if "target_arch" in text:
        raise RewriteError(f"{path}: already distinguishes architectures; review by hand")
    count = text.count(PREDICATE)
    fallbacks = sum(
        PREDICATE in match.group("platforms") for match in FALLBACK.finditer(text)
    )
    if not fallbacks:
        raise RewriteError(
            f"{path}: no #[cfg(not(any(...)))] fallback names macOS, so 32-bit macOS "
            "would be left with nothing"
        )
    if count <= fallbacks:
        raise RewriteError(f"{path}: no code is selected with {PREDICATE}")
    return text.replace(PREDICATE, NARROWED), count


def rewrite(crate: Path, files: list[str]) -> list[tuple[str, int]]:
    if not (crate / "Cargo.toml").is_file():
        raise RewriteError(f"{crate}: not a crate")
    if len(set(files)) != len(files):
        raise RewriteError("a file is named twice")
    edits: list[tuple[Path, str, str, int]] = []
    for raw in files:
        pure = PurePosixPath(raw)
        if pure.is_absolute() or ".." in pure.parts or pure.suffix != ".rs" or pure.parts[:1] != ("src",):
            raise RewriteError(f"{raw}: name a Rust source below the crate's src/")
        path = crate.joinpath(*pure.parts)
        if not path.is_file() or path.is_symlink():
            raise RewriteError(f"{path}: no such source file")
        text, count = narrowed(path)
        edits.append((path, raw, text, count))
    for path, _, text, _ in edits:
        path.write_bytes(text.encode("utf-8"))
    return [(raw, count) for _, raw, _, count in edits]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("crate", type=Path, help="crate directory, e.g. codex-rs/tui")
    parser.add_argument("files", nargs="+", help="sources relative to the crate, e.g. src/a.rs")
    args = parser.parse_args(argv)
    try:
        edits = rewrite(args.crate, args.files)
    except (RewriteError, OSError, UnicodeError) as exc:
        print(f"exclude-x86-from-macos-files: {exc}", file=sys.stderr)
        return 1
    for raw, count in edits:
        print(f"{count:3d}  {raw}")
    total = sum(count for _, count in edits)
    print(f"narrowed {total} macOS predicates in {len(edits)} files of {args.crate.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
