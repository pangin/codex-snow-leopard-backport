#!/usr/bin/env bash
# Survey which releases the latest-track recipe can stage as it stands.
#
# For every ref on stdin (one per line) this checks out the release in a
# throwaway worktree, runs the real `stage-latest-cross.sh --source-only`, and
# records the outcome together with the release's Rust pin and the locked
# versions of the crates the recipe overlays. Nothing is built.
#
#   survey-latest-stageability.sh UPSTREAM_REPO OUTPUT.tsv < refs.txt
#
# CODEX_SL_SURVEY_STAGE_SCRIPT names another stage script of this kit to
# survey with, such as scripts/stage-latest-cross-next.sh.
#
# UPSTREAM_REPO may be a blobless partial clone; missing blobs are fetched
# from its promisor remote on demand.
set -euo pipefail

if [[ $# -ne 2 ]]; then
    echo "usage: $0 /path/to/upstream-repo output.tsv < refs" >&2
    exit 2
fi

repo=$(cd -- "$1" && pwd -P)
output=$2
script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
stage_script="$script_root/${CODEX_SL_SURVEY_STAGE_SCRIPT:-scripts/stage-latest-cross.sh}"
scratch=$(mktemp -d "${TMPDIR:-/tmp}/codex-sl-survey.XXXXXX")
trap 'git -C "$repo" worktree prune >/dev/null 2>&1 || true; rm -rf -- "$scratch"' EXIT

locked_versions() {
    # Every locked version of one crate, comma separated.
    awk -v crate="$1" '
        $0 == "name = \"" crate "\"" { wanted = 1; next }
        wanted && /^version = / {
            gsub(/^version = "|"$/, "")
            versions = versions (versions == "" ? "" : ",") $0
            wanted = 0
        }
        END { print versions }
    '
}

printf 'ref\tcommit\trust_pin\tring\tsecurity_framework\tmio\ttokio\tserial2\twebbrowser\tos_info\tselection\tstage_source\tdetail\n' > "$output"

while IFS= read -r ref; do
    [[ -z "$ref" ]] && continue
    commit=$(git -C "$repo" rev-parse --verify "refs/tags/$ref^{commit}")
    lock=$(git -C "$repo" show "$commit:codex-rs/Cargo.lock" 2>/dev/null || true)
    # The oldest releases have no toolchain file; that is a result, not an error.
    pin=$({ git -C "$repo" show "$commit:codex-rs/rust-toolchain.toml" 2>/dev/null || true; } |
        sed -nE 's/^[[:space:]]*channel[[:space:]]*=[[:space:]]*"([^"]+)".*$/\1/p' | head -n 1)
    versions=()
    for crate in ring security-framework mio tokio serial2 webbrowser os_info; do
        versions+=("$(locked_versions "$crate" <<< "$lock")")
    done

    worktree="$scratch/worktree"
    status=ok
    detail=
    selection=
    if ! git -C "$repo" worktree add --quiet --detach "$worktree" "$commit" \
            > "$scratch/checkout.log" 2>&1; then
        status=checkout_failed
        detail=$(tail -n 1 "$scratch/checkout.log")
    elif ! selection=$(CODEX_TAG="$ref" CODEX_COMMIT="$commit" \
            bash "$stage_script" --print-patch-selection "$worktree" \
            2> "$scratch/stage.log" | tr '\n' ';'); then
        status=failed
        detail=$(grep -v '^$' "$scratch/stage.log" | tail -n 1)
    elif ! CODEX_TAG="$ref" CODEX_COMMIT="$commit" \
            bash "$stage_script" --source-only "$worktree" \
            > "$scratch/stage.log" 2>&1; then
        status=failed
        detail=$(grep -v '^$' "$scratch/stage.log" | tail -n 1)
    fi
    git -C "$repo" worktree remove --force "$worktree" >/dev/null 2>&1 || rm -rf -- "$worktree"
    git -C "$repo" worktree prune >/dev/null 2>&1 || true

    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
        "$ref" "$commit" "${pin:-}" "${versions[@]}" "${selection%;}" "$status" \
        "$(tr '\t\r\n' '   ' <<< "$detail")" >> "$output"
    printf '%s\t%s\n' "$ref" "$status" >&2
done
