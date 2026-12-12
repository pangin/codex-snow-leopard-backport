#!/usr/bin/env bash
# Stage one release on a builder that may never have seen it.
#
# The next-track copy of stage-latest-release.sh: identical except that it
# stages with stage-latest-cross-next.sh. The recipes made before 0.173 pin
# the original files, so they keep their canaries.
#
# This is the stage step of the latest-track recipes. It downloads the
# release's locked dependencies into CARGO_HOME, then applies the Snow Leopard
# changes with stage-latest-cross.sh. Downloading rewrites Cargo.lock, so it
# happens in a second, throwaway worktree of the same commit; the checkout
# that will be built is only ever touched by the staging itself.
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: CODEX_TAG=rust-vX CODEX_COMMIT=OID $0 /path/to/codex-checkout" >&2
    exit 2
fi
: "${CODEX_TAG:?set the exact physical release ref}"
: "${CODEX_COMMIT:?set the exact peeled release commit}"
: "${CARGO_HOME:?set the Cargo home that the build will read offline}"

script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
checkout=$(cd -- "$1" && pwd -P)
# shellcheck source=scripts/latest-toolchain.sh
source "$script_root/scripts/latest-toolchain.sh"
select_latest_toolchain "$checkout" "$CODEX_COMMIT"

rust_host="${RUST_BUILD_ROOT:?set RUST_BUILD_ROOT or CODEX_SL_TOOLCHAINS}/x86_64-unknown-linux-gnu"
export CARGO_BIN=${CARGO_BIN:-"$rust_host/stage1-tools-bin/cargo"}
# Cargo asks this compiler for the target's cfg while it selects packages.
export RUSTC="$rust_host/stage1/bin/rustc"
export LD_LIBRARY_PATH="$rust_host/ci-llvm/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

downloads="$checkout.deps"
if [[ -e "$downloads" ]]; then
    echo "refusing to reuse an existing download checkout: $downloads" >&2
    exit 1
fi
remove_downloads() {
    git -C "$checkout" worktree remove --force "$downloads" >/dev/null 2>&1 || rm -rf -- "$downloads"
    git -C "$checkout" worktree prune >/dev/null 2>&1 || true
}
trap remove_downloads EXIT
git -C "$checkout" worktree add --quiet --detach "$downloads" "$CODEX_COMMIT"
bash "$script_root/scripts/fetch-latest-deps.sh" "$downloads"
# What was downloaded must be the release's own dependency graph.
release_lock=$(mktemp "${TMPDIR:-/tmp}/codex-sl-release-lock.XXXXXX")
git -C "$checkout" show "$CODEX_COMMIT:codex-rs/Cargo.lock" > "$release_lock"
python3 "$script_root/scripts/lock-local-crates.py" verify \
    --release-lock "$release_lock" --lock "$downloads/codex-rs/Cargo.lock" >&2
rm -f -- "$release_lock"
remove_downloads
trap - EXIT

bash "$script_root/scripts/stage-latest-cross-next.sh" "$checkout"
