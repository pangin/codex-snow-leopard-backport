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
family=slf-01-ab6914c92c1f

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

find_crate() {
    local package=$1
    local match
    match=$(find "$registry_root" -type d -path "*/$package" -print -quit 2>/dev/null || true)
    if [[ -z "$match" ]]; then
        echo "missing cached crate $package; run cargo fetch first" >&2
        exit 1
    fi
    printf '%s\n' "$match"
}

stage_crate() {
    local package=$1
    local name=$2
    local source
    local destination="$codex_rs/patches/$name"
    source=$(find_crate "$package")
    mkdir -p -- "$codex_rs/patches"
    rm -rf -- "$destination"
    cp -R -- "$source" "$destination"
}

stage_crate ring-0.17.14 ring
stage_crate security-framework-2.11.1 security-framework
stage_crate mio-1.0.3 mio
stage_crate tokio-1.44.2 tokio

cp -- "$script_root/patches/security-framework/src/secure_transport.rs" \
    "$codex_rs/patches/security-framework/src/secure_transport.rs"
cp -- "$script_root/patches/mio/kqueue.rs" \
    "$codex_rs/patches/mio/src/sys/unix/selector/kqueue.rs"
cp -- "$script_root/patches/tokio/signal.rs" \
    "$codex_rs/patches/tokio/src/runtime/signal/mod.rs"
patch -d "$codex_rs/patches/ring" -p1 < \
    "$script_root/patches/latest/ring-i686-apple-darwin.patch"

family_patch_dir="$script_root/patches/families/$family"
for family_patch in \
    "$family_patch_dir/manifest-local-crates.patch" \
    "$family_patch_dir/lock-local-crates.patch"; do
    git -C "$codex_root" apply --check "$family_patch"
    git -C "$codex_root" apply "$family_patch"
done

echo "staged $family for $CODEX_TAG at $CODEX_COMMIT"
