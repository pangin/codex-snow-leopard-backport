#!/usr/bin/env bash
# Build the C probes that run on the Mac, for i686-apple-darwin:
#
#   compat-runtime-probe  calls the entry points of compat/ (tests/compat-runtime-probe.c)
#   kqueue-wake-probe     measures which ways of waking a kqueue poller lose
#                         wakes on that kernel (tests/kqueue-wake-probe.c)
#
# The compat probe is linked the way the CLI is: against the compatibility
# archive, and against Foundation, because objc_autoreleasePoolPush is built
# on NSAutoreleasePool and returns NULL in a process that has not loaded that
# class. (A probe linked without Foundation fails there on the Mac, whatever
# the shim does.)
#
# run-device-checks.sh runs every file named in CODEX_SL_PROBES first.
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: $0 /path/to/output-directory" >&2
    exit 2
fi

script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
mkdir -p -- "$1"
output=$(cd -- "$1" && pwd -P)
osxcross_target_dir=${OSXCROSS_TARGET_DIR:-/mnt/d/codex-snowleopard-build/osxcross-target}
cross_tools_dir=${SNOW_LEOPARD_TOOLS_DIR:-/mnt/d/codex-snowleopard-build/wsl-tools/bin}
cc="$cross_tools_dir/i686-apple-darwin-clang"
ar="$cross_tools_dir/i686-apple-darwin-ar"
export OSXCROSS_TARGET_DIR="$osxcross_target_dir"
export SDKROOT="$osxcross_target_dir/SDK/MacOSX10.6.sdk"
export MACOSX_DEPLOYMENT_TARGET=10.6
for required in "$cc" "$ar" "$SDKROOT"; do
    if [[ ! -e "$required" ]]; then
        echo "missing build input: $required" >&2
        exit 1
    fi
done

work=$(mktemp -d "${TMPDIR:-/tmp}/codex-sl-device-probes.XXXXXX")
trap 'rm -rf -- "$work"' EXIT
cp -- "$script_root/compat/codex_sl_compat.h" "$work/codex_sl_compat.h"
objects=()
for source in getentropy at_family acl_permset_mask sec_trust_ocsp; do
    "$cc" -I"$work" -include "$work/codex_sl_compat.h" \
        -c "$script_root/compat/$source.c" -o "$work/$source.o"
    objects+=("$work/$source.o")
done
"$ar" rcs "$work/libcodex_sl_compat.a" "${objects[@]}"
"$cc" -Wall -I"$work" -include "$work/codex_sl_compat.h" \
    "$script_root/tests/compat-runtime-probe.c" "$work/libcodex_sl_compat.a" \
    -lobjc -framework Foundation -Wl,-dead_strip -o "$output/compat-runtime-probe"
"$cc" -Wall -O1 "$script_root/tests/kqueue-wake-probe.c" -o "$output/kqueue-wake-probe"
echo "built $output/compat-runtime-probe and $output/kqueue-wake-probe"
