#!/usr/bin/env bash
# Build one staged release with the patched Rust that matches its pin.
#
# This is the build step of the latest-track recipes. The work is done by
# build-latest-cross.sh; this only chooses the toolchain (see
# latest-toolchain.sh), so that one builder can serve releases with
# different pins.
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: CODEX_TAG=rust-vX CODEX_COMMIT=OID $0 /path/to/staged-checkout" >&2
    exit 2
fi
: "${CODEX_TAG:?set the exact physical release ref}"
: "${CODEX_COMMIT:?set the exact peeled release commit}"

script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
checkout=$(cd -- "$1" && pwd -P)
# shellcheck source=scripts/latest-toolchain.sh
source "$script_root/scripts/latest-toolchain.sh"
select_latest_toolchain "$checkout" "$CODEX_COMMIT"

# The monitor routes a release with the crates its recipe replaces. They must
# be the ones this checkout was actually staged with.
if [[ -n "${CODEX_SL_PATCHED_PACKAGES:-}" ]]; then
    staged_packages=$(python3 "$script_root/scripts/lock-local-crates.py" list \
        --manifest "$checkout/codex-rs/Cargo.toml" | paste -sd, -)
    if [[ "$staged_packages" != "$CODEX_SL_PATCHED_PACKAGES" ]]; then
        echo "staged local crates ($staged_packages) differ from the routed recipe ($CODEX_SL_PATCHED_PACKAGES)" >&2
        exit 1
    fi
fi
exec bash "$script_root/scripts/build-latest-cross.sh" "$checkout"
