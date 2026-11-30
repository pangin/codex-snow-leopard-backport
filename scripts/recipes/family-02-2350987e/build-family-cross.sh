#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: CODEX_TAG=rust-vX CODEX_COMMIT=OID CODEX_SL_FAMILY=slf-NN-* $0 /path/to/codex-checkout" >&2
    exit 2
fi

: "${CODEX_TAG:?set the exact physical release ref}"
: "${CODEX_COMMIT:?set the exact peeled release commit}"
: "${CODEX_SL_FAMILY:?set the compatibility family ID}"
: "${CODEX_SL_PATCHED_PACKAGES:?set comma-separated package@version entries}"

codex_root=$(cd -- "$1" && pwd -P)
script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
codex_rs="$codex_root/codex-rs"
actual_commit=$(git -C "$codex_root" rev-parse HEAD)
if [[ "$actual_commit" != "$CODEX_COMMIT" ]]; then
    echo "expected $CODEX_TAG commit $CODEX_COMMIT, found $actual_commit" >&2
    exit 1
fi
if [[ "$CODEX_SL_FAMILY" =~ ^slf-([0-9]{2})-[0-9a-f]{12}$ ]]; then
    family_number=${BASH_REMATCH[1]}
else
    echo "invalid compatibility family ID: $CODEX_SL_FAMILY" >&2
    exit 2
fi
stage_script=${CODEX_SL_STAGE_SCRIPT:-$script_root/scripts/stage-family-${family_number}-cross.sh}

rust_build_root=${RUST_BUILD_ROOT:-/mnt/d/codex-snowleopard-build/rust-build}
osxcross_target_dir=${OSXCROSS_TARGET_DIR:-/mnt/d/codex-snowleopard-build/osxcross-target}
cross_tools_dir=${SNOW_LEOPARD_TOOLS_DIR:-/mnt/d/codex-snowleopard-build/wsl-tools/bin}
cargo_home=${CARGO_HOME:-/home/pangin/codex-backports/cargo-home}
cargo_target_dir=${CARGO_TARGET_DIR:-/home/pangin/codex-backports/target/$CODEX_TAG}

rustc="$rust_build_root/x86_64-unknown-linux-gnu/stage1/bin/rustc"
cargo="$rust_build_root/x86_64-unknown-linux-gnu/stage1-tools-bin/cargo"
llvm_lib="$rust_build_root/x86_64-unknown-linux-gnu/ci-llvm/lib"
llvm_objcopy="$rust_build_root/x86_64-unknown-linux-gnu/ci-llvm/bin/llvm-objcopy"
sdkroot="$osxcross_target_dir/SDK/MacOSX10.6.sdk"
cc="$cross_tools_dir/i686-apple-darwin-clang"
cxx="$cross_tools_dir/i686-apple-darwin-clang++"
ar="$cross_tools_dir/i686-apple-darwin-ar"
compat_build_dir="$cargo_target_dir/snow-leopard-compat"
compat_archive="$compat_build_dir/libcodex_sl_compat.a"
compat_header="$compat_build_dir/codex_sl_compat.h"
postprocess_bin_dir="$cargo_target_dir/snow-leopard-tools/bin"
rust_objcopy="$postprocess_bin_dir/rust-objcopy"

for required in "$codex_rs/Cargo.toml" "$stage_script" "$rustc" "$cargo" "$llvm_lib" \
    "$llvm_objcopy" "$sdkroot" "$cc" "$cxx" "$ar"; do
    if [[ ! -e "$required" ]]; then
        echo "missing build input: $required" >&2
        exit 1
    fi
done

mkdir -p -- "$compat_build_dir"
cp -- "$script_root/compat/codex_sl_compat.h" "$compat_header"
OSXCROSS_TARGET_DIR="$osxcross_target_dir" SDKROOT="$sdkroot" \
MACOSX_DEPLOYMENT_TARGET=10.6 "$cc" \
    -I"$compat_build_dir" -include "$compat_header" \
    -c "$script_root/compat/getentropy.c" -o "$compat_build_dir/getentropy.o"
OSXCROSS_TARGET_DIR="$osxcross_target_dir" \
    "$ar" rcs "$compat_archive" "$compat_build_dir/getentropy.o"
compat_hash=$(sha256sum "$compat_archive" | awk '{ print substr($1, 1, 16) }')

# Historical release profiles request symbol stripping, so rustc invokes a
# host tool named rust-objcopy after linking. The locally built stage1 sysroot
# does not install that alias. Provide its matching LLVM 22 objcopy from a
# Linux-native directory; using the stage0 alias would load LLVM 21 instead.
mkdir -p -- "$postprocess_bin_dir"
ln -sfn -- "$llvm_objcopy" "$rust_objcopy"

