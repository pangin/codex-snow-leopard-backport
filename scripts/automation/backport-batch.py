#!/usr/bin/env python3
"""Build a list of releases one after another and keep a ledger of each.

Every release goes through the same steps the release monitor uses: the
committed recipe registry routes it, and ``run-backport-release.sh`` stages,
builds, statically verifies and archives it. A release that cannot be routed
or does not build is recorded with the reason and the batch moves on.

This builds what the registry can route, including recipes whose physical
canary is still outstanding: the canary has to be built before it can be run
on the Mac. Nothing here touches the Mac or any installed Codex.

The ledger is a TSV that is only ever appended to. A release that already has
a ``built`` row for the same recipe digest is skipped, so an interrupted batch
can simply be started again.

A compiler that dies on a signal (``rustc interrupted by SIGSEGV``) says
nothing about the release: on the builder this was written for it happened
three times in one day, each time in another place of the compiler, and the
same inputs built the next time. Such a failure is recorded like any other
and the release is then built once more, from a new checkout and an empty
target directory. A compiler the kernel killed for lack of memory is not
this case; the build script deals with that itself.
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time


REPO = Path(__file__).resolve().parents[2]
FIELDS = (
    "finished_utc",
    "ref",
    "commit",
    "family_id",
    "recipe_id",
    "recipe_digest",
    "route_status",
    "result",
    "stage",
    "verification",
    "binary_sha256",
    "binary_bytes",
    "artifact_dir",
    "seconds",
    "detail",
)
BUILDABLE = ("ready", "canary_required")
# What each step prints once it has finished, in the order a release passes
# them. The download is checked against the release lock too, with no local
# crates, so the lock step is the report that names at least one.
STEPS = (
    ("fetch", re.compile(r"fetched locked dependencies of ")),
    ("stage", re.compile(r"staged Snow Leopard patches in ")),
    ("lock", re.compile(r"lock agrees with the release lock apart from [1-9][0-9]* local crates")),
    ("compile", re.compile(r"Finished `release` profile")),
    ("verify", re.compile(r"verify-snow-leopard-binary: PASS")),
)
ERROR_RE = re.compile(r"^(?:error|fatal)\b.*$", re.M)
# What a compiler that died on a signal of its own leaves in the log: rustc's
# handler names the signal, and where there is no handler Cargo does.
CRASHED_RE = re.compile(
    r"rustc interrupted by SIG(?:SEGV|BUS|ILL|ABRT|FPE)"
    r"|\(signal: [0-9]+, SIG(?:SEGV|BUS|ILL|ABRT|FPE)\b"
)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def route(ref: str, scratch: Path) -> dict[str, object]:
    output = scratch / "route.json"
    process = subprocess.run(
        [
            sys.executable,
            str(REPO / "scripts/automation/route-release-recipes.py"),
            "--classification", str(REPO / "rust-release-classification.tsv"),
            "--families", str(REPO / "rust-release-families.tsv"),
            "--recipes", str(REPO / "scripts/automation/backport-recipes.json"),
            "--gates", str(REPO / "scripts/automation/canary-gates.json"),
            "--repo-root", str(REPO),
            "--ref", ref,
            "--output", str(output),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if process.returncode != 0:
        raise RuntimeError(process.stderr.strip().splitlines()[-1] if process.stderr.strip() else "routing failed")
    routes = json.loads(output.read_text(encoding="utf-8"))["routes"]
    if len(routes) != 1 or routes[0]["ref"] != ref:
        raise RuntimeError("routing did not return exactly this release")
    return routes[0]


def already_built(ledger: Path, ref: str, recipe_digest: str) -> bool:
    if not ledger.is_file():
        return False
    with ledger.open(encoding="utf-8", newline="") as stream:
        return any(
            row["ref"] == ref and row["recipe_digest"] == recipe_digest and row["result"] == "built"
            for row in csv.DictReader(stream, delimiter="\t")
        )


def append(ledger: Path, row: dict[str, object]) -> None:
    new = not ledger.is_file()
    ledger.parent.mkdir(parents=True, exist_ok=True)
    with ledger.open("a", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, FIELDS, delimiter="\t", lineterminator="\n")
        if new:
            writer.writeheader()
        writer.writerow({field: str(row.get(field, "")).replace("\t", " ").replace("\n", " ") for field in FIELDS})


def failure(log_text: str) -> tuple[str, str]:
    """Return the step a failed release stopped in and why.

    The step is the first one that did not report that it finished. The
    reason is the first compiler, Cargo or Git error; the scripts' own
    refusals are printed last, so without one the final line is used.
    """
    failed = next((name for name, done in STEPS if not done.search(log_text)), "archive")
    lines = [line.strip() for line in log_text.splitlines() if line.strip()]
    match = ERROR_RE.search(log_text)
    reason = match.group(0).strip() if match else (lines[-1] if lines else "no output")
    return failed, reason[:300]


def build_one(ref: str, args: argparse.Namespace, scratch: Path) -> dict[str, object]:
    started = time.monotonic()
    row: dict[str, object] = {"ref": ref, "verification": "none"}

    def finish(result: str, **fields: object) -> dict[str, object]:
        row.update(fields)
        row["result"] = result
        row["seconds"] = int(time.monotonic() - started)
        row["finished_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return row

    try:
        routed = route(ref, scratch)
    except (RuntimeError, OSError, json.JSONDecodeError) as exc:
        return finish("unroutable", stage="route", detail=str(exc))
    row.update(
        commit=routed.get("commit", ""),
        family_id=routed.get("family_id", ""),
        route_status=routed["route_status"],
    )
    if routed["route_status"] not in BUILDABLE:
        return finish("review_pending", stage="route", detail=f"no recipe: {routed['route_status']}")
    row.update(recipe_id=routed["recipe_id"], recipe_digest=routed["recipe_digest"])
    if already_built(args.ledger, ref, str(routed["recipe_digest"])):
        return {}

    work_root = Path(os.environ["CODEX_SL_WORK_ROOT"])
    suffix = f"{args.run_id}-{args.attempt}"
    log_path = work_root / "logs" / f"{ref}-{suffix}.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    checkout = work_root / f"{ref}-{suffix}"
    target = Path(os.environ["CODEX_SL_TARGET_ROOT"]) / ref
    with log_path.open("wb") as log:
        process = subprocess.run(
            [
                "bash",
                str(REPO / "scripts/automation/run-backport-release.sh"),
                ref,
                str(routed["tag_object"]),
                str(routed["commit"]),
                str(routed["family_id"]),
                str(routed["recipe_id"]),
                str(routed["recipe_digest"]),
                str(routed["manifest_path"]),
                str(routed["stage_script"]),
                str(routed["build_script"]),
                ",".join(routed["patched_packages"]),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
            env=os.environ | {"GITHUB_RUN_ID": args.run_id, "GITHUB_RUN_ATTEMPT": str(args.attempt)},
            check=False,
        )
    log_text = log_path.read_text(encoding="utf-8", errors="replace")
    artifact = work_root / "artifacts" / f"{ref}-{suffix}" / "codex"
    try:
        if process.returncode == 0 and artifact.is_file():
            return finish(
                "built",
                stage="archive",
                verification="static",
                binary_sha256=sha256(artifact),
                binary_bytes=artifact.stat().st_size,
                artifact_dir=str(artifact.parent),
                # The V8 helper is a separate program that this target cannot
                # have; it is noted here so that it is not mistaken for the CLI.
                detail="CLI only; codex-code-mode-host: unsupported-rusty-v8-sandbox-i686-apple-darwin"
                if "code-mode-host-status=unsupported" in log_text
                else "",
            )
        stage, detail = failure(log_text)
        # Not a column of the ledger: tells the batch to build once more.
        row["compiler_crashed"] = CRASHED_RE.search(log_text) is not None
        return finish("failed", stage=stage, detail=f"exit {process.returncode}: {detail}")
    finally:
        # The archive holds the binary; the checkout and the intermediate
        # objects of one release are several gigabytes and are not kept.
        if not args.keep_work:
            subprocess.run(
                ["git", "-C", os.environ["CODEX_SL_UPSTREAM_REPO"], "worktree", "remove", "--force", str(checkout)],
                capture_output=True,
                check=False,
            )
            shutil.rmtree(checkout, ignore_errors=True)
            subprocess.run(
                ["git", "-C", os.environ["CODEX_SL_UPSTREAM_REPO"], "worktree", "prune"],
                capture_output=True,
                check=False,
            )
            shutil.rmtree(target, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("refs", type=Path, help="file with one release ref per line")
    parser.add_argument("--ledger", required=True, type=Path)
    parser.add_argument("--run-id", default="batch", help="names the worktrees, logs and archives")
    parser.add_argument("--attempt", type=int, default=1)
    parser.add_argument("--crash-retries", type=int, default=1,
                        help="how often a release is built again after its compiler died on a signal")
    parser.add_argument("--keep-work", action="store_true", help="keep checkouts and target directories")
    args = parser.parse_args(argv)
    for required in ("CODEX_SL_UPSTREAM_REPO", "CODEX_SL_WORK_ROOT", "CODEX_SL_TARGET_ROOT", "CARGO_HOME"):
        if not os.environ.get(required):
            print(f"backport-batch: set {required}", file=sys.stderr)
            return 2
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", args.run_id):
        print("backport-batch: invalid --run-id", file=sys.stderr)
        return 2
    refs = [line.strip() for line in args.refs.read_text(encoding="utf-8").splitlines() if line.strip()]
    # Batches that share a work root run side by side, and the router writes
    # a file of a fixed name: each batch routes in a directory of its own, or
    # two that route at the same moment read each other's answer.
    scratch = Path(os.environ["CODEX_SL_WORK_ROOT"]) / "batch-scratch" / args.run_id
    scratch.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    for ref in refs:
        attempt = args.attempt
        while True:
            row = build_one(ref, argparse.Namespace(**{**vars(args), "attempt": attempt}), scratch)
            if not row:
                print(f"{ref}\talready built", flush=True)
                counts["already built"] = counts.get("already built", 0) + 1
                break
            append(args.ledger, row)
            again = bool(row.get("compiler_crashed")) and attempt - args.attempt < args.crash_retries
            name = "compiler crashed, built again" if again else str(row["result"])
            counts[name] = counts.get(name, 0) + 1
            print(
                f"{ref}\t{row['result']}\t{row.get('stage', '')}\t{row.get('seconds', '')}s\t"
                f"{row.get('binary_sha256', '') or row.get('detail', '')}",
                flush=True,
            )
            if not again:
                break
            print(f"{ref}\tthe compiler died on a signal; building once more", flush=True)
            attempt += 1
    print("; ".join(f"{name}: {count}" for name, count in sorted(counts.items())), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
