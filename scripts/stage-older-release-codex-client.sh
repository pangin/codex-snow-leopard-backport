#!/usr/bin/env bash
# Stage an older release that keeps its HTTP client in codex-client.
#
# From rust-v0.142.1 the HTTP client reads the macOS system proxy settings
# through CFNetwork constants that Mac OS X 10.6 does not have, and its proxy
# factory builds every client. stage-older-cross.sh makes the changes this
# needs where the code lives from 0.143 on, in http-client; 0.142.1 to
# 0.142.5 keep the same code in codex-client, where it does not look. This
# script stages such a release as stage-older-release.sh does and then makes
# the same changes to codex-client, with the same patches for its paths.
#
# It is a script of its own, and not a change to stage-older-cross.sh,
# because every older recipe pins that script: changing it would give every
# older recipe a new digest and send each back to its physical canary.
#
#   CODEX_TAG=rust-vX CODEX_COMMIT=OID stage-older-release-codex-client.sh /path/to/codex-checkout
#   CODEX_TAG=rust-vX CODEX_COMMIT=OID stage-older-release-codex-client.sh --print-selection /path/to/repository
#
# --print-selection prints what stage-older-cross.sh prints and, for a
# release of this layout, one line more: codex-client-source=PATCH,...
# Like stage-older-cross.sh it reads only the release's commit.
set -euo pipefail

mode=full
if [[ $# -eq 2 && "$1" == "--print-selection" ]]; then
    mode=$1
    shift
fi
if [[ $# -ne 1 ]]; then
    echo "usage: CODEX_TAG=rust-vX CODEX_COMMIT=OID $0 [--print-selection] /path/to/codex-checkout" >&2
    exit 2
fi
: "${CODEX_TAG:?set the exact physical release ref}"
: "${CODEX_COMMIT:?set the exact peeled release commit}"

codex_root=$(cd -- "$1" && pwd -P)
script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
older_patches="$script_root/patches/older"
latest_patches="$script_root/patches/latest"

if ! git -C "$codex_root" cat-file -e "$CODEX_COMMIT^{commit}" 2>/dev/null; then
    echo "not a repository that has $CODEX_TAG commit $CODEX_COMMIT: $codex_root" >&2
    exit 2
fi
tree_file() {
    git -C "$codex_root" show "$CODEX_COMMIT:codex-rs/$1" 2>/dev/null
}
tree_has() {
    git -C "$codex_root" cat-file -e "$CODEX_COMMIT:codex-rs/$1" 2>/dev/null
}

# The changes stage-older-cross.sh makes for 0.143 to 0.145, whose proxy
# factory builds every client, made here for codex-client: the same proxy
# and autorelease-pool patches for its paths, and the Rustls auth change for
# the function that came before the factory.
patches=()
if tree_has codex-client/src/outbound_proxy/macos.rs && ! tree_has http-client/src/outbound_proxy/macos.rs; then
    # The login crate hands codex-client a builder for its raw auth client;
    # the patch makes that client install the Rustls provider and use Rustls,
    # as the factory patches of 0.143 to 0.145 do.
    patches=(
        "$older_patches/codex-snow-leopard-api-proxy-only-codex-client.patch"
        "$older_patches/codex-snow-leopard-rustls-auth-codex-client.patch"
        "$older_patches/codex-macos-autorelease-pool-codex-client.patch"
    )
    # The helper process that runs code mode cannot exist on this target.
    if awk '
            /id: Feature::CodeModeHost,/ { spec = NR }
            spec && NR <= spec + 4 && /default_enabled: true,/ { found = 1 }
            END { exit !found }
        ' <<< "$(tree_file features/src/lib.rs || true)"; then
        patches+=("$latest_patches/codex-disable-code-mode-host-i686-macos.patch")
    fi
fi

# Prove against the commit itself, with no checkout, that the patches apply
# one after another.
verify_patches() {
    local index patch_file
    index=$(mktemp "${TMPDIR:-/tmp}/codex-sl-index.XXXXXX")
    # Git creates the index itself; it only needs an unused name.
    rm -f -- "$index"
    GIT_INDEX_FILE="$index" git -C "$codex_root" read-tree "$CODEX_COMMIT"
    for patch_file in "${patches[@]}"; do
        if ! GIT_INDEX_FILE="$index" git -C "$codex_root" apply --cached "$patch_file" 2>/dev/null; then
            rm -f -- "$index"
            echo "unsupported: $(basename -- "$patch_file") does not fit the sources of $CODEX_TAG" >&2
            return 1
        fi
    done
    rm -f -- "$index"
}

if [[ "$mode" == "--print-selection" ]]; then
    bash "$script_root/scripts/stage-older-cross.sh" --print-selection "$codex_root"
    if [[ ${#patches[@]} -gt 0 ]]; then
        verify_patches
        printf 'codex-client-source=%s\n' "$(IFS=,; printf '%s' "${patches[*]##*/}")"
    fi
    exit 0
fi

if [[ ${#patches[@]} -eq 0 ]]; then
    echo "$CODEX_TAG does not keep its HTTP client in codex-client: stage it with stage-older-release.sh" >&2
    exit 1
fi
verify_patches
bash "$script_root/scripts/stage-older-release.sh" "$codex_root"
for patch_file in "${patches[@]}"; do
    git -C "$codex_root" apply --check "$patch_file"
    git -C "$codex_root" apply "$patch_file"
done
echo "made the codex-client changes for Mac OS X 10.6 in $codex_root"
