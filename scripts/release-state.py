#!/usr/bin/env python3
"""Resumable, auditable state for the physical ``rust-v*`` release set.

Every mutable transition uses compare-and-swap tokens.  Inventory rows and
attempts are immutable, successful stages have typed evidence, and completion
is derived by re-validating the complete evidence chain rather than by trusting
a single status bit.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional, Sequence


STAGES = (
    "inventoried",
    "preflight",
    "fetched",
    "staged",
    "locked_build",
    "static_verified",
    "runtime_version",
    "runtime_help",
    "functional",
    "complete",
)
STAGE_INDEX = {stage: index for index, stage in enumerate(STAGES)}
REQUIRED_INVENTORY_COLUMNS = (
    "ref",
    "tag_object",
    "commit",
    "tag_date",
    "has_cargo_workspace",
)
REQUIRED_BUILD_INPUTS = ("source_version", "patch_family", "compiler_commit")
ARTIFACT_STAGES = STAGES[STAGE_INDEX["locked_build"] :]
VERIFICATION_STAGES = STAGES[STAGE_INDEX["static_verified"] :]
LOG_REQUIRED_STAGES = (
    "locked_build",
    "static_verified",
    "runtime_version",
    "runtime_help",
    "functional",
)
OID_RE = re.compile(r"^[0-9a-fA-F]{40}(?:[0-9a-fA-F]{24})?$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
INVENTORY_SELECTOR_RE = re.compile(r"^[0-9a-fA-F]{8,64}$")
RECIPE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,63}$")
SCHEMA_VERSION = 2
PHYSICAL_RECEIPT_SCHEMA_VERSION = 2
PHYSICAL_RECEIPT_TYPE = "snow_leopard_physical_completion"
PHYSICAL_RUNTIME_STAGES = ("runtime_version", "runtime_help", "functional")


class ReleaseStateError(RuntimeError):
    """A rejected inventory, evidence item, or state transition."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z"
    )


def _canonical_json(value: Any) -> str:
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ReleaseStateError(f"value is not canonical JSON: {exc}") from exc


