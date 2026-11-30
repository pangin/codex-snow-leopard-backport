#!/usr/bin/env python3
"""Bind a release's Cargo.lock to the locally patched crates without re-resolving.

The staged manifest replaces a few registry crates with audited local paths.
``cargo update --offline -p`` accepts that, but it also unlocks everything
those crates depend on and resolves it again against whatever happens to be
downloaded, so the result drifts from the versions the release shipped with.

``list``    prints the name@version of every path crate that the workspace
            manifest substitutes for a crates.io package.
``rewrite`` takes the release's own lock and only drops the registry source
            of those packages, which is how Cargo records a path replacement.
``verify``  proves that a lock, after Cargo has normalised it, still agrees
            with the release's lock everywhere else.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
import tomllib


REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
SPEC_RE = re.compile(r"([A-Za-z0-9_-]+)@([0-9A-Za-z.+-]+)\Z")
PACKAGE_HEADER = "[[package]]\n"
# A workspace member is identified by name alone: the release lock records it
# at a placeholder version and Cargo rewrites that to the released one.
MEMBER = "member"
CRATE = "crate"


class LockError(ValueError):
    pass


def read_toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise LockError(f"{path}: {exc}") from exc


def parse_specs(specs: list[str]) -> set[tuple[str, str]]:
    result: set[tuple[str, str]] = set()
    for spec in specs:
        match = SPEC_RE.fullmatch(spec)
        if match is None:
            raise LockError(f"invalid package spec {spec!r}; expected name@version")
        result.add((match.group(1), match.group(2)))
    if len(result) != len(specs):
        raise LockError("package specs must be unique")
    return result


def local_crates(manifest: Path) -> list[str]:
    """Return name@version for each path entry under [patch.crates-io]."""
    patches = read_toml(manifest).get("patch", {}).get("crates-io", {})
    specs: list[str] = []
    for key, value in patches.items():
        if not isinstance(value, dict) or "path" not in value:
            continue
        crate_manifest = manifest.parent / value["path"] / "Cargo.toml"
        package = read_toml(crate_manifest).get("package", {})
        name, version = package.get("name"), package.get("version")
        if name != value.get("package", key):
            raise LockError(f"{crate_manifest}: package is {name!r}, patch names {key!r}")
        if not isinstance(version, str):
            raise LockError(f"{crate_manifest}: package version is not a literal string")
        specs.append(f"{name}@{version}")
    if not specs:
        raise LockError(f"{manifest}: no path entries under [patch.crates-io]")
    parse_specs(specs)
    return sorted(specs)


def rewrite(release_lock: Path, output: Path, specs: set[tuple[str, str]]) -> None:
    if not specs:
        raise LockError("rewrite needs at least one name@version")
    text = release_lock.read_text(encoding="utf-8")
    first = text.find(PACKAGE_HEADER)
    if first < 0:
        raise LockError(f"{release_lock}: no packages")
    blocks = text[first:].split(PACKAGE_HEADER)[1:]
    # Tables after the last package ([metadata], [[patch.unused]]) are not
    # part of that package.
    trailer = ""
    tail = re.search(r"(?m)^\[", blocks[-1])
    if tail:
        blocks[-1], trailer = blocks[-1][: tail.start()], blocks[-1][tail.start() :]

    remaining = set(specs)
    for index, block in enumerate(blocks):
        name = re.search(r'(?m)^name = "([^"\n]*)"$', block)
        version = re.search(r'(?m)^version = "([^"\n]*)"$', block)
        if name is None or version is None:
            raise LockError(f"{release_lock}: package without a name or version")
        identity = (name.group(1), version.group(1))
        if identity not in specs:
            continue
        label = f"{identity[0]}@{identity[1]}"
        if identity not in remaining:
            raise LockError(f"{label} is locked more than once")
        stripped, count = re.subn(r'(?m)^(?:source|checksum) = "[^"\n]*"\n', "", block)
        if count != 2 or f'source = "{REGISTRY}"\n' not in block:
            raise LockError(f"{label} is not a crates.io package in the release lock")
        blocks[index] = stripped
        remaining.discard(identity)
    if remaining:
        missing = ", ".join(sorted(f"{name}@{version}" for name, version in remaining))
        raise LockError(f"not present in the release lock: {missing}")

    rewritten = text[:first] + "".join(PACKAGE_HEADER + block for block in blocks) + trailer
    output.write_text(rewritten, encoding="utf-8", newline="\n")
    # The edit is textual; prove structurally that it did nothing else.
    problems, _ = compare(release_lock, output, specs)
    if problems:
        raise LockError("rewrite changed more than the named packages: " + "; ".join(problems))


class Lock:
    """A lock file with every dependency resolved to the package it names."""

    def __init__(self, path: Path, specs: set[tuple[str, str]]):
        data = read_toml(path)
        self.path = path
        self.unused_patches = bool(data.get("patch", {}).get("unused"))
        self.packages: dict[tuple, dict] = {}
        by_name: dict[str, list[dict]] = {}
        for package in data.get("package", []):
            name, version = package.get("name"), package.get("version")
            if not isinstance(name, str) or not isinstance(version, str):
                raise LockError(f"{path}: package without a name or version")
            source = package.get("source")
            local = source is None and (name, version) in specs
            # A replaced crate keeps the identity it has in the release lock.
            key = (
                (MEMBER, name)
                if source is None and not local
                else (CRATE, name, version, REGISTRY if local else source)
            )
            if key in self.packages:
                raise LockError(f"{path}: {name} {version} is locked more than once")
            package = dict(package, key=key, local=local)
            self.packages[key] = package
            by_name.setdefault(name, []).append(package)
        for package in self.packages.values():
            package["edges"] = frozenset(
                self._resolve(by_name, package, dependency)
                for dependency in package.get("dependencies", [])
            )

    def _resolve(self, by_name: dict[str, list[dict]], package: dict, dependency: str) -> tuple:
        # Cargo writes "name", "name version" or "name version (source)",
        # using the shortest form that is unambiguous in this lock.
        name, _, rest = dependency.partition(" ")
        version, _, source = rest.partition(" ")
        candidates = by_name.get(name, [])
        if version:
            candidates = [c for c in candidates if c["version"] == version]
        if source:
            candidates = [c for c in candidates if "(" + str(c.get("source")) + ")" == source]
        if len(candidates) != 1:
            owner = package["name"]
            raise LockError(
                f"{self.path}: {owner} depends on {dependency!r}, "
                f"which names {len(candidates)} packages"
            )
        return candidates[0]["key"]


def describe(key: tuple) -> str:
    return key[1] if key[0] == MEMBER else f"{key[1]} {key[2]}"


def compare(
    release_lock: Path, lock: Path, specs: set[tuple[str, str]]
) -> tuple[list[str], list[str]]:
    """Return (differences the local crates do not explain, packages dropped)."""
    before, after = Lock(release_lock, set()), Lock(lock, specs)
    problems: list[str] = []
    if after.unused_patches:
        problems.append("a [patch] entry is unused, so a local crate is not in the graph")

    for key, package in sorted(after.packages.items()):
        label = describe(key)
        original = before.packages.get(key)
        if original is None:
            problems.append(f"added {label}")
            continue
        gained = sorted(describe(edge) for edge in package["edges"] - original["edges"])
        lost = sorted(describe(edge) for edge in original["edges"] - package["edges"])
        if gained:
            problems.append(f"{label} gained " + ", ".join(gained))
        if key[0] == MEMBER or package["local"]:
            # Staging owns these manifests and may drop a dependency.
            continue
        if lost:
            problems.append(f"{label} lost " + ", ".join(lost))
        if (package.get("source"), package.get("checksum")) != (
            original.get("source"),
            original.get("checksum"),
        ):
            problems.append(f"{label} changed its source or checksum")

    local = {(p["name"], p["version"]) for p in after.packages.values() if p["local"]}
    for name, version in sorted(specs - local):
        problems.append(f"{name} {version} is not bound to a local path")
    dropped = sorted(describe(key) for key in before.packages.keys() - after.packages.keys())
    return problems, dropped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list")
    listing.add_argument("--manifest", required=True, type=Path, help="workspace Cargo.toml")
    for name in ("rewrite", "verify"):
        command = commands.add_parser(name)
        command.add_argument("--release-lock", required=True, type=Path)
        command.add_argument(
            "--lock", required=True, type=Path, help="lock to write (rewrite) or check (verify)"
        )
        command.add_argument("packages", nargs="*", metavar="name@version")
    args = parser.parse_args(argv)
    try:
        if args.command == "list":
            print("\n".join(local_crates(args.manifest)))
            return 0
        specs = parse_specs(args.packages)
        if args.command == "rewrite":
            rewrite(args.release_lock, args.lock, specs)
            return 0
        problems, dropped = compare(args.release_lock, args.lock, specs)
    except (LockError, OSError, UnicodeError) as exc:
        print(f"lock-local-crates: {exc}", file=sys.stderr)
        return 2
    if problems:
        print("lock-local-crates: the lock drifted from the release lock:", file=sys.stderr)
        for problem in problems:
            print(f"  {problem}", file=sys.stderr)
        return 1
    print(f"lock agrees with the release lock apart from {len(specs)} local crates")
    if dropped:
        print("no longer referenced: " + ", ".join(dropped))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
