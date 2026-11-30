#!/usr/bin/env python3
"""Plan or fetch the exact Git blobs needed by the release classifier.

The default mode is a strictly local, read-only plan.  Network access is only
possible when both ``--fetch`` and ``--remote`` are supplied.  Source trees are
never checked out and source files are never executed.
"""

from __future__ import annotations

import argparse
import ast
import csv
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from typing import Any, Iterable, Mapping


SCHEMA_VERSION = 1
DEFAULT_CLASSIFIER = Path(__file__).with_name("classify-rust-releases.py")
OBJECT_ID_RE = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")
GIT_CONTEXT_VARIABLES = {
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE",
    "GIT_NAMESPACE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_QUARANTINE_PATH",
    "GIT_REPLACE_REF_BASE",
    "GIT_SHALLOW_FILE",
    "GIT_WORK_TREE",
}


class HydrationError(RuntimeError):
    """A deterministic validation or Git-object error."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class InventoryRow:
    ordinal: int
    ref: str
    tag_object: str
    commit: str


@dataclass(frozen=True)
class ClassifierSpec:
    sha256: str
    manifest_path: str
    lock_path: str
    patch_targets: tuple[tuple[str, str], ...]

    @property
    def paths(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                {
                    self.manifest_path,
                    self.lock_path,
                    *(path for _field, path in self.patch_targets),
                }
            )
        )


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("ascii")


def _git_environment() -> dict[str, str]:
    environment = os.environ.copy()
    # `git -C <repo>` does not override these variables.  Letting any of them
    # through could make a report name one repository while Git reads or writes
    # another repository, object store, index, namespace, or injected config.
    # Transport/credential/proxy variables are intentionally preserved.
    for name in tuple(environment):
        if (
            name in GIT_CONTEXT_VARIABLES
            or name == "GIT_CONFIG_PARAMETERS"
            or name.startswith("GIT_CONFIG_")
        ):
            environment.pop(name, None)
    environment.update(
        {
            "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
            "LC_ALL": "C",
        }
    )
    return environment


def _valid_physical_tag_name(ref: str) -> bool:
    """Validate a literal tag name without invoking Git's revision parser."""

    if not ref.startswith("rust-v") or ref.endswith(("/", ".")):
        return False
    if ".." in ref or "@{" in ref or "//" in ref:
        return False
    if any(
        ord(character) < 0x20
        or ord(character) == 0x7F
        or character in " ~^:?*[\\"
        for character in ref
    ):
        return False
    components = ref.split("/")
    return all(
        component
        and not component.startswith(".")
        and not component.endswith(".lock")
        for component in components
    )


