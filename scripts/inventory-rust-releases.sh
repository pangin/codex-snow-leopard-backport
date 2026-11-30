#!/usr/bin/env bash
set -euo pipefail

if [[ $# -lt 1 || $# -gt 2 ]]; then
    echo "usage: $0 /path/to/codex-repository [output.tsv]" >&2
    exit 2
fi

repository=$(cd -- "$1" && pwd -P)
output=${2:-rust-release-inventory.tsv}

if [[ ! -d "$repository/.git" ]]; then
    echo "not a Git repository: $repository" >&2
    exit 2
fi

printf 'ref\ttag_object\tcommit\ttag_date\thas_cargo_workspace\n' > "$output"

while IFS=$'\x1f' read -r ref object peeled date; do
    if [[ -z "$peeled" ]]; then
        commit=$object
    else
        commit=$peeled
    fi

    if [[ ! "$object" =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]] ||
       [[ ! "$commit" =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]]; then
        echo "invalid object identity for tag $ref" >&2
        exit 1
    fi

    if GIT_NO_LAZY_FETCH=1 git -C "$repository" ls-tree "$commit" -- \
        codex-rs/Cargo.toml | grep -q $'\tcodex-rs/Cargo.toml$'; then
        has_workspace=true
    else
        has_workspace=false
    fi
    printf '%s\t%s\t%s\t%s\t%s\n' \
        "$ref" "$object" "$commit" "$date" "$has_workspace" >> "$output"
done < <(
    git -C "$repository" for-each-ref \
        --sort=version:refname \
        --format='%(refname:short)%1f%(objectname)%1f%(*objectname)%1f%(creatordate:iso-strict)' \
        'refs/tags/rust-v*'
)

count=$(($(wc -l < "$output") - 1))
echo "inventoried $count physical rust-v tags in $output"
