#!/usr/bin/env bash
# Build the compatibility archive that the patched Rust standard library links
# while x.py bootstraps i686-apple-darwin; the bootstrap config names the
# result in its target rustflags. It holds the same objects that
# build-latest-cross.sh links into Codex.
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: $0 /path/to/output-directory" >&2
    exit 2
fi

script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
mkdir -p -- "$1"
output_dir=$(cd -- "$1" && pwd -P)
osxcross_target_dir=${OSXCROSS_TARGET_DIR:-/mnt/d/codex-snowleopard-build/osxcross-target}
cross_tools_dir=${SNOW_LEOPARD_TOOLS_DIR:-/mnt/d/codex-snowleopard-build/wsl-tools/bin}
sdkroot="$osxcross_target_dir/SDK/MacOSX10.6.sdk"
cc="$cross_tools_dir/i686-apple-darwin-clang"
ar="$cross_tools_dir/i686-apple-darwin-ar"
nm=${NM:-"$osxcross_target_dir/bin/i386-apple-darwin10-nm"}
header="$output_dir/codex_sl_compat.h"
archive="$output_dir/libcodex_sl_compat.a"

for required in "$sdkroot" "$cc" "$ar" "$nm"; do
    if [[ ! -e "$required" ]]; then
        echo "missing build input: $required" >&2
        exit 1
    fi
done

cp -- "$script_root/compat/codex_sl_compat.h" "$header"
objects=()
for source in getentropy at_family; do
    OSXCROSS_TARGET_DIR="$osxcross_target_dir" \
    SDKROOT="$sdkroot" \
    MACOSX_DEPLOYMENT_TARGET=10.6 \
    "$cc" \
        -I"$output_dir" \
        -include "$header" \
        -c "$script_root/compat/$source.c" \
        -o "$output_dir/$source.o"
    objects+=("$output_dir/$source.o")
done
rm -f -- "$archive"
OSXCROSS_TARGET_DIR="$osxcross_target_dir" \
"$ar" rcs "$archive" "${objects[@]}"

# libstd must find every libc entry point it references here.
defined=$("$nm" -g "$archive" | awk '$2 == "T" { print $3 }')
for symbol in \
    _getentropy \
    _CCRandomGenerateBytes \
    _clock_gettime \
    _clock_getres \
    _strnlen \
    _fclonefileat \
    _openat \
    _unlinkat \
    _renameat \
    _fchmodat; do
    if ! grep -Fx -- "$symbol" <<< "$defined" >/dev/null; then
        echo "toolchain compatibility archive does not define $symbol" >&2
        exit 1
    fi
done

sha256sum "$archive"
echo "$archive"
