#!/usr/bin/env python3
"""Classify physical Codex ``rust-v*`` refs without changing a checkout.

The input is the TSV produced by ``inventory-rust-releases.sh``.  Source data
is read directly from Git objects with ``git cat-file``; the command never
checks out a ref, changes the index, or contacts a remote.
"""

from __future__ import annotations

import argparse
import csv
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any, Iterable, Mapping

try:
    import tomllib
except ModuleNotFoundError as exc:  # pragma: no cover - Python < 3.11
    raise SystemExit("classify-rust-releases.py requires Python 3.11 or newer") from exc


SCHEMA_VERSION = 1
MANIFEST_PATH = "codex-rs/Cargo.toml"
LOCK_PATH = "codex-rs/Cargo.lock"
DEPENDENCIES = ("ring", "aws-lc-sys", "mio", "tokio", "serial2")
PATCH_TARGETS = {
    "has_exec_server_no_follow_unix": "codex-rs/exec-server/src/no_follow/unix.rs",
    "has_rmcp_client_macos_stdio": "codex-rs/rmcp-client/src/macos_stdio.rs",
    "has_http_client_outbound_proxy_macos": (
        "codex-rs/http-client/src/outbound_proxy/macos.rs"
    ),
}

OUTPUT_FIELDS = (
    "schema_version",
    "ref",
    "inventory_tag_object",
    "tag_object",
    "inventory_commit",
    "peeled_commit",
    "tag_date",
    "classification_status",
    "has_cargo_workspace",
    "has_workspace_table",
    "has_workspace_version",
    "workspace_version",
    "cargo_manifest_blob",
    "has_cargo_lock",
    "cargo_lock_blob",
    "cargo_lock_sha256",
    "ring_versions",
    "aws_lc_sys_versions",
    "mio_versions",
    "tokio_versions",
    "serial2_versions",
    "has_exec_server_no_follow_unix",
    "has_rmcp_client_macos_stdio",
    "has_http_client_outbound_proxy_macos",
    "family_signature_sha256",
)

_OBJECT_ID_RE = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")


class GitReadError(RuntimeError):
    """A requested Git object could not be read."""


