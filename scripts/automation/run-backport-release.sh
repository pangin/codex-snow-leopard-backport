#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 10 ]]; then
    echo "usage: $0 rust-vX.Y.Z TAG_OBJECT PEELED_COMMIT FAMILY_ID RECIPE_ID RECIPE_DIGEST MANIFEST_PATH STAGE_SCRIPT BUILD_SCRIPT PATCHED_PACKAGES_CSV" >&2
    exit 2
fi

release_ref=$1
expected_tag_object=$2
expected_commit=$3
family_id=$4
recipe_id=$5
recipe_digest=$6
manifest_path=$7
stage_script=$8
build_script=$9
patched_packages=${10}
if [[ ! "$release_ref" =~ ^rust-v[0-9A-Za-z._+/-]+$ ]] ||
   [[ "$release_ref" == *".."* || "$release_ref" == *"@{"* || "$release_ref" == *"//"* ]] ||
   [[ "$release_ref" == */ || "$release_ref" == *. || "$release_ref" == *.lock ]]; then
    echo "invalid physical release ref: $release_ref" >&2
    exit 2
fi
IFS=/ read -r -a ref_components <<< "$release_ref"
for component in "${ref_components[@]}"; do
    if [[ -z "$component" || "$component" == .* || "$component" == *.lock ]]; then
        echo "invalid physical release ref component: $component" >&2
        exit 2
    fi
done
if [[ ! "$expected_tag_object" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]] ||
   [[ ! "$expected_commit" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]; then
    echo "invalid immutable tag identity" >&2
    exit 2
fi
if [[ ! "$family_id" =~ ^slf-[0-9]{2}-[0-9a-f]{12}$ ]] ||
   [[ ! "$recipe_id" =~ ^[a-z0-9][a-z0-9._-]{2,63}$ ]] ||
   [[ ! "$recipe_digest" =~ ^[0-9a-f]{64}$ ]]; then
    echo "invalid routed family or recipe identity" >&2
    exit 2
fi

: "${CODEX_SL_UPSTREAM_REPO:?set CODEX_SL_UPSTREAM_REPO on the selected runner}"
: "${CODEX_SL_WORK_ROOT:?set CODEX_SL_WORK_ROOT on the selected runner}"

script_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
upstream=$(cd -- "$CODEX_SL_UPSTREAM_REPO" && pwd -P)
work_root=$(mkdir -p -- "$CODEX_SL_WORK_ROOT" && cd -- "$CODEX_SL_WORK_ROOT" && pwd -P)

# Revalidate the trusted recipe in the builder checkout.  This closes the gap
# between the hosted routing job and the self-hosted builder, and rejects path
# traversal, symlinks, manifest drift, or script drift before executing code.
python3 - \
    "$script_root" "$family_id" "$recipe_id" "$recipe_digest" \
    "$manifest_path" "$stage_script" "$build_script" "$patched_packages" <<'PY'
import hashlib
import json
import re
import sys
from pathlib import Path, PurePosixPath

root = Path(sys.argv[1]).resolve(strict=True)
family_id, recipe_id, recipe_digest = sys.argv[2:5]
manifest_raw, stage_raw, build_raw, patched_csv = sys.argv[5:9]

def trusted_file(raw: str, prefix: str) -> Path:
    pure = PurePosixPath(raw)
    if (
        "\\" in raw
        or "\0" in raw
        or pure.is_absolute()
        or not pure.parts
        or any(part in ("", ".", "..") for part in pure.parts)
        or not raw.startswith(prefix)
    ):
        raise SystemExit(f"unsafe routed recipe path: {raw!r}")
    candidate = root.joinpath(*pure.parts)
    resolved = candidate.resolve(strict=True)
    try:
        resolved.relative_to(root)
    except ValueError:
        raise SystemExit(f"routed recipe path escapes repository: {raw!r}")
    current = root
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise SystemExit(f"routed recipe path contains a symlink: {raw!r}")
    if not resolved.is_file():
        raise SystemExit(f"routed recipe path is not a file: {raw!r}")
    return resolved

manifest_path = trusted_file(manifest_raw, "scripts/recipes/")
manifest_bytes = manifest_path.read_bytes()
if hashlib.sha256(manifest_bytes).hexdigest() != recipe_digest:
    raise SystemExit("routed recipe manifest digest mismatch")
try:
    manifest = json.loads(manifest_bytes)
except (UnicodeDecodeError, json.JSONDecodeError) as exc:
    raise SystemExit(f"invalid recipe manifest: {exc}")
if manifest.get("schema") != "codex-snow-leopard-recipe-v1":
    raise SystemExit("unsupported recipe manifest schema")
if manifest.get("recipe_id") != recipe_id or manifest.get("family_id") != family_id:
    raise SystemExit("routed recipe identity does not match its manifest")
expected_packages = manifest.get("patched_packages")
if (
    not isinstance(expected_packages, list)
    or not expected_packages
    or any(
        not isinstance(item, str)
        or re.fullmatch(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9_.+-]+", item) is None
        for item in expected_packages
    )
    or ",".join(expected_packages) != patched_csv
):
    raise SystemExit("routed patched-package set does not match its manifest")
scripts = manifest.get("scripts")
if not isinstance(scripts, list):
    raise SystemExit("recipe manifest scripts must be an array")
by_path = {}
for item in scripts:
    if not isinstance(item, dict) or not isinstance(item.get("path"), str):
        raise SystemExit("malformed recipe script entry")
    raw = item["path"]
    if raw in by_path or re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", ""))) is None:
        raise SystemExit("duplicate or malformed recipe script entry")
    by_path[raw] = item["sha256"]
for raw in (stage_raw, build_raw):
    path = trusted_file(raw, "scripts/")
    expected = by_path.get(raw)
    if expected is None or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise SystemExit(f"routed recipe script digest mismatch: {raw}")
PY

case "$work_root" in
    /|/home|/Users) echo "unsafe work root: $work_root" >&2; exit 2 ;;
