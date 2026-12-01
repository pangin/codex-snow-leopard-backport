#!/usr/bin/env bash
# Stage one release of the older track: the releases before the latest
# track's layouts, which pin Rust versions this kit has no patched compiler
# for and arrange their manifests in many different ways.
#
# The Snow Leopard changes are the ones the latest track makes, expressed so
# that they follow the release instead of one manifest layout:
#
# - ring, security-framework 2.11.1, mio and tokio (and serial2, webbrowser,
#   coreaudio-sys, mach2, cpal and an aws-lc-sys whose build script cannot
#   cross-compile, where the release locks them) are copied from the
#   downloaded registry at exactly the locked version, after their archives
#   were checked against the checksums in the release's own lock, and
#   patched there.
# - The workspace manifest gets its [patch.crates-io] entries from
#   patch-local-crates.py, which proves it changed nothing else.
# - Source patches are chosen by what the release's tree contains.
#
#   stage-older-cross.sh /path/to/codex-checkout
#   stage-older-cross.sh --print-selection /path/to/repository
#
# --print-selection only reads the release's commit, so it works in any
# repository that has it, checked out or not, and needs no downloads.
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
codex_rs="$codex_root/codex-rs"
older_patches="$script_root/patches/older"
latest_patches="$script_root/patches/latest"

if ! git -C "$codex_root" cat-file -e "$CODEX_COMMIT^{commit}" 2>/dev/null; then
    echo "not a repository that has $CODEX_TAG commit $CODEX_COMMIT: $codex_root" >&2
    exit 2
fi

# Everything is decided from the commit the release is, not from whatever a
# working copy holds.
tree_file() {
    git -C "$codex_root" show "$CODEX_COMMIT:codex-rs/$1" 2>/dev/null
}
tree_has() {
    git -C "$codex_root" cat-file -e "$CODEX_COMMIT:codex-rs/$1" 2>/dev/null
}
release_lock=$(tree_file Cargo.lock) || {
    echo "$CODEX_TAG has no codex-rs/Cargo.lock" >&2
    exit 1
}
locked_versions() {
    awk -v name="$1" '
        $0 == "name = \"" name "\"" { found = 1; next }
        found && /^version = / { gsub(/^version = "|"$/, ""); print }
        { found = 0 }
    ' <<< "$release_lock"
}
locked_checksum() {
    awk -v name="$1" -v version="$2" '
        /^\[\[package\]\]$/ { n = ""; v = "" }
        /^name = / { n = $0; gsub(/^name = "|"$/, "", n) }
        /^version = / { v = $0; gsub(/^version = "|"$/, "", v) }
        /^checksum = / && n == name && v == version {
            gsub(/^checksum = "|"$/, ""); print; exit
        }
    ' <<< "$release_lock"
}
# Print the one locked version of a crate, nothing when it is not locked, and
# fail when the release locks several: the patch entry would replace only one.
single_version() {
    local versions
    versions=$(locked_versions "$1")
    if [[ "$versions" == *$'\n'* ]]; then
        echo "$CODEX_TAG locks $1 at several versions: ${versions//$'\n'/ }" >&2
        return 1
    fi
    printf '%s' "$versions"
}
require_locked() {
    if ! locked_versions "$1" | grep -Fxq -- "$2"; then
        echo "$CODEX_TAG does not lock $1 $2, which this track replaces" >&2
        exit 1
    fi
}

# The kit's ring patch and SecureTransport source are written for exactly
# these versions, which every release so far locks.
require_locked ring 0.17.14
require_locked security-framework 2.11.1
mio_version=$(single_version mio)
tokio_version=$(single_version tokio)
serial2_version=$(single_version serial2)
webbrowser_version=$(single_version webbrowser)
if [[ -z "$mio_version" || -z "$tokio_version" ]]; then
    echo "$CODEX_TAG locks no mio or no tokio" >&2
    exit 1
fi

