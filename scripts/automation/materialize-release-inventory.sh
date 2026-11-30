#!/usr/bin/env bash
set -euo pipefail

usage() {
    echo "usage: $0 --repo-dir DIR --output-dir DIR [--remote URL]" >&2
    exit 2
}

repo_dir=
output_dir=
remote_url=https://github.com/openai/codex.git
while (($#)); do
    case "$1" in
        --repo-dir) repo_dir=${2-}; shift 2 ;;
        --output-dir) output_dir=${2-}; shift 2 ;;
        --remote) remote_url=${2-}; shift 2 ;;
        *) usage ;;
    esac
done

[[ -n "$repo_dir" && -n "$output_dir" ]] || usage
if [[ "$remote_url" != "https://github.com/openai/codex.git" ]]; then
    echo "refusing non-official upstream: $remote_url" >&2
    exit 2
fi
if [[ -e "$repo_dir" ]] && [[ -n "$(find "$repo_dir" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
    echo "repository directory must be absent or empty: $repo_dir" >&2
    exit 2
fi

script_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd -P)
mkdir -p -- "$repo_dir" "$output_dir"

# This is a metadata-only, ephemeral repository.  No upstream checkout,
# hooks, build scripts, or package scripts are executed on the hosted runner.
git -c init.templateDir= init --quiet "$repo_dir"
git -C "$repo_dir" remote add origin "$remote_url"
git -C "$repo_dir" config remote.origin.promisor true
# The classifier reads Cargo manifests and lockfiles.  Keep ordinary source
# blobs while excluding only unusually large release assets; if a required
# blob is omitted, the classifier deliberately fails with lazy fetch disabled.
git -C "$repo_dir" config remote.origin.partialclonefilter blob:limit=10m

refspec='refs/tags/rust-v*:refs/tags/rust-v*'
GIT_TERMINAL_PROMPT=0 git -C "$repo_dir" fetch \
    --quiet --depth=1 --filter=blob:limit=10m --no-tags origin "$refspec"

# A second non-forced fetch catches tags created during the first request and
# fails rather than rewriting a tag that raced with the snapshot.
GIT_TERMINAL_PROMPT=0 git -C "$repo_dir" fetch \
    --quiet --depth=1 --filter=blob:limit=10m --no-tags origin "$refspec"

GIT_NO_LAZY_FETCH=1 "$script_root/scripts/inventory-rust-releases.sh" \
    "$repo_dir" "$output_dir/inventory.tsv"
GIT_NO_LAZY_FETCH=1 python3 "$script_root/scripts/classify-rust-releases.py" \
    --repo "$repo_dir" \
    --inventory "$output_dir/inventory.tsv" \
    --format jsonl \
    --output "$output_dir/classification.jsonl"

sha256sum "$output_dir/inventory.tsv" "$output_dir/classification.jsonl" \
    > "$output_dir/SHA256SUMS"
