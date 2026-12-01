#!/usr/bin/env python3
"""Write the latest-track recipes for the releases that were surveyed.

``survey-latest-stageability.sh`` records, for every release, the Rust pin,
the locked versions of the crates the recipe replaces, and which variant of
each source patch the release takes. Releases that agree on all of that and
on their family are built by exactly the same inputs, so they share one
recipe; the newest of them is its canary.

Each recipe pins every script and patch by digest. Changing any of them
changes the recipe, and a recipe needs its own physical canary before the
monitor builds with it.

What only some releases need is pinned only by their recipes, so that a
change to it leaves the other recipes, and what was built with them, alone.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import shutil
import sys


SCHEMA = "codex-snow-leopard-recipe-v1"
STABLE_REF_RE = re.compile(r"rust-v([0-9]+)\.([0-9]+)\.([0-9]+)\Z")
SCRIPTS = (
    "scripts/build-latest-cross.sh",
    "scripts/build-latest-release.sh",
    "scripts/exclude-x86-from-macos-cfg.py",
    "scripts/fetch-latest-deps.sh",
    "scripts/latest-toolchain.sh",
    "scripts/lock-local-crates.py",
    "scripts/settle-target-times.py",
    "scripts/stage-latest-cross.sh",
    "scripts/stage-latest-release.sh",
    "scripts/verify-snow-leopard-binary.sh",
)
# scripts/memory-governor.py is deliberately not listed: it only decides when
# each compiler runs, so tuning it for a builder's memory must not turn every
# recipe into a new one that needs its canary again.
STAGE_SCRIPT = "scripts/stage-latest-release.sh"
BUILD_SCRIPT = "scripts/build-latest-release.sh"
PATCH_FILES = (
    "compat/acl_permset_mask.c",
    "compat/at_family.c",
    "compat/codex_sl_compat.h",
    "compat/getentropy.c",
    "patches/security-framework/src/secure_transport.rs",
)
PATCH_TREE = "patches/latest"
# The patched compilers this track can use: the upstream commit each was
# built from and the patch that was applied to it.
TOOLCHAINS = {
    "1.95.0": (
        "59807616e1fa2540724bfbac14d7976d7e4a3860",
        "toolchains/rust-1.95.0-snow-leopard.patch",
    ),
    "1.99.1": (
        "58cf8f9c35b355199727627d07ae34a4e2846d67",
        "toolchains/rust-1.99.1-snow-leopard.patch",
    ),
}
# How the Darwin waker of each mio version reaches the thread that polls:
#   "setup"     registers an EVFILT_USER event once and triggers it on every
#               wake. Works on Mac OS X 10.6.
#   "one-shot"  adds a one-shot event and triggers it in the same change on
#               every wake. 10.6 does not trigger in the change that adds, so
#               every other wake is lost. These releases are staged by
#               WAKER_STAGE_SCRIPT, which patches the staged copy of mio.
# A version that is not listed is refused: read `wake` in its
# src/sys/unix/selector/kqueue.rs, then list it.
MIO_WAKERS = {"1.2.0": "setup", "1.2.4": "one-shot"}
WAKER_STAGE_SCRIPT = "scripts/stage-latest-waker-release.sh"
WAKER_PATCH = "patches/mio-waker/mio-wake-twice-snow-leopard.patch"
# Crates the staged manifest replaces, in the order the build reports them.
LOCAL_CRATES = ("mio", "ring", "security-framework", "serial2", "tokio", "webbrowser")
LOCAL_SECURITY_FRAMEWORK = "2.11.1"


class RecipeError(ValueError):
    pass


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_tsv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def version(ref: str) -> tuple[int, int, int]:
    match = STABLE_REF_RE.fullmatch(ref)
    if match is None:
        raise RecipeError(f"not a final release: {ref}")
    return tuple(int(part) for part in match.groups())


def hashed(root: Path, paths: list[str]) -> list[dict[str, str]]:
    entries = []
    for raw in sorted(paths):
        path = root / raw
        if not path.is_file() or path.is_symlink():
            raise RecipeError(f"missing recipe input: {raw}")
        entries.append({"path": raw, "sha256": sha256(path)})
    return entries


def build(args: argparse.Namespace) -> list[dict[str, object]]:
    root = args.repo_root.resolve(strict=True)
    families = {
        row["family_signature_sha256"]: row["family_id"] for row in read_tsv(args.families)
    }
    classified = {row["ref"]: row for row in read_tsv(args.classification)}
    script_paths = list(SCRIPTS)
    patch_paths = list(PATCH_FILES) + [
        path.relative_to(root).as_posix()
        for path in sorted((root / PATCH_TREE).rglob("*"))
        if path.is_file()
    ]
    scripts = hashed(root, script_paths)
    patches = hashed(root, patch_paths)
    waker_scripts = hashed(root, script_paths + [WAKER_STAGE_SCRIPT])
    waker_patches = hashed(root, patch_paths + [WAKER_PATCH])

    groups: dict[tuple[str, ...], list[dict[str, str]]] = {}
    for row in read_tsv(args.layouts):
        ref = row["ref"]
        if row["stage_source"] != "ok":
            raise RecipeError(f"{ref} did not stage: {row['detail']}")
        release = classified.get(ref)
        if release is None or release["classification_status"] != "ok":
            raise RecipeError(f"{ref} is not classified")
        if release["peeled_commit"] != row["commit"]:
            raise RecipeError(f"{ref}: surveyed commit differs from the classification")
        if row["rust_pin"] not in TOOLCHAINS:
            raise RecipeError(f"{ref}: no patched toolchain for Rust {row['rust_pin']}")
        signature = release["family_signature_sha256"]
        if signature not in families:
            raise RecipeError(f"{ref}: unknown family signature")
        locked = {
            "mio": row["mio"],
            "ring": row["ring"],
            "security-framework": LOCAL_SECURITY_FRAMEWORK,
            "serial2": row["serial2"],
            "tokio": row["tokio"],
            "webbrowser": row["webbrowser"],
        }
        if LOCAL_SECURITY_FRAMEWORK not in row["security_framework"].split(","):
            raise RecipeError(f"{ref}: security-framework {LOCAL_SECURITY_FRAMEWORK} is not locked")
        if any("," in value or not value for value in locked.values()):
            raise RecipeError(f"{ref}: a replaced crate is locked at no or several versions")
        if locked["mio"] not in MIO_WAKERS:
            raise RecipeError(
                f"{ref}: mio {locked['mio']} is not in MIO_WAKERS; read how its Darwin "
                "waker wakes before building with it"
            )
        packages = ",".join(f"{name}@{locked[name]}" for name in LOCAL_CRATES)
        key = (signature, row["rust_pin"], packages, row["selection"])
        groups.setdefault(key, []).append(row)

    newest_in_family: dict[str, tuple[int, int, int]] = {}
    for (signature, *_), rows in groups.items():
        newest = max(version(row["ref"]) for row in rows)
        newest_in_family[signature] = max(newest, newest_in_family.get(signature, newest))

    entries: list[dict[str, object]] = []
    for (signature, pin, packages, selection), rows in groups.items():
        rows.sort(key=lambda row: version(row["ref"]))
        canary = rows[-1]
        canary_release = classified[canary["ref"]]
        compiler_commit, compiler_patch = TOOLCHAINS[pin]
        family_id = families[signature]
        patch_selection = dict(item.split("=", 1) for item in selection.split(";") if item)
        mio_version = dict(item.split("@", 1) for item in packages.split(","))["mio"]
        one_shot_waker = MIO_WAKERS[mio_version] == "one-shot"
        if one_shot_waker:
            patch_selection["mio_waker_patch"] = Path(WAKER_PATCH).name
        manifest: dict[str, object] = {
            "schema": SCHEMA,
            "recipe_id": "",
            "family_id": family_id,
            "family_signature_sha256": signature,
            "canary": {
                "ref": canary["ref"],
                "tag_object": canary_release["tag_object"],
                "commit": canary_release["peeled_commit"],
            },
            "target": {
                "triple": "i686-apple-darwin",
                "minimum_macos": "10.6",
                "rust_pin": pin,
                "compiler_commit": compiler_commit,
                "compiler_patch_sha256": sha256(root / compiler_patch),
            },
            "patch_selection": patch_selection,
            "scripts": waker_scripts if one_shot_waker else scripts,
            "patches": waker_patches if one_shot_waker else patches,
            "patched_packages": packages.split(","),
        }
        # The identifier names what the recipe is for and commits to its inputs.
        body = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        refs = sorted(row["ref"] for row in rows)
        digest = hashlib.sha256(body + "\n".join(refs).encode("utf-8")).hexdigest()[:8]
        recipe_id = f"latest-{family_id[:6].replace('-', '')}-rust{pin}-{digest}"
        manifest["recipe_id"] = recipe_id
        manifest_path = f"scripts/recipes/{recipe_id}/recipe.json"
        entries.append(
            {
                "manifest": manifest,
                "entry": {
                    "recipe_id": recipe_id,
                    "family_id": family_id,
                    "family_signature_sha256": signature,
                    "recipe_kind": "latest",
                    "manifest_path": manifest_path,
                    "recipe_digest": "",
                    "stage_script": WAKER_STAGE_SCRIPT if one_shot_waker else STAGE_SCRIPT,
                    "build_script": BUILD_SCRIPT,
                    "patched_packages": packages.split(","),
                    "canary_ref": canary["ref"],
                    "supported_refs": refs,
                    "follows_family": version(canary["ref"]) == newest_in_family[signature],
                },
            }
        )
    entries.sort(key=lambda item: version(item["entry"]["canary_ref"]), reverse=True)
    return entries


def write(args: argparse.Namespace, generated: list[dict[str, object]]) -> None:
    root = args.repo_root.resolve(strict=True)
    registry_path = root / "scripts/automation/backport-recipes.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    gates = json.loads((root / "scripts/automation/canary-gates.json").read_text(encoding="utf-8"))
    kept = [recipe for recipe in registry["recipes"] if recipe["recipe_kind"] != "latest"]
    wanted = {item["entry"]["recipe_id"] for item in generated}
    gated = {gate["recipe_id"] for gate in gates["gates"]}
    orphaned = sorted(
        recipe["recipe_id"]
        for recipe in registry["recipes"]
        if recipe["recipe_kind"] == "latest"
        and recipe["recipe_id"] not in wanted
        and recipe["recipe_id"] in gated
    )
    if orphaned:
        raise RecipeError(
            "these recipes changed but still have a canary gate; remove the gate "
            f"deliberately first: {', '.join(orphaned)}"
        )

    recipes_root = root / "scripts/recipes"
    for stale in sorted(recipes_root.glob("latest-*")):
        if stale.is_dir() and not stale.is_symlink() and stale.name not in wanted:
            shutil.rmtree(stale)
    for item in generated:
        entry, manifest = item["entry"], item["manifest"]
        manifest_path = root / entry["manifest_path"]
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        entry["recipe_digest"] = sha256(manifest_path)
    registry["recipes"] = kept + [item["entry"] for item in generated]
    registry_path.write_text(
        json.dumps(registry, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--layouts", required=True, type=Path, help="survey TSV")
    parser.add_argument("--classification", required=True, type=Path)
    parser.add_argument("--families", required=True, type=Path)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--check", action="store_true", help="report without writing")
    args = parser.parse_args(argv)
    try:
        generated = build(args)
        if not args.check:
            write(args, generated)
    except (RecipeError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f"make-latest-recipes: {exc}", file=sys.stderr)
        return 1
    for item in generated:
        entry = item["entry"]
        refs = entry["supported_refs"]
        print(
            f"{entry['recipe_id']}\tcanary={entry['canary_ref']}\trefs={len(refs)}"
            f"\tfollows_family={str(entry['follows_family']).lower()}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
