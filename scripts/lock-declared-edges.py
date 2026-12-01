#!/usr/bin/env python3
"""Add declared dependency edges to a release's Cargo.lock, and prove a lock has them.

The kit builds a release with the dependency graph the release locked.
Staging may still have to turn on a feature of a crate that the release leaves
off, when nothing else gives a 32-bit Mac OS X 10.6 build what it needs. The
packages such a feature uses are in the release's lock already, at the
versions the release chose, but the edges to them are not. Those edges are
declared one by one, and a build accepts exactly the declared ones:

``expect``  writes the release's lock with the declared edges added. The build
            then holds Cargo to that file the way it holds it to the release's
            own lock (lock-local-crates.py), so an edge nobody declared still
            stops the build, and so does a package the release did not lock.
``check``   proves that a lock has every declared edge, so a declaration that
            describes nothing stops the build as well.

An edge is written ``FROM@VERSION>TO@VERSION``. Both packages must be crates.io
packages of the release's lock at exactly those versions, TO must be the only
package of its name, and the edge must not be there yet.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
import tomllib


REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
EDGE_RE = re.compile(
    r"([A-Za-z0-9_-]+)@([0-9A-Za-z.+-]+)>([A-Za-z0-9_-]+)@([0-9A-Za-z.+-]+)\Z"
)
PACKAGE_HEADER = "[[package]]\n"
DEPENDENCIES_RE = re.compile(r'(?m)^dependencies = \[\n((?: "[^"\n]*",\n)*)\]\n')


class EdgeError(ValueError):
    pass


def parse_edges(texts: list[str]) -> list[tuple[str, str, str, str]]:
    edges = []
    for text in texts:
        match = EDGE_RE.fullmatch(text)
        if match is None:
            raise EdgeError(f"invalid edge {text!r}; expected FROM@VERSION>TO@VERSION")
        edges.append(match.groups())
    if not edges:
        raise EdgeError("no edge was declared")
    if len(set(edges)) != len(edges):
        raise EdgeError("an edge is declared twice")
    return edges


def packages_of(path: Path) -> list[dict]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")).get("package", [])
    except tomllib.TOMLDecodeError as exc:
        raise EdgeError(f"{path}: {exc}") from exc


def named(packages: list[dict], name: str) -> list[dict]:
    return [package for package in packages if package.get("name") == name]


def has_edge(package: dict, name: str, version: str) -> bool:
    """Whether a package's dependency list names NAME at VERSION.

    Cargo writes "name", "name version" or "name version (source)", using the
    shortest form that is unambiguous in the lock.
    """
    for dependency in package.get("dependencies", []):
        parts = dependency.split(" ")
        if parts[0] == name and (len(parts) == 1 or parts[1] == version):
            return True
    return False


def registry_package(packages: list[dict], name: str, version: str, path: Path) -> dict:
    found = [p for p in named(packages, name) if p.get("version") == version]
    if len(found) != 1:
        raise EdgeError(f"{path}: {name} {version} is locked {len(found)} times")
    if found[0].get("source") != REGISTRY:
        raise EdgeError(f"{path}: {name} {version} is not a crates.io package")
    return found[0]


def expect(release_lock: Path, output: Path, edges: list[tuple[str, str, str, str]]) -> None:
    packages = packages_of(release_lock)
    additions: dict[tuple[str, str], list[str]] = {}
    for source, source_version, target, target_version in edges:
        package = registry_package(packages, source, source_version, release_lock)
        registry_package(packages, target, target_version, release_lock)
        if len(named(packages, target)) != 1:
            raise EdgeError(
                f"{release_lock}: {target} is locked at several versions; "
                "an edge to it cannot be declared by name"
            )
        if has_edge(package, target, target_version):
            raise EdgeError(f"{source} {source_version} already depends on {target} in the release's lock")
        additions.setdefault((source, source_version), []).append(target)

    text = release_lock.read_text(encoding="utf-8")
    first = text.find(PACKAGE_HEADER)
    if first < 0:
        raise EdgeError(f"{release_lock}: no packages")
    blocks = text[first:].split(PACKAGE_HEADER)[1:]
    remaining = dict(additions)
    for index, block in enumerate(blocks):
        name = re.search(r'(?m)^name = "([^"\n]*)"$', block)
        version = re.search(r'(?m)^version = "([^"\n]*)"$', block)
        if name is None or version is None:
            raise EdgeError(f"{release_lock}: package without a name or version")
        gained = remaining.pop((name.group(1), version.group(1)), None)
        if gained is None:
            continue
        listed = DEPENDENCIES_RE.search(block)
        if listed is None:
            raise EdgeError(
                f"{release_lock}: {name.group(1)} {version.group(1)} has no dependency list "
                "written the way Cargo writes one"
            )
        entries = re.findall(r' "([^"\n]*)",\n', listed.group(1)) + gained
        # Cargo orders a list by package; for the names in a lock that is the
        # order of the entries as text.
        body = "".join(f' "{entry}",\n' for entry in sorted(entries))
        blocks[index] = (
            block[: listed.start()] + "dependencies = [\n" + body + "]\n" + block[listed.end():]
        )
    if remaining:
        raise EdgeError(f"{release_lock}: could not find the package blocks of {sorted(remaining)}")
    output.write_text(
        text[:first] + "".join(PACKAGE_HEADER + block for block in blocks),
        encoding="utf-8", newline="\n",
    )

    # The edit is textual; prove structurally that it added the edges and
    # changed nothing else.
    def identity(package: dict) -> tuple:
        return (package.get("name"), package.get("version"), package.get("source"))

    before = {identity(package): package for package in packages}
    after_packages = packages_of(output)
    after = {identity(package): package for package in after_packages}
    if len(after) != len(after_packages) or before.keys() != after.keys():
        raise EdgeError(f"{output}: the packages are not those of the release's lock")
    for key, package in after.items():
        original = before[key]
        wanted = list(original.get("dependencies", []))
        if key[2] == REGISTRY:
            wanted += additions.get((key[0], key[1]), [])
        if dict(package, dependencies=None) != dict(original, dependencies=None) or sorted(
            package.get("dependencies", [])
        ) != sorted(wanted):
            raise EdgeError(f"{output}: {key[0]} {key[1]} differs by more than the declared edges")


def check(lock: Path, edges: list[tuple[str, str, str, str]]) -> None:
    packages = packages_of(lock)
    missing = []
    for source, source_version, target, target_version in edges:
        found = [p for p in named(packages, source) if p.get("version") == source_version]
        targets = [p for p in named(packages, target) if p.get("version") == target_version]
        if len(found) != 1 or len(targets) != 1 or not has_edge(found[0], target, target_version):
            missing.append(f"{source}@{source_version}>{target}@{target_version}")
    if missing:
        raise EdgeError(f"{lock}: declared but not in the lock: " + ", ".join(missing))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    expecting = commands.add_parser("expect")
    expecting.add_argument("--release-lock", required=True, type=Path)
    expecting.add_argument("--output", required=True, type=Path)
    expecting.add_argument("edges", nargs="+", metavar="FROM@VERSION>TO@VERSION")
    checking = commands.add_parser("check")
    checking.add_argument("--lock", required=True, type=Path)
    checking.add_argument("edges", nargs="+", metavar="FROM@VERSION>TO@VERSION")
    args = parser.parse_args(argv)
    try:
        edges = parse_edges(args.edges)
        if args.command == "expect":
            expect(args.release_lock, args.output, edges)
            print(f"expected lock: the release's lock and {len(edges)} declared edges")
        else:
            check(args.lock, edges)
            print(f"the lock has the {len(edges)} declared edges")
    except (EdgeError, OSError, UnicodeError) as exc:
        print(f"lock-declared-edges: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