def _json_hash(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _file_sha256(path: os.PathLike[str] | str) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise ReleaseStateError(f"cannot read evidence file {os.fspath(path)!r}: {exc}") from exc
    return digest.hexdigest()


def _validated_sha256(value: Optional[str], field: str) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise ReleaseStateError(f"{field} must be a 64-digit hexadecimal SHA-256")
    return value.lower()


def _parse_bool(value: str, field: str) -> bool:
    normalized = value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise ReleaseStateError(f"{field} must be true or false, found {value!r}")


def _nonempty_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReleaseStateError(f"{field} must be a nonempty string")
    return value.strip()


def _require_mapping(value: Any, field: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ReleaseStateError(f"{field} must be a JSON object")
    return value


def _successful_status(value: Mapping[str, Any], field: str) -> None:
    if value.get("success") is not True and value.get("passed") is not True:
        raise ReleaseStateError(f"{field} must explicitly set success or passed to true")
    if "exit_code" in value and value["exit_code"] != 0:
        raise ReleaseStateError(f"{field}.exit_code must be zero")


class ReleaseState:
    """SQLite-backed release state with immutable audit history."""

    def __init__(self, database: os.PathLike[str] | str):
        self.database = os.fspath(database)
        self._db = sqlite3.connect(
            self.database,
            timeout=30.0,
            isolation_level=None,
        )
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA busy_timeout = 30000")
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = FULL")
        try:
            self._create_schema()
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "ReleaseState":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[None]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        else:
            self._db.execute("COMMIT")

    def _create_schema(self) -> None:
        """Validate an existing database version before executing any DDL."""
        tables = {
            row["name"]
            for row in self._db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        is_new = not tables
        if not is_new:
            if "schema_meta" not in tables:
                raise ReleaseStateError(
                    "existing database has no schema_meta table; refusing to modify it"
                )
            try:
                version = self._db.execute(
                    "SELECT value FROM schema_meta WHERE key = 'schema_version'"
                ).fetchone()
            except sqlite3.Error as exc:
                raise ReleaseStateError(
                    f"cannot read existing database schema version: {exc}"
                ) from exc
            if version is None or version["value"] != str(SCHEMA_VERSION):
                found = "missing" if version is None else version["value"]
                raise ReleaseStateError(
                    f"database schema {found} is not supported "
                    f"(expected {SCHEMA_VERSION})"
                )

        self._db.executescript(
            f"""
            CREATE TABLE IF NOT EXISTS schema_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS inventories (
                id INTEGER PRIMARY KEY,
                sha256 TEXT NOT NULL UNIQUE CHECK(length(sha256) = 64),
                byte_count INTEGER NOT NULL CHECK(byte_count >= 0),
                row_count INTEGER NOT NULL CHECK(row_count > 0),
                source_path TEXT NOT NULL,
                imported_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS inventory_refs (
                id INTEGER PRIMARY KEY,
                inventory_id INTEGER NOT NULL REFERENCES inventories(id),
                ordinal INTEGER NOT NULL CHECK(ordinal > 0),
                ref TEXT NOT NULL,
                tag_object TEXT NOT NULL,
                peeled_commit TEXT NOT NULL,
                tag_date TEXT NOT NULL,
                has_cargo_workspace INTEGER NOT NULL
                    CHECK(has_cargo_workspace IN (0, 1)),
                workspace_metadata_json TEXT NOT NULL,
                inventory_row_json TEXT NOT NULL,
                UNIQUE(inventory_id, ref),
                UNIQUE(inventory_id, ordinal)
            );

            CREATE INDEX IF NOT EXISTS inventory_refs_commit_idx
                ON inventory_refs(inventory_id, peeled_commit);
            CREATE INDEX IF NOT EXISTS inventory_refs_physical_idx
                ON inventory_refs(ref, tag_object, peeled_commit, inventory_id);

            CREATE TABLE IF NOT EXISTS ref_inputs (
                inventory_ref_id INTEGER PRIMARY KEY REFERENCES inventory_refs(id),
                inputs_json TEXT NOT NULL,
                effective_sha256 TEXT NOT NULL CHECK(length(effective_sha256) = 64),
                generation INTEGER NOT NULL CHECK(generation >= 0),
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS input_history (
                id INTEGER PRIMARY KEY,
                inventory_ref_id INTEGER NOT NULL REFERENCES inventory_refs(id),
                previous_sha256 TEXT,
                effective_sha256 TEXT NOT NULL CHECK(length(effective_sha256) = 64),
                generation INTEGER NOT NULL CHECK(generation >= 0),
                inputs_json TEXT NOT NULL,
                changed_at TEXT NOT NULL,
                invalidated_from TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS stage_attempts (
                id INTEGER PRIMARY KEY,
                inventory_ref_id INTEGER NOT NULL REFERENCES inventory_refs(id),
                stage TEXT NOT NULL CHECK(stage IN ({','.join(repr(s) for s in STAGES)})),
                status TEXT NOT NULL
                    CHECK(status IN ('success', 'failure', 'invalidated')),
                inputs_sha256 TEXT NOT NULL CHECK(length(inputs_sha256) = 64),
                input_generation INTEGER NOT NULL CHECK(input_generation >= 0),
                predecessor_attempt_id INTEGER REFERENCES stage_attempts(id),
                logs_json TEXT NOT NULL,
                artifact_path TEXT,
                artifact_sha256 TEXT,
                artifact_evidence_json TEXT NOT NULL,
                message TEXT,
                details_json TEXT NOT NULL,
                recorded_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS stage_attempts_ref_idx
                ON stage_attempts(inventory_ref_id, id);

            CREATE TABLE IF NOT EXISTS stage_current (
                inventory_ref_id INTEGER NOT NULL REFERENCES inventory_refs(id),
                stage TEXT NOT NULL CHECK(stage IN ({','.join(repr(s) for s in STAGES)})),
                status TEXT NOT NULL
                    CHECK(status IN ('success', 'failure', 'invalidated')),
                attempt_id INTEGER NOT NULL REFERENCES stage_attempts(id),
                PRIMARY KEY(inventory_ref_id, stage)
            );

            CREATE TABLE IF NOT EXISTS carry_forward_events (
                id INTEGER PRIMARY KEY,
                source_inventory_ref_id INTEGER NOT NULL REFERENCES inventory_refs(id),
                target_inventory_ref_id INTEGER NOT NULL REFERENCES inventory_refs(id),
                source_attempt_id INTEGER NOT NULL REFERENCES stage_attempts(id),
                target_attempt_id INTEGER NOT NULL REFERENCES stage_attempts(id),
                stage TEXT NOT NULL CHECK(stage IN ({','.join(repr(s) for s in STAGES)})),
                physical_identity_sha256 TEXT NOT NULL CHECK(length(physical_identity_sha256) = 64),
                source_inputs_json TEXT NOT NULL,
                artifact_rechecked INTEGER NOT NULL CHECK(artifact_rechecked IN (0, 1)),
                carried_at TEXT NOT NULL
            );

            CREATE TRIGGER IF NOT EXISTS inventories_no_update
            BEFORE UPDATE ON inventories BEGIN
                SELECT RAISE(ABORT, 'inventories are immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS inventories_no_delete
            BEFORE DELETE ON inventories BEGIN
                SELECT RAISE(ABORT, 'inventories are immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS inventory_refs_no_update
            BEFORE UPDATE ON inventory_refs BEGIN
                SELECT RAISE(ABORT, 'inventory refs are immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS inventory_refs_no_delete
            BEFORE DELETE ON inventory_refs BEGIN
                SELECT RAISE(ABORT, 'inventory refs are immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS input_history_no_update
            BEFORE UPDATE ON input_history BEGIN
                SELECT RAISE(ABORT, 'input history is immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS input_history_no_delete
            BEFORE DELETE ON input_history BEGIN
                SELECT RAISE(ABORT, 'input history is immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS stage_attempts_no_update
            BEFORE UPDATE ON stage_attempts BEGIN
                SELECT RAISE(ABORT, 'stage attempts are immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS stage_attempts_no_delete
            BEFORE DELETE ON stage_attempts BEGIN
                SELECT RAISE(ABORT, 'stage attempts are immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS carry_forward_no_update
            BEFORE UPDATE ON carry_forward_events BEGIN
                SELECT RAISE(ABORT, 'carry-forward audit is immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS carry_forward_no_delete
            BEFORE DELETE ON carry_forward_events BEGIN
                SELECT RAISE(ABORT, 'carry-forward audit is immutable');
            END;
            """
        )
        if is_new:
            self._db.execute(
                "INSERT INTO schema_meta(key, value) VALUES('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

    @staticmethod
    def _parse_inventory(raw: bytes) -> list[dict[str, Any]]:
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ReleaseStateError("inventory must be UTF-8") from exc

        reader = csv.DictReader(io.StringIO(text, newline=""), delimiter="\t")
        if reader.fieldnames is None:
            raise ReleaseStateError("inventory has no header")
        missing = [
            column for column in REQUIRED_INVENTORY_COLUMNS if column not in reader.fieldnames
        ]
        if missing:
            raise ReleaseStateError(
                "inventory is missing required columns: " + ", ".join(missing)
            )

        result: list[dict[str, Any]] = []
        seen_refs: set[str] = set()
        for line_number, raw_row in enumerate(reader, start=2):
            if None in raw_row:
                raise ReleaseStateError(
                    f"line {line_number} has more fields than the header"
                )
            row = {key: (value or "") for key, value in raw_row.items()}
            if not any(row.values()):
                continue
            ref = row["ref"]
            if not ref.startswith("rust-v"):
                raise ReleaseStateError(
                    f"line {line_number} ref is not a physical rust-v tag: {ref!r}"
                )
            if ref in seen_refs:
                raise ReleaseStateError(
                    f"line {line_number} repeats physical ref {ref!r}"
                )
            seen_refs.add(ref)
            for field in ("tag_object", "commit"):
                if not OID_RE.fullmatch(row[field]):
                    raise ReleaseStateError(
                        f"line {line_number} {field} is not a Git object ID"
                    )
            has_workspace = _parse_bool(
                row["has_cargo_workspace"],
                f"line {line_number} has_cargo_workspace",
            )
            extra_fields = {
                key: value
                for key, value in row.items()
                if key not in REQUIRED_INVENTORY_COLUMNS
            }
            workspace_metadata = {
                "has_cargo_workspace": has_workspace,
                "source_version": row.get("source_version") or None,
                "inventory_fields": extra_fields,
            }
            result.append(
                {
                    "ref": ref,
                    "tag_object": row["tag_object"].lower(),
                    "commit": row["commit"].lower(),
                    "tag_date": row["tag_date"],
                    "has_cargo_workspace": has_workspace,
                    "workspace_metadata": workspace_metadata,
                    "inventory_row": row,
                }
            )
        if not result:
            raise ReleaseStateError("inventory contains no physical refs")
        return result

    @staticmethod
    def _effective_inputs(
        inventory_sha256: str,
        row: Mapping[str, Any],
        inputs: Mapping[str, Any],
    ) -> str:
        identity = {
            "inventory_sha256": inventory_sha256,
            "ref": row["ref"],
            "tag_object": row["tag_object"],
            "peeled_commit": row["commit"],
            "workspace_metadata": row["workspace_metadata"],
            "build_inputs": inputs,
        }
        return _json_hash(identity)

    @staticmethod
    def _physical_identity(row: Mapping[str, Any]) -> dict[str, str]:
        return {
            "ref": str(row["ref"]),
            "tag_object": str(row["tag_object"]),
            "peeled_commit": str(row.get("commit", row.get("peeled_commit"))),
        }

    def _find_carry_source(self, row: Mapping[str, Any]) -> Optional[sqlite3.Row]:
        active = self._db.execute(
            "SELECT value FROM schema_meta WHERE key = 'active_inventory_sha256'"
        ).fetchone()
        active_sha = active["value"] if active is not None else ""
        return self._db.execute(
            """
            SELECT r.id, r.ref, r.tag_object, r.peeled_commit,
                   i.sha256 AS inventory_sha256,
                   ri.inputs_json, ri.effective_sha256, ri.generation
            FROM inventory_refs AS r
            JOIN inventories AS i ON i.id = r.inventory_id
            JOIN ref_inputs AS ri ON ri.inventory_ref_id = r.id
            WHERE r.ref = ? AND r.tag_object = ? AND r.peeled_commit = ?
            ORDER BY CASE WHEN i.sha256 = ? THEN 0 ELSE 1 END, i.id DESC
            LIMIT 1
            """,
            (row["ref"], row["tag_object"], row["commit"], active_sha),
        ).fetchone()

    @staticmethod
    def _declared_inputs_match(row: Mapping[str, Any], inputs: Mapping[str, Any]) -> bool:
        inventory_row = row["inventory_row"]
        for key in REQUIRED_BUILD_INPUTS:
            declared = inventory_row.get(key)
            if declared not in (None, "") and inputs.get(key) != declared:
                return False
        return True

    def import_inventory(
        self,
        path: os.PathLike[str] | str,
        *,
        activate: bool = True,
        carry_forward: bool = True,
    ) -> dict[str, Any]:
        source = Path(path)
        raw = source.read_bytes()
        inventory_sha256 = hashlib.sha256(raw).hexdigest()
        rows = self._parse_inventory(raw)
        imported_at = _utc_now()
        created = False
        carried_refs = 0
        carried_attempts = 0

        with self._transaction():
            existing = self._db.execute(
                "SELECT id, row_count, byte_count FROM inventories WHERE sha256 = ?",
                (inventory_sha256,),
            ).fetchone()
            if existing is not None:
                if existing["row_count"] != len(rows) or existing["byte_count"] != len(raw):
                    raise ReleaseStateError(
                        "inventory hash collision or corrupt database metadata"
                    )
                inventory_id = existing["id"]
            else:
                cursor = self._db.execute(
                    """
                    INSERT INTO inventories(
                        sha256, byte_count, row_count, source_path, imported_at
                    ) VALUES(?, ?, ?, ?, ?)
                    """,
                    (
                        inventory_sha256,
                        len(raw),
                        len(rows),
                        str(source.resolve()),
                        imported_at,
                    ),
                )
                inventory_id = cursor.lastrowid
                created = True
                for ordinal, row in enumerate(rows, start=1):
                    carry_source = self._find_carry_source(row) if carry_forward else None
                    carried_inputs: dict[str, Any] = {}
                    if carry_source is not None:
                        possible_inputs = json.loads(carry_source["inputs_json"])
                        if self._declared_inputs_match(row, possible_inputs):
                            carried_inputs = possible_inputs
                        else:
                            carry_source = None
                    inputs_json = _canonical_json(carried_inputs)
                    cursor = self._db.execute(
                        """
                        INSERT INTO inventory_refs(
                            inventory_id, ordinal, ref, tag_object, peeled_commit,
                            tag_date, has_cargo_workspace,
                            workspace_metadata_json, inventory_row_json
                        ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            inventory_id,
                            ordinal,
                            row["ref"],
                            row["tag_object"],
                            row["commit"],
                            row["tag_date"],
                            int(row["has_cargo_workspace"]),
                            _canonical_json(row["workspace_metadata"]),
                            _canonical_json(row["inventory_row"]),
                        ),
                    )
                    ref_id = cursor.lastrowid
                    inputs_sha256 = self._effective_inputs(
                        inventory_sha256, row, carried_inputs
                    )
                    self._db.execute(
                        """
                        INSERT INTO ref_inputs(
                            inventory_ref_id, inputs_json, effective_sha256,
                            generation, updated_at
                        ) VALUES(?, ?, ?, 0, ?)
                        """,
                        (ref_id, inputs_json, inputs_sha256, imported_at),
                    )
                    self._db.execute(
                        """
                        INSERT INTO input_history(
                            inventory_ref_id, previous_sha256, effective_sha256,
                            generation, inputs_json, changed_at, invalidated_from
                        ) VALUES(?, NULL, ?, 0, ?, ?, 'preflight')
                        """,
                        (ref_id, inputs_sha256, inputs_json, imported_at),
                    )
                    details = _canonical_json(
                        {"inventory_sha256": inventory_sha256, "ordinal": ordinal}
                    )
                    attempt = self._db.execute(
                        """
                        INSERT INTO stage_attempts(
                            inventory_ref_id, stage, status, inputs_sha256,
                            input_generation, predecessor_attempt_id, logs_json,
                            artifact_path, artifact_sha256, artifact_evidence_json,
                            message, details_json, recorded_at
                        ) VALUES(?, 'inventoried', 'success', ?, 0, NULL, '[]',
                                 NULL, NULL, '{}',
                                 'imported from immutable inventory', ?, ?)
                        """,
                        (ref_id, inputs_sha256, details, imported_at),
                    ).lastrowid
                    self._db.execute(
                        """
                        INSERT INTO stage_current(
                            inventory_ref_id, stage, status, attempt_id
                        ) VALUES(?, 'inventoried', 'success', ?)
                        """,
                        (ref_id, attempt),
                    )
                    if carry_source is not None:
                        count = self._carry_forward_attempts(
                            carry_source,
                            ref_id,
                            row,
                            inputs_sha256,
                            attempt,
                            imported_at,
                        )
                        if count:
                            carried_refs += 1
                            carried_attempts += count

            if activate:
                self._db.execute(
                    """
                    INSERT INTO schema_meta(key, value)
                    VALUES('active_inventory_sha256', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (inventory_sha256,),
                )

        return {
            "inventory_sha256": inventory_sha256,
            "row_count": len(rows),
            "created": created,
            "active": activate,
            "carried_refs": carried_refs,
            "carried_attempts": carried_attempts,
        }

    def _carry_forward_attempts(
        self,
        source: sqlite3.Row,
        target_ref_id: int,
        target_row: Mapping[str, Any],
        target_inputs_sha256: str,
        target_predecessor_id: int,
        now: str,
    ) -> int:
        source_inputs = json.loads(source["inputs_json"])
        physical = self._physical_identity(target_row)
        physical_hash = _json_hash(physical)
        current = self._db.execute(
            """
            SELECT sc.stage, sc.status, a.*
            FROM stage_current AS sc
            JOIN stage_attempts AS a ON a.id = sc.attempt_id
            WHERE sc.inventory_ref_id = ?
            """,
            (source["id"],),
        ).fetchall()
        by_stage = {entry["stage"]: entry for entry in current}
        predecessor = target_predecessor_id
        source_inventoried = by_stage.get("inventoried")
        if (
            source_inventoried is None
            or source_inventoried["status"] != "success"
            or source_inventoried["inputs_sha256"] != source["effective_sha256"]
            or source_inventoried["input_generation"] != source["generation"]
        ):
            return 0
        source_predecessor = source_inventoried["id"]
        carried = 0
        for stage in STAGES[1:]:
            old = by_stage.get(stage)
            if (
                old is None
                or old["status"] != "success"
                or old["inputs_sha256"] != source["effective_sha256"]
                or old["input_generation"] != source["generation"]
                or old["predecessor_attempt_id"] != source_predecessor
            ):
                break
            logs = json.loads(old["logs_json"])
            details = json.loads(old["details_json"])
            evidence = json.loads(old["artifact_evidence_json"])
            try:
                self._validate_stored_logs(logs)
                rechecked = self._validate_stored_artifact(
                    stage,
                    old["artifact_path"],
                    old["artifact_sha256"],
                    evidence,
                )
                self._validate_success_evidence(
                    stage,
                    details,
                    source_inputs,
                    physical,
                    logs,
                )
            except ReleaseStateError:
                break
            details = dict(details)
            details["carry_forward"] = {
                "source_inventory_sha256": source["inventory_sha256"],
                "source_inventory_ref_id": source["id"],
                "source_attempt_id": old["id"],
                "source_inputs_sha256": source["effective_sha256"],
                "physical_identity_sha256": physical_hash,
            }
            new_attempt = self._db.execute(
                """
                INSERT INTO stage_attempts(
                    inventory_ref_id, stage, status, inputs_sha256,
                    input_generation, predecessor_attempt_id, logs_json,
                    artifact_path, artifact_sha256, artifact_evidence_json,
                    message, details_json, recorded_at
                ) VALUES(?, ?, 'success', ?, 0, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    target_ref_id,
                    stage,
                    target_inputs_sha256,
                    predecessor,
                    old["logs_json"],
                    old["artifact_path"],
                    old["artifact_sha256"],
                    old["artifact_evidence_json"],
                    f"carried forward from inventory {source['inventory_sha256']}",
                    _canonical_json(details),
                    now,
                ),
            ).lastrowid
            self._db.execute(
                """
                INSERT INTO stage_current(
                    inventory_ref_id, stage, status, attempt_id
                ) VALUES(?, ?, 'success', ?)
                """,
                (target_ref_id, stage, new_attempt),
            )
            self._db.execute(
                """
                INSERT INTO carry_forward_events(
                    source_inventory_ref_id, target_inventory_ref_id,
                    source_attempt_id, target_attempt_id, stage,
                    physical_identity_sha256, source_inputs_json,
                    artifact_rechecked, carried_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source["id"],
                    target_ref_id,
                    old["id"],
                    new_attempt,
                    stage,
                    physical_hash,
                    source["inputs_json"],
                    int(rechecked),
                    now,
                ),
            )
            predecessor = new_attempt
            source_predecessor = old["id"]
            carried += 1
        return carried

    def _inventory(self, inventory: Optional[str]) -> sqlite3.Row:
        if inventory is None:
            active = self._db.execute(
                "SELECT value FROM schema_meta WHERE key = 'active_inventory_sha256'"
            ).fetchone()
            if active is None:
                raise ReleaseStateError("no active inventory; import one first")
            inventory = active["value"]
        if not isinstance(inventory, str) or not INVENTORY_SELECTOR_RE.fullmatch(inventory):
            raise ReleaseStateError(
                "inventory selector must be 8 to 64 hexadecimal digits"
            )
        matches = self._db.execute(
            "SELECT * FROM inventories WHERE substr(sha256, 1, ?) = ? ORDER BY id",
            (len(inventory), inventory.lower()),
        ).fetchall()
        if not matches:
            raise ReleaseStateError(f"unknown inventory {inventory!r}")
        if len(matches) > 1:
            raise ReleaseStateError(f"ambiguous inventory prefix {inventory!r}")
        return matches[0]

    def _ref(self, inventory_id: int, ref: str) -> sqlite3.Row:
        row = self._db.execute(
            "SELECT * FROM inventory_refs WHERE inventory_id = ? AND ref = ?",
            (inventory_id, ref),
        ).fetchone()
        if row is None:
            raise ReleaseStateError(f"inventory does not contain physical ref {ref!r}")
        return row

    @staticmethod
    def _ref_identity(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "ref": row["ref"],
            "tag_object": row["tag_object"],
            "commit": row["peeled_commit"],
            "workspace_metadata": json.loads(row["workspace_metadata_json"]),
        }

    def get_ref(self, ref: str, *, inventory: Optional[str] = None) -> dict[str, Any]:
        inv = self._inventory(inventory)
        row = self._ref(inv["id"], ref)
        result = self._ref_identity(row)
        result.update(
            {
                "ordinal": row["ordinal"],
                "tag_date": row["tag_date"],
                "has_cargo_workspace": bool(row["has_cargo_workspace"]),
                "inventory_sha256": inv["sha256"],
                "inventory_row": json.loads(row["inventory_row_json"]),
            }
        )
        return result

    def get_build_inputs(
        self,
        ref: str,
        *,
        inventory: Optional[str] = None,
    ) -> dict[str, Any]:
        """Return the current build-input document and its CAS identity.

        Importers must merge the fields they own into this document instead of
        reconstructing it.  Reconstructing it would silently discard recipe,
        patch, script, and archive identities managed by later pipeline stages.
        """
        inv = self._inventory(inventory)
        row = self._ref(inv["id"], ref)
        current = self._db.execute(
            """
            SELECT inputs_json, effective_sha256, generation
            FROM ref_inputs WHERE inventory_ref_id = ?
            """,
            (row["id"],),
        ).fetchone()
        if current is None:
            raise ReleaseStateError("ref has no build-input identity")
        return {
            "ref": ref,
            "inventory_sha256": inv["sha256"],
            "inputs": json.loads(current["inputs_json"]),
            "inputs_sha256": current["effective_sha256"],
            "input_generation": current["generation"],
        }

    def activate_inventory_after_preflight(self, inventory: str) -> dict[str, Any]:
        """Atomically activate an inventory whose refs all passed current preflight.

        The check and active-pointer update intentionally share one immediate
        transaction.  A refresh may therefore populate an inactive snapshot in
        several resumable calls without exposing a partially preflighted active
        inventory.
        """
        with self._transaction():
            inv = self._inventory(inventory)
            rows = self._db.execute(
                """
                SELECT r.ref,
                       inputs.effective_sha256, inputs.generation,
                       preflight_current.status AS preflight_status,
                       preflight_attempt.inputs_sha256 AS preflight_inputs_sha256,
                       preflight_attempt.input_generation AS preflight_generation,
                       preflight_attempt.predecessor_attempt_id,
                       inventoried_current.status AS inventoried_status,
                       inventoried_current.attempt_id AS inventoried_attempt_id
                FROM inventory_refs AS r
                JOIN ref_inputs AS inputs ON inputs.inventory_ref_id = r.id
                LEFT JOIN stage_current AS preflight_current
                  ON preflight_current.inventory_ref_id = r.id
                 AND preflight_current.stage = 'preflight'
                LEFT JOIN stage_attempts AS preflight_attempt
                  ON preflight_attempt.id = preflight_current.attempt_id
                LEFT JOIN stage_current AS inventoried_current
                  ON inventoried_current.inventory_ref_id = r.id
                 AND inventoried_current.stage = 'inventoried'
                WHERE r.inventory_id = ?
                ORDER BY r.ordinal
                """,
                (inv["id"],),
            ).fetchall()
            stale = [
                row["ref"]
                for row in rows
                if row["preflight_status"] != "success"
                or row["inventoried_status"] != "success"
                or row["preflight_inputs_sha256"] != row["effective_sha256"]
                or row["preflight_generation"] != row["generation"]
                or row["predecessor_attempt_id"] != row["inventoried_attempt_id"]
            ]
            if stale:
                preview = ", ".join(stale[:5])
                if len(stale) > 5:
                    preview += f", ... ({len(stale)} total)"
                raise ReleaseStateError(
                    "cannot activate inventory before every ref has current "
                    f"successful preflight: {preview}"
                )
            previous = self._db.execute(
                "SELECT value FROM schema_meta WHERE key = 'active_inventory_sha256'"
            ).fetchone()
            self._db.execute(
                """
                INSERT INTO schema_meta(key, value)
                VALUES('active_inventory_sha256', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (inv["sha256"],),
            )
        return {
            "inventory_sha256": inv["sha256"],
            "previous_inventory_sha256": (
                previous["value"] if previous is not None else None
            ),
            "row_count": len(rows),
            "activated": True,
        }

    def transition_token(
        self,
        ref: str,
        stage: str,
        *,
        inventory: Optional[str] = None,
    ) -> dict[str, Any]:
        if stage not in STAGE_INDEX or stage == "inventoried":
            raise ReleaseStateError("stage must be a stage after inventoried")
        inv = self._inventory(inventory)
        row = self._ref(inv["id"], ref)
        inputs = self._db.execute(
            "SELECT effective_sha256, generation FROM ref_inputs WHERE inventory_ref_id = ?",
            (row["id"],),
        ).fetchone()
        predecessor = self._db.execute(
            "SELECT attempt_id, status FROM stage_current WHERE inventory_ref_id = ? AND stage = ?",
            (row["id"], STAGES[STAGE_INDEX[stage] - 1]),
        ).fetchone()
        current = self._db.execute(
            "SELECT attempt_id FROM stage_current WHERE inventory_ref_id = ? AND stage = ?",
            (row["id"], stage),
        ).fetchone()
        return {
            "inputs_sha256": inputs["effective_sha256"],
            "input_generation": inputs["generation"],
            "predecessor_attempt_id": (
                predecessor["attempt_id"] if predecessor is not None else None
            ),
            "predecessor_status": predecessor["status"] if predecessor is not None else None,
            "current_attempt_id": current["attempt_id"] if current is not None else None,
        }

    def _invalidate_from(
        self,
        ref_id: int,
        start_index: int,
        inputs_sha256: str,
        input_generation: int,
        reason: str,
        now: str,
    ) -> list[str]:
        current = {
            row["stage"]: row
            for row in self._db.execute(
                """
                SELECT sc.stage, sc.status, sc.attempt_id,
                       a.inputs_sha256, a.input_generation
                FROM stage_current AS sc
                JOIN stage_attempts AS a ON a.id = sc.attempt_id
                WHERE sc.inventory_ref_id = ?
                """,
                (ref_id,),
            )
        }
        invalidated: list[str] = []
        for stage in STAGES[start_index:]:
            prior = current.get(stage)
            if prior is None:
                continue
            if (
                prior["status"] == "invalidated"
                and prior["inputs_sha256"] == inputs_sha256
                and prior["input_generation"] == input_generation
            ):
                continue
            details = _canonical_json(
                {
                    "reason": reason,
                    "prior_attempt_id": prior["attempt_id"],
                    "prior_status": prior["status"],
                }
            )
            attempt = self._db.execute(
                """
                INSERT INTO stage_attempts(
                    inventory_ref_id, stage, status, inputs_sha256,
                    input_generation, predecessor_attempt_id, logs_json,
                    artifact_path, artifact_sha256, artifact_evidence_json,
                    message, details_json, recorded_at
                ) VALUES(?, ?, 'invalidated', ?, ?, NULL, '[]', NULL, NULL,
                         '{}', ?, ?, ?)
                """,
                (ref_id, stage, inputs_sha256, input_generation, reason, details, now),
            ).lastrowid
            self._db.execute(
                """
                UPDATE stage_current SET status = 'invalidated', attempt_id = ?
                WHERE inventory_ref_id = ? AND stage = ?
                """,
                (attempt, ref_id, stage),
            )
            invalidated.append(stage)
        return invalidated

    def set_build_inputs(
        self,
        ref: str,
        inputs: Mapping[str, Any],
        *,
        expected_inputs_sha256: str,
        expected_generation: Optional[int] = None,
        inventory: Optional[str] = None,
        invalidate_from: str = "preflight",
    ) -> dict[str, Any]:
        if invalidate_from not in STAGE_INDEX or invalidate_from == "inventoried":
            raise ReleaseStateError("invalidate_from must be a stage after inventoried")
        expected = _validated_sha256(expected_inputs_sha256, "expected inputs SHA-256")
        assert expected is not None
        if not isinstance(inputs, Mapping):
            raise ReleaseStateError("build inputs must be a JSON object")
        inputs_dict = dict(inputs)
        inputs_json = _canonical_json(inputs_dict)
        now = _utc_now()

        with self._transaction():
            inv = self._inventory(inventory)
            row = self._ref(inv["id"], ref)
            current = self._db.execute(
                "SELECT * FROM ref_inputs WHERE inventory_ref_id = ?",
                (row["id"],),
            ).fetchone()
            if current is None:
                raise ReleaseStateError("ref has no build-input identity")
            if current["effective_sha256"] != expected:
                raise ReleaseStateError(
                    "stale build-input CAS token: expected "
                    f"{expected}, current is {current['effective_sha256']}"
                )
            if expected_generation is not None and current["generation"] != expected_generation:
                raise ReleaseStateError(
                    "stale build-input generation: expected "
                    f"{expected_generation}, current is {current['generation']}"
                )
            identity = {
                "ref": row["ref"],
                "tag_object": row["tag_object"],
                "commit": row["peeled_commit"],
                "workspace_metadata": json.loads(row["workspace_metadata_json"]),
            }
            effective_sha256 = self._effective_inputs(
                inv["sha256"], identity, inputs_dict
            )
            if current["effective_sha256"] == effective_sha256:
                return {
                    "ref": ref,
                    "inputs_sha256": effective_sha256,
                    "input_generation": current["generation"],
                    "changed": False,
                    "invalidated": [],
                    "effective_invalidate_from": None,
                }

            # Build inputs participate in every downstream claim.  The safe
            # earliest stage is therefore always preflight; callers may ask for
            # preflight but can never preserve evidence by naming a later stage.
            effective_invalidate_from = "preflight"
            generation = current["generation"] + 1
            self._db.execute(
                """
                UPDATE ref_inputs
                SET inputs_json = ?, effective_sha256 = ?, generation = ?, updated_at = ?
                WHERE inventory_ref_id = ? AND effective_sha256 = ? AND generation = ?
                """,
                (
                    inputs_json,
                    effective_sha256,
                    generation,
                    now,
                    row["id"],
                    expected,
                    current["generation"],
                ),
            )
            if self._db.execute("SELECT changes() AS n").fetchone()["n"] != 1:
                raise ReleaseStateError("build-input CAS lost a concurrent update")
            self._db.execute(
                """
                INSERT INTO input_history(
                    inventory_ref_id, previous_sha256, effective_sha256,
                    generation, inputs_json, changed_at, invalidated_from
                ) VALUES(?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    current["effective_sha256"],
                    effective_sha256,
                    generation,
                    inputs_json,
                    now,
                    effective_invalidate_from,
                ),
            )
            inventory_details = _canonical_json(
                {
                    "inventory_sha256": inv["sha256"],
                    "ordinal": row["ordinal"],
                    "reason": "inventory identity rebound to changed build inputs",
                    "previous_inputs_sha256": current["effective_sha256"],
                }
            )
            inventoried_attempt = self._db.execute(
                """
                INSERT INTO stage_attempts(
                    inventory_ref_id, stage, status, inputs_sha256,
                    input_generation, predecessor_attempt_id, logs_json,
                    artifact_path, artifact_sha256, artifact_evidence_json,
                    message, details_json, recorded_at
                ) VALUES(?, 'inventoried', 'success', ?, ?, NULL, '[]',
                         NULL, NULL, '{}',
                         'inventory identity rebound after build-input change', ?, ?)
                """,
                (row["id"], effective_sha256, generation, inventory_details, now),
            ).lastrowid
            self._db.execute(
                """
                UPDATE stage_current SET status = 'success', attempt_id = ?
                WHERE inventory_ref_id = ? AND stage = 'inventoried'
                """,
                (inventoried_attempt, row["id"]),
            )
            invalidated = self._invalidate_from(
                row["id"],
                STAGE_INDEX[effective_invalidate_from],
                effective_sha256,
                generation,
                "build inputs changed",
                now,
            )

        return {
            "ref": ref,
            "inputs_sha256": effective_sha256,
            "input_generation": generation,
            "changed": True,
            "invalidated": invalidated,
            "requested_invalidate_from": invalidate_from,
            "effective_invalidate_from": effective_invalidate_from,
        }

    @staticmethod
    def _prepare_logs(
        logs: Optional[Sequence[str | Mapping[str, Any] | Sequence[Optional[str]]]],
    ) -> list[dict[str, Any]]:
        prepared: list[dict[str, Any]] = []
        for entry in logs or ():
            if isinstance(entry, (str, os.PathLike)):
                raw: dict[str, Any] = {"path": os.fspath(entry)}
            elif isinstance(entry, Mapping):
                raw = dict(entry)
            else:
                pair = list(entry)
                if len(pair) != 2:
                    raise ReleaseStateError("each log tuple must be (path, sha256)")
                raw = {"path": str(pair[0]), "sha256": pair[1]}
            path = _nonempty_string(raw.get("path"), "log path")
            supplied_hash = _validated_sha256(raw.get("sha256"), "log SHA-256")
            local = Path(path)
            if local.is_file():
                actual_hash = _file_sha256(local)
                if supplied_hash is not None and supplied_hash != actual_hash:
                    raise ReleaseStateError(f"log SHA-256 does not match {path!r}")
                prepared.append(
                    {
                        "kind": "local",
                        "path": str(local.resolve()),
                        "sha256": actual_hash,
                        "byte_count": local.stat().st_size,
                    }
                )
                continue
            if raw.get("kind") != "authenticated_remote" or raw.get("authenticated") is not True:
                raise ReleaseStateError(
                    f"log {path!r} is not readable locally and lacks authenticated remote evidence"
                )
            host = _nonempty_string(raw.get("host"), "remote log host")
            method = _nonempty_string(
                raw.get("verification_method"), "remote log verification_method"
            )
            if supplied_hash is None:
                raise ReleaseStateError("authenticated remote log evidence requires sha256")
            normalized = dict(raw)
            normalized.update(
                {
                    "kind": "authenticated_remote",
                    "path": path,
                    "sha256": supplied_hash,
                    "host": host,
                    "authenticated": True,
                    "verification_method": method,
                }
            )
            prepared.append(normalized)
        return prepared

    @staticmethod
    def _prepare_remote_artifact(
        evidence: Mapping[str, Any],
    ) -> tuple[str, str, dict[str, Any]]:
        raw = dict(evidence)
        if raw.get("kind") != "authenticated_remote" or raw.get("authenticated") is not True:
            raise ReleaseStateError(
                "remote artifact evidence must have kind=authenticated_remote and authenticated=true"
            )
        location = _nonempty_string(
            raw.get("location", raw.get("path")), "remote artifact location"
        )
        host = _nonempty_string(raw.get("host"), "remote artifact host")
        method = _nonempty_string(
            raw.get("verification_method"), "remote artifact verification_method"
        )
        sha256 = _validated_sha256(raw.get("sha256"), "remote artifact SHA-256")
        if sha256 is None:
            raise ReleaseStateError("remote artifact evidence requires sha256")
        normalized = dict(raw)
        normalized.update(
            {
                "kind": "authenticated_remote",
                "location": location,
                "host": host,
                "sha256": sha256,
                "authenticated": True,
                "verification_method": method,
            }
        )
        if raw.get("verified_at") is not None:
            normalized["verified_at"] = _nonempty_string(
                raw["verified_at"], "remote artifact verified_at"
            )
        return location, sha256, normalized

    @staticmethod
    def _prepare_artifact(
        artifact_path: Optional[os.PathLike[str] | str],
        artifact_sha256: Optional[str],
        artifact_evidence: Optional[Mapping[str, Any]],
    ) -> tuple[Optional[str], Optional[str], dict[str, Any]]:
        expected = _validated_sha256(artifact_sha256, "artifact SHA-256")
        if artifact_evidence is not None:
            if artifact_path is not None:
                raise ReleaseStateError(
                    "choose a readable local artifact or authenticated remote evidence, not both"
                )
            path, actual, evidence = ReleaseState._prepare_remote_artifact(
                artifact_evidence
            )
            if expected is not None and expected != actual:
                raise ReleaseStateError(
                    "artifact SHA-256 differs from authenticated remote evidence"
                )
            return path, actual, evidence
        if artifact_path is None:
            if expected is not None:
                raise ReleaseStateError(
                    "a bare artifact SHA-256 is insufficient; provide a readable file or authenticated remote evidence"
                )
            return None, None, {}
        path = os.fspath(artifact_path)
        local = Path(path)
        if not local.is_file():
            raise ReleaseStateError(
                f"artifact {path!r} is not a readable local file; provide authenticated remote evidence"
            )
        actual = _file_sha256(local)
        if expected is not None and expected != actual:
            raise ReleaseStateError(f"artifact SHA-256 does not match {path!r}")
        return (
            str(local.resolve()),
            actual,
            {
                "kind": "local",
                "path": str(local.resolve()),
                "sha256": actual,
                "byte_count": local.stat().st_size,
            },
        )

    @staticmethod
    def _validate_stored_logs(logs: Any) -> None:
        if not isinstance(logs, list):
            raise ReleaseStateError("stored logs evidence is not a JSON array")
        for entry in logs:
            item = _require_mapping(entry, "stored log")
            path = _nonempty_string(item.get("path"), "stored log path")
            expected = _validated_sha256(item.get("sha256"), "stored log SHA-256")
            if expected is None:
                raise ReleaseStateError("stored log has no SHA-256")
            if item.get("kind") == "local":
                local = Path(path)
                if not local.is_file() or _file_sha256(local) != expected:
                    raise ReleaseStateError(f"stored local log changed or vanished: {path!r}")
            elif item.get("kind") == "authenticated_remote":
                if item.get("authenticated") is not True:
                    raise ReleaseStateError("stored remote log is not authenticated")
                _nonempty_string(item.get("host"), "stored remote log host")
                _nonempty_string(
                    item.get("verification_method"),
                    "stored remote log verification_method",
                )
            else:
                raise ReleaseStateError("stored log evidence has an unknown kind")

    @staticmethod
    def _validate_stored_artifact(
        stage: str,
        path: Optional[str],
        sha256: Optional[str],
        evidence: Any,
    ) -> bool:
        if stage not in ARTIFACT_STAGES:
            return False
        expected = _validated_sha256(sha256, "stored artifact SHA-256")
        if expected is None:
            raise ReleaseStateError(f"{stage} has no artifact SHA-256")
        item = _require_mapping(evidence, "stored artifact evidence")
        if item.get("kind") == "local":
            local_path = _nonempty_string(
                item.get("path", path), "stored local artifact path"
            )
            if not Path(local_path).is_file() or _file_sha256(local_path) != expected:
                raise ReleaseStateError(
                    f"stored local artifact changed or vanished: {local_path!r}"
                )
            if _validated_sha256(item.get("sha256"), "artifact evidence SHA-256") != expected:
                raise ReleaseStateError("stored local artifact evidence hash differs")
            return True
        if item.get("kind") == "authenticated_remote":
            _, remote_hash, _ = ReleaseState._prepare_remote_artifact(item)
            if remote_hash != expected:
                raise ReleaseStateError("stored remote artifact evidence hash differs")
            return False
        raise ReleaseStateError(
            f"{stage} lacks readable local or authenticated remote artifact evidence"
        )

    @staticmethod
    def _validate_runtime_host(value: Any, field: str = "runtime_host") -> Mapping[str, Any]:
        host = _require_mapping(value, field)
        _nonempty_string(host.get("machine_id"), f"{field}.machine_id")
        if host.get("architecture") is not None and host.get("architecture") != "i386":
            raise ReleaseStateError(f"{field}.architecture must be exactly i386")
        if host.get("os_version") != "10.6.8":
            raise ReleaseStateError(f"{field}.os_version must be exactly 10.6.8")
        _nonempty_string(host.get("os_build"), f"{field}.os_build")
        if host.get("physical") is not True:
            raise ReleaseStateError(f"{field}.physical must be true")
        if host.get("authenticated") is not True:
            raise ReleaseStateError(f"{field}.authenticated must be true")
        return host

    @staticmethod
    def _validate_success_evidence(
        stage: str,
        details: Mapping[str, Any],
        inputs: Mapping[str, Any],
        physical: Mapping[str, Any],
        logs: Sequence[Mapping[str, Any]],
    ) -> None:
        if stage == "preflight":
            for key in REQUIRED_BUILD_INPUTS:
                value = _nonempty_string(inputs.get(key), f"build input {key}")
                if key == "compiler_commit" and not OID_RE.fullmatch(value):
                    raise ReleaseStateError(
                        "build input compiler_commit must be a Git object ID"
                    )
        if stage in LOG_REQUIRED_STAGES and not logs:
            raise ReleaseStateError(f"successful {stage} requires a hashed log")
        if stage == "locked_build":
            build = _require_mapping(details.get("build_status"), "build_status")
            _successful_status(build, "build_status")
            if build.get("target") != "i686-apple-darwin":
                raise ReleaseStateError(
                    "build_status.target must be i686-apple-darwin"
                )
            if build.get("profile") != "release":
                raise ReleaseStateError("build_status.profile must be release")
            if build.get("locked") is not True:
                raise ReleaseStateError("build_status.locked must be true")
        elif stage == "static_verified":
            macho = _require_mapping(details.get("macho_status"), "macho_status")
            _successful_status(macho, "macho_status")
            if macho.get("arch", macho.get("architecture")) != "i386":
                raise ReleaseStateError("macho_status architecture must be i386")
            minimum = str(macho.get("minimum_macos", macho.get("minimum_os", "")))
            if minimum not in ("10.6", "10.6.0"):
                raise ReleaseStateError("macho_status minimum macOS must be 10.6")
            if macho.get("forbidden_unresolved_symbols") != []:
                raise ReleaseStateError(
                    "macho_status.forbidden_unresolved_symbols must be an empty array"
                )
        elif stage == "runtime_version":
            ReleaseState._validate_runtime_host(details.get("runtime_host"))
            version = _require_mapping(details.get("version_status"), "version_status")
            _successful_status(version, "version_status")
            if version.get("exit_code") != 0:
                raise ReleaseStateError("version_status.exit_code must be zero")
            if version.get("matched_ref_version") is not True:
                raise ReleaseStateError(
                    "version_status.matched_ref_version must be true"
                )
            output = _nonempty_string(version.get("output"), "version_status.output")
            source_version = _nonempty_string(
                inputs.get("source_version"), "build input source_version"
            )
            if source_version not in output:
                raise ReleaseStateError(
                    "version_status.output does not contain source_version"
                )
        elif stage == "runtime_help":
            ReleaseState._validate_runtime_host(details.get("runtime_host"))
            help_status = _require_mapping(details.get("help_status"), "help_status")
            _successful_status(help_status, "help_status")
            if help_status.get("exit_code") != 0:
                raise ReleaseStateError("help_status.exit_code must be zero")
            if help_status.get("nonempty") is not True:
                raise ReleaseStateError("help_status.nonempty must be true")
            _nonempty_string(help_status.get("output"), "help_status.output")
        elif stage == "functional":
            ReleaseState._validate_runtime_host(details.get("runtime_host"))
            functional = _require_mapping(
                details.get("functional_status"), "functional_status"
            )
            _successful_status(functional, "functional_status")
            if functional.get("exit_code") != 0:
                raise ReleaseStateError("functional_status.exit_code must be zero")
            _nonempty_string(functional.get("probe"), "functional_status.probe")

    def _locked_build_attempt(self, ref_id: int) -> Optional[sqlite3.Row]:
        return self._db.execute(
            """
            SELECT a.* FROM stage_current AS sc
            JOIN stage_attempts AS a ON a.id = sc.attempt_id
            WHERE sc.inventory_ref_id = ? AND sc.stage = 'locked_build'
              AND sc.status = 'success'
            """,
            (ref_id,),
        ).fetchone()

    def record_stage(
        self,
        ref: str,
        stage: str,
        status: str,
        *,
        expected_inputs_sha256: str,
        expected_predecessor_attempt_id: int,
        expected_current_attempt_id: Optional[int] = None,
        expected_generation: Optional[int] = None,
        inventory: Optional[str] = None,
        logs: Optional[
            Sequence[str | Mapping[str, Any] | Sequence[Optional[str]]]
        ] = None,
        artifact_path: Optional[os.PathLike[str] | str] = None,
        artifact_sha256: Optional[str] = None,
        artifact_evidence: Optional[Mapping[str, Any]] = None,
        message: Optional[str] = None,
        details: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        if stage not in STAGE_INDEX or stage == "inventoried":
            raise ReleaseStateError("stage must be a stage after inventoried")
        if status not in ("success", "failure"):
            raise ReleaseStateError("status must be success or failure")
        expected = _validated_sha256(expected_inputs_sha256, "expected inputs SHA-256")
        assert expected is not None
        if not isinstance(expected_predecessor_attempt_id, int):
            raise ReleaseStateError("expected predecessor attempt id must be an integer")
        prepared_logs = self._prepare_logs(logs)
        prepared_path, prepared_hash, prepared_evidence = self._prepare_artifact(
            artifact_path, artifact_sha256, artifact_evidence
        )
        details_dict = dict(details or {})
        details_json = _canonical_json(details_dict)
        logs_json = _canonical_json(prepared_logs)
        now = _utc_now()
        index = STAGE_INDEX[stage]

        with self._transaction():
            inv = self._inventory(inventory)
            row = self._ref(inv["id"], ref)
            inputs = self._db.execute(
                "SELECT * FROM ref_inputs WHERE inventory_ref_id = ?",
                (row["id"],),
            ).fetchone()
            if inputs is None:
                raise ReleaseStateError("ref has no build-input identity")
            if inputs["effective_sha256"] != expected:
                raise ReleaseStateError(
                    "stale stage CAS token: expected inputs "
                    f"{expected}, current is {inputs['effective_sha256']}"
                )
            if expected_generation is not None and inputs["generation"] != expected_generation:
                raise ReleaseStateError(
                    "stale stage input generation: expected "
                    f"{expected_generation}, current is {inputs['generation']}"
                )
            predecessor = STAGES[index - 1]
            predecessor_state = self._db.execute(
                """
                SELECT sc.status, sc.attempt_id, a.inputs_sha256, a.input_generation
                FROM stage_current AS sc
                JOIN stage_attempts AS a ON a.id = sc.attempt_id
                WHERE sc.inventory_ref_id = ? AND sc.stage = ?
                """,
                (row["id"], predecessor),
            ).fetchone()
            if predecessor_state is None or predecessor_state["status"] != "success":
                raise ReleaseStateError(
                    f"cannot record {stage}: predecessor {predecessor} is not successful"
                )
            if predecessor_state["attempt_id"] != expected_predecessor_attempt_id:
                raise ReleaseStateError(
                    f"stale predecessor CAS token for {predecessor}: expected "
                    f"{expected_predecessor_attempt_id}, current is "
                    f"{predecessor_state['attempt_id']}"
                )
            if (
                predecessor_state["inputs_sha256"] != expected
                or predecessor_state["input_generation"] != inputs["generation"]
            ):
                raise ReleaseStateError(
                    f"cannot record {stage}: predecessor evidence belongs to stale build inputs"
                )
            current = self._db.execute(
                """
                SELECT attempt_id FROM stage_current
                WHERE inventory_ref_id = ? AND stage = ?
                """,
                (row["id"], stage),
            ).fetchone()
            current_id = current["attempt_id"] if current is not None else None
            if current_id != expected_current_attempt_id:
                raise ReleaseStateError(
                    f"stale current-stage CAS token for {stage}: expected "
                    f"{expected_current_attempt_id}, current is {current_id}"
                )

            physical = {
                "ref": row["ref"],
                "tag_object": row["tag_object"],
                "peeled_commit": row["peeled_commit"],
            }
            input_values = json.loads(inputs["inputs_json"])
            if status == "success":
                self._validate_success_evidence(
                    stage, details_dict, input_values, physical, prepared_logs
                )
                if stage in ARTIFACT_STAGES:
                    build = self._locked_build_attempt(row["id"])
                    if stage == "locked_build":
                        if prepared_hash is None:
                            raise ReleaseStateError(
                                "successful locked_build requires verified artifact evidence"
                            )
                    else:
                        if build is None or build["artifact_sha256"] is None:
                            raise ReleaseStateError(
                                "locked_build has no successful verified artifact"
                            )
                        if prepared_hash is None:
                            build_evidence = json.loads(build["artifact_evidence_json"])
                            if build_evidence.get("kind") != "local":
                                raise ReleaseStateError(
                                    f"successful {stage} requires fresh authenticated remote artifact evidence"
                                )
                            prepared_path, prepared_hash, prepared_evidence = self._prepare_artifact(
                                build["artifact_path"], build["artifact_sha256"], None
                            )
                        if prepared_hash != build["artifact_sha256"]:
                            raise ReleaseStateError(
                                f"{stage} artifact differs from the locked_build artifact"
                            )
                    self._validate_stored_artifact(
                        stage,
                        prepared_path,
                        prepared_hash,
                        prepared_evidence,
                    )
                    if (
                        stage in ("runtime_version", "runtime_help", "functional")
                        and prepared_evidence.get("kind") == "authenticated_remote"
                    ):
                        runtime_host = self._validate_runtime_host(
                            details_dict.get("runtime_host")
                        )
                        if prepared_evidence.get("host") != runtime_host["machine_id"]:
                            raise ReleaseStateError(
                                f"{stage} remote artifact host does not match runtime_host.machine_id"
                            )
                # The hashes were initially collected before the write lock so
                # workers do not hold it while reading large files. Recheck
                # under the same transaction that commits the CAS transition.
                self._validate_stored_logs(prepared_logs)
                if stage == "complete":
                    validation = self._validate_completion_locked(
                        row,
                        inputs,
                        require_complete=False,
                    )
                    details_dict["completion_validation"] = validation
                    details_json = _canonical_json(details_dict)

            invalidated = self._invalidate_from(
                row["id"],
                index + 1,
                expected,
                inputs["generation"],
                f"upstream stage {stage} was recorded again",
                now,
            )
            attempt = self._db.execute(
                """
                INSERT INTO stage_attempts(
                    inventory_ref_id, stage, status, inputs_sha256,
                    input_generation, predecessor_attempt_id, logs_json,
                    artifact_path, artifact_sha256, artifact_evidence_json,
                    message, details_json, recorded_at
                ) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    row["id"],
                    stage,
                    status,
                    expected,
                    inputs["generation"],
                    expected_predecessor_attempt_id,
                    logs_json,
                    prepared_path,
                    prepared_hash,
                    _canonical_json(prepared_evidence),
                    message,
                    details_json,
                    now,
                ),
            ).lastrowid
            self._db.execute(
                """
                INSERT INTO stage_current(
                    inventory_ref_id, stage, status, attempt_id
                ) VALUES(?, ?, ?, ?)
                ON CONFLICT(inventory_ref_id, stage) DO UPDATE SET
                    status = excluded.status,
                    attempt_id = excluded.attempt_id
                WHERE stage_current.attempt_id = ?
                   OR (? IS NULL AND stage_current.attempt_id IS NULL)
                """,
                (
                    row["id"],
                    stage,
                    status,
                    attempt,
                    expected_current_attempt_id,
                    expected_current_attempt_id,
                ),
            )
            # INSERT succeeds for an absent row.  UPDATE must affect one row;
            # the explicit check above already provides a useful error, while
            # this guards against a future trigger or concurrent schema user.
            if self._db.execute("SELECT changes() AS n").fetchone()["n"] != 1:
                raise ReleaseStateError("stage CAS lost a concurrent update")

        return {
            "attempt_id": attempt,
            "ref": ref,
            "stage": stage,
            "status": status,
            "inputs_sha256": expected,
            "input_generation": inputs["generation"],
            "predecessor_attempt_id": expected_predecessor_attempt_id,
            "logs": prepared_logs,
            "artifact_path": prepared_path,
            "artifact_sha256": prepared_hash,
            "artifact_evidence": prepared_evidence,
            "invalidated": invalidated,
        }

    def _validate_completion_locked(
        self,
        row: sqlite3.Row,
        inputs: sqlite3.Row,
        *,
        require_complete: bool,
    ) -> dict[str, Any]:
        required = STAGES if require_complete else STAGES[:-1]
        attempts = self._db.execute(
            """
            SELECT sc.stage, sc.status AS current_status,
                   a.stage AS attempt_stage,
                   a.inventory_ref_id AS attempt_inventory_ref_id,
                   a.*
            FROM stage_current AS sc
            JOIN stage_attempts AS a ON a.id = sc.attempt_id
            WHERE sc.inventory_ref_id = ?
            """,
            (row["id"],),
        ).fetchall()
        by_stage = {attempt["stage"]: attempt for attempt in attempts}
        input_values = json.loads(inputs["inputs_json"])
        inventory = self._db.execute(
            "SELECT sha256 FROM inventories WHERE id = ?", (row["inventory_id"],)
        ).fetchone()
        identity = {
            "ref": row["ref"],
            "tag_object": row["tag_object"],
            "commit": row["peeled_commit"],
            "workspace_metadata": json.loads(row["workspace_metadata_json"]),
        }
        if (
            inventory is None
            or self._effective_inputs(inventory["sha256"], identity, input_values)
            != inputs["effective_sha256"]
        ):
            raise ReleaseStateError(
                "current build-input hash does not match the immutable inventory identity"
            )
        physical = {
            "ref": row["ref"],
            "tag_object": row["tag_object"],
            "peeled_commit": row["peeled_commit"],
        }
        predecessor_id: Optional[int] = None
        artifact_hash: Optional[str] = None
        runtime_host_json: Optional[str] = None
        evidence_modes: dict[str, str] = {}
        for stage in required:
            attempt = by_stage.get(stage)
            if attempt is None or attempt["current_status"] != "success":
                raise ReleaseStateError(f"completion requires successful {stage}")
            if (
                attempt["attempt_stage"] != stage
                or attempt["attempt_inventory_ref_id"] != row["id"]
            ):
                raise ReleaseStateError(
                    f"current-stage pointer for {stage} references unrelated evidence"
                )
            if (
                attempt["inputs_sha256"] != inputs["effective_sha256"]
                or attempt["input_generation"] != inputs["generation"]
            ):
                raise ReleaseStateError(
                    f"completion evidence for {stage} belongs to stale build inputs"
                )
            if stage == "inventoried":
                if attempt["predecessor_attempt_id"] is not None:
                    raise ReleaseStateError("inventoried evidence has a predecessor")
            elif attempt["predecessor_attempt_id"] != predecessor_id:
                raise ReleaseStateError(
                    f"completion evidence chain is broken at {stage}"
                )
            logs = json.loads(attempt["logs_json"])
            self._validate_stored_logs(logs)
            details = json.loads(attempt["details_json"])
            if stage != "inventoried":
                self._validate_success_evidence(
                    stage, details, input_values, physical, logs
                )
            if stage in ARTIFACT_STAGES:
                artifact_evidence = json.loads(attempt["artifact_evidence_json"])
                self._validate_stored_artifact(
                    stage,
                    attempt["artifact_path"],
                    attempt["artifact_sha256"],
                    artifact_evidence,
                )
                if artifact_hash is None:
                    artifact_hash = attempt["artifact_sha256"]
                elif attempt["artifact_sha256"] != artifact_hash:
                    raise ReleaseStateError(
                        f"{stage} does not bind the locked_build artifact SHA-256"
                    )
                evidence_modes[stage] = str(artifact_evidence.get("kind"))
            if stage in ("runtime_version", "runtime_help", "functional"):
                host = details["runtime_host"]
                canonical_host = _canonical_json(host)
                if runtime_host_json is None:
                    runtime_host_json = canonical_host
                elif canonical_host != runtime_host_json:
                    raise ReleaseStateError(
                        "runtime stages were not executed on the same authenticated physical host"
                    )
            predecessor_id = attempt["id"]
        return {
            "valid": True,
            "validated_at": _utc_now(),
            "inputs_sha256": inputs["effective_sha256"],
            "input_generation": inputs["generation"],
            "artifact_sha256": artifact_hash,
            "artifact_evidence_modes": evidence_modes,
            "last_attempt_id": predecessor_id,
        }

    def validate_completion(
        self,
        ref: str,
        *,
        inventory: Optional[str] = None,
    ) -> dict[str, Any]:
        with self._transaction():
            inv = self._inventory(inventory)
            row = self._ref(inv["id"], ref)
            inputs = self._db.execute(
                "SELECT * FROM ref_inputs WHERE inventory_ref_id = ?",
                (row["id"],),
            ).fetchone()
            result = self._validate_completion_locked(
                row, inputs, require_complete=True
            )
        result.update({"ref": ref, "inventory_sha256": inv["sha256"]})
        return result

    def export_physical_receipt(
        self,
        ref: str,
        *,
        recipe_id: str,
        recipe_digest: str,
        inventory: Optional[str] = None,
    ) -> dict[str, Any]:
        """Export a self-hashed receipt for one fully verified physical run.

        The caller-supplied recipe identity is an assertion, not new evidence:
        both values must already be part of the current build-input identity.
        Every current stage is revalidated while the database write lock is
        held, then the three runtime stages are additionally required to carry
        fresh authenticated-remote evidence from the same physical host.
        """

        normalized_recipe_id = _nonempty_string(recipe_id, "recipe_id")
        if not RECIPE_ID_RE.fullmatch(normalized_recipe_id):
            raise ReleaseStateError(
                "recipe_id must match [a-z0-9][a-z0-9._-]{2,63}"
            )
        normalized_recipe_digest = _validated_sha256(
            recipe_digest, "recipe_digest"
        )
        assert normalized_recipe_digest is not None

        with self._transaction():
            inv = self._inventory(inventory)
            row = self._ref(inv["id"], ref)
            inputs = self._db.execute(
                "SELECT * FROM ref_inputs WHERE inventory_ref_id = ?",
                (row["id"],),
            ).fetchone()
            if inputs is None:
                raise ReleaseStateError("ref has no build-input identity")
            input_values = json.loads(inputs["inputs_json"])
            if input_values.get("recipe_id") != normalized_recipe_id:
                raise ReleaseStateError(
                    "recipe_id does not match the current build inputs"
                )
            input_recipe_digest = _validated_sha256(
                input_values.get("recipe_digest"),
                "build input recipe_digest",
            )
            if input_recipe_digest != normalized_recipe_digest:
                raise ReleaseStateError(
                    "recipe_digest does not match the current build inputs"
                )

            validation = self._validate_completion_locked(
                row, inputs, require_complete=True
            )
            binary_sha256 = _validated_sha256(
                validation.get("artifact_sha256"), "validated binary SHA-256"
            )
            if binary_sha256 is None:
                raise ReleaseStateError(
                    "complete evidence chain has no validated binary SHA-256"
                )

            attempts = self._db.execute(
                """
                SELECT sc.stage, sc.status AS current_status,
                       a.id AS attempt_id, a.inputs_sha256,
                       a.input_generation, a.predecessor_attempt_id,
                       a.logs_json, a.artifact_sha256,
                       a.artifact_evidence_json, a.details_json,
                       a.recorded_at
                FROM stage_current AS sc
                JOIN stage_attempts AS a ON a.id = sc.attempt_id
                WHERE sc.inventory_ref_id = ?
                  AND sc.stage IN ('runtime_version', 'runtime_help',
                                   'functional', 'complete')
                """,
                (row["id"],),
            ).fetchall()
            by_stage = {attempt["stage"]: attempt for attempt in attempts}
            runtime_host_json: Optional[str] = None
            runtime_host: Optional[dict[str, Any]] = None
            runtime_evidence: dict[str, dict[str, Any]] = {}

            for stage in PHYSICAL_RUNTIME_STAGES:
                attempt = by_stage.get(stage)
                if attempt is None or attempt["current_status"] != "success":
                    raise ReleaseStateError(
                        f"physical receipt requires current successful {stage}"
                    )
                if (
                    attempt["inputs_sha256"] != inputs["effective_sha256"]
                    or attempt["input_generation"] != inputs["generation"]
                ):
                    raise ReleaseStateError(
                        f"physical receipt {stage} evidence uses stale build inputs"
                    )
                if attempt["artifact_sha256"] != binary_sha256:
                    raise ReleaseStateError(
                        f"physical receipt {stage} evidence uses a different binary"
                    )

                details = json.loads(attempt["details_json"])
                host = dict(
                    self._validate_runtime_host(
                        details.get("runtime_host"),
                        f"{stage}.runtime_host",
                    )
                )
                if host.get("architecture") != "i386":
                    raise ReleaseStateError(
                        f"physical receipt {stage} requires runtime_host.architecture=i386"
                    )
                canonical_host = _canonical_json(host)
                if runtime_host_json is None:
                    runtime_host_json = canonical_host
                    runtime_host = host
                elif canonical_host != runtime_host_json:
                    raise ReleaseStateError(
                        "physical receipt runtime stages use different hosts"
                    )
                assert runtime_host is not None
                machine_id = str(runtime_host["machine_id"])

                artifact_evidence = _require_mapping(
                    json.loads(attempt["artifact_evidence_json"]),
                    f"{stage} artifact evidence",
                )
                if (
                    artifact_evidence.get("kind") != "authenticated_remote"
                    or artifact_evidence.get("authenticated") is not True
                    or artifact_evidence.get("host") != machine_id
                ):
                    raise ReleaseStateError(
                        f"physical receipt {stage} requires authenticated remote "
                        "artifact evidence from runtime_host.machine_id"
                    )
                _, remote_binary_sha256, normalized_artifact_evidence = (
                    self._prepare_remote_artifact(artifact_evidence)
                )
                if remote_binary_sha256 != binary_sha256:
                    raise ReleaseStateError(
                        f"physical receipt {stage} remote binary SHA-256 differs"
                    )

                logs = json.loads(attempt["logs_json"])
                self._validate_stored_logs(logs)
                log_sha256: list[str] = []
                for log_index, raw_log in enumerate(logs):
                    log = _require_mapping(raw_log, f"{stage} log {log_index}")
                    if (
                        log.get("kind") != "authenticated_remote"
                        or log.get("authenticated") is not True
                        or log.get("host") != machine_id
                    ):
                        raise ReleaseStateError(
                            f"physical receipt {stage} requires authenticated "
                            "remote logs from runtime_host.machine_id"
                        )
                    digest = _validated_sha256(
                        log.get("sha256"), f"{stage} log {log_index} SHA-256"
                    )
                    assert digest is not None
                    log_sha256.append(digest)

                runtime_evidence[stage] = {
                    "attempt_id": attempt["attempt_id"],
                    "predecessor_attempt_id": attempt["predecessor_attempt_id"],
                    "inputs_sha256": attempt["inputs_sha256"],
                    "input_generation": attempt["input_generation"],
                    "binary_sha256": binary_sha256,
                    "artifact_evidence_sha256": _json_hash(
                        normalized_artifact_evidence
                    ),
                    "details_sha256": _json_hash(details),
                    "logs_sha256": log_sha256,
                    "recorded_at": attempt["recorded_at"],
                }

            complete = by_stage.get("complete")
            if (
                complete is None
                or complete["current_status"] != "success"
                or complete["attempt_id"] != validation["last_attempt_id"]
            ):
                raise ReleaseStateError(
                    "physical receipt completion attempt changed during validation"
                )
            assert runtime_host is not None
            physical_verification = {
                "host": runtime_host,
                "runtime_evidence": runtime_evidence,
            }
            physical_verification["evidence_sha256"] = _json_hash(
                physical_verification
            )
            receipt: dict[str, Any] = {
                "schema_version": PHYSICAL_RECEIPT_SCHEMA_VERSION,
                "receipt_type": PHYSICAL_RECEIPT_TYPE,
                "inventory_sha256": inv["sha256"],
                "ref": row["ref"],
                "tag_object": row["tag_object"],
                "commit": row["peeled_commit"],
                "inputs": {
                    "generation": inputs["generation"],
                    "sha256": inputs["effective_sha256"],
                },
                "recipe": {
                    "id": normalized_recipe_id,
                    "digest": normalized_recipe_digest,
                },
                "binary": {"sha256": binary_sha256},
                "physical_verification": physical_verification,
                "completion": {
                    "attempt_id": complete["attempt_id"],
                    "recorded_at": complete["recorded_at"],
                    "validated_at": validation["validated_at"],
                },
            }
            receipt["receipt_sha256"] = _json_hash(receipt)
        return receipt

    def validate_inventory_completion(
        self, *, inventory: Optional[str] = None
    ) -> dict[str, Any]:
        inv = self._inventory(inventory)
        refs = self._db.execute(
            "SELECT ref FROM inventory_refs WHERE inventory_id = ? ORDER BY ordinal",
            (inv["id"],),
        ).fetchall()
        validated = [
            self.validate_completion(row["ref"], inventory=inv["sha256"])
            for row in refs
        ]
        return {
            "valid": True,
            "inventory_sha256": inv["sha256"],
            "row_count": len(validated),
            "refs": validated,
        }

    def list_refs(
        self,
        *,
        inventory: Optional[str] = None,
        state: str = "all",
    ) -> list[dict[str, Any]]:
        if state not in ("all", "pending", "failed", "complete", "incomplete"):
            raise ReleaseStateError(
                "state must be all, pending, failed, complete, or incomplete"
            )
        inv = self._inventory(inventory)
        rows = self._db.execute(
            """
            SELECT r.id, r.ordinal, r.ref, r.tag_object, r.peeled_commit,
                   r.tag_date, r.has_cargo_workspace,
                   r.workspace_metadata_json, i.effective_sha256, i.generation,
                   sc.stage, sc.status, sc.attempt_id,
                   a.artifact_sha256, a.recorded_at
            FROM inventory_refs AS r
            JOIN ref_inputs AS i ON i.inventory_ref_id = r.id
            LEFT JOIN stage_current AS sc ON sc.inventory_ref_id = r.id
            LEFT JOIN stage_attempts AS a ON a.id = sc.attempt_id
            WHERE r.inventory_id = ?
            ORDER BY r.ordinal, sc.stage
            """,
            (inv["id"],),
        ).fetchall()
        grouped: dict[int, dict[str, Any]] = {}
        stage_states: dict[int, dict[str, sqlite3.Row]] = {}
        for row in rows:
            if row["id"] not in grouped:
                grouped[row["id"]] = {
                    "ordinal": row["ordinal"],
                    "ref": row["ref"],
                    "tag_object": row["tag_object"],
                    "commit": row["peeled_commit"],
                    "tag_date": row["tag_date"],
                    "has_cargo_workspace": bool(row["has_cargo_workspace"]),
                    "workspace_metadata": json.loads(row["workspace_metadata_json"]),
                    "inventory_sha256": inv["sha256"],
                    "inputs_sha256": row["effective_sha256"],
                    "input_generation": row["generation"],
                }
                stage_states[row["id"]] = {}
            if row["stage"] is not None:
                stage_states[row["id"]][row["stage"]] = row

        result: list[dict[str, Any]] = []
        for ref_id, item in grouped.items():
            stages = stage_states[ref_id]
            next_stage: Optional[str] = None
            last_success: Optional[str] = None
            for stage_name in STAGES:
                current = stages.get(stage_name)
                if current is None or current["status"] != "success":
                    next_stage = stage_name
                    break
                last_success = stage_name
            if next_stage is None:
                ref_state = "complete"
                current_status = "success"
                predecessor_attempt_id = stages["functional"]["attempt_id"]
                current_attempt_id = stages["complete"]["attempt_id"]
            else:
                current = stages.get(next_stage)
                current_status = current["status"] if current is not None else "pending"
                ref_state = "failed" if current_status == "failure" else "pending"
                predecessor_stage = STAGES[STAGE_INDEX[next_stage] - 1]
                predecessor = stages.get(predecessor_stage)
                predecessor_attempt_id = (
                    predecessor["attempt_id"] if predecessor is not None else None
                )
                current_attempt_id = current["attempt_id"] if current is not None else None
            item.update(
                {
                    "state": ref_state,
                    "current_status": current_status,
                    "last_success": last_success,
                    "next_stage": next_stage,
                    "next_predecessor_attempt_id": predecessor_attempt_id,
                    "next_current_attempt_id": current_attempt_id,
                }
            )
            if (
                state == "all"
                or state == ref_state
                or (state == "incomplete" and ref_state != "complete")
            ):
                result.append(item)
        return result

    def resume_refs(
        self,
        *,
        inventory: Optional[str] = None,
        limit: Optional[int] = None,
        include_failed: bool = True,
    ) -> list[dict[str, Any]]:
        if limit is not None and limit < 1:
            raise ReleaseStateError("limit must be positive")
        refs = self.list_refs(inventory=inventory, state="incomplete")
        if not include_failed:
            refs = [row for row in refs if row["state"] != "failed"]
        return refs[:limit] if limit is not None else refs

    def history(
        self,
        ref: str,
        *,
        inventory: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        inv = self._inventory(inventory)
        row = self._ref(inv["id"], ref)
        attempts = self._db.execute(
            """
            SELECT id, stage, status, inputs_sha256, input_generation,
                   predecessor_attempt_id, logs_json, artifact_path,
                   artifact_sha256, artifact_evidence_json, message,
                   details_json, recorded_at
            FROM stage_attempts
            WHERE inventory_ref_id = ? ORDER BY id
            """,
            (row["id"],),
        ).fetchall()
        return [
            {
                "attempt_id": attempt["id"],
                "stage": attempt["stage"],
                "status": attempt["status"],
                "inputs_sha256": attempt["inputs_sha256"],
                "input_generation": attempt["input_generation"],
                "predecessor_attempt_id": attempt["predecessor_attempt_id"],
                "logs": json.loads(attempt["logs_json"]),
                "artifact_path": attempt["artifact_path"],
                "artifact_sha256": attempt["artifact_sha256"],
                "artifact_evidence": json.loads(attempt["artifact_evidence_json"]),
                "message": attempt["message"],
                "details": json.loads(attempt["details_json"]),
                "recorded_at": attempt["recorded_at"],
            }
            for attempt in attempts
        ]

    def carry_forward_history(
        self,
        ref: str,
        *,
        inventory: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        inv = self._inventory(inventory)
        row = self._ref(inv["id"], ref)
        events = self._db.execute(
            """
            SELECT e.*, i.sha256 AS source_inventory_sha256
            FROM carry_forward_events AS e
            JOIN inventory_refs AS r ON r.id = e.source_inventory_ref_id
            JOIN inventories AS i ON i.id = r.inventory_id
            WHERE e.target_inventory_ref_id = ? ORDER BY e.id
            """,
            (row["id"],),
        ).fetchall()
        return [
            {
                "stage": event["stage"],
                "source_inventory_sha256": event["source_inventory_sha256"],
                "source_attempt_id": event["source_attempt_id"],
                "target_attempt_id": event["target_attempt_id"],
                "physical_identity_sha256": event["physical_identity_sha256"],
                "source_inputs": json.loads(event["source_inputs_json"]),
                "artifact_rechecked": bool(event["artifact_rechecked"]),
                "carried_at": event["carried_at"],
            }
            for event in events
        ]


def _load_json_object(value: Optional[str]) -> dict[str, Any]:
    if value is None:
        return {}
    candidate = Path(value)
    try:
        text = candidate.read_text(encoding="utf-8") if candidate.is_file() else value
        parsed = json.loads(text)
    except (OSError, json.JSONDecodeError) as exc:
        raise ReleaseStateError(f"cannot read JSON object: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ReleaseStateError("JSON value must be an object")
    return parsed


def _parse_assignments(values: Iterable[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for value in values:
        if "=" not in value:
            raise ReleaseStateError(f"input assignment must be KEY=VALUE: {value!r}")
        key, item = value.split("=", 1)
        if not key:
            raise ReleaseStateError("input assignment key cannot be empty")
        if key in result:
            raise ReleaseStateError(f"input assignment repeats key {key!r}")
        result[key] = item
    return result


def _write_json_atomically(path: os.PathLike[str] | str, value: Any) -> None:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(
                value,
                ensure_ascii=False,
                sort_keys=True,
                indent=2,
                allow_nan=False,
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        os.replace(temporary, output)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _print_rows(rows: Sequence[Mapping[str, Any]], as_json: bool) -> None:
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, sort_keys=True, indent=2))
        return
    columns = (
        "ordinal",
        "ref",
        "commit",
        "state",
        "last_success",
        "next_stage",
        "current_status",
        "inputs_sha256",
        "input_generation",
        "next_predecessor_attempt_id",
        "next_current_attempt_id",
    )
    print("\t".join(columns))
    for row in rows:
        print("\t".join("" if row.get(key) is None else str(row[key]) for key in columns))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Track resumable Snow Leopard backports for physical rust-v tags"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", required=True, help="SQLite state database")

    subparsers.add_parser("init", parents=[common], help="create/verify the database")

    import_parser = subparsers.add_parser(
        "import", parents=[common], help="import an immutable inventory TSV"
    )
    import_parser.add_argument("inventory_tsv")
    import_parser.add_argument("--no-activate", action="store_true")
    import_parser.add_argument("--no-carry-forward", action="store_true")

    inputs = subparsers.add_parser(
        "inputs", parents=[common], help="set build inputs and invalidate stale stages"
    )
    inputs.add_argument("--inventory")
    inputs.add_argument("--ref", required=True)
    inputs.add_argument("--json", help="JSON object or a path containing one")
    inputs.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    inputs.add_argument("--expected-inputs-sha256", required=True)
    inputs.add_argument("--expected-generation", type=int)
    inputs.add_argument("--invalidate-from", choices=STAGES[1:], default="preflight")

    record = subparsers.add_parser(
        "record", parents=[common], help="atomically record one stage attempt"
    )
    record.add_argument("--inventory")
    record.add_argument("--ref", required=True)
    record.add_argument("--stage", required=True, choices=STAGES[1:])
    record.add_argument("--status", required=True, choices=("success", "failure"))
    record.add_argument("--expected-inputs-sha256", required=True)
    record.add_argument("--expected-generation", type=int)
    record.add_argument("--expected-predecessor-attempt-id", required=True, type=int)
    record.add_argument("--expected-current-attempt-id", type=int)
    record.add_argument("--log", action="append", default=[])
    record.add_argument("--log-sha256", action="append", default=[])
    record.add_argument(
        "--log-evidence",
        action="append",
        default=[],
        help="authenticated remote log evidence JSON object or path",
    )
    record.add_argument("--artifact")
    record.add_argument("--artifact-sha256")
    record.add_argument(
        "--artifact-evidence",
        help="authenticated remote artifact JSON object or path",
    )
    record.add_argument("--message")
    record.add_argument("--details", help="JSON object or a path containing one")

    list_parser = subparsers.add_parser(
        "list", parents=[common], help="list refs and their next resumable stage"
    )
    list_parser.add_argument("--inventory")
    list_parser.add_argument(
        "--state",
        choices=("all", "pending", "failed", "complete", "incomplete"),
        default="all",
    )
    list_parser.add_argument("--json", action="store_true")

    resume = subparsers.add_parser(
        "resume", parents=[common], help="list refs that still need work"
    )
    resume.add_argument("--inventory")
    resume.add_argument("--limit", type=int)
    resume.add_argument("--skip-failed", action="store_true")
    resume.add_argument("--json", action="store_true")

    history = subparsers.add_parser(
        "history", parents=[common], help="show immutable attempt history for one ref"
    )
    history.add_argument("--inventory")
    history.add_argument("--ref", required=True)

    validate = subparsers.add_parser(
        "validate", parents=[common], help="revalidate completion evidence and artifact hashes"
    )
    validate.add_argument("--inventory")
    validate.add_argument("--ref")

    receipt = subparsers.add_parser(
        "export-physical-receipt",
        parents=[common],
        help="revalidate and export a schema-v2 physical Snow Leopard receipt",
    )
    receipt.add_argument("--inventory")
    receipt.add_argument("--ref", required=True)
    receipt.add_argument("--recipe-id", required=True)
    receipt.add_argument("--recipe-digest", required=True)
    receipt.add_argument("--output", required=True)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        with ReleaseState(args.db) as state:
            if args.command == "init":
                print(
                    json.dumps(
                        {"database": str(Path(args.db).resolve()), "schema": SCHEMA_VERSION}
                    )
                )
            elif args.command == "import":
                print(
                    json.dumps(
                        state.import_inventory(
                            args.inventory_tsv,
                            activate=not args.no_activate,
                            carry_forward=not args.no_carry_forward,
                        ),
                        sort_keys=True,
                    )
                )
            elif args.command == "inputs":
                values = _load_json_object(args.json)
                assignments = _parse_assignments(args.set)
                overlap = set(values).intersection(assignments)
                if overlap:
                    raise ReleaseStateError(
                        "input keys supplied twice: " + ", ".join(sorted(overlap))
                    )
                values.update(assignments)
                print(
                    json.dumps(
                        state.set_build_inputs(
                            args.ref,
                            values,
                            expected_inputs_sha256=args.expected_inputs_sha256,
                            expected_generation=args.expected_generation,
                            inventory=args.inventory,
                            invalidate_from=args.invalidate_from,
                        ),
                        sort_keys=True,
                    )
                )
            elif args.command == "record":
                if len(args.log_sha256) > len(args.log):
                    raise ReleaseStateError(
                        "--log-sha256 cannot occur more often than --log"
                    )
                logs = [
                    {
                        "path": path,
                        "sha256": (
                            args.log_sha256[index]
                            if index < len(args.log_sha256)
                            else None
                        ),
                    }
                    for index, path in enumerate(args.log)
                ]
                logs.extend(_load_json_object(value) for value in args.log_evidence)
                print(
                    json.dumps(
                        state.record_stage(
                            args.ref,
                            args.stage,
                            args.status,
                            expected_inputs_sha256=args.expected_inputs_sha256,
                            expected_generation=args.expected_generation,
                            expected_predecessor_attempt_id=(
                                args.expected_predecessor_attempt_id
                            ),
                            expected_current_attempt_id=args.expected_current_attempt_id,
                            inventory=args.inventory,
                            logs=logs,
                            artifact_path=args.artifact,
                            artifact_sha256=args.artifact_sha256,
                            artifact_evidence=(
                                _load_json_object(args.artifact_evidence)
                                if args.artifact_evidence is not None
                                else None
                            ),
                            message=args.message,
                            details=_load_json_object(args.details),
                        ),
                        ensure_ascii=False,
                        sort_keys=True,
                    )
                )
            elif args.command == "list":
                _print_rows(
                    state.list_refs(inventory=args.inventory, state=args.state),
                    args.json,
                )
            elif args.command == "resume":
                _print_rows(
                    state.resume_refs(
                        inventory=args.inventory,
                        limit=args.limit,
                        include_failed=not args.skip_failed,
                    ),
                    args.json,
                )
            elif args.command == "history":
                print(
                    json.dumps(
                        state.history(args.ref, inventory=args.inventory),
                        ensure_ascii=False,
                        sort_keys=True,
                        indent=2,
                    )
                )
            elif args.command == "validate":
                result = (
                    state.validate_completion(args.ref, inventory=args.inventory)
                    if args.ref
                    else state.validate_inventory_completion(inventory=args.inventory)
                )
                print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
            elif args.command == "export-physical-receipt":
                result = state.export_physical_receipt(
                    args.ref,
                    recipe_id=args.recipe_id,
                    recipe_digest=args.recipe_digest,
                    inventory=args.inventory,
                )
                _write_json_atomically(args.output, result)
                print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    except (OSError, sqlite3.Error, ReleaseStateError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
