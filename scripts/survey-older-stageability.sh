#!/usr/bin/env bash
# Survey which releases the older-track recipe can stage as it stands.
#
# For every ref on stdin (one per line) this asks the real
# `stage-older-release-security-framework-3.sh --print-selection` what the
# release would be staged with: the answer of
# `stage-older-cross.sh --print-selection`; for a release that keeps its HTTP
# client in codex-client, the patches that crate takes besides; and for one
# whose native-tls uses security-framework 3.x, that version. It records the
# answer or the refusal with the release's
# Rust pin and the locked versions of the crates the recipe replaces. It only
# reads commits: nothing is checked out, downloaded or built.
#
#   survey-older-stageability.sh UPSTREAM_REPO OUTPUT.tsv < refs.txt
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
scratch=$(mktemp -d "${TMPDIR:-/tmp}/codex-sl-survey.XXXXXX")
trap 'rm -rf -- "$scratch"' EXIT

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

printf 'ref\tcommit\trust_pin\tring\tsecurity_framework\tmio\ttokio\tserial2\twebbrowser\tselection\tstage_source\tdetail\n' > "$output"

while IFS= read -r ref; do
    ref=${ref%$'\r'}
    [[ -z "$ref" ]] && continue
    commit=$(git -C "$repo" rev-parse --verify "refs/tags/$ref^{commit}")
    lock=$(git -C "$repo" show "$commit:codex-rs/Cargo.lock" 2>/dev/null || true)
    # The oldest releases have no toolchain file; that is a result, not an error.
    pin=$({ git -C "$repo" show "$commit:codex-rs/rust-toolchain.toml" 2>/dev/null || true; } |
        sed -nE 's/^[[:space:]]*channel[[:space:]]*=[[:space:]]*"([^"]+)".*$/\1/p' | head -n 1)
    versions=()
    for crate in ring security-framework mio tokio serial2 webbrowser; do
        versions+=("$(locked_versions "$crate" <<< "$lock")")
    done

    status=ok
    detail=
    selection=
    if ! selection=$(CODEX_TAG="$ref" CODEX_COMMIT="$commit" \
            bash "$script_root/scripts/stage-older-release-security-framework-3.sh" --print-selection "$repo" \
            2> "$scratch/stage.log" | tr '\n' ';'); then
        status=failed
        selection=
        detail=$(grep -v '^$' "$scratch/stage.log" | tail -n 1)
    fi

    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' \
        "$ref" "$commit" "${pin:-}" "${versions[@]}" "${selection%;}" "$status" \
        "$(tr '\t\r\n' '   ' <<< "$detail")" >> "$output"
    printf '%s\t%s\n' "$ref" "$status" >&2
done