class GitReader:
    """Read physical refs and objects from one local Git repository.

    Object queries are served by two long-lived ``git cat-file`` processes.
    Besides avoiding thousands of process launches, walking trees by object ID
    lets us tell an absent path from a path whose promised object is not
    available locally.
    """

    def __init__(self, repo: Path) -> None:
        self.repo = repo.resolve()
        self._object_info_cache: dict[str, tuple[str, str, int]] = {}
        self._commit_tree_cache: dict[str, str] = {}
        self._tree_cache: dict[str, dict[bytes, tuple[str, str]]] = {}
        self._info_process: subprocess.Popen[bytes] | None = None
        self._content_process: subprocess.Popen[bytes] | None = None
        probe = self._run("rev-parse", "--git-dir", check=False)
        if probe.returncode != 0:
            raise GitReadError(f"not a Git repository: {repo}")
        self._tag_objects = self._load_physical_tag_refs()
        try:
            self._info_process = self._start_batch_process(
                "--batch-check=%(objectname)\t%(objecttype)\t%(objectsize)"
            )
            self._content_process = self._start_batch_process("--batch")
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _git_environment() -> dict[str, str]:
        env = os.environ.copy()
        env.update(
            {
                "GIT_OPTIONAL_LOCKS": "0",
                # A partial clone normally lets cat-file lazily fetch a missing
                # promised object.  Classification must be strictly local.
                "GIT_NO_LAZY_FETCH": "1",
                "GIT_NO_REPLACE_OBJECTS": "1",
                "GIT_TERMINAL_PROMPT": "0",
                "LC_ALL": "C",
            }
        )
        return env

    def _run(
        self,
        *args: str,
        input_bytes: bytes | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        process = subprocess.run(
            ["git", "-C", os.fspath(self.repo), *args],
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=self._git_environment(),
            check=False,
        )
        if check and process.returncode != 0:
            detail = process.stderr.decode("utf-8", "replace").strip()
            suffix = f": {detail}" if detail else ""
            raise GitReadError(f"git {' '.join(args[:2])} failed{suffix}")
        return process

    def _load_physical_tag_refs(self) -> dict[str, str]:
        process = self._run(
            "for-each-ref",
            "--format=%(refname)%00%(objectname)",
            "refs/tags/",
        )
        refs: dict[str, str] = {}
        prefix = b"refs/tags/"
        for line in process.stdout.splitlines():
            try:
                full_ref, oid_bytes = line.split(b"\0", 1)
            except ValueError as exc:
                raise GitReadError("git for-each-ref returned malformed output") from exc
            if not full_ref.startswith(prefix):
                raise GitReadError("git for-each-ref returned a non-tag ref")
            try:
                ref = full_ref[len(prefix) :].decode("utf-8", "strict")
                oid = oid_bytes.decode("ascii", "strict").lower()
            except UnicodeDecodeError as exc:
                raise GitReadError("git for-each-ref returned an invalid ref or ID") from exc
            if not _OBJECT_ID_RE.fullmatch(oid):
                raise GitReadError("git for-each-ref returned an invalid object ID")
            refs[ref] = oid
        return refs

    def _start_batch_process(self, mode: str) -> subprocess.Popen[bytes]:
        try:
            return subprocess.Popen(
                ["git", "-C", os.fspath(self.repo), "cat-file", mode],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=self._git_environment(),
                bufsize=0,
            )
        except OSError as exc:
            raise GitReadError(f"could not start persistent git cat-file: {exc}") from exc

    @staticmethod
    def _process_detail(process: subprocess.Popen[bytes]) -> str:
        if process.poll() is None or process.stderr is None:
            return ""
        detail = process.stderr.read().decode("utf-8", "replace").strip()
        return f": {detail}" if detail else ""

    def _query_line(self, process: subprocess.Popen[bytes], oid: str) -> bytes:
        if process.stdin is None or process.stdout is None:
            raise GitReadError("persistent git cat-file has no usable pipes")
        try:
            process.stdin.write(oid.encode("ascii") + b"\n")
            process.stdin.flush()
            line = process.stdout.readline()
        except (BrokenPipeError, OSError) as exc:
            detail = self._process_detail(process)
            raise self._unavailable(oid, detail) from exc
        if not line:
            detail = self._process_detail(process)
            raise self._unavailable(oid, detail)
        return line.rstrip(b"\r\n")

    @staticmethod
    def _unavailable(oid: str, detail: str = "") -> GitReadError:
        return GitReadError(
            f"required Git object {oid} is unavailable locally or corrupt; "
            f"lazy fetching is disabled{detail}"
        )

    def physical_tag_object(self, ref: str) -> str | None:
        """Return the exact object named by a physical tag, without revision parsing."""

        return self._tag_objects.get(ref)

    def object_info(self, oid: str) -> tuple[str, str, int]:
        """Return ``(oid, type, size)`` for a full local object ID.

        Missing full IDs are not equivalent to absent repository paths: they
        mean the repository is incomplete or corrupt, so they are fatal.
        """

        oid = oid.lower()
        if not _OBJECT_ID_RE.fullmatch(oid):
            raise GitReadError("invalid object ID")
        if oid in self._object_info_cache:
            return self._object_info_cache[oid]
        if self._info_process is None:
            raise GitReadError("persistent git cat-file is closed")
        line = self._query_line(self._info_process, oid)
        if line.endswith(b" missing") or line.endswith(b" ambiguous"):
            raise self._unavailable(oid)
        try:
            fields = line.decode("ascii", "strict").split("\t")
        except UnicodeDecodeError as exc:
            raise GitReadError("git cat-file returned non-ASCII object metadata") from exc
        if (
            len(fields) != 3
            or not _OBJECT_ID_RE.fullmatch(fields[0])
            or fields[0].lower() != oid
        ):
            raise GitReadError("git cat-file returned malformed object metadata")
        try:
            size = int(fields[2])
        except ValueError as exc:
            raise GitReadError("git cat-file returned an invalid object size") from exc
        if size < 0:
            raise GitReadError("git cat-file returned a negative object size")
        result = oid, fields[1], size
        self._object_info_cache[oid] = result
        return result

    @staticmethod
    def _read_exact(stream: Any, size: int) -> bytes:
        chunks: list[bytes] = []
        remaining = size
        while remaining:
            chunk = stream.read(remaining)
            if not chunk:
                raise GitReadError("git cat-file truncated an object")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    @lru_cache(maxsize=256)
    def object_bytes(self, oid: str) -> bytes:
        oid, expected_type, expected_size = self.object_info(oid)
        if self._content_process is None or self._content_process.stdout is None:
            raise GitReadError("persistent git cat-file is closed")
        header = self._query_line(self._content_process, oid)
        if header.endswith(b" missing") or header.endswith(b" ambiguous"):
            raise self._unavailable(oid)
        try:
            fields = header.decode("ascii", "strict").split(" ")
        except UnicodeDecodeError as exc:
            raise GitReadError("git cat-file returned a non-ASCII object header") from exc
        if len(fields) != 3 or fields[0].lower() != oid:
            raise GitReadError("git cat-file returned a malformed object header")
        try:
            actual_size = int(fields[2])
        except ValueError as exc:
            raise GitReadError("git cat-file returned an invalid object size") from exc
        if fields[1] != expected_type or actual_size != expected_size:
            raise GitReadError("git cat-file returned inconsistent object metadata")
        data = self._read_exact(self._content_process.stdout, actual_size)
        if self._read_exact(self._content_process.stdout, 1) != b"\n":
            raise GitReadError("git cat-file returned a malformed object terminator")
        return data

    def _commit_tree(self, commit: str) -> str:
        if commit in self._commit_tree_cache:
            return self._commit_tree_cache[commit]
        info = self.object_info(commit)
        if info[1] != "commit":
            raise GitReadError(f"expected commit object, found {info[1]}")
        data = self.object_bytes(commit)
        first_line = data.split(b"\n", 1)[0]
        if not first_line.startswith(b"tree "):
            raise GitReadError(f"commit object {commit} has no valid tree header")
        try:
            tree_oid = first_line[5:].decode("ascii", "strict").lower()
        except UnicodeDecodeError as exc:
            raise GitReadError(f"commit object {commit} has an invalid tree ID") from exc
        if not _OBJECT_ID_RE.fullmatch(tree_oid):
            raise GitReadError(f"commit object {commit} has an invalid tree ID")
        tree_info = self.object_info(tree_oid)
        if tree_info[1] != "tree":
            raise GitReadError(f"commit object {commit} points to a non-tree object")
        self._commit_tree_cache[commit] = tree_oid
        return tree_oid

    def _tree_entries(self, tree_oid: str) -> dict[bytes, tuple[str, str]]:
        if tree_oid in self._tree_cache:
            return self._tree_cache[tree_oid]
        info = self.object_info(tree_oid)
        if info[1] != "tree":
            raise GitReadError(f"expected tree object, found {info[1]}")
        data = self.object_bytes(tree_oid)
        raw_oid_size = len(tree_oid) // 2
        entries: dict[bytes, tuple[str, str]] = {}
        offset = 0
        while offset < len(data):
            space = data.find(b" ", offset)
            nul = data.find(b"\0", space + 1) if space >= 0 else -1
            oid_end = nul + 1 + raw_oid_size if nul >= 0 else -1
            if space <= offset or nul <= space + 1 or oid_end > len(data):
                raise GitReadError(f"tree object {tree_oid} is corrupt")
            mode_bytes = data[offset:space]
            name = data[space + 1 : nul]
            if b"/" in name or name in (b"", b".", b".."):
                raise GitReadError(f"tree object {tree_oid} has an invalid entry")
            try:
                mode = mode_bytes.decode("ascii", "strict")
            except UnicodeDecodeError as exc:
                raise GitReadError(f"tree object {tree_oid} has an invalid mode") from exc
            if not mode or any(char not in "01234567" for char in mode):
                raise GitReadError(f"tree object {tree_oid} has an invalid mode")
            child_oid = data[nul + 1 : oid_end].hex()
            if name in entries:
                raise GitReadError(f"tree object {tree_oid} has duplicate entries")
            entries[name] = (mode, child_oid)
            offset = oid_end
        self._tree_cache[tree_oid] = entries
        return entries

    def _resolve_path(self, commit: str, path: str) -> tuple[str, str, int] | None:
        components = path.encode("utf-8").split(b"/")
        if not components or any(item in (b"", b".", b"..") for item in components):
            raise GitReadError("invalid repository path")
        tree_oid = self._commit_tree(commit)
        for index, component in enumerate(components):
            entry = self._tree_entries(tree_oid).get(component)
            if entry is None:
                return None
            _mode, child_oid = entry
            child_info = self.object_info(child_oid)
            if index == len(components) - 1:
                return child_info
            if child_info[1] != "tree":
                return None
            tree_oid = child_oid
        raise AssertionError("path traversal did not terminate")

    def read_blob(self, commit: str, path: str) -> tuple[str, bytes] | None:
        info = self._resolve_path(commit, path)
        if info is None or info[1] != "blob":
            return None
        return info[0], self.object_bytes(info[0])

    def has_blob(self, commit: str, path: str) -> bool:
        info = self._resolve_path(commit, path)
        return info is not None and info[1] == "blob"

    def peel_to_commit(self, oid: str) -> str | None:
        """Peel annotated (including nested) tags without ``rev-parse``."""

        current = oid.lower()
        seen: set[str] = set()
        for _ in range(32):
            if current in seen:
                return None
            seen.add(current)
            info = self.object_info(current)
            current, object_type, _ = info
            if object_type == "commit":
                return current
            if object_type != "tag":
                return None
            tag_data = self.object_bytes(current)
            object_line = next(
                (line for line in tag_data.splitlines() if line.startswith(b"object ")),
                None,
            )
            if object_line is None:
                return None
            try:
                next_oid = object_line[7:].decode("ascii")
            except UnicodeDecodeError:
                return None
            if not _OBJECT_ID_RE.fullmatch(next_oid):
                return None
            current = next_oid.lower()
        return None

    def close(self) -> None:
        for attribute in ("_info_process", "_content_process"):
            process = getattr(self, attribute, None)
            if process is None:
                continue
            setattr(self, attribute, None)
            try:
                if process.stdin is not None:
                    process.stdin.close()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                process.terminate()
                try:
                    process.wait(timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    process.kill()
                    process.wait()
            finally:
                if process.stdout is not None:
                    process.stdout.close()
                if process.stderr is not None:
                    process.stderr.close()

    def __enter__(self) -> GitReader:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


def _bool_text(value: bool) -> str:
    return "true" if value else "false"


def _inventory_bool(value: str | None) -> bool | None:
    if value is None or value == "":
        return None
    lowered = value.strip().lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    return None


def _valid_physical_tag_name(ref: str) -> bool:
    """Apply Git refname rules without asking Git to parse the inventory value."""

    if not ref.startswith("rust-v") or ref.endswith(("/", ".")):
        return False
    if ".." in ref or "@{" in ref or "//" in ref:
        return False
    if any(
        ord(char) < 0x20
        or ord(char) == 0x7F
        or char in " ~^:?*[\\"
        for char in ref
    ):
        return False
    components = ref.split("/")
    return all(
        component
        and not component.startswith(".")
        and not component.endswith(".lock")
        for component in components
    )


def _parse_manifest(data: bytes) -> tuple[bool, bool, str]:
    manifest = tomllib.loads(data.decode("utf-8-sig"))
    workspace = manifest.get("workspace")
    has_workspace_table = isinstance(workspace, dict)
    version: Any = None
    if has_workspace_table:
        package = workspace.get("package")
        if isinstance(package, dict):
            version = package.get("version")
    if isinstance(version, str):
        return has_workspace_table, True, version
    return has_workspace_table, False, ""


def _parse_lock(data: bytes) -> dict[str, list[str]]:
    lock = tomllib.loads(data.decode("utf-8-sig"))
    versions: dict[str, set[str]] = {name: set() for name in DEPENDENCIES}
    packages = lock.get("package", [])
    if not isinstance(packages, list):
        raise ValueError("Cargo.lock package value is not an array")
    for package in packages:
        if not isinstance(package, dict):
            continue
        name = package.get("name")
        version = package.get("version")
        if name in versions and isinstance(version, str):
            versions[name].add(version)
    return {name: sorted(values) for name, values in versions.items()}


def _empty_result(row: Mapping[str, str]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "ref": row.get("ref") or "",
        "inventory_tag_object": (row.get("tag_object") or "").lower(),
        "tag_object": "",
        "inventory_commit": (row.get("commit") or "").lower(),
        "peeled_commit": "",
        "tag_date": row.get("tag_date") or "",
        "classification_status": "",
        "has_cargo_workspace": False,
        "has_workspace_table": False,
        "has_workspace_version": False,
        "workspace_version": "",
        "cargo_manifest_blob": "",
        "has_cargo_lock": False,
        "cargo_lock_blob": "",
        "cargo_lock_sha256": "",
        "ring_versions": [],
        "aws_lc_sys_versions": [],
        "mio_versions": [],
        "tokio_versions": [],
        "serial2_versions": [],
        "has_exec_server_no_follow_unix": False,
        "has_rmcp_client_macos_stdio": False,
        "has_http_client_outbound_proxy_macos": False,
        "family_signature_sha256": "",
    }


def _family_hash(result: Mapping[str, Any], parse_state: Mapping[str, bool]) -> str:
    # Intentionally omit ref, object IDs, and the workspace version value.  The
    # hash groups releases by the compatibility surfaces for which a canary is
    # useful while duplicate physical refs naturally remain separate rows.
    family = {
        "schema": "codex-snow-leopard-preflight-family-v1",
        "cargo": {
            "manifest_present": result["has_cargo_workspace"],
            "manifest_parse_ok": parse_state["manifest_parse_ok"],
            "workspace_table_present": result["has_workspace_table"],
            "workspace_version_present": result["has_workspace_version"],
            "lock_present": result["has_cargo_lock"],
            "lock_parse_ok": parse_state["lock_parse_ok"],
        },
        "dependencies": {
            name: result[name.replace("-", "_") + "_versions"]
            for name in DEPENDENCIES
        },
        "patch_targets": {
            field: result[field] for field in sorted(PATCH_TARGETS)
        },
    }
    encoded = json.dumps(
        family, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("ascii")
    return hashlib.sha256(encoded).hexdigest()


def classify_row(reader: GitReader, row: Mapping[str, str]) -> dict[str, Any]:
    result = _empty_result(row)
    issues: list[str] = []

    def issue(name: str) -> None:
        if name not in issues:
            issues.append(name)

    ref = result["ref"]
    if not _valid_physical_tag_name(ref):
        issue("invalid_ref")
        physical_oid = None
    else:
        physical_oid = reader.physical_tag_object(ref)
    inventory_oid = result["inventory_tag_object"]
    if physical_oid is None and not issues:
        issue("missing_ref")
        source_info = None
    elif physical_oid is None:
        source_info = None
    else:
        ref_info = reader.object_info(physical_oid)
        source_info = ref_info
        result["tag_object"] = ref_info[0]
        if inventory_oid and inventory_oid != ref_info[0]:
            issue("inventory_tag_object_mismatch")

    peeled = reader.peel_to_commit(source_info[0]) if source_info is not None else None
    if source_info is not None:
        if peeled is None:
            issue("unresolved_commit")
        else:
            result["peeled_commit"] = peeled
            inventory_commit = result["inventory_commit"]
            if inventory_commit and inventory_commit != peeled:
                issue("inventory_commit_mismatch")

    manifest_parse_ok = False
    lock_parse_ok = False
    if peeled is not None:
        manifest_blob = reader.read_blob(peeled, MANIFEST_PATH)
        if manifest_blob is None:
            issue("missing_workspace")
        else:
            result["has_cargo_workspace"] = True
            result["cargo_manifest_blob"] = manifest_blob[0]
            try:
                (
                    result["has_workspace_table"],
                    result["has_workspace_version"],
                    result["workspace_version"],
                ) = _parse_manifest(manifest_blob[1])
                manifest_parse_ok = True
            except (UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError):
                issue("manifest_parse_error")

        expected_workspace = _inventory_bool(row.get("has_cargo_workspace"))
        if (
            expected_workspace is not None
            and expected_workspace != result["has_cargo_workspace"]
        ):
            issue("inventory_workspace_mismatch")

        lock_blob = reader.read_blob(peeled, LOCK_PATH)
        if lock_blob is not None:
            result["has_cargo_lock"] = True
            result["cargo_lock_blob"] = lock_blob[0]
            result["cargo_lock_sha256"] = hashlib.sha256(lock_blob[1]).hexdigest()
            try:
                dependency_versions = _parse_lock(lock_blob[1])
                lock_parse_ok = True
                for name, versions in dependency_versions.items():
                    result[name.replace("-", "_") + "_versions"] = versions
            except (UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError):
                issue("lock_parse_error")

        for field, path in PATCH_TARGETS.items():
            result[field] = reader.has_blob(peeled, path)

    result["classification_status"] = ";".join(issues) if issues else "ok"
    result["family_signature_sha256"] = _family_hash(
        result,
        {
            "manifest_parse_ok": manifest_parse_ok,
            "lock_parse_ok": lock_parse_ok,
        },
    )
    return result


def read_inventory(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        required = {"ref", "tag_object", "commit"}
        if reader.fieldnames is None or not required.issubset(reader.fieldnames):
            expected = ", ".join(sorted(required))
            raise ValueError(f"inventory is missing required columns: {expected}")
        return [dict(row) for row in reader]


def _tsv_value(value: Any) -> str:
    if isinstance(value, bool):
        return _bool_text(value)
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=True, separators=(",", ":"))
    return str(value)


def write_tsv(rows: Iterable[Mapping[str, Any]], stream: Any) -> None:
    writer = csv.DictWriter(
        stream,
        fieldnames=OUTPUT_FIELDS,
        delimiter="\t",
        lineterminator="\n",
        extrasaction="ignore",
    )
    writer.writeheader()
    for row in rows:
        writer.writerow({field: _tsv_value(row[field]) for field in OUTPUT_FIELDS})


def write_jsonl(rows: Iterable[Mapping[str, Any]], stream: Any) -> None:
    for row in rows:
        projected = {field: row[field] for field in OUTPUT_FIELDS}
        stream.write(
            json.dumps(
                projected,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n"
        )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path, help="local Codex Git repo")
    parser.add_argument(
        "--inventory",
        required=True,
        type=Path,
        help="TSV from inventory-rust-releases.sh",
    )
    parser.add_argument(
        "--format",
        choices=("tsv", "jsonl"),
        default="tsv",
        help="output format (default: tsv)",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="output path; stdout is used when omitted",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        with GitReader(args.repo) as reader:
            inventory = read_inventory(args.inventory)
            rows = [classify_row(reader, row) for row in inventory]
    except (GitReadError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    output = None
    try:
        if args.output is None:
            output = sys.stdout
        else:
            output = args.output.open("w", encoding="utf-8", newline="")
        if args.format == "tsv":
            write_tsv(rows, output)
        else:
            write_jsonl(rows, output)
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        if output is not None and output is not sys.stdout:
            output.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
