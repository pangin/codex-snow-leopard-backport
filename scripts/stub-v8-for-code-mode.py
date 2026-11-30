#!/usr/bin/env python3
"""Take V8 out of a Codex release whose CLI links it for code mode.

From 0.117 to 0.146 ``codex-core`` depends on ``codex-code-mode``, which runs
JavaScript in V8 inside the CLI process. V8 has no 32-bit Intel macOS build,
so those releases cannot be linked for Mac OS X 10.6 as they are. This makes
the smallest change that lets the rest of the CLI build:

- ``code-mode/src/runtime/mod.rs`` keeps its message and request types, and
  ``spawn_runtime`` keeps its signature but returns an error instead of
  starting an isolate. Everything that drove the isolate goes: the function's
  body, the items after it and the submodules they used.
- The ``v8`` crate is replaced by ``patches/older/v8-stub``, which only spells
  the few names the remaining code still mentions. It keeps the real crate's
  features and dependency declarations, so that the rest of the dependency
  graph resolves exactly as the release locked it, but it has no build script
  and nothing to download.

Code mode then reports that it is unavailable when a cell is run; nothing
else in the CLI uses V8.

    stub-v8-for-code-mode.py check --repository DIR --commit OID
    stub-v8-for-code-mode.py apply --repository DIR --commit OID \
        --v8-manifest FILE --stand-in DIR

``check`` only reads the commit and says whether the rule fits it. ``apply``
makes the same checks and then edits the checkout, which must be that commit,
and writes the stand-in for the ``v8`` crate whose manifest it is given.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib


RUNTIME = "codex-rs/code-mode/src/runtime/mod.rs"
RUNTIME_DIR = "codex-rs/code-mode/src/runtime"
MARKER = "pub(crate) fn spawn_runtime("
SIGNATURE_RE = re.compile(r"pub\(crate\) fn spawn_runtime\(.*\) -> Result<.*\bString,? ?> \{")
V8_PATH_RE = re.compile(r"\bv8::[A-Za-z0-9_]+(?:::[A-Za-z0-9_]+)*")
# What patches/older/v8-stub/lib.rs provides, as the sources spell it.
STUB_NAMES = frozenset(
    {
        "v8::IsolateHandle",
        "v8::Platform",
        "v8::SharedRef",
        "v8::UniqueRef",
        "v8::V8::initialize",
        "v8::V8::initialize_platform",
        "v8::V8::set_flags_from_string",
        "v8::icu::set_common_data_77",
        "v8::new_default_platform",
    }
)
STUB_BODY = (
    "    // Snow Leopard backport: V8 has no 32-bit Intel macOS build, so there\n"
    "    // is no runtime to start. Code mode reports that instead of running.\n"
    '    Err("code mode is unavailable in this build: V8 has no 32-bit Intel macOS build".to_string())\n'
    "}\n"
)
MESSAGE = "code mode is unavailable in this build"


class StubError(ValueError):
    pass


class Release:
    """The files of one commit, read with Git and never from a working copy."""

    def __init__(self, repository: Path, commit: str):
        self.repository = repository
        self.commit = commit

    def git(self, *arguments: str, ok: tuple[int, ...] = (0,)) -> str:
        process = subprocess.run(
            ["git", "-C", str(self.repository), *arguments],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
        if process.returncode not in ok:
            raise StubError(f"git {arguments[0]} failed: {process.stderr.strip()}")
        return process.stdout

    def read(self, path: str) -> str | None:
        process = subprocess.run(
            ["git", "-C", str(self.repository), "show", f"{self.commit}:{path}"],
            capture_output=True, check=False,
        )
        if process.returncode != 0:
            return None
        return process.stdout.decode("utf-8")

    def v8_names_outside_the_runtime(self) -> set[str]:
        # Everything that is compiled into the CLI except the code that goes.
        # The V8 experiment crate is not part of the CLI and tests are not built.
        found = self.git(
            "grep", "-h", "-o", "-E", r"\bv8::[A-Za-z0-9_]+(::[A-Za-z0-9_]+)*", self.commit, "--",
            "codex-rs/*.rs",
            f":(exclude){RUNTIME_DIR}/*",
            ":(exclude)codex-rs/v8-poc/*",
            ":(exclude)*tests.rs",
            ":(exclude)codex-rs/*/tests/*",
            ok=(0, 1),
        )
        return set(found.split())


def rewrite_runtime(text: str) -> tuple[str, list[str]]:
    """Return the stubbed runtime module and the submodules it no longer has."""
    lines = text.splitlines(keepends=True)
    starts = [index for index, line in enumerate(lines) if line.startswith(MARKER)]
    if len(starts) != 1:
        raise StubError(f"{RUNTIME} declares spawn_runtime {len(starts)} times, expected once")
    start = starts[0]
    end = next(
        (index for index in range(start, len(lines)) if lines[index].rstrip().endswith("{")), None
    )
    if end is None:
        raise StubError(f"{RUNTIME}: spawn_runtime has no body")
    signature = "".join(lines[start : end + 1])
    if SIGNATURE_RE.fullmatch(" ".join(signature.split())) is None:
        raise StubError(f"{RUNTIME}: spawn_runtime does not return Result<_, String>")

    dropped: list[str] = []
    kept: list[str] = []
    for line in lines[:start]:
        module = re.fullmatch(r"mod ([a-z_][a-z0-9_]*);\s*", line)
        if module:
            dropped.append(module.group(1))
            continue
        kept.append(line)
    # An import from a submodule that is gone would not resolve.
    prefix: list[str] = []
    for line in kept:
        imported = re.match(r"\s*(?:pub(?:\([a-z]+\))? )?use (?:self::)?([a-z_][a-z0-9_]*)::", line)
        if imported and imported.group(1) in dropped:
            if not line.rstrip().endswith(";"):
                raise StubError(f"{RUNTIME}: an import from {imported.group(1)} spans several lines")
            continue
        prefix.append(line)

    stubbed = "".join(prefix) + "#[allow(unused_variables)]\n" + signature + STUB_BODY
    unknown = sorted(set(V8_PATH_RE.findall(stubbed)) - STUB_NAMES)
    if unknown:
        raise StubError(f"{RUNTIME} still needs {', '.join(unknown)} from V8 before spawn_runtime")
    return stubbed, dropped


def check(release: Release) -> tuple[str, list[str]]:
    text = release.read(RUNTIME)
    if text is None:
        raise StubError(f"the release has no {RUNTIME}")
    stubbed, dropped = rewrite_runtime(text)
    for module in dropped:
        source = release.read(f"{RUNTIME_DIR}/{module}.rs")
        if source is None:
            source = release.read(f"{RUNTIME_DIR}/{module}/mod.rs")
        # Only code that drives V8 may go; anything else would be missed.
        if source is None or "v8::" not in source:
            raise StubError(f"{RUNTIME_DIR}/{module} is not V8 code, so it cannot simply be dropped")
    unknown = sorted(release.v8_names_outside_the_runtime() - STUB_NAMES)
    if unknown:
        raise StubError("the stand-in does not provide " + ", ".join(unknown))
    return stubbed, dropped


def toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else json.dumps(key)


def toml_value(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (str, int)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        inner = ", ".join(f"{toml_key(key)} = {toml_value(item)}" for key, item in value.items())
        return "{ " + inner + " }" if inner else "{}"
    raise StubError(f"the v8 manifest holds a value this script cannot write: {value!r}")


def toml_table(header: str, table: dict[str, object]) -> list[str]:
    return [f"[{header}]", *(f"{toml_key(key)} = {toml_value(value)}" for key, value in table.items()), ""]


def stub_manifest(manifest: dict) -> tuple[str, str]:
    """Return the stand-in's manifest and the crate version it stands in for."""
    package = manifest.get("package", {})
    if package.get("name") != "v8" or not isinstance(package.get("version"), str):
        raise StubError("the staged crate is not the v8 crate")
    version = package["version"]
    lines = toml_table("package", {
        "name": "v8",
        "version": version,
        "edition": package.get("edition", "2021"),
        "description": "Stand-in for rusty_v8 on 32-bit Intel macOS; see src/lib.rs",
        # The real crate's build script downloads or builds the engine.
        "build": False,
        "autobins": False,
        "autoexamples": False,
        "autotests": False,
        "autobenches": False,
    })
    lines += toml_table("lib", {"path": "src/lib.rs"})
    lines += toml_table("features", manifest.get("features", {}))
    # What the release's lock records about this crate stays true: the same
    # dependencies with the same features, although nothing here uses them.
    for kind in ("dependencies", "build-dependencies"):
        if manifest.get(kind):
            lines += toml_table(kind, manifest[kind])
    for target, tables in manifest.get("target", {}).items():
        for kind in ("dependencies", "build-dependencies"):
            if tables.get(kind):
                lines += toml_table(f"target.{json.dumps(target)}.{kind}", tables[kind])
    text = "\n".join(lines)
    try:
        written = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise StubError(f"the stand-in's manifest does not parse: {exc}") from exc
    for kind in ("features", "dependencies", "build-dependencies"):
        if written.get(kind, {}) != manifest.get(kind, {}):
            raise StubError(f"the stand-in's {kind} differ from the real crate's")
    return text, version


