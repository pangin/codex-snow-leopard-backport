#!/usr/bin/env python3
"""Write the older-track recipes for the releases that were surveyed.

``survey-older-stageability.sh`` records, for every release before the latest
track, the locked versions of the crates the recipe replaces and which source
patches the release takes, or why the track refuses it. Releases that agree
on all of that and on their family are built by exactly the same inputs, so
they share one recipe; the newest of them is its canary. Every older release
is compiled with the track's one patched Rust, whatever it pins itself.

A release that another reviewed recipe already lists keeps that recipe. A
release the track refuses gets none and stays in review.

Each recipe pins by digest the scripts of the track and the patches its own
releases are staged with, and nothing else: a patch that only other releases
take does not belong to it. Changing a pinned file changes the recipe, and a
recipe needs its own physical canary before the monitor builds with it.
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
PREFIX = "older-"
STABLE_REF_RE = re.compile(r"rust-v([0-9]+)\.([0-9]+)\.([0-9]+)\Z")
SCRIPTS = (
    "scripts/build-older-cross.sh",
    "scripts/fetch-latest-deps.sh",
    "scripts/lock-declared-edges.py",
    "scripts/lock-local-crates.py",
    "scripts/older-toolchain.sh",
    "scripts/patch-local-crates.py",
    "scripts/settle-target-times.py",
    "scripts/stage-older-cross.sh",
    "scripts/stage-older-release.sh",
    "scripts/verify-snow-leopard-binary.sh",
)
# scripts/memory-governor.py is deliberately not listed; see make-latest-recipes.py.
STAGE_SCRIPT = "scripts/stage-older-release.sh"
# Releases that keep their HTTP client in codex-client (from 0.142.x until
# 0.143 moved it to http-client) are staged by a script of their own, which
# makes for that crate the changes stage-older-cross.sh makes for http-client
# (see its header). Their selection names those patches under this key; the
# script and the patches belong to their recipes and to no other.
CODEX_CLIENT_SOURCE = "codex-client-source"
CODEX_CLIENT_STAGE_SCRIPT = "scripts/stage-older-release-codex-client.sh"
# rust-v0.105.0 locks a native-tls that uses security-framework 3.7.0 beside
# 2.11.1. A script of its own stages that copy too, with the kit's patch;
# its selection names the version under this key.
SECURITY_FRAMEWORK_3 = "security-framework-3"
SECURITY_FRAMEWORK_3_STAGE_SCRIPT = "scripts/stage-older-release-security-framework-3.sh"
SECURITY_FRAMEWORK_3_PATCHES = {
    "3.7.0": "patches/older/security-framework-3.7.0-snow-leopard.patch",
}
BUILD_SCRIPT = "scripts/build-older-cross.sh"
# What every release of the track is staged and built with.
PATCH_FILES = (
    "compat/acl_permset_mask.c",
    "compat/at_family.c",
    "compat/codex_sl_compat.h",
    "compat/getentropy.c",
    "compat/sec_trust_ocsp.c",
    "patches/latest/mio-fdupfd-snow-leopard.patch",
    "patches/latest/ring-i686-apple-darwin.patch",
    "patches/latest/tokio-fdupfd-snow-leopard.patch",
    "patches/security-framework/src/secure_transport.rs",
)
# What a release takes in addition when staging replaces one more crate.
# Which of the two webbrowser sources is used depends on the crate itself.
CRATE_INPUTS = {
    "serial2": ("patches/older/serial2-ioctl-request-width.patch",),
    "webbrowser": (
        "patches/latest/webbrowser/src/macos.rs",
        "patches/older/webbrowser-open-command.rs",
    ),
    "aws-lc-sys": ("patches/older/aws-lc-sys-skip-memcmp-check-when-cross.patch",),
    "coreaudio-sys": ("patches/older/coreaudio-sys-names-newer-than-10.6.patch",),
    "mach2": ("patches/older/mach2-thread-status-on-32-bit-x86.patch",),
    "cpal": ("patches/older/cpal-format-flags-from-10.6-headers.patch",),
    "os_info": ("patches/latest/os-info-sw-vers-i686-macos.patch",),
    "v8": ("patches/older/v8-stub/lib.rs",),
}
# reqwest has no patch file: a rule rewrites its copy.
CRATE_SCRIPTS = {
    "reqwest": ("scripts/reqwest-rustls-by-default.py",),
    "v8": ("scripts/stub-v8-for-code-mode.py",),
}
# Rules a selection applies to the release's own crates, and their scripts.
RULE_SCRIPTS = {
    "realtime-webrtc": ("scripts/exclude-x86-from-macos-cfg.py",),
    # Before 0.42: the local reqwest gets Rustls and the system's roots.
    "reqwest-roots": ("scripts/reqwest-rustls-system-roots.py",),
}
# Where a source patch named in a selection is kept.
SOURCE_PATCH_DIRECTORIES = ("patches/older", "patches/latest")
# The one patched compiler of this track: the release it is, the upstream
# commit it was built from and the patch that was applied to it.
RUST = "1.95.0"
COMPILER_COMMIT = "59807616e1fa2540724bfbac14d7976d7e4a3860"
COMPILER_PATCH = "toolchains/rust-1.95.0-snow-leopard.patch"
RING = "0.17.14"
SECURITY_FRAMEWORK = "2.11.1"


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


def packages(row: dict[str, str], selection: dict[str, str]) -> list[str]:
    """The crates staging replaces, as the build reports them: sorted by name."""
    ref = row["ref"]
    if RING not in row["ring"].split(","):
        raise RecipeError(f"{ref}: ring {RING} is not locked")
    if SECURITY_FRAMEWORK not in row["security_framework"].split(","):
        raise RecipeError(f"{ref}: security-framework {SECURITY_FRAMEWORK} is not locked")
    locked = {"ring": RING, "security-framework": SECURITY_FRAMEWORK}
    for name in ("mio", "tokio", "serial2", "webbrowser"):
        chosen = selection.get(name, "")
        if chosen == "none" and name in ("serial2", "webbrowser"):
            continue
        # The survey's own columns must agree with what staging selected.
        if not chosen or chosen == "none" or chosen != row[name]:
            raise RecipeError(f"{ref}: {name} is locked at {row[name]!r}, staging selected {chosen!r}")
        locked[name] = chosen
    # Where the CLI links V8, the crate is replaced by the kit's stand-in; an
    # aws-lc-sys that cannot cross-compile and coreaudio-sys by patched copies.
    # reqwest where its clients are made to start with Rustls, and an os_info
    # that would otherwise ask Foundation without an autorelease pool.
    for name in ("aws-lc-sys", "coreaudio-sys", "mach2", "cpal", "os_info", "reqwest", "v8"):
        if selection.get(name, "none") != "none":
            locked[name] = selection[name]
    specs = [f"{name}@{locked[name]}" for name in sorted(locked)]
    second = selection.get(SECURITY_FRAMEWORK_3, "none")
    if second != "none":
        if second not in row["security_framework"].split(","):
            raise RecipeError(f"{ref}: security-framework {second} is not locked")
        # Both copies of the crate, in the order the build lists them.
        specs.insert(specs.index(f"security-framework@{SECURITY_FRAMEWORK}") + 1,
                     f"security-framework@{second}")
    return specs


def inputs(root: Path, selection: dict[str, str]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """The scripts and patches one selection is staged and built with."""
    scripts, patches = list(SCRIPTS), list(PATCH_FILES)
    for crate in sorted(set(CRATE_INPUTS) | set(CRATE_SCRIPTS)):
        if selection.get(crate, "none") != "none":
            patches += CRATE_INPUTS.get(crate, ())
            scripts += CRATE_SCRIPTS.get(crate, ())
    for rule in sorted(RULE_SCRIPTS):
        if selection.get(rule, "none") != "none":
            scripts += RULE_SCRIPTS[rule]
    names = selection.get("source", "none").split(",")
    second = selection.get(SECURITY_FRAMEWORK_3, "none")
    if second != "none":
        if second not in SECURITY_FRAMEWORK_3_PATCHES:
            raise RecipeError(f"no patch for security-framework {second}")
        if selection.get(CODEX_CLIENT_SOURCE, "none") != "none":
            raise RecipeError("no stage script takes both codex-client and security-framework 3")
        scripts.append(SECURITY_FRAMEWORK_3_STAGE_SCRIPT)
        patches.append(SECURITY_FRAMEWORK_3_PATCHES[second])
    if selection.get(CODEX_CLIENT_SOURCE, "none") != "none":
        scripts.append(CODEX_CLIENT_STAGE_SCRIPT)
        names += selection[CODEX_CLIENT_SOURCE].split(",")
    for name in names:
        if name == "none":
            continue
        found = [f"{directory}/{name}" for directory in SOURCE_PATCH_DIRECTORIES
                 if (root / directory / name).is_file()]
        if len(found) != 1 or "/" in name:
            raise RecipeError(f"source patch {name!r} is in {len(found)} patch directories")
        patches += found
    return hashed(root, scripts), hashed(root, patches)


def stage_script(selection: dict[str, str]) -> str:
    """The script the releases of one selection are staged with."""
    if selection.get(SECURITY_FRAMEWORK_3, "none") != "none":
        if selection.get(CODEX_CLIENT_SOURCE, "none") != "none":
            raise RecipeError("no stage script takes both codex-client and security-framework 3")
        return SECURITY_FRAMEWORK_3_STAGE_SCRIPT
    if selection.get(CODEX_CLIENT_SOURCE, "none") != "none":
        return CODEX_CLIENT_STAGE_SCRIPT
    return STAGE_SCRIPT


def build(args: argparse.Namespace) -> tuple[list[dict[str, object]], list[str]]:
    root = args.repo_root.resolve(strict=True)
    families = {
        row["family_signature_sha256"]: row["family_id"] for row in read_tsv(args.families)
    }
    classified = {row["ref"]: row for row in read_tsv(args.classification)}
    registry = json.loads(
        (root / "scripts/automation/backport-recipes.json").read_text(encoding="utf-8")
    )
    # Releases a reviewed recipe of another kind already lists keep it.
    taken = {
        ref
        for recipe in registry["recipes"]
        if not str(recipe["recipe_id"]).startswith(PREFIX)
        for ref in recipe.get("supported_refs", [])
    }

    groups: dict[tuple[str, ...], list[dict[str, str]]] = {}
    skipped: list[str] = []
    for row in read_tsv(args.layouts):
        ref = row["ref"]
        version(ref)
        if row["stage_source"] != "ok":
            skipped.append(f"{ref}\trefused\t{row['detail']}")
            continue
        if ref in taken:
            skipped.append(f"{ref}\tkept\tanother recipe lists this release")
            continue
        release = classified.get(ref)
        if release is None or release["classification_status"] != "ok":
            raise RecipeError(f"{ref} is not classified")
        if release["peeled_commit"] != row["commit"]:
            raise RecipeError(f"{ref}: surveyed commit differs from the classification")
        signature = release["family_signature_sha256"]
        if signature not in families:
            raise RecipeError(f"{ref}: unknown family signature")
        selection = dict(item.split("=", 1) for item in row["selection"].split(";") if item)
        key = (signature, ",".join(packages(row, selection)), row["selection"])
        groups.setdefault(key, []).append(row)

    entries: list[dict[str, object]] = []
    for (signature, package_list, selection), rows in groups.items():
        rows.sort(key=lambda row: version(row["ref"]))
        canary = rows[-1]
        canary_release = classified[canary["ref"]]
        family_id = families[signature]
        refs = sorted(row["ref"] for row in rows)
        chosen = dict(item.split("=", 1) for item in selection.split(";") if item)
        scripts, patches = inputs(root, chosen)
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
                # The compiler the recipe builds with; the release's own pin
                # is older or absent and is listed per release below.
                "rust_pin": RUST,
                "compiler_commit": COMPILER_COMMIT,
                "compiler_patch_sha256": sha256(root / COMPILER_PATCH),
            },
            "release_rust_pins": {row["ref"]: row["rust_pin"] or "none" for row in rows},
            "patch_selection": chosen,
            "scripts": scripts,
            "patches": patches,
            "patched_packages": package_list.split(","),
        }
        # The identifier names what the recipe is for and commits to its inputs.
        body = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
        digest = hashlib.sha256(body + "\n".join(refs).encode("utf-8")).hexdigest()[:8]
        recipe_id = f"{PREFIX}{family_id[:6].replace('-', '')}-{digest}"
        manifest["recipe_id"] = recipe_id
        manifest_path = f"scripts/recipes/{recipe_id}/recipe.json"
        entries.append(
            {
                "manifest": manifest,
                "entry": {
                    "recipe_id": recipe_id,
                    "family_id": family_id,
                    "family_signature_sha256": signature,
                    "recipe_kind": "historical",
                    "manifest_path": manifest_path,
                    "recipe_digest": "",
                    "stage_script": stage_script(chosen),
                    "build_script": BUILD_SCRIPT,
                    "patched_packages": package_list.split(","),
                    "canary_ref": canary["ref"],
                    "supported_refs": refs,
                },
            }
        )
    entries.sort(key=lambda item: version(item["entry"]["canary_ref"]), reverse=True)
    return entries, skipped


def write(args: argparse.Namespace, generated: list[dict[str, object]]) -> None:
    root = args.repo_root.resolve(strict=True)
    registry_path = root / "scripts/automation/backport-recipes.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    gates = json.loads((root / "scripts/automation/canary-gates.json").read_text(encoding="utf-8"))
    wanted = {item["entry"]["recipe_id"] for item in generated}
    gated = {gate["recipe_id"] for gate in gates["gates"]}
    older = [r for r in registry["recipes"] if str(r["recipe_id"]).startswith(PREFIX)]
    orphaned = sorted(
        r["recipe_id"] for r in older if r["recipe_id"] not in wanted and r["recipe_id"] in gated
    )
    if orphaned:
        raise RecipeError(
            "these recipes changed but still have a canary gate; remove the gate "
            f"deliberately first: {', '.join(orphaned)}"
        )

    recipes_root = root / "scripts/recipes"
    for stale in sorted(recipes_root.glob(f"{PREFIX}*")):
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
    # Reviewed historical recipes stay first, the latest track stays last.
    others = [r for r in registry["recipes"] if not str(r["recipe_id"]).startswith(PREFIX)]
    registry["recipes"] = (
        [r for r in others if r["recipe_kind"] != "latest"]
        + [item["entry"] for item in generated]
        + [r for r in others if r["recipe_kind"] == "latest"]
    )
    registry_path.write_text(
        json.dumps(registry, indent=2) + "\n", encoding="utf-8", newline="\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--layouts", required=True, type=Path, help="older-track survey TSV")
    parser.add_argument("--classification", required=True, type=Path)
    parser.add_argument("--families", required=True, type=Path)
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--check", action="store_true", help="report without writing")
    args = parser.parse_args(argv)
    try:
        generated, skipped = build(args)
        if not args.check:
            write(args, generated)
    except (RecipeError, OSError, KeyError, json.JSONDecodeError) as exc:
        print(f"make-older-recipes: {exc}", file=sys.stderr)
        return 1
    for item in generated:
        entry = item["entry"]
        print(f"{entry['recipe_id']}\tcanary={entry['canary_ref']}\trefs={len(entry['supported_refs'])}")
    for line in skipped:
        print(line, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
