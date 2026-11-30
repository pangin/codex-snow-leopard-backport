#!/usr/bin/env bash
set -euo pipefail

preflight_only=false
if [[ $# -eq 2 && "$1" == "--toolchain-preflight" ]]; then
    preflight_only=true
    shift
fi
if [[ $# -ne 1 ]]; then
    echo "usage: $0 [--toolchain-preflight] /path/to/codex-checkout" >&2
    exit 2
fi

codex_root=$(cd -- "$1" && pwd -P)
script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
codex_rs="$codex_root/codex-rs"
expected_tag=${CODEX_TAG:-rust-v0.155.1}
expected_commit=${CODEX_COMMIT:-be2951ea34f0d295ed0becf97079f92fa5f6950e}

actual_commit=$(git -C "$codex_root" rev-parse HEAD)
if [[ "$actual_commit" != "$expected_commit" ]]; then
    echo "expected $expected_tag commit $expected_commit, found $actual_commit" >&2
    exit 1
fi

rust_build_root=${RUST_BUILD_ROOT:-/mnt/d/codex-snowleopard-build/rust-build}
osxcross_target_dir=${OSXCROSS_TARGET_DIR:-/mnt/d/codex-snowleopard-build/osxcross-target}
cross_tools_dir=${SNOW_LEOPARD_TOOLS_DIR:-/mnt/d/codex-snowleopard-build/wsl-tools/bin}
cargo_home=${CARGO_HOME:-/home/pangin/codex-backports/cargo-home}
cargo_target_dir=${CARGO_TARGET_DIR:-/home/pangin/codex-backports/target/$expected_tag}

rustc="$rust_build_root/x86_64-unknown-linux-gnu/stage1/bin/rustc"
# Cargo runs on the build host. An explicit absolute path to a matching
# released host Cargo is also usable with our patched stage1 RUSTC/sysroot.
cargo=${CARGO_BIN:-"$rust_build_root/x86_64-unknown-linux-gnu/stage1-tools-bin/cargo"}
if [[ -n "${CARGO_BIN:-}" && "$cargo" != /* ]]; then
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
if ! command -v python3 >/dev/null; then
    echo "missing build input: python3" >&2
    exit 1
fi

# Read the exact release pin from the verified upstream commit, not the
# staged checkout. A locally built Rust may report the same release as -dev.
rust_pin=$(git -C "$codex_root" show "${expected_commit}:codex-rs/rust-toolchain.toml" |
    sed -nE 's/^[[:space:]]*channel[[:space:]]*=[[:space:]]*"([0-9]+\.[0-9]+\.[0-9]+)"[[:space:]]*$/\1/p')
if [[ ! "$rust_pin" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "missing or ambiguous numeric Rust toolchain pin at $expected_tag" >&2
    exit 1
fi
export LD_LIBRARY_PATH="$llvm_lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
check_host_tool() {
    local bin=$1 version_info host release
    version_info=$("$bin" -vV) || return 1
    host=$(awk '$1 == "host:" { print $2 }' <<< "$version_info")
    release=$(awk '$1 == "release:" { print $2 }' <<< "$version_info")
    if [[ "$host" != x86_64-unknown-linux-gnu ||
          ( "$release" != "$rust_pin" && "$release" != "$rust_pin-dev" ) ]]; then
        echo "toolchain mismatch: $bin reports release=$release host=$host; expected $rust_pin or $rust_pin-dev on x86_64-unknown-linux-gnu" >&2
        return 1
    fi
}
check_host_tool "$rustc"
check_host_tool "$cargo"

# rustc prints a path even when the target is uninstalled. Inspect that
# target's actual rlibs, not rustc's host rlibs or metadata-only .rmeta files.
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
# Build scripts and procedural macros run on the build host. A toolchain made
# with `x.py build library/std` has std there but no proc_macro; build the
# `library` alias instead.
require_rlibs x86_64-unknown-linux-gnu core std proc_macro
if [[ "$preflight_only" == true ]]; then
    printf 'toolchain ready: %s, i686-apple-darwin\nrustc=%s\ncargo=%s\n' "$rust_pin" "$rustc" "$cargo"
    exit 0
fi

mkdir -p -- "$compat_build_dir"
cp -- "$script_root/compat/codex_sl_compat.h" "$compat_header"
compat_objects=()
for compat_source in getentropy at_family acl_permset_mask; do
    OSXCROSS_TARGET_DIR="$osxcross_target_dir" \
    SDKROOT="$sdkroot" \
    MACOSX_DEPLOYMENT_TARGET=10.6 \
    "$cc" \
        -I"$compat_build_dir" \
        -include "$compat_header" \
        -c "$script_root/compat/$compat_source.c" \
        -o "$compat_build_dir/$compat_source.o"
    compat_objects+=("$compat_build_dir/$compat_source.o")
done
rm -f -- "$compat_archive"
OSXCROSS_TARGET_DIR="$osxcross_target_dir" \
"$ar" rcs "$compat_archive" "${compat_objects[@]}"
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
export RUSTFLAGS="-C target-cpu=yonah -C link-arg=$compat_archive"
export AWS_LC_SYS_NO_ASM=1
export AWS_LC_SYS_CMAKE_BUILDER=0

cd -- "$codex_rs"

# Keep the general release build at O2; the staged Cargo profile override
# forces only aws-lc-sys to O0, as required by its portable no-assembly path.
export CARGO_PROFILE_RELEASE_OPT_LEVEL=2
# Upstream's ThinLTO leaves LLVM bitcode in dependency rlibs and its final link
# exceeds the WSL memory ceiling. Disable it for the whole dependency graph so
# the legacy Apple linker receives ordinary i386 Mach-O objects. Eight codegen
# units keep every object below the old linker's 24-bit relocation limit.
export CARGO_PROFILE_RELEASE_LTO=false
export CARGO_PROFILE_RELEASE_CODEGEN_UNITS=8
export CARGO_PROFILE_RELEASE_DEBUG=0
# One job is the safe default under the WSL memory ceiling. A builder with
# headroom may raise it; the job count does not change the outputs.
build_jobs=${CODEX_SL_BUILD_JOBS:-1}
if [[ ! "$build_jobs" =~ ^[1-9][0-9]*$ ]]; then
    echo "CODEX_SL_BUILD_JOBS must be a positive integer" >&2
    exit 1
fi
export CARGO_BUILD_JOBS=$build_jobs

# The staged manifest replaces a few registry crates with audited local paths.
# Start from the release's own lock, drop only the registry source of those
# crates, let Cargo normalise the result, and prove that nothing else moved.
# `cargo update -p` is not used: it unlocks everything those crates depend on
# and resolves it again against whatever happens to be downloaded.
lock_tool="$script_root/scripts/lock-local-crates.py"
release_lock="$compat_build_dir/release-Cargo.lock"
git -C "$codex_root" show "${expected_commit}:codex-rs/Cargo.lock" > "$release_lock"
local_crate_list=$(python3 "$lock_tool" list --manifest "$codex_rs/Cargo.toml")
mapfile -t local_crates <<< "$local_crate_list"
# This resolves the whole workspace for the target and the build host, which
# is what the dependency download step fetched.
resolve_graph() {
    "$cargo" metadata --offline --format-version 1 \
        --filter-platform i686-apple-darwin "$@" >/dev/null
}
check_lock() {
    python3 "$lock_tool" verify --release-lock "$release_lock" \
        --lock "$codex_rs/Cargo.lock" "${local_crates[@]}" >&2
    resolve_graph --locked
}
python3 "$lock_tool" rewrite --release-lock "$release_lock" \
    --lock "$codex_rs/Cargo.lock" "${local_crates[@]}"
resolve_graph
check_lock

# The final crate is compiled and optimised on one thread, which bounds its
# memory. Rust 1.99 replaced the two options that ask for this.
serial_compiler=(-Z no-parallel-backend -Z threads=1)
if "$rustc" -Z unstable-options --jobs-backend=1 --jobs-frontend=1 --print sysroot >/dev/null 2>&1; then
    serial_compiler=(-Z unstable-options --jobs-backend=1 --jobs-frontend=1)
fi

build_binary() {
    local package=$1
    local binary=$2
    # The governor pauses the youngest compilers while memory is short, so
    # that a high job count does not cost a crate that is nearly built.
    python3 "$script_root/scripts/memory-governor.py" -- \
    "$cargo" rustc \
        --release \
        --locked \
        --offline \
        -p "$package" \
        --bin "$binary" \
        --target i686-apple-darwin \
        -- \
        -C lto=off \
        -C debuginfo=0 \
        -C opt-level=1 \
        -C codegen-units=8 \
        -C metadata="snow_leopard_$compat_hash" \
        "${serial_compiler[@]}"
}

# Cargo sets some timestamps itself, for example a build script's output is
# dated to the moment the script started. A target directory on a Windows
# drive shared into the container keeps those to the second but everything
# else to the nanosecond, so on the next Cargo run the script looks newer than
# its own output and nearly the whole graph is rebuilt. Dating every file
# alike makes none of them newer than another; what is up to date is still
# decided by Cargo's recorded fingerprints.
settle_target_times() {
    find "$cargo_target_dir" -type f -exec touch -c -d "@$(date +%s)" {} +
}
settle_target_times

# Several of the largest workspace crates can reach the compiler at the same
# time and exhaust the builder's memory. Cargo keeps every crate that
# finished, so when the kernel killed a compiler the rest is built one crate
# at a time instead of failing the release.
build_log="$compat_build_dir/cargo-rustc.log"
if ! { build_binary codex-cli codex 2>&1 >&3 | tee "$build_log" >&2; } 3>&1; then
    if [[ "$build_jobs" -gt 1 ]] && grep -q 'signal: 9, SIGKILL' "$build_log"; then
        echo "a compiler was killed for lack of memory; finishing with one job" >&2
        settle_target_times
        export CARGO_BUILD_JOBS=1
        build_binary codex-cli codex
    else
        exit 1
    fi
fi

# codex-code-mode-host embeds rusty_v8 with v8_enable_sandbox. V8's sandbox
# requires a 64-bit pointer-compression shared cage, and rusty_v8 v150.4.0 has
# neither a prebuilt i686-apple-darwin archive nor a macOS x86 source-build
# toolchain. The staged source patch therefore disables this stable feature by
# default only on 32-bit macOS. Keep the status machine-readable for release
# automation instead of pretending that a non-functional helper was produced.
code_mode_host_status=unsupported-rusty-v8-sandbox-i686-apple-darwin

# Prove that the build left the lock exactly as it was verified.
check_lock

codex_binary="$cargo_target_dir/i686-apple-darwin/release/codex"
# The binary that is shipped carries no local symbols. They are a quarter of
# the file and nothing uses them at run time; the linked original stays
# beside it for anyone who needs to symbolise a crash.
deploy_binary="$codex_binary-deploy"
cp -- "$codex_binary" "$deploy_binary.tmp"
"$strip" -x "$deploy_binary.tmp"
mv -f -- "$deploy_binary.tmp" "$deploy_binary"
echo "code-mode-host-status=$code_mode_host_status" >&2
echo "$deploy_binary"
