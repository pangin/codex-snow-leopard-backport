#!/usr/bin/env python3
"""Point a workspace's [patch.crates-io] table at locally staged crates.

    patch-local-crates.py --manifest codex-rs/Cargo.toml NAME [NAME ...]

For every NAME this adds ``NAME = { path = "patches/NAME" }`` to the
``[patch.crates-io]`` table of the workspace manifest, creating the table
when the release has none. The latest track does the same with context
patches, which only fit the manifests they were cut from; older releases
arrange that part of the manifest in too many ways for that.

The edit is textual so that the rest of the manifest stays byte for byte as
released, and it is then checked structurally: the manifest must parse to
exactly what it was before plus the new entries. A crate the release already
patches is refused rather than replaced.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
import tomllib


NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")
HEADER = "[patch.crates-io]"


class ManifestError(ValueError):
    pass


def add_local_crates(text: str, names: list[str], directory: str = "patches") -> str:
    if not names or len(set(names)) != len(names):
        raise ManifestError("name each local crate exactly once")
    for name in names:
        if NAME_RE.fullmatch(name) is None:
            raise ManifestError(f"invalid crate name {name!r}")
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"manifest does not parse: {exc}") from exc
    if "workspace" not in before:
        raise ManifestError("not a workspace manifest")
    existing = before.get("patch", {}).get("crates-io", {})
    taken = sorted(set(names) & set(existing))
    if taken:
        raise ManifestError("the release already patches " + ", ".join(taken))

    newline = "\r\n" if "\r\n" in text else "\n"
    entries = "".join(f'{name} = {{ path = "{directory}/{name}" }}{newline}' for name in names)
    lines = text.splitlines(keepends=True)
    headers = [index for index, line in enumerate(lines) if line.strip() == HEADER]
    if len(headers) > 1:
        raise ManifestError(f"more than one {HEADER} table")
    if headers:
        lines.insert(headers[0] + 1, entries)
        edited = "".join(lines)
    elif existing:
        # The table exists in a spelling this script does not edit.
        raise ManifestError(f"{HEADER} is not written as a plain table header")
    else:
        separator = "" if text.endswith(("\n", "\r\n")) or not text else newline
        edited = f"{text}{separator}{newline}{HEADER}{newline}{entries}"

    try:
        after = tomllib.loads(edited)
    except tomllib.TOMLDecodeError as exc:
        raise ManifestError(f"edited manifest does not parse: {exc}") from exc
    expected = dict(before)
    expected["patch"] = dict(before.get("patch", {}))
    expected["patch"]["crates-io"] = {
        **existing,
        **{name: {"path": f"{directory}/{name}"} for name in names},
    }
    if after != expected:
        raise ManifestError("the edit changed more than the new patch entries")
    return edited


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--manifest", required=True, type=Path, help="workspace Cargo.toml")
    parser.add_argument("names", nargs="+", metavar="NAME")
    args = parser.parse_args(argv)
    try:
        # Read and write bytes as they are: the manifest keeps its line ends.
        text = args.manifest.read_bytes().decode("utf-8")
        edited = add_local_crates(text, args.names)
        args.manifest.write_bytes(edited.encode("utf-8"))
    except (ManifestError, OSError, UnicodeError) as exc:
        print(f"patch-local-crates: {exc}", file=sys.stderr)
        return 1
    print(f"patched {len(args.names)} local crates into {args.manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