esac

origin=$(git -C "$upstream" remote get-url origin)
case "$origin" in
    https://github.com/openai/codex|\
    https://github.com/openai/codex.git|\
    git@github.com:openai/codex.git|\
    ssh://git@github.com/openai/codex.git) ;;
    *) echo "refusing non-official upstream origin: $origin" >&2; exit 2 ;;
esac

if existing_tag_object=$(git -C "$upstream" rev-parse --verify "refs/tags/$release_ref" 2>/dev/null); then
    if [[ "$existing_tag_object" != "$expected_tag_object" ]]; then
        echo "local tag object mismatch: $existing_tag_object != $expected_tag_object" >&2
        exit 1
    fi
else
    GIT_TERMINAL_PROMPT=0 git -C "$upstream" fetch --no-tags origin \
        "refs/tags/$release_ref:refs/tags/$release_ref"
fi

actual_tag_object=$(git -C "$upstream" rev-parse --verify "refs/tags/$release_ref")
actual_commit=$(git -C "$upstream" rev-parse --verify "refs/tags/$release_ref^{}")
if [[ "$actual_tag_object" != "$expected_tag_object" ]]; then
    echo "fetched tag object mismatch: $actual_tag_object != $expected_tag_object" >&2
    exit 1
fi
if [[ "$actual_commit" != "$expected_commit" ]]; then
    echo "fetched tag identity mismatch: $actual_commit != $expected_commit" >&2
    exit 1
fi

run_suffix=${GITHUB_RUN_ID:-manual}-${GITHUB_RUN_ATTEMPT:-1}
checkout="$work_root/$release_ref-$run_suffix"
if [[ -e "$checkout" ]]; then
    echo "refusing to overwrite existing worktree: $checkout" >&2
    exit 1
