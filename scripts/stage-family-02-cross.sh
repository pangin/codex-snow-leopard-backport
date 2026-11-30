#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: CODEX_TAG=rust-vX CODEX_COMMIT=OID $0 /path/to/codex-checkout" >&2
    exit 2
fi

: "${CODEX_TAG:?set the exact physical release ref}"
: "${CODEX_COMMIT:?set the exact peeled release commit}"

codex_root=$(cd -- "$1" && pwd -P)
script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
codex_rs="$codex_root/codex-rs"
cargo_home=${CARGO_HOME:-/home/pangin/codex-backports/cargo-home}
registry_root="$cargo_home/registry/src"
registry_cache="$cargo_home/registry/cache"
family=slf-02-52eca26f8470

if ! git -C "$codex_root" rev-parse --is-inside-work-tree >/dev/null 2>&1 ||
   [[ ! -f "$codex_rs/Cargo.toml" ]]; then
    echo "not a Codex checkout: $codex_root" >&2
    exit 2
fi
if [[ -n "$(git -C "$codex_root" status --porcelain --untracked-files=normal)" ]]; then
    echo "refusing to stage over an already modified checkout" >&2
    exit 1
fi
actual_commit=$(git -C "$codex_root" rev-parse HEAD)
if [[ "$actual_commit" != "$CODEX_COMMIT" ]]; then
    echo "expected $CODEX_TAG commit $CODEX_COMMIT, found $actual_commit" >&2
    exit 1
fi

file_sha256() {
    sha256sum "$1" | awk '{ print $1 }'
}

find_cached() {
    local root=$1
    local kind=$2
    local pattern=$3
    local match
    match=$(find "$root" -type "$kind" -name "$pattern" -print -quit 2>/dev/null || true)
    if [[ -z "$match" ]]; then
        echo "missing cached Cargo input $pattern under $root" >&2
        exit 1
    fi
    printf '%s\n' "$match"
}

stage_crate() {
    local package=$1
    local name=$2
    local expected_archive_sha256=$3
    local source archive destination actual_archive_sha256
    source=$(find_cached "$registry_root" d "$package")
    archive=$(find_cached "$registry_cache" f "$package.crate")
    actual_archive_sha256=$(file_sha256 "$archive")
    if [[ "$actual_archive_sha256" != "$expected_archive_sha256" ]]; then
        echo "$package archive SHA-256 mismatch: $actual_archive_sha256" >&2
        exit 1
    fi
    destination="$codex_rs/patches/$name"
    mkdir -p -- "$codex_rs/patches"
    rm -rf -- "$destination"
    cp -R -- "$source" "$destination"
}

stage_crate ring-0.17.14 ring \
    a4689e6c2294d81e88dc6261c768b63bc4fcdb852be6d1352498b114f61383b7
stage_crate security-framework-2.11.1 security-framework \
    897b2245f0b511c87893af39b033e5ca9cce68824c4d7e7630b5a1d339658d02
stage_crate mio-1.0.4 mio \
    78bed444cc8a2160f01cbcf811ef18cac863ad68ae8ca62092e8db51d51c761c
stage_crate tokio-1.46.1 tokio \
    0cc3a2344dafbe23a245241fe8b09735b521110d30fcefbbd5feb1797ca35d17

cp -- "$script_root/patches/security-framework/src/secure_transport.rs" \
    "$codex_rs/patches/security-framework/src/secure_transport.rs"

apply_crate_patch() {
    local crate=$1
    local patch_file=$2
    patch -d "$codex_rs/patches/$crate" -p1 --dry-run < "$patch_file" >/dev/null
    patch -d "$codex_rs/patches/$crate" -p1 < "$patch_file"
}

apply_crate_patch ring \
    "$script_root/patches/latest/ring-i686-apple-darwin.patch"
apply_crate_patch mio \
    "$script_root/patches/families/$family/overlays/mio-1.0.4-fdupfd-snow-leopard.patch"
apply_crate_patch tokio \
    "$script_root/patches/families/$family/overlays/tokio-1.46.1-fdupfd-snow-leopard.patch"

family_patch_dir="$script_root/patches/families/$family"
for family_patch in \
    "$family_patch_dir/manifest-local-crates.patch" \
    "$family_patch_dir/lock-local-crates.patch"; do
    git -C "$codex_root" apply --check "$family_patch"
    git -C "$codex_root" apply "$family_patch"
done

git -C "$codex_root" diff --check
echo "staged $family for $CODEX_TAG at $CODEX_COMMIT"