def _safe_repository_path(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise HydrationError("invalid_classifier_spec", f"{label} is not a path")
    path = PurePosixPath(value)
    if (
        path.is_absolute()
        or "\\" in value
        or "\0" in value
        or "//" in value
        or value.endswith("/")
        or any(part in ("", ".", "..") for part in path.parts)
    ):
        raise HydrationError(
            "invalid_classifier_spec", f"{label} is not a safe repository path"
        )
    return value


def load_classifier_spec(path: Path) -> ClassifierSpec:
    """Read classifier constants through AST literals; never import/execute it."""

    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise HydrationError(
            "classifier_read_failed", f"cannot read classifier specification: {exc}"
        ) from exc
    try:
        source = raw.decode("utf-8-sig")
        tree = ast.parse(source, filename=os.fspath(path))
    except (UnicodeDecodeError, SyntaxError) as exc:
        raise HydrationError(
            "invalid_classifier_spec", f"cannot parse classifier specification: {exc}"
        ) from exc

    assignments: dict[str, ast.AST] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                assignments[target.id] = node.value

    values: dict[str, object] = {}
    for name in ("MANIFEST_PATH", "LOCK_PATH", "PATCH_TARGETS"):
        node = assignments.get(name)
        if node is None:
            raise HydrationError(
                "invalid_classifier_spec", f"classifier does not define {name}"
            )
        try:
            values[name] = ast.literal_eval(node)
        except (ValueError, TypeError, SyntaxError) as exc:
            raise HydrationError(
                "invalid_classifier_spec", f"classifier {name} is not a literal"
            ) from exc

    manifest_path = _safe_repository_path(values["MANIFEST_PATH"], "MANIFEST_PATH")
    lock_path = _safe_repository_path(values["LOCK_PATH"], "LOCK_PATH")
    raw_targets = values["PATCH_TARGETS"]
    if not isinstance(raw_targets, dict) or not raw_targets:
        raise HydrationError(
            "invalid_classifier_spec", "PATCH_TARGETS is not a non-empty mapping"
        )
    patch_targets: list[tuple[str, str]] = []
    for field, target_path in raw_targets.items():
        if not isinstance(field, str) or not field:
            raise HydrationError(
                "invalid_classifier_spec", "PATCH_TARGETS has an invalid field"
            )
        patch_targets.append(
            (field, _safe_repository_path(target_path, f"PATCH_TARGETS[{field!r}]"))
        )

    return ClassifierSpec(
        sha256=hashlib.sha256(raw).hexdigest(),
        manifest_path=manifest_path,
        lock_path=lock_path,
        patch_targets=tuple(sorted(patch_targets)),
    )


def read_inventory(path: Path) -> tuple[bytes, list[InventoryRow]]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise HydrationError(
            "inventory_read_failed", f"cannot read inventory: {exc}"
        ) from exc
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HydrationError("invalid_inventory", "inventory is not UTF-8") from exc

    reader = csv.DictReader(text.splitlines(), delimiter="\t")
    required = {"ref", "tag_object", "commit"}
    if reader.fieldnames is None:
        raise HydrationError("invalid_inventory", "inventory has no header")
    if len(reader.fieldnames) != len(set(reader.fieldnames)):
        raise HydrationError("invalid_inventory", "inventory has duplicate columns")
    missing_columns = sorted(required.difference(reader.fieldnames))
    if missing_columns:
        raise HydrationError(
            "invalid_inventory",
            "inventory is missing required columns: " + ", ".join(missing_columns),
        )

    rows: list[InventoryRow] = []
    for ordinal, row in enumerate(reader, 1):
        if None in row:
            raise HydrationError(
                "invalid_inventory", f"inventory row {ordinal} has extra columns"
            )
        ref = row.get("ref") or ""
        tag_object = (row.get("tag_object") or "").lower()
        commit = (row.get("commit") or "").lower()
        if not _valid_physical_tag_name(ref):
            raise HydrationError(
                "invalid_inventory_ref",
                f"inventory row {ordinal} has invalid physical tag {ref!r}",
            )
        if not OBJECT_ID_RE.fullmatch(tag_object):
            raise HydrationError(
                "invalid_inventory_object",
                f"inventory row {ordinal} has invalid tag object ID",
            )
        if not OBJECT_ID_RE.fullmatch(commit):
            raise HydrationError(
                "invalid_inventory_commit",
                f"inventory row {ordinal} has invalid commit object ID",
            )
        rows.append(InventoryRow(ordinal, ref, tag_object, commit))
    if not rows:
        raise HydrationError("invalid_inventory", "inventory has no rows")
    return raw, rows


class GitObjects:
    """Strictly local Git-object reader backed by two persistent processes."""

    def __init__(self, repository: Path) -> None:
        self.repository = repository.resolve()
        self._info_cache: dict[str, tuple[str, str, int] | None] = {}
        self._content_cache: dict[str, bytes] = {}
        self._tree_cache: dict[str, dict[bytes, tuple[str, str]]] = {}
        self._commit_tree_cache: dict[str, str] = {}
        self._peel_cache: dict[str, str] = {}
        self._info_process: subprocess.Popen[bytes] | None = None
        self._content_process: subprocess.Popen[bytes] | None = None

        probe = self.run("rev-parse", "--git-dir", check=False)
        if probe.returncode != 0:
            raise HydrationError(
                "not_a_repository", f"not a Git repository: {repository}"
            )
        format_result = self.run("rev-parse", "--show-object-format")
        self.object_format = format_result.stdout.decode("ascii", "strict").strip()
        if self.object_format not in ("sha1", "sha256"):
            raise HydrationError(
                "unsupported_object_format",
                f"unsupported Git object format {self.object_format!r}",
            )
        self.oid_length = 40 if self.object_format == "sha1" else 64
        self.raw_oid_size = self.oid_length // 2
        # Asking `git cat-file --batch-check` about a promised-but-absent blob
        # is not portable across Git versions. Some return `<oid> missing`,
        # while others terminate the whole batch process when
        # GIT_NO_LAZY_FETCH=1. Enumerating the local object store once lets us
        # distinguish that case without transport access or one process per
        # object. `--batch-all-objects` lists only objects physically present
        # in the repository/object alternates, not promisor placeholders.
        self.local_object_ids = self._read_local_object_ids()
        self.physical_tags = self._read_physical_tags()
        try:
            self._info_process = self._start_batch(
                "--batch-check=%(objectname)\t%(objecttype)\t%(objectsize)"
            )
            self._content_process = self._start_batch("--batch")
        except BaseException:
            self.close()
            raise

    def run(
        self,
        *arguments: str,
        check: bool = True,
        input_bytes: bytes | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        process = subprocess.run(
            ["git", "-C", os.fspath(self.repository), *arguments],
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_git_environment(),
            check=False,
        )
        if check and process.returncode != 0:
            detail = process.stderr.decode("utf-8", "replace").strip()
            suffix = f": {detail}" if detail else ""
            raise HydrationError(
                "git_command_failed", f"git {arguments[0]} failed{suffix}"
            )
        return process

    def _read_physical_tags(self) -> dict[str, str]:
        process = self.run(
            "for-each-ref",
            "--format=%(refname)%00%(objectname)",
            "refs/tags/",
        )
        result: dict[str, str] = {}
        prefix = b"refs/tags/"
        for line in process.stdout.splitlines():
            try:
                full_ref, raw_oid = line.split(b"\0", 1)
            except ValueError as exc:
                raise HydrationError(
                    "malformed_git_output", "git returned a malformed physical ref"
                ) from exc
            if not full_ref.startswith(prefix):
                raise HydrationError(
                    "malformed_git_output", "git returned a non-tag physical ref"
                )
            try:
                ref = full_ref[len(prefix) :].decode("utf-8", "strict")
                oid = raw_oid.decode("ascii", "strict").lower()
            except UnicodeDecodeError as exc:
                raise HydrationError(
                    "malformed_git_output", "git returned a non-UTF-8 ref or object ID"
                ) from exc
            if len(oid) != self.oid_length or not OBJECT_ID_RE.fullmatch(oid):
                raise HydrationError(
                    "malformed_git_output", "git returned an invalid object ID"
                )
            result[ref] = oid
        return result

    def _read_local_object_ids(self) -> frozenset[str]:
        process = self.run(
            "cat-file",
            "--batch-all-objects",
            "--batch-check=%(objectname)",
            "--unordered",
        )
        result: set[str] = set()
        for raw_oid in process.stdout.splitlines():
            try:
                oid = raw_oid.decode("ascii", "strict").lower()
            except UnicodeDecodeError as exc:
                raise HydrationError(
                    "malformed_git_output",
                    "git returned a non-ASCII local object ID",
                ) from exc
            if len(oid) != self.oid_length or not OBJECT_ID_RE.fullmatch(oid):
                raise HydrationError(
                    "malformed_git_output",
                    "git returned an invalid local object ID",
                )
            result.add(oid)
        return frozenset(result)

    def _start_batch(self, mode: str) -> subprocess.Popen[bytes]:
        try:
            return subprocess.Popen(
                ["git", "-C", os.fspath(self.repository), "cat-file", mode],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_git_environment(),
                bufsize=0,
            )
        except OSError as exc:
            raise HydrationError(
                "git_process_failed", f"cannot start git cat-file: {exc}"
            ) from exc

    @staticmethod
    def _read_exact(stream: Any, size: int) -> bytes:
        chunks: list[bytes] = []
        remaining = size
        while remaining:
            chunk = stream.read(remaining)
            if not chunk:
                raise HydrationError(
                    "truncated_git_object", "git cat-file truncated an object"
                )
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _query_line(self, process: subprocess.Popen[bytes], oid: str) -> bytes:
        if process.stdin is None or process.stdout is None:
            raise HydrationError("git_process_failed", "git cat-file pipe is closed")
        try:
            process.stdin.write(oid.encode("ascii") + b"\n")
            process.stdin.flush()
            line = process.stdout.readline()
        except (BrokenPipeError, OSError) as exc:
            raise HydrationError(
                "git_process_failed", f"git cat-file failed while reading {oid}"
            ) from exc
        if not line:
            raise HydrationError(
                "git_process_failed", f"git cat-file stopped while reading {oid}"
            )
        return line.rstrip(b"\r\n")

    def object_info(self, oid: str) -> tuple[str, str, int] | None:
        oid = oid.lower()
        if len(oid) != self.oid_length or not OBJECT_ID_RE.fullmatch(oid):
            raise HydrationError("invalid_object_id", "invalid Git object ID")
        if oid in self._info_cache:
            return self._info_cache[oid]
        if oid not in self.local_object_ids:
            self._info_cache[oid] = None
            return None
        if self._info_process is None:
            raise HydrationError("git_process_failed", "git cat-file is closed")
        line = self._query_line(self._info_process, oid)
        if line.endswith(b" missing") or line.endswith(b" ambiguous"):
            self._info_cache[oid] = None
            return None
        try:
            fields = line.decode("ascii", "strict").split("\t")
        except UnicodeDecodeError as exc:
            raise HydrationError(
                "malformed_git_output", "git returned non-ASCII object metadata"
            ) from exc
        if len(fields) != 3 or fields[0].lower() != oid:
            raise HydrationError(
                "malformed_git_output", "git returned malformed object metadata"
            )
        try:
            size = int(fields[2])
        except ValueError as exc:
            raise HydrationError(
                "malformed_git_output", "git returned an invalid object size"
            ) from exc
        if size < 0:
            raise HydrationError(
                "malformed_git_output", "git returned a negative object size"
            )
        result = (oid, fields[1], size)
        self._info_cache[oid] = result
        return result

    def require_info(self, oid: str, expected_type: str | None = None) -> tuple[str, str, int]:
        info = self.object_info(oid)
        if info is None:
            raise HydrationError(
                "missing_graph_object",
                f"required non-blob Git object {oid} is unavailable locally",
            )
        if expected_type is not None and info[1] != expected_type:
            raise HydrationError(
                "unexpected_object_type",
                f"expected {expected_type} object {oid}, found {info[1]}",
            )
        return info

    def object_bytes(self, oid: str, expected_type: str | None = None) -> bytes:
        if oid in self._content_cache:
            data = self._content_cache[oid]
            if expected_type is not None:
                self.require_info(oid, expected_type)
            return data
        info = self.require_info(oid, expected_type)
        if self._content_process is None or self._content_process.stdout is None:
            raise HydrationError("git_process_failed", "git cat-file is closed")
        header = self._query_line(self._content_process, oid)
        if header.endswith(b" missing") or header.endswith(b" ambiguous"):
            raise HydrationError(
                "missing_graph_object", f"required Git object {oid} disappeared"
            )
        try:
            fields = header.decode("ascii", "strict").split(" ")
        except UnicodeDecodeError as exc:
            raise HydrationError(
                "malformed_git_output", "git returned a non-ASCII object header"
            ) from exc
        if len(fields) != 3 or fields[0].lower() != oid or fields[1] != info[1]:
            raise HydrationError(
                "malformed_git_output", "git returned an inconsistent object header"
            )
        try:
            size = int(fields[2])
        except ValueError as exc:
            raise HydrationError(
                "malformed_git_output", "git returned an invalid object size"
            ) from exc
        if size != info[2]:
            raise HydrationError(
                "malformed_git_output", "git returned an inconsistent object size"
            )
        data = self._read_exact(self._content_process.stdout, size)
        if self._read_exact(self._content_process.stdout, 1) != b"\n":
            raise HydrationError(
                "malformed_git_output", "git returned a malformed object terminator"
            )
        self._content_cache[oid] = data
        return data

    def peel_to_commit(self, oid: str) -> str:
        oid = oid.lower()
        if oid in self._peel_cache:
            return self._peel_cache[oid]
        start = oid
        seen: set[str] = set()
        for _depth in range(32):
            if oid in seen:
                raise HydrationError("invalid_tag_object", "annotated tag cycle detected")
            seen.add(oid)
            info = self.require_info(oid)
            if info[1] == "commit":
                self._peel_cache[start] = oid
                return oid
            if info[1] != "tag":
                raise HydrationError(
                    "invalid_tag_object", f"physical tag resolves to {info[1]}, not commit"
                )
            data = self.object_bytes(oid, "tag")
            header = data.split(b"\n\n", 1)[0]
            object_lines = [
                line for line in header.splitlines() if line.startswith(b"object ")
            ]
            if len(object_lines) != 1:
                raise HydrationError(
                    "invalid_tag_object", f"tag object {oid} has no unique object header"
                )
            try:
                next_oid = object_lines[0][7:].decode("ascii", "strict").lower()
            except UnicodeDecodeError as exc:
                raise HydrationError(
                    "invalid_tag_object", f"tag object {oid} has invalid object header"
                ) from exc
            if len(next_oid) != self.oid_length or not OBJECT_ID_RE.fullmatch(next_oid):
                raise HydrationError(
                    "invalid_tag_object", f"tag object {oid} has invalid target ID"
                )
            oid = next_oid
        raise HydrationError("invalid_tag_object", "annotated tag nesting exceeds 32")

    def commit_tree(self, commit: str) -> str:
        if commit in self._commit_tree_cache:
            return self._commit_tree_cache[commit]
        data = self.object_bytes(commit, "commit")
        first_line = data.split(b"\n", 1)[0]
        if not first_line.startswith(b"tree "):
            raise HydrationError(
                "invalid_commit_object", f"commit object {commit} has no tree header"
            )
        try:
            tree_oid = first_line[5:].decode("ascii", "strict").lower()
        except UnicodeDecodeError as exc:
            raise HydrationError(
                "invalid_commit_object", f"commit object {commit} has invalid tree ID"
            ) from exc
        if len(tree_oid) != self.oid_length or not OBJECT_ID_RE.fullmatch(tree_oid):
            raise HydrationError(
                "invalid_commit_object", f"commit object {commit} has invalid tree ID"
            )
        self.require_info(tree_oid, "tree")
        self._commit_tree_cache[commit] = tree_oid
        return tree_oid

    def tree_entries(self, tree_oid: str) -> Mapping[bytes, tuple[str, str]]:
        if tree_oid in self._tree_cache:
            return self._tree_cache[tree_oid]
        data = self.object_bytes(tree_oid, "tree")
        entries: dict[bytes, tuple[str, str]] = {}
        offset = 0
        while offset < len(data):
            space = data.find(b" ", offset)
            nul = data.find(b"\0", space + 1) if space >= 0 else -1
            oid_end = nul + 1 + self.raw_oid_size if nul >= 0 else -1
            if space <= offset or nul <= space + 1 or oid_end > len(data):
                raise HydrationError(
                    "corrupt_tree_object", f"tree object {tree_oid} is corrupt"
                )
            raw_mode = data[offset:space]
            name = data[space + 1 : nul]
            if not name or b"/" in name or name in (b".", b".."):
                raise HydrationError(
                    "corrupt_tree_object", f"tree object {tree_oid} has invalid entry"
                )
            try:
                mode = raw_mode.decode("ascii", "strict")
            except UnicodeDecodeError as exc:
                raise HydrationError(
                    "corrupt_tree_object", f"tree object {tree_oid} has invalid mode"
                ) from exc
            if not mode or any(character not in "01234567" for character in mode):
                raise HydrationError(
                    "corrupt_tree_object", f"tree object {tree_oid} has invalid mode"
                )
            child_oid = data[nul + 1 : oid_end].hex()
            if name in entries:
                raise HydrationError(
                    "corrupt_tree_object", f"tree object {tree_oid} has duplicate entry"
                )
            entries[name] = (mode, child_oid)
            offset = oid_end
        self._tree_cache[tree_oid] = entries
        return entries

    def resolve_path(self, commit: str, path: str) -> tuple[str, str] | None:
        components = path.encode("utf-8").split(b"/")
        tree_oid = self.commit_tree(commit)
        for index, component in enumerate(components):
            entry = self.tree_entries(tree_oid).get(component)
            if entry is None:
                return None
            mode, child_oid = entry
            if index == len(components) - 1:
                return mode, child_oid
            if mode not in ("40000", "040000"):
                return None
            self.require_info(child_oid, "tree")
            tree_oid = child_oid
        raise AssertionError("path traversal did not terminate")

    def close(self) -> None:
        for attribute in ("_info_process", "_content_process"):
            process = getattr(self, attribute)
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

    def __enter__(self) -> GitObjects:
        return self

    def __exit__(self, *_exception: object) -> None:
        self.close()


def validate_inventory(
    git: GitObjects, rows: Iterable[InventoryRow]
) -> dict[str, set[str]]:
    """Validate each literal physical ref and return commit-to-ref aliases."""

    commit_refs: dict[str, set[str]] = {}
    for row in rows:
        if len(row.tag_object) != git.oid_length or len(row.commit) != git.oid_length:
            raise HydrationError(
                "object_format_mismatch",
                f"inventory row {row.ordinal} object ID length does not match "
                f"repository {git.object_format}",
            )
        physical_oid = git.physical_tags.get(row.ref)
        if physical_oid is None:
            raise HydrationError(
                "missing_physical_ref",
                f"inventory row {row.ordinal} physical ref {row.ref!r} is missing",
            )
        if physical_oid != row.tag_object:
            raise HydrationError(
                "tag_object_mismatch",
                f"inventory row {row.ordinal} tag object does not match physical ref",
            )
        peeled = git.peel_to_commit(row.tag_object)
        if peeled != row.commit:
            raise HydrationError(
                "commit_object_mismatch",
                f"inventory row {row.ordinal} commit does not match physical tag peel",
            )
        git.require_info(row.commit, "commit")
        commit_refs.setdefault(row.commit, set()).add(row.ref)
    return commit_refs


def enumerate_plan(
    git: GitObjects,
    commit_refs: Mapping[str, set[str]],
    paths: Iterable[str],
) -> dict[str, Any]:
    blob_uses: dict[str, dict[str, set[str]]] = {}
    absent: dict[str, set[str]] = {}
    non_blob: dict[tuple[str, str, str], set[str]] = {}

    for commit in sorted(commit_refs):
        refs = commit_refs[commit]
        for path in sorted(paths):
            resolved = git.resolve_path(commit, path)
            if resolved is None:
                absent.setdefault(path, set()).update(refs)
                continue
            mode, oid = resolved
            if mode in ("100644", "100755", "120000"):
                blob_uses.setdefault(oid, {}).setdefault(path, set()).update(refs)
                continue
            info = git.object_info(oid)
            if info is None:
                raise HydrationError(
                    "missing_non_blob_target",
                    f"non-blob target object {oid} at {path} is unavailable locally",
                )
            non_blob.setdefault((path, mode, oid), set()).update(refs)

    blobs: list[dict[str, Any]] = []
    missing_oids: list[str] = []
    for oid in sorted(blob_uses):
        info = git.object_info(oid)
        available = info is not None
        if info is not None and info[1] != "blob":
            raise HydrationError(
                "unexpected_object_type", f"tree entry {oid} is {info[1]}, not blob"
            )
        if not available:
            missing_oids.append(oid)
        uses = [
            {"path": path, "refs": sorted(refs)}
            for path, refs in sorted(blob_uses[oid].items())
        ]
        blobs.append({"available": available, "oid": oid, "uses": uses})

    return {
        "absent_paths": [
            {"path": path, "refs": sorted(refs)}
            for path, refs in sorted(absent.items())
        ],
        "blobs": blobs,
        "missing_oids": missing_oids,
        "non_blob_paths": [
            {"mode": mode, "oid": oid, "path": path, "refs": sorted(refs)}
            for (path, mode, oid), refs in sorted(non_blob.items())
        ],
    }


def _remote_is_promisor(repository: Path, remote: str) -> None:
    names = subprocess.run(
        ["git", "-C", os.fspath(repository), "remote"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_git_environment(),
        check=False,
    )
    if names.returncode != 0:
        raise HydrationError("git_command_failed", "cannot list configured remotes")
    configured = names.stdout.decode("utf-8", "strict").splitlines()
    if remote not in configured:
        raise HydrationError(
            "unknown_remote", f"remote {remote!r} is not configured in the repository"
        )
    promisor = subprocess.run(
        [
            "git",
            "-C",
            os.fspath(repository),
            "config",
            "--bool",
            "--get",
            f"remote.{remote}.promisor",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_git_environment(),
        check=False,
    )
    if promisor.returncode != 0 or promisor.stdout.strip().lower() != b"true":
        raise HydrationError(
            "remote_not_promisor",
            f"remote {remote!r} is not configured as a promisor remote",
        )


def fetch_blobs(repository: Path, remote: str, object_ids: Iterable[str]) -> None:
    """Fetch every exact object ID in one protocol request, without ref updates."""

    requested = sorted(set(object_ids))
    if not requested:
        return
    _remote_is_promisor(repository, remote)
    process = subprocess.run(
        [
            "git",
            "-C",
            os.fspath(repository),
            "-c",
            "fetch.negotiationAlgorithm=noop",
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-write-fetch-head",
            "--no-recurse-submodules",
            "--no-update-shallow",
            "--no-auto-maintenance",
            "--no-write-commit-graph",
            "--filter=blob:none",
            "--stdin",
            remote,
        ],
        input=("\n".join(requested) + "\n").encode("ascii"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=_git_environment(),
        check=False,
    )
    if process.returncode != 0:
        detail = process.stderr.decode("utf-8", "replace").strip()
        suffix = f": {detail}" if detail else ""
        raise HydrationError("fetch_failed", f"exact-object fetch failed{suffix}")


def build_report(
    *,
    repository: Path,
    inventory_raw: bytes,
    rows: list[InventoryRow],
    spec: ClassifierSpec,
    object_format: str,
    plan: Mapping[str, Any],
    fetch_requested: bool,
    remote: str | None,
    fetched: bool,
) -> dict[str, Any]:
    missing = list(plan["missing_oids"])
    plan_identity = {
        "classifier_spec_sha256": spec.sha256,
        "inventory_sha256": hashlib.sha256(inventory_raw).hexdigest(),
        "objects": [
            {"oid": blob["oid"], "uses": blob["uses"]} for blob in plan["blobs"]
        ],
    }
    return {
        "absent_paths": plan["absent_paths"],
        "blob_count": len(plan["blobs"]),
        "blobs": plan["blobs"],
        "classifier_spec": {
            "cargo_lock": spec.lock_path,
            "cargo_manifest": spec.manifest_path,
            "patch_targets": [
                {"field": field, "path": path}
                for field, path in spec.patch_targets
            ],
            "sha256": spec.sha256,
        },
        "fetch": {
            "transport_invoked": fetched,
            "process_count": 1 if fetched else 0,
            "remote": remote if fetch_requested else None,
            "requested": fetch_requested,
            "requested_object_count": len(missing) if fetched else 0,
        },
        "inventory": {
            "row_count": len(rows),
            "sha256": hashlib.sha256(inventory_raw).hexdigest(),
            "unique_physical_ref_count": len({row.ref for row in rows}),
            "unique_release_identity_count": len(
                {(row.ref, row.tag_object, row.commit) for row in rows}
            ),
        },
        "missing_blob_count": len(missing),
        "missing_blob_oids": missing,
        "mode": "fetch" if fetch_requested else "plan",
        "non_blob_paths": plan["non_blob_paths"],
        "object_format": object_format,
        "plan_sha256": hashlib.sha256(_canonical_json(plan_identity)).hexdigest(),
        "repository": os.fspath(repository.resolve()),
        "schema_version": SCHEMA_VERSION,
        "status": "complete" if not missing else "needs_fetch",
    }


def _write_report(report: Mapping[str, Any], output: Path | None) -> None:
    encoded = _canonical_json(report) + b"\n"
    if output is None:
        sys.stdout.buffer.write(encoded)
        return
    try:
        output.write_bytes(encoded)
    except OSError as exc:
        raise HydrationError("output_write_failed", f"cannot write report: {exc}") from exc


def parse_arguments(arguments: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Plan or explicitly fetch only the blobs required by "
            "classify-rust-releases.py"
        )
    )
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--classifier", type=Path, default=DEFAULT_CLASSIFIER)
    parser.add_argument("--output", type=Path)
    parser.add_argument(
        "--fetch",
        action="store_true",
        help="allow one explicit exact-object network fetch",
    )
    parser.add_argument(
        "--remote",
        help="configured promisor remote; required with --fetch",
    )
    args = parser.parse_args(arguments)
    if args.fetch and not args.remote:
        parser.error("--fetch requires an explicit --remote")
    if args.remote and not args.fetch:
        parser.error("--remote is only valid with --fetch")
    return args


def main(arguments: list[str] | None = None) -> int:
    args = parse_arguments(arguments)
    try:
        inventory_raw, rows = read_inventory(args.inventory)
        spec = load_classifier_spec(args.classifier)
        with GitObjects(args.repo) as git:
            commit_refs = validate_inventory(git, rows)
            initial_plan = enumerate_plan(git, commit_refs, spec.paths)
            object_format = git.object_format

        fetched = False
        final_plan = initial_plan
        if args.fetch and initial_plan["missing_oids"]:
            fetch_blobs(args.repo.resolve(), args.remote, initial_plan["missing_oids"])
            fetched = True
            # Revalidate identities and every path after the network operation.
            with GitObjects(args.repo) as git:
                commit_refs = validate_inventory(git, rows)
                final_plan = enumerate_plan(git, commit_refs, spec.paths)
                if [blob["oid"] for blob in final_plan["blobs"]] != [
                    blob["oid"] for blob in initial_plan["blobs"]
                ]:
                    raise HydrationError(
                        "plan_changed_after_fetch",
                        "exact object plan changed after fetch",
                    )
            if final_plan["missing_oids"]:
                raise HydrationError(
                    "incomplete_fetch",
                    "one or more requested blobs remain unavailable after fetch",
                )

        report = build_report(
            repository=args.repo,
            inventory_raw=inventory_raw,
            rows=rows,
            spec=spec,
            object_format=object_format,
            plan=final_plan,
            fetch_requested=args.fetch,
            remote=args.remote,
            fetched=fetched,
        )
        # Preserve the original exact fetch request in a successful fetch report.
        if fetched:
            report["fetch"]["requested_object_count"] = len(
                initial_plan["missing_oids"]
            )
            report["fetch"]["requested_object_oids"] = initial_plan["missing_oids"]
        _write_report(report, args.output)
        return 0
    except HydrationError as exc:
        error = {
            "error": {"code": exc.code, "message": str(exc)},
            "schema_version": SCHEMA_VERSION,
            "status": "error",
        }
        sys.stderr.buffer.write(_canonical_json(error) + b"\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