export CARGO_HOME="$cargo_home"
export CARGO_TARGET_DIR="$cargo_target_dir"
export CARGO_NET_OFFLINE=true
export RUSTC="$rustc"
export LD_LIBRARY_PATH="$llvm_lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export PATH="$postprocess_bin_dir:$PATH"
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
export CARGO_PROFILE_RELEASE_OPT_LEVEL=2
export CARGO_PROFILE_RELEASE_LTO=false
export CARGO_PROFILE_RELEASE_CODEGEN_UNITS=8
export CARGO_PROFILE_RELEASE_DEBUG=0
export CARGO_BUILD_JOBS=1

cd -- "$codex_rs"
file_sha256() {
    sha256sum "$1" | awk '{ print $1 }'
}

overlay_file_count=$(
    cd -- "$codex_rs/patches"
    find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum | wc -l
)
overlay_tree_sha256=$(
    cd -- "$codex_rs/patches"
    find . -type f -print0 | LC_ALL=C sort -z | xargs -0 -r sha256sum | sha256sum | awk '{ print $1 }'
)
family_patch_dir="$script_root/patches/families/$CODEX_SL_FAMILY"
for family_patch in \
    "$family_patch_dir/manifest-local-crates.patch" \
    "$family_patch_dir/lock-local-crates.patch"; do
    if [[ ! -f "$family_patch" ]]; then
        echo "missing family patch: $family_patch" >&2
        exit 1
    fi
done

echo "source-commit=$actual_commit" >&2
echo "staged-manifest-sha256=$(file_sha256 "$codex_rs/Cargo.toml")" >&2
echo "staged-lock-sha256=$(file_sha256 "$codex_rs/Cargo.lock")" >&2
echo "overlay-file-count=$overlay_file_count" >&2
echo "overlay-tree-sha256=$overlay_tree_sha256" >&2
echo "stage-script-sha256=$(file_sha256 "$stage_script")" >&2
echo "build-script-sha256=$(file_sha256 "$script_root/scripts/build-family-cross.sh")" >&2
echo "manifest-patch-sha256=$(file_sha256 "$family_patch_dir/manifest-local-crates.patch")" >&2
echo "lock-patch-sha256=$(file_sha256 "$family_patch_dir/lock-local-crates.patch")" >&2

verify_local_lock_package() {
    local package=$1
    local version=$2
    local manifest="$codex_rs/patches/$package/Cargo.toml"

    if [[ ! -f "$manifest" ]]; then
        echo "missing local patched manifest: $manifest" >&2
        return 1
    fi
    if ! awk -v expected_name="$package" -v expected_version="$version" '
        BEGIN { RS = ""; found = 0; invalid = 0 }
        {
            name = ""
            version = ""
            has_source = 0
            has_checksum = 0
            count = split($0, lines, "\n")
            for (i = 1; i <= count; i++) {
                if (lines[i] == "name = \"" expected_name "\"") {
                    name = expected_name
                } else if (lines[i] == "version = \"" expected_version "\"") {
                    version = expected_version
                } else if (lines[i] ~ /^source = /) {
                    has_source = 1
                } else if (lines[i] ~ /^checksum = /) {
                    has_checksum = 1
                }
            }
            if (name == expected_name && version == expected_version) {
                found++
                if (has_source || has_checksum) {
                    invalid = 1
                }
            }
        }
        END { exit(found == 1 && invalid == 0 ? 0 : 1) }
    ' Cargo.lock; then
        echo "Cargo.lock does not bind $package@$version to exactly one local path package" >&2
        return 1
    fi
}

IFS=',' read -r -a patched_packages <<< "$CODEX_SL_PATCHED_PACKAGES"
if [[ ${#patched_packages[@]} -eq 0 ]]; then
    echo "no patched packages were supplied" >&2
    exit 2
fi
for patched_package in "${patched_packages[@]}"; do
    if [[ ! "$patched_package" =~ ^[A-Za-z0-9_.+-]+@[A-Za-z0-9_.+-]+$ ]]; then
        echo "invalid patched package identity: $patched_package" >&2
        exit 2
    fi
    package=${patched_package%@*}
    version=${patched_package##*@}
    verify_local_lock_package "$package" "$version"
done
"$cargo" metadata --locked --offline --format-version 1 --no-deps >/dev/null

"$cargo" rustc \
    --release --locked --offline -p codex-cli --bin codex \
    --target i686-apple-darwin -- \
    -C lto=off -C debuginfo=0 -C opt-level=1 -C codegen-units=8 \
    -C metadata="snow_leopard_${CODEX_SL_FAMILY}_$compat_hash" \
    -Z no-parallel-backend -Z threads=1

"$cargo" metadata --locked --offline --format-version 1 --no-deps >/dev/null
binary="$cargo_target_dir/i686-apple-darwin/release/codex"
echo "family=$CODEX_SL_FAMILY" >&2
echo "code-mode-host-status=not-present-or-unsupported-on-i686-apple-darwin" >&2
echo "$binary"
