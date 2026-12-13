#!/usr/bin/env python3
"""Write rust-release-physical.tsv from the physical receipts.

``release-status-report.py`` marks a release ``physical`` when the table names
the digest of the binary that ran on the Mac. This derives that table from the
receipts ``record-physical-canary.py`` exported and from what the release-state
database holds for each of them, so that a row cannot say more than a recorded
device run showed. A release has a row only when its run included the request
to the API that the service answered: the runs recorded before that check
existed did not show that their binaries could be used, and what they did
show is kept in rust-release-physical-before-api-check.tsv.

    physical-rows.py --receipts artifacts/receipts --db artifacts/release-state.sqlite3 \
        --table rust-release-physical.tsv
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
from pathlib import Path
import re
import sys
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
FIELDS = ("ref", "binary_sha256", "note")
FINAL = re.compile(r"rust-v([0-9]+)\.([0-9]+)\.([0-9]+)\Z")


class RowsError(ValueError):
    pass


def load_state() -> Any:
    path = SCRIPT_DIR.parent / "release-state.py"
    spec = importlib.util.spec_from_file_location("physical_rows_release_state", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def version(ref: str) -> tuple[int, ...]:
    match = FINAL.fullmatch(ref)
    return tuple(int(part) for part in match.groups()) if match else (0, 0, 0)


def note(functional: dict[str, Any], recorded_at: str) -> str:
    """One line that says which checks the device run consisted of."""
    details = functional["details"]
    ui = details.get("terminal_ui", {})
    sign_in = details.get("sign_in_checks", {})
    reach = details.get("api_reach", {})
    parts = ["version", "help"]
    if ui:
        screen = {"sign-in": "sign-in menu", "login-required": "login notice"}.get(
            ui.get("tui_first_screen", ""), "first screen")
        described = f"terminal UI ({screen}"
        if ui.get("tui_device_code") == "shown":
            described += ", device-code screen"
        if ui.get("tui_exit_by") == "hangup":
            described += ", left when its terminal closed"
        parts.append(described + ")")
    probe = details.get("functional_status", {}).get("probe", "")
    parts.append("no completion subcommand" if "no completion subcommand" in probe else "completion")
    offered = [
        label for key, label, absent in (
            ("login_status", "status", "not-in-this-release"),
            ("api_key_login", "API key", "not-in-this-release"),
            ("browser_oauth", "browser callback wait", "skipped"),
            ("device_auth", "device authorisation polling", "not-in-this-release"),
        ) if sign_in.get(key) not in (None, absent)
    ]
    if offered:
        parts.append("sign-in checks: " + ", ".join(offered))
    answered = "API request answered over HTTPS"
    if reach.get("websocket_answer") == "401":
        answered += " and WebSocket"
    parts.append(answered)
    return f"{'; '.join(parts)}; on the Mac, {recorded_at[:10]}"


def build(args: argparse.Namespace) -> list[dict[str, str]]:
    state_module = load_state()
    # Nothing is carried over from the table as it was: a row exists only
    # for a run on record that includes the request to the API.
    rows: dict[str, dict[str, str]] = {}
    receipts = sorted(args.receipts.glob("*.json"))
    with state_module.ReleaseState(args.db) as state:
        for path in receipts:
            receipt = json.loads(path.read_text(encoding="utf-8"))
            ref = receipt["ref"]
            digest = receipt["binary"]["sha256"]
            try:
                validated = state.validate_completion(ref)
            except state_module.ReleaseStateError:
                # A receipt from an inventory or a run the database no longer
                # holds as current: its hand-written row, if any, stays.
                continue
            if validated["artifact_sha256"] != digest:
                continue
            functional = next(
                attempt for attempt in reversed(state.history(ref))
                if attempt["stage"] == "functional" and attempt["status"] == "success"
                and attempt["artifact_sha256"] == digest
            )
            if functional["details"].get("api_reach", {}).get("https_answer") != "401":
                # Recorded before the checks sent a request to the API: such
                # a run does not show that the binary can be used.
                continue
            rows[ref] = {
                "ref": ref,
                "binary_sha256": digest,
                "note": note(functional, receipt["completion"]["recorded_at"]),
            }
    return sorted(rows.values(), key=lambda row: version(row["ref"]), reverse=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts", required=True, type=Path)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--table", required=True, type=Path, help="read, then rewritten")
    args = parser.parse_args(argv)
    try:
        rows = build(args)
    except (RowsError, OSError, KeyError, json.JSONDecodeError, StopIteration) as exc:
        print(f"physical-rows: {exc!r}", file=sys.stderr)
        return 1
    with args.table.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, FIELDS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} releases with a device run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
