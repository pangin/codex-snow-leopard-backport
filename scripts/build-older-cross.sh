#!/usr/bin/env bash
# Build one staged release of the older track.
#
# The steps are those of build-latest-cross.sh. What differs is what an older
# release needs: it is compiled with the track's one patched Rust instead of
# the release it pins, its profile is not allowed to strip with a tool the
# cross toolchain lacks, and lints a newer compiler added stay warnings.
#
# With --check the release is only type-checked for the target, which finds
# what its sources need long before a full build would, and links nothing.
# It goes on past a crate that fails, so one run reports every crate that
# does not compile.
set -euo pipefail

check_only=false
if [[ $# -eq 2 && "$1" == "--check" ]]; then
    check_only=true
    shift
fi
if [[ $# -ne 1 ]]; then
    echo "usage: CODEX_TAG=rust-vX CODEX_COMMIT=OID $0 [--check] /path/to/staged-checkout" >&2
    exit 2
fi
: "${CODEX_TAG:?set the exact physical release ref}"
: "${CODEX_COMMIT:?set the exact peeled release commit}"

codex_root=$(cd -- "$1" && pwd -P)
script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
codex_rs="$codex_root/codex-rs"

actual_commit=$(git -C "$codex_root" rev-parse HEAD)
if [[ "$actual_commit" != "$CODEX_COMMIT" ]]; then
    echo "expected $CODEX_TAG commit $CODEX_COMMIT, found $actual_commit" >&2
    exit 1
fi

# shellcheck source=scripts/older-toolchain.sh
source "$script_root/scripts/older-toolchain.sh"
select_older_toolchain "$codex_root" "$CODEX_COMMIT"
release_pin=$(older_release_rust_pin "$codex_root" "$CODEX_COMMIT")

# The monitor routes a release with the crates its recipe replaces. They must
# be the ones this checkout was actually staged with.
lock_tool="$script_root/scripts/lock-local-crates.py"
local_crate_list=$(python3 "$lock_tool" list --manifest "$codex_rs/Cargo.toml" | tr -d '\r')
staged_packages=$(paste -sd, - <<< "$local_crate_list")
if [[ -n "${CODEX_SL_PATCHED_PACKAGES:-}" &&
      "$staged_packages" != "$CODEX_SL_PATCHED_PACKAGES" ]]; then
    echo "staged local crates ($staged_packages) differ from the routed recipe ($CODEX_SL_PATCHED_PACKAGES)" >&2
    exit 1
fi
mapfile -t local_crates <<< "$local_crate_list"
# Dependency edges that staging declared for features it turned on in a local
# crate (lock-declared-edges.py). Most releases have none.
edges_tool="$script_root/scripts/lock-declared-edges.py"
declared_edges=()
if [[ -f "$codex_rs/patches/declared-lock-edges.txt" ]]; then
    mapfile -t declared_edges < <(tr -d '\r' < "$codex_rs/patches/declared-lock-edges.txt")
fi

rust_build_root=${RUST_BUILD_ROOT:-/mnt/d/codex-snowleopard-build/rust-build}
osxcross_target_dir=${OSXCROSS_TARGET_DIR:-/mnt/d/codex-snowleopard-build/osxcross-target}
cross_tools_dir=${SNOW_LEOPARD_TOOLS_DIR:-/mnt/d/codex-snowleopard-build/wsl-tools/bin}
cargo_home=${CARGO_HOME:?set the Cargo home the release was staged with}
cargo_target_dir=${CARGO_TARGET_DIR:?set the directory to build in}

rustc="$rust_build_root/x86_64-unknown-linux-gnu/stage1/bin/rustc"
cargo=${CARGO_BIN:-"$rust_build_root/x86_64-unknown-linux-gnu/stage1-tools-bin/cargo"}
if [[ "$cargo" != /* ]]; then
    echo "CARGO_BIN must be an absolute path to the host Cargo executable" >&2
    exit 1
fi
llvm_lib="$rust_build_root/x86_64-unknown-linux-gnu/ci-llvm/lib"
sdkroot="$osxcross_target_dir/SDK/MacOSX10.6.sdk"
cc="$cross_tools_dir/i686-apple-darwin-clang"
cxx="$cross_tools_dir/i686-apple-darwin-clang++"
ar="$cross_tools_dir/i686-apple-darwin-ar"
strip="$osxcross_target_dir/bin/i386-apple-darwin10-strip"
compat_build_dir="$cargo_target_dir/snow-leopard-compat"
compat_archive="$compat_build_dir/libcodex_sl_compat.a"
compat_header="$compat_build_dir/codex_sl_compat.h"

for required in "$codex_rs/Cargo.toml" "$rustc" "$cargo" "$llvm_lib" \
    "$sdkroot" "$cc" "$cxx" "$ar" "$strip"; do
    if [[ ! -e "$required" ]]; then
        echo "missing build input: $required" >&2
        exit 1
    fi
done

export LD_LIBRARY_PATH="$llvm_lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
check_host_tool() {
    local bin=$1 version_info host release
    version_info=$("$bin" -vV) || return 1
    host=$(awk '$1 == "host:" { print $2 }' <<< "$version_info")
    release=$(awk '$1 == "release:" { print $2 }' <<< "$version_info")
    if [[ "$host" != x86_64-unknown-linux-gnu ||
          ( "$release" != "$OLDER_TRACK_RUST" && "$release" != "$OLDER_TRACK_RUST-dev" ) ]]; then
        echo "toolchain mismatch: $bin reports release=$release host=$host; the older track builds with $OLDER_TRACK_RUST on x86_64-unknown-linux-gnu" >&2
        return 1
    fi
}
check_host_tool "$rustc"
check_host_tool "$cargo"

# Inspect each target's actual rlibs, as build-latest-cross.sh does.
require_rlibs() {
    local triple=$1 libdir crate archive found
    shift
    libdir=$("$rustc" --print target-libdir --target "$triple")
    for crate in "$@"; do
        found=false
        for archive in "$libdir/lib$crate-"*.rlib; do
            if [[ -f "$archive" && "$(LC_ALL=C head -c 8 -- "$archive")" == '!<arch>' ]]; then
                found=true
                break
            fi
        done
        if [[ "$found" != true ]]; then
            echo "missing $crate rlib archive for $triple in $libdir" >&2
            exit 1
        fi
    done
}
require_rlibs i686-apple-darwin core std
require_rlibs x86_64-unknown-linux-gnu core std proc_macro
echo "release-rust-pin=${release_pin:-none}" >&2
echo "built-with-rust=$OLDER_TRACK_RUST" >&2

mkdir -p -- "$compat_build_dir"
cp -- "$script_root/compat/codex_sl_compat.h" "$compat_header"
compat_objects=()
# The latest track's three, and one entry point only older releases call.
for compat_source in getentropy at_family acl_permset_mask sec_trust_ocsp; do
    OSXCROSS_TARGET_DIR="$osxcross_target_dir" SDKROOT="$sdkroot" MACOSX_DEPLOYMENT_TARGET=10.6 \
        "$cc" -I"$compat_build_dir" -include "$compat_header" \
        -c "$script_root/compat/$compat_source.c" -o "$compat_build_dir/$compat_source.o"
    compat_objects+=("$compat_build_dir/$compat_source.o")
done
rm -f -- "$compat_archive"
OSXCROSS_TARGET_DIR="$osxcross_target_dir" "$ar" rcs "$compat_archive" "${compat_objects[@]}"
compat_hash=$(sha256sum "$compat_archive" | awk '{ print substr($1, 1, 16) }')

export CARGO_HOME="$cargo_home"
export CARGO_TARGET_DIR="$cargo_target_dir"
export CARGO_NET_OFFLINE=true
export RUSTC="$rustc"
export OSXCROSS_TARGET_DIR="$osxcross_target_dir"
export SDKROOT="$sdkroot"
export MACOSX_DEPLOYMENT_TARGET=10.6
export CARGO_TARGET_I686_APPLE_DARWIN_LINKER="$cc"
export CC_i686_apple_darwin="$cc"
export CXX_i686_apple_darwin="$cxx"
export AR_i686_apple_darwin="$ar"
export CFLAGS_i686_apple_darwin="-include $compat_header"
export CXXFLAGS_i686_apple_darwin="$CFLAGS_i686_apple_darwin"
# The release was written for an older compiler. Lints that arrived since
# must not fail a crate that denies warnings; they do not change the code.
export RUSTFLAGS="-C target-cpu=yonah -C link-arg=$compat_archive --cap-lints warn"
export AWS_LC_SYS_NO_ASM=1
export AWS_LC_SYS_CMAKE_BUILDER=0

cd -- "$codex_rs"

# The same profile the latest track builds with; see build-latest-cross.sh.
export CARGO_PROFILE_RELEASE_OPT_LEVEL=2
export CARGO_PROFILE_RELEASE_LTO=false
export CARGO_PROFILE_RELEASE_CODEGEN_UNITS=8
export CARGO_PROFILE_RELEASE_DEBUG=0
# Older profiles ask rustc to strip, which it does with a rust-objcopy the
# cross toolchain does not install. The binary is stripped below instead,
# with the Apple tool, exactly as on the latest track.
export CARGO_PROFILE_RELEASE_STRIP=none
build_jobs=${CODEX_SL_BUILD_JOBS:-1}
if [[ ! "$build_jobs" =~ ^[1-9][0-9]*$ ]]; then
    echo "CODEX_SL_BUILD_JOBS must be a positive integer" >&2
    exit 1
fi
export CARGO_BUILD_JOBS=$build_jobs

# Bind the release's own lock to the local crates; see build-latest-cross.sh.
release_lock="$compat_build_dir/release-Cargo.lock"
git -C "$codex_root" show "${CODEX_COMMIT}:codex-rs/Cargo.lock" > "$release_lock"
if [[ ${#declared_edges[@]} -gt 0 ]]; then
    # Cargo is then held to the release's lock with exactly those edges added.
    python3 "$edges_tool" expect --release-lock "$release_lock" \
        --output "$compat_build_dir/expected-Cargo.lock" "${declared_edges[@]}" >&2
    release_lock="$compat_build_dir/expected-Cargo.lock"
fi
resolve_graph() {
    "$cargo" metadata --offline --format-version 1 \
        --filter-platform i686-apple-darwin "$@" >/dev/null
}
check_lock() {
    python3 "$lock_tool" verify --release-lock "$release_lock" \
        --lock "$codex_rs/Cargo.lock" "${local_crates[@]}" >&2
    if [[ ${#declared_edges[@]} -gt 0 ]]; then
        python3 "$edges_tool" check --lock "$codex_rs/Cargo.lock" "${declared_edges[@]}" >&2
    fi
    resolve_graph --locked
}
python3 "$lock_tool" rewrite --release-lock "$release_lock" \
    --lock "$codex_rs/Cargo.lock" "${local_crates[@]}"
resolve_graph
check_lock

# aws-lc-sys is built without assembly for this target, and its portable C
# only stays small and correct on i386 without optimisation. The latest track
# writes this override into the manifest; here it is a Cargo setting, which
# a release that has no aws-lc-sys simply does not use.
aws_lc_profile=(--config "profile.release.package.aws-lc-sys.opt-level=0")

build_binary() {
    python3 "$script_root/scripts/memory-governor.py" -- \
        "$cargo" rustc "${aws_lc_profile[@]}" --release --locked --offline \
        -p codex-cli --bin codex --target i686-apple-darwin -- \
        -C lto=off -C debuginfo=0 -C opt-level=1 -C codegen-units=8 \
        -C metadata="snow_leopard_$compat_hash" \
        -Z no-parallel-backend -Z threads=1
}

if [[ "$check_only" == true ]]; then
    python3 "$script_root/scripts/memory-governor.py" -- \
        "$cargo" check "${aws_lc_profile[@]}" --keep-going --release --locked --offline \
        -p codex-cli --bin codex --target i686-apple-darwin
    check_lock
    echo "checked $CODEX_TAG for i686-apple-darwin" >&2
    exit 0
fi

# See build-latest-cross.sh for why the target's file times are rounded down.
settle_target_times() {
    python3 "$script_root/scripts/settle-target-times.py" "$cargo_target_dir"
}
settle_target_times

build_log="$compat_build_dir/cargo-rustc.log"
if ! { build_binary 2>&1 >&3 | tee "$build_log" >&2; } 3>&1; then
    if [[ "$build_jobs" -gt 1 ]] && grep -q 'signal: 9, SIGKILL' "$build_log"; then
        echo "a compiler was killed for lack of memory; finishing with one job" >&2
        settle_target_times
        export CARGO_BUILD_JOBS=1
        build_binary
    else
        exit 1
    fi
fi

# Prove that the build left the lock exactly as it was verified.
check_lock

codex_binary="$cargo_target_dir/i686-apple-darwin/release/codex"
deploy_binary="$codex_binary-deploy"
cp -- "$codex_binary" "$deploy_binary.tmp"
"$strip" -x "$deploy_binary.tmp"
mv -f -- "$deploy_binary.tmp" "$deploy_binary"
echo "$deploy_binary"