def write_stub_crate(real_manifest: Path, crate: Path, stub_source: Path) -> str:
    """Write the stand-in for the crate with this manifest; return its version."""
    manifest, version = stub_manifest(tomllib.loads(real_manifest.read_text(encoding="utf-8")))
    if crate.exists():
        raise StubError(f"{crate} exists already")
    (crate / "src").mkdir(parents=True)
    (crate / "Cargo.toml").write_text(manifest, encoding="utf-8", newline="\n")
    shutil.copyfile(stub_source, crate / "src" / "lib.rs")
    return version


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "apply"):
        command = commands.add_parser(name)
        command.add_argument("--repository", required=True, type=Path)
        command.add_argument("--commit", required=True)
        if name == "apply":
            command.add_argument("--v8-manifest", required=True, type=Path,
                                 help="Cargo.toml of the v8 crate the release locks")
            command.add_argument("--stand-in", required=True, type=Path,
                                 help="directory to write the stand-in crate to")
    args = parser.parse_args(argv)
    stub_source = Path(__file__).resolve().parents[1] / "patches" / "older" / "v8-stub" / "lib.rs"
    try:
        release = Release(args.repository, args.commit)
        stubbed, dropped = check(release)
        if args.command == "check":
            print("runtime submodules that go: " + (", ".join(dropped) or "none"))
            return 0
        head = release.git("rev-parse", "HEAD").strip()
        resolved = release.git("rev-parse", f"{args.commit}^{{commit}}").strip()
        if head != resolved:
            raise StubError(f"the checkout is at {head}, not at {resolved}")
        runtime = args.repository / RUNTIME
        if runtime.read_bytes().decode("utf-8") != release.read(RUNTIME):
            raise StubError(f"{RUNTIME} is not as released")
        version = write_stub_crate(args.v8_manifest, args.stand_in, stub_source)
        runtime.write_bytes(stubbed.encode("utf-8"))
    except (StubError, OSError, UnicodeError, tomllib.TOMLDecodeError) as exc:
        print(f"stub-v8-for-code-mode: {exc}", file=sys.stderr)
        return 1
    print(f"replaced V8 {version} by the stand-in; code mode reports that it is unavailable")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
