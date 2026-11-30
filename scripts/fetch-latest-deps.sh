#!/usr/bin/env bash
# Download every crate the offline cross-build of one release needs.
#
# The locked graph has two halves: the i686-apple-darwin target and the build
# host, which compiles build scripts and proc macros with their own
# host-only dependencies. Fetching the target alone leaves the offline build
# without those.
#
# `cargo fetch` rewrites Cargo.lock (release tags leave the workspace crates
# at 0.0.0 there), so run this in a checkout that exists only for downloading,
# never in the one that will be staged and built.
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: CODEX_TAG=rust-vX CODEX_COMMIT=OID CARGO_BIN=/abs/cargo $0 /path/to/download-checkout" >&2
    exit 2
fi

: "${CODEX_TAG:?set the exact physical release ref}"
: "${CODEX_COMMIT:?set the exact peeled release commit}"
: "${CARGO_BIN:?set the absolute path of the host Cargo}"
: "${CARGO_HOME:?set the Cargo home that the build will read offline}"

codex_root=$(cd -- "$1" && pwd -P)
manifest="$codex_root/codex-rs/Cargo.toml"
if [[ "$CARGO_BIN" != /* || ! -x "$CARGO_BIN" ]]; then
    echo "CARGO_BIN must be an absolute path to the host Cargo executable" >&2
    exit 1
fi
actual_commit=$(git -C "$codex_root" rev-parse HEAD)
if [[ "$actual_commit" != "$CODEX_COMMIT" ]]; then
    echo "expected $CODEX_TAG commit $CODEX_COMMIT, found $actual_commit" >&2
    exit 1
fi

# Cargo asks rustc for each target's cfg. Prefer the compiler that ships
# beside this Cargo unless the caller chose one.
if [[ -z "${RUSTC:-}" && -x "$(dirname -- "$CARGO_BIN")/rustc" ]]; then
    export RUSTC="$(dirname -- "$CARGO_BIN")/rustc"
fi
host=$("$CARGO_BIN" -vV | awk '$1 == "host:" { print $2 }')
if [[ -z "$host" ]]; then
    echo "cannot determine the build host triple from $CARGO_BIN" >&2
    exit 1
fi

export CARGO_NET_GIT_FETCH_WITH_CLI=true
"$CARGO_BIN" fetch \
    --manifest-path "$manifest" \
    --target i686-apple-darwin \
    --target "$host"
echo "fetched locked dependencies of $CODEX_TAG for i686-apple-darwin and $host"