# Before 0.39 the build script of aws-lc-sys links and runs a test program
# even in a cross build, which fails here. The kit has the fix 0.39 made for
# the one such version these releases lock.
aws_lc_sys_version=$(single_version aws-lc-sys)
aws_lc_sys_patched=
if [[ -n "$aws_lc_sys_version" &&
      "$(printf '%s\n0.39.0\n' "$aws_lc_sys_version" | sort -V | head -n 1)" != 0.39.0 ]]; then
    if [[ "$aws_lc_sys_version" != 0.37.0 ]]; then
        echo "unsupported: $CODEX_TAG locks aws-lc-sys $aws_lc_sys_version, whose build script cannot cross-compile and has no patch here" >&2
        exit 1
    fi
    aws_lc_sys_patched=$aws_lc_sys_version
fi

# coreaudio-sys generates its bindings from the SDK's headers, and the crates
# that use it (the voice input of 0.105 to 0.139) name three constants the
# Mac OS X 10.6 SDK does not have yet. The kit's copy supplies them.
coreaudio_sys_version=$(single_version coreaudio-sys)
if [[ -n "$coreaudio_sys_version" && ! "$coreaudio_sys_version" =~ ^0\.2\.[0-9]+$ ]]; then
    echo "unsupported: $CODEX_TAG locks coreaudio-sys $coreaudio_sys_version, which this track has no patch for" >&2
    exit 1
fi

# mach2 0.4 re-exports, for both Intel architectures, a module it only
# declares for the 64-bit one, so it does not compile for 32-bit x86. The
# same voice input brings it in.
mach2_version=$(single_version mach2)
mach2_patched=
if [[ "$mach2_version" =~ ^0\.4\.[0-9]+$ ]]; then
    mach2_patched=$mach2_version
fi

# cpal 0.15, the voice input itself, assigns audio format flags that the
# Mac OS X 10.6 headers declare in a plain enum, which binds as a signed
# integer, to an unsigned field.
cpal_version=$(single_version cpal)
cpal_patched=
if [[ "$cpal_version" =~ ^0\.15\.[0-9]+$ ]]; then
    cpal_patched=$cpal_version
fi

# reqwest. A client built with its default features uses the system's TLS,
# which on Mac OS X 10.6 ends at version 1.0: no request reaches a service.
# From 0.42 the workspace compiles Rustls into reqwest as well, which shows
# in the lock as a dependency of reqwest on rustls. There
# reqwest-rustls-by-default.py makes Rustls the backend a client starts with
# on 32-bit macOS.
reqwest_rustls=
reqwest_versions=$(locked_versions reqwest | grep -E '^0\.12\.' || true)
if [[ "$reqwest_versions" == *$'\n'* ]]; then
    echo "$CODEX_TAG locks reqwest 0.12 at several versions: ${reqwest_versions//$'\n'/ }" >&2
    exit 1
fi
if [[ -n "$reqwest_versions" ]] && awk -v version="$reqwest_versions" '
        /^\[\[package\]\]$/ { n = ""; v = ""; inside = 0 }
        /^name = / { n = $0; gsub(/^name = "|"$/, "", n) }
        /^version = / { v = $0; gsub(/^version = "|"$/, "", v) }
        /^dependencies = \[/ { inside = (n == "reqwest" && v == version); next }
        inside && /^\]/ { inside = 0 }
        inside && /^ "rustls("| )/ { found = 1 }
        END { exit !found }
    ' <<< "$release_lock"; then
    reqwest_rustls=$reqwest_versions
fi
# A release before that asks reqwest for no Rustls. Its lock holds a Rustls
# stack all the same, because reqwest names one for features the release
# leaves off. reqwest-rustls-system-roots.py turns those features on in the
# local copy and has a client trust the certificates the system trusts, as
# the release's own TLS would have. That adds edges between packages of the
# release's lock, and no package: the rule names the edges, staging declares
# them, and the build accepts exactly those (lock-declared-edges.py).
reqwest_system_roots=
declared_edges=
if [[ -n "$reqwest_versions" && -z "$reqwest_rustls" ]]; then
    if ! declared_edges=$(python3 "$script_root/scripts/reqwest-rustls-system-roots.py" \
            --edges - <<< "$release_lock" 2>&1); then
        echo "unsupported: $CODEX_TAG builds reqwest without Rustls and its lock has no Rustls to turn on: ${declared_edges#reqwest-rustls-system-roots: }" >&2
        exit 1
    fi
    declared_edges=$(tr -d '\r' <<< "$declared_edges")
    reqwest_system_roots=$reqwest_versions