fi
git -C "$upstream" worktree add --detach "$checkout" "$expected_commit"

export CODEX_TAG="$release_ref"
export CODEX_COMMIT="$expected_commit"
export CODEX_SL_FAMILY="$family_id"
export CODEX_SL_RECIPE_ID="$recipe_id"
export CODEX_SL_RECIPE_DIGEST="$recipe_digest"
export CODEX_SL_RECIPE_MANIFEST="$script_root/$manifest_path"
export CODEX_SL_PATCHED_PACKAGES="$patched_packages"
export CODEX_SL_STAGE_SCRIPT="$script_root/$stage_script"
if [[ -n "${CODEX_SL_TARGET_ROOT:-}" ]]; then
    mkdir -p -- "$CODEX_SL_TARGET_ROOT"
    export CARGO_TARGET_DIR="$CODEX_SL_TARGET_ROOT/$release_ref"
fi

# From here on the release is staged and compiled, which is what needs the
# builder's memory: wait for the turn if large builds take turns here.
. "$script_root/scripts/automation/build-slot.sh"
take_build_slot

"$script_root/$stage_script" "$checkout"
binary=$("$script_root/$build_script" "$checkout" | tail -n 1)
if [[ ! -f "$binary" ]]; then
    echo "build did not produce the reported binary: $binary" >&2
    exit 1
fi
code_mode_host=$(dirname -- "$binary")/codex-code-mode-host
"$script_root/scripts/verify-snow-leopard-binary.sh" "$binary"
sha256sum "$binary"
code_mode_host_status=unsupported-rusty-v8-sandbox-i686-apple-darwin
if [[ ! -d "$checkout/codex-rs/code-mode-host" ]]; then
    # A release from before the helper existed has only the CLI to report.
    code_mode_host_status=not-in-this-release
fi
if [[ -f "$code_mode_host" ]]; then
    "$script_root/scripts/verify-snow-leopard-binary.sh" "$code_mode_host"
    sha256sum "$code_mode_host"
    code_mode_host_status=built
fi

artifact_dir="$work_root/artifacts/$release_ref-$run_suffix"
mkdir -p -- "$artifact_dir"
if ! ln -- "$binary" "$artifact_dir/codex" 2>/dev/null; then
    cp -- "$binary" "$artifact_dir/codex"
fi
if [[ "$code_mode_host_status" == built ]]; then
    if ! ln -- "$code_mode_host" "$artifact_dir/codex-code-mode-host" 2>/dev/null; then
        cp -- "$code_mode_host" "$artifact_dir/codex-code-mode-host"
    fi
fi
{
    printf 'release_ref=%s\n' "$release_ref"
    printf 'tag_object=%s\n' "$expected_tag_object"
    printf 'commit=%s\n' "$expected_commit"
    printf 'family_id=%s\n' "$family_id"
    printf 'recipe_id=%s\n' "$recipe_id"
    printf 'recipe_digest=%s\n' "$recipe_digest"
    printf 'recipe_manifest=%s\n' "$manifest_path"
    printf 'stage_script=%s\n' "$stage_script"
    printf 'build_script=%s\n' "$build_script"
    printf 'code_mode_host_status=%s\n' "$code_mode_host_status"
    sha256sum "$artifact_dir/codex"
    if [[ -f "$artifact_dir/codex-code-mode-host" ]]; then
        sha256sum "$artifact_dir/codex-code-mode-host"
    fi
} > "$artifact_dir/MANIFEST.txt"

echo "code-mode-host-status=$code_mode_host_status" >&2
if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    printf 'binary=%s\nartifact_dir=%s\ncode_mode_host_status=%s\nworktree=%s\nrecipe_id=%s\nrecipe_digest=%s\n' \
        "$binary" "$artifact_dir" "$code_mode_host_status" "$checkout" \
        "$recipe_id" "$recipe_digest" >> "$GITHUB_OUTPUT"
fi
printf '%s\n' "$binary"