fi
# os_info. From 3.14 it reads the system version through Foundation, from
# whichever thread asks and without an autorelease pool, and on 10.6 every
# such call logs a leak to standard error. 32-bit macOS asks sw_vers, which
# is the crate's own fallback and all that earlier versions did.
os_info_patched=
if locked_versions os_info | grep -Fxq 3.14.0; then
    os_info_patched=$(single_version os_info)
fi

local_crates=(ring security-framework mio tokio)
[[ -n "$serial2_version" ]] && local_crates+=(serial2)
[[ -n "$webbrowser_version" ]] && local_crates+=(webbrowser)
[[ -n "$aws_lc_sys_patched" ]] && local_crates+=(aws-lc-sys)
[[ -n "$coreaudio_sys_version" ]] && local_crates+=(coreaudio-sys)
[[ -n "$mach2_patched" ]] && local_crates+=(mach2)
[[ -n "$cpal_patched" ]] && local_crates+=(cpal)
[[ -n "$reqwest_rustls$reqwest_system_roots" ]] && local_crates+=(reqwest)
[[ -n "$os_info_patched" ]] && local_crates+=(os_info)

# Source patches, chosen by what the tree contains. Each entry is a patch
# file below patches/; a release that needs none stages with none.
source_patches=()
select_source_patches() {
    local cli_manifest code_mode_manifest
    # Read each file completely before searching it: a search that stops at
    # the first match must not turn into a failed pipeline.
    cli_manifest=$(tree_file cli/Cargo.toml || true)
    code_mode_manifest=$(tree_file code-mode/Cargo.toml || true)
    if ! grep -qx 'name = "codex-cli"' <<< "$cli_manifest"; then
        echo "unsupported layout: codex-rs/cli is not the codex-cli package at $CODEX_TAG" >&2
        return 1
    fi
    # From 0.117 to 0.146 codex-core links V8 through codex-code-mode, and V8
    # has no 32-bit macOS build. The code that drives it is taken out and the
    # crate replaced by a stand-in, when stub-v8-for-code-mode.py finds the
    # release the way its rule expects. Later releases keep V8 in a separate
    # host binary and need none of this.
    v8_version=
    if grep -Eq '^v8[[:space:]]*=' <<< "$code_mode_manifest"; then
        local v8_report
        v8_version=$(single_version v8)
        if [[ -z "$v8_version" ]]; then
            echo "unsupported: codex-code-mode of $CODEX_TAG depends on V8, but no v8 crate is locked" >&2
            return 1
        fi
        if ! v8_report=$(python3 "$script_root/scripts/stub-v8-for-code-mode.py" check \
                --repository "$codex_root" --commit "$CODEX_COMMIT" 2>&1); then
            echo "unsupported: the CLI of $CODEX_TAG links V8, which has no 32-bit macOS build, and it cannot be taken out: ${v8_report#stub-v8-for-code-mode: }" >&2
            return 1
        fi
    fi
    # From 0.119 to 0.139 the TUI links WebRTC through codex-realtime-webrtc,
    # whose macOS backend is a prebuilt library that has no 32-bit form. The
    # crate has a path for platforms without one, and the rule the latest
    # track uses for user verification sends this target down it.
    realtime_webrtc=
    if grep -Eq '^codex-realtime-webrtc[[:space:]]*=' <<< "$(tree_file tui/Cargo.toml || true)"; then
        local webrtc_manifest
        webrtc_manifest=$(tree_file realtime-webrtc/Cargo.toml || true)
        if [[ "$(grep -Fxc "[target.'cfg(target_os = \"macos\")'.dependencies]" <<< "$webrtc_manifest")" != 1 ]]; then
            echo "unsupported: the TUI of $CODEX_TAG links WebRTC, and codex-realtime-webrtc does not keep its macOS backend in one dependency table" >&2
            return 1
        fi
        realtime_webrtc=cfg-rule
    fi
    # From 0.143 the HTTP client reads the system proxy settings through
    # APIs newer than Mac OS X 10.6 and builds its TLS clients itself. The
    # latest track patches that source from 0.149 on; these are the same
    # changes for the ways the code was arranged before.
    if tree_has http-client/src/outbound_proxy/macos.rs; then
        local login_client client_builder rustls_auth autorelease_pool
        login_client=$(tree_file login/src/auth/default_client.rs || true)
        if client_builder=$(tree_file http-client/src/client_builder.rs); then
            autorelease_pool="$older_patches/codex-macos-autorelease-pool-early.patch"
            if grep -q 'fn with_rustls_tls' <<< "$client_builder"; then
                # 0.148: as from 0.149, apart from the proxy source.
                rustls_auth="$latest_patches/codex-snow-leopard-rustls-auth.patch"
            else
                # 0.146 and 0.147: the client builder cannot yet be told to
                # use Rustls; the patch brings that switch with it.
                rustls_auth="$older_patches/codex-snow-leopard-rustls-auth-client-builder.patch"
            fi
        else
            # 0.143 to 0.145: the proxy factory builds every client.
            autorelease_pool="$older_patches/codex-macos-autorelease-pool-factory.patch"
            if grep -q 'fn create_raw_auth_client' <<< "$login_client"; then
                rustls_auth="$older_patches/codex-snow-leopard-rustls-auth-factory.patch"
            else
                rustls_auth="$older_patches/codex-snow-leopard-rustls-auth-factory-reqwest.patch"
            fi
        fi
        source_patches=(
            "$older_patches/codex-snow-leopard-api-proxy-only-early.patch"
            "$rustls_auth"
            "$autorelease_pool"
        )
        # The helper process that runs code mode cannot exist on this target.
        # Where a release turns it on by default, that default is turned off.
        if awk '
                /id: Feature::CodeModeHost,/ { spec = NR }
                spec && NR <= spec + 4 && /default_enabled: true,/ { found = 1 }
                END { exit !found }
            ' <<< "$(tree_file features/src/lib.rs || true)"; then
            source_patches+=("$latest_patches/codex-disable-code-mode-host-i686-macos.patch")
        fi
    fi
    verify_source_patches
}
# Prove against the commit itself, with no checkout, that the selected
# patches apply one after another.
verify_source_patches() {
    [[ ${#source_patches[@]} -eq 0 ]] && return 0
    local index patch_file
    index=$(mktemp "${TMPDIR:-/tmp}/codex-sl-index.XXXXXX")
    # Git creates the index itself; it only needs an unused name.
    rm -f -- "$index"
    GIT_INDEX_FILE="$index" git -C "$codex_root" read-tree "$CODEX_COMMIT"
    for patch_file in "${source_patches[@]}"; do
        if ! GIT_INDEX_FILE="$index" git -C "$codex_root" apply --cached "$patch_file" 2>/dev/null; then
            rm -f -- "$index"
            echo "unsupported: $(basename -- "$patch_file") does not fit the sources of $CODEX_TAG" >&2
            return 1
        fi
    done
    rm -f -- "$index"
}
select_source_patches
if [[ -n "$v8_version" ]]; then
    local_crates+=(v8)
fi

if [[ "$mode" == "--print-selection" ]]; then
    printf 'mio=%s\n' "$mio_version"
    printf 'tokio=%s\n' "$tokio_version"
    printf 'serial2=%s\n' "${serial2_version:-none}"
    printf 'webbrowser=%s\n' "${webbrowser_version:-none}"
    printf 'aws-lc-sys=%s\n' "${aws_lc_sys_patched:-none}"
    printf 'coreaudio-sys=%s\n' "${coreaudio_sys_version:-none}"
    printf 'mach2=%s\n' "${mach2_patched:-none}"
    printf 'cpal=%s\n' "${cpal_patched:-none}"
    printf 'reqwest=%s\n' "${reqwest_rustls:-${reqwest_system_roots:-none}}"
    if [[ -n "$reqwest_system_roots" ]]; then
        printf 'reqwest-roots=system\n'
        printf 'lock-edges=%s\n' "$(paste -sd, - <<< "$declared_edges")"
    else
        printf 'reqwest-roots=none\n'
        printf 'lock-edges=none\n'
    fi
    printf 'os_info=%s\n' "${os_info_patched:-none}"
    printf 'v8=%s\n' "${v8_version:-none}"
    printf 'realtime-webrtc=%s\n' "${realtime_webrtc:-none}"
    if [[ ${#source_patches[@]} -eq 0 ]]; then
        printf 'source=none\n'
    else
        printf 'source=%s\n' "$(IFS=,; printf '%s' "${source_patches[*]##*/}")"
    fi
    exit 0
fi

if [[ ! -f "$codex_rs/Cargo.toml" ]]; then
    echo "not a Codex checkout: $codex_root" >&2
    exit 2
fi
actual_commit=$(git -C "$codex_root" rev-parse HEAD)
if [[ "$actual_commit" != "$CODEX_COMMIT" ]]; then
    echo "expected $CODEX_TAG commit $CODEX_COMMIT, found $actual_commit" >&2
    exit 1
fi
if [[ -n "$(git -C "$codex_root" status --porcelain --untracked-files=normal)" ]]; then
    echo "refusing to stage over an already modified checkout" >&2
    exit 1
fi

cargo_home=${CARGO_HOME:?set the Cargo home the dependencies were downloaded into}
registry_src="$cargo_home/registry/src"
registry_cache="$cargo_home/registry/cache"

# Print where the registry unpacked one crate, after proving that the
# archive it was unpacked from is the one the release locked.
locate_crate() {
    local name=$1 version=$2
    local package="$name-$version" expected archive actual source
    expected=$(locked_checksum "$name" "$version")
    if [[ ! "$expected" =~ ^[0-9a-f]{64}$ ]]; then
        echo "$CODEX_TAG locks no crates.io checksum for $package" >&2
        exit 1
    fi
    archive=$(find "$registry_cache" -type f -name "$package.crate" -print -quit 2>/dev/null || true)
    source=$(find "$registry_src" -mindepth 2 -maxdepth 2 -type d -name "$package" -print -quit 2>/dev/null || true)
    if [[ -z "$archive" || -z "$source" ]]; then
        echo "missing downloaded crate $package; fetch the release's dependencies first" >&2
        exit 1
    fi
    actual=$(sha256sum "$archive" | awk '{ print $1 }')
    if [[ "$actual" != "$expected" ]]; then
        echo "$package archive is $actual, but $CODEX_TAG locks $expected" >&2
        exit 1
    fi
    printf '%s\n' "$source"
}
# Copy one crate from the registry into the checkout.
stage_crate() {
    local name=$1 version=$2 source destination
    source=$(locate_crate "$name" "$version")
    destination="$codex_rs/patches/$name"
    rm -rf -- "$destination"
    cp -R -- "$source" "$destination"
}
apply_crate_patch() {
    local name=$1 patch_file=$2
    if ! patch -d "$codex_rs/patches/$name" -p1 --dry-run < "$patch_file" >/dev/null; then
        echo "$(basename -- "$patch_file") does not apply to the $name this release locks" >&2
        exit 1
    fi
    patch -d "$codex_rs/patches/$name" -p1 < "$patch_file"
}

mkdir -p -- "$codex_rs/patches"
stage_crate ring 0.17.14
stage_crate security-framework 2.11.1
stage_crate mio "$mio_version"
stage_crate tokio "$tokio_version"
cp -- "$script_root/patches/security-framework/src/secure_transport.rs" \
    "$codex_rs/patches/security-framework/src/secure_transport.rs"
apply_crate_patch ring "$latest_patches/ring-i686-apple-darwin.patch"
apply_crate_patch mio "$latest_patches/mio-fdupfd-snow-leopard.patch"
apply_crate_patch tokio "$latest_patches/tokio-fdupfd-snow-leopard.patch"
if [[ -n "$serial2_version" ]]; then
    stage_crate serial2 "$serial2_version"
    apply_crate_patch serial2 "$older_patches/serial2-ioctl-request-width.patch"
fi
if [[ -n "$webbrowser_version" ]]; then
    stage_crate webbrowser "$webbrowser_version"
    # Every webbrowser release opens URLs through an API newer than Mac OS X
    # 10.6. The kit's replacement starts /usr/bin/open instead. The crate's
    # macOS-only dependencies stay in its manifest, unused.
    if [[ ! -f "$codex_rs/patches/webbrowser/src/macos.rs" ]]; then
        echo "webbrowser $webbrowser_version has no src/macos.rs to replace" >&2
        exit 1
    fi
    if grep -q 'dont_switch' "$codex_rs/patches/webbrowser/src/lib.rs"; then
        cp -- "$latest_patches/webbrowser/src/macos.rs" "$codex_rs/patches/webbrowser/src/macos.rs"
    else
        # The same replacement for a webbrowser whose options cannot yet ask
        # for the browser to stay in the background.
        cp -- "$older_patches/webbrowser-open-command.rs" "$codex_rs/patches/webbrowser/src/macos.rs"
    fi
fi

if [[ -n "$aws_lc_sys_patched" ]]; then
    stage_crate aws-lc-sys "$aws_lc_sys_patched"
    apply_crate_patch aws-lc-sys "$older_patches/aws-lc-sys-skip-memcmp-check-when-cross.patch"
fi
if [[ -n "$coreaudio_sys_version" ]]; then
    stage_crate coreaudio-sys "$coreaudio_sys_version"
    apply_crate_patch coreaudio-sys "$older_patches/coreaudio-sys-names-newer-than-10.6.patch"
fi
if [[ -n "$mach2_patched" ]]; then
    stage_crate mach2 "$mach2_patched"
    apply_crate_patch mach2 "$older_patches/mach2-thread-status-on-32-bit-x86.patch"
fi
if [[ -n "$cpal_patched" ]]; then
    stage_crate cpal "$cpal_patched"
    apply_crate_patch cpal "$older_patches/cpal-format-flags-from-10.6-headers.patch"
fi
if [[ -n "$reqwest_rustls" ]]; then
    stage_crate reqwest "$reqwest_rustls"
    python3 "$script_root/scripts/reqwest-rustls-by-default.py" "$codex_rs/patches/reqwest"
fi
if [[ -n "$reqwest_system_roots" ]]; then
    stage_crate reqwest "$reqwest_system_roots"
    python3 "$script_root/scripts/reqwest-rustls-system-roots.py" "$codex_rs/patches/reqwest"
    # What the build may find in the lock beyond the release's own edges.
    printf '%s\n' "$declared_edges" > "$codex_rs/patches/declared-lock-edges.txt"
fi
if [[ -n "$os_info_patched" ]]; then
    stage_crate os_info "$os_info_patched"
    apply_crate_patch os_info "$latest_patches/os-info-sw-vers-i686-macos.patch"
fi
if [[ -n "$v8_version" ]]; then
    # The stand-in needs nothing of the real crate but its manifest.
    v8_source=$(locate_crate v8 "$v8_version")
    python3 "$script_root/scripts/stub-v8-for-code-mode.py" apply \
        --repository "$codex_root" --commit "$CODEX_COMMIT" \
        --v8-manifest "$v8_source/Cargo.toml" --stand-in "$codex_rs/patches/v8"
fi

for source_patch in "${source_patches[@]}"; do
    git -C "$codex_root" apply --check "$source_patch"
    git -C "$codex_root" apply "$source_patch"
done
if [[ -n "$realtime_webrtc" ]]; then
    python3 "$script_root/scripts/exclude-x86-from-macos-cfg.py" "$codex_rs/realtime-webrtc"
fi

python3 "$script_root/scripts/patch-local-crates.py" \
    --manifest "$codex_rs/Cargo.toml" "${local_crates[@]}"

echo "staged Snow Leopard patches in $codex_root"
echo "the build script binds Cargo.lock to the local crates"
