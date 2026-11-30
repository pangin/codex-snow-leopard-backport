#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: $0 /path/to/codex" >&2
    exit 2
fi

binary=$(cd -- "$(dirname -- "$1")" && pwd -P)/$(basename -- "$1")
osxcross_target_dir=${OSXCROSS_TARGET_DIR:-/mnt/d/codex-snowleopard-build/osxcross-target}
sdkroot=${SDKROOT:-"$osxcross_target_dir/SDK/MacOSX10.6.sdk"}
otool=${OTOOL:-"$osxcross_target_dir/bin/i386-apple-darwin10-otool"}
nm=${NM:-"$osxcross_target_dir/bin/i386-apple-darwin10-nm"}

for required in "$binary" "$otool" "$nm"; do
    if [[ ! -e "$required" ]]; then
        echo "missing verification input: $required" >&2
        exit 1
    fi
done

architecture=$(file -b "$binary")
if [[ "$architecture" != *"Mach-O i386 executable"* ]]; then
    echo "not an i386 Mach-O executable: $architecture" >&2
    exit 1
fi

load_commands=$($otool -l "$binary")
minimum_version=$(printf '%s\n' "$load_commands" |
    awk '
        $1 == "cmd" && $2 == "LC_VERSION_MIN_MACOSX" { in_min = 1; next }
        in_min && $1 == "version" { print $2; exit }
    ')
if [[ "$minimum_version" != "10.6" && "$minimum_version" != "10.6.0" ]]; then
    echo "unexpected minimum macOS version: ${minimum_version:-missing}" >&2
    exit 1
fi

load_command_names=$(printf '%s\n' "$load_commands" |
    awk '$1 == "cmd" { print $2 }')
for forbidden_command in \
    LC_MAIN \
    LC_BUILD_VERSION \
    LC_DYLD_CHAINED_FIXUPS \
    LC_DYLD_EXPORTS_TRIE; do
    if printf '%s\n' "$load_command_names" |
       grep -Fx -- "$forbidden_command" >/dev/null; then
        echo "unsupported Snow Leopard load command: $forbidden_command" >&2
        exit 1
    fi
done
if ! printf '%s\n' "$load_command_names" | grep -Fx -- LC_UNIXTHREAD >/dev/null; then
    echo "missing legacy LC_UNIXTHREAD entry point" >&2
    exit 1
fi
tls_sections=$(printf '%s\n' "$load_commands" |
    awk '$1 == "sectname" && $2 ~ /^__thread_/ { print $2 }')
if [[ -n "$tls_sections" ]]; then
    echo "native TLS section is unsupported on this Snow Leopard target" >&2
    printf '%s\n' "$tls_sections" >&2
    exit 1
fi

undefined_symbols=$($nm -u "$binary" | awk 'NF { print $NF }')
for forbidden in \
    _getentropy \
    _CCRandomGenerateBytes \
    _clock_gettime \
    _clock_getres \
    _strnlen \
    _fclonefileat \
    _openat \
    _fstatat \
    _SSLCreateContext \
    _SSLSetProtocolVersionMin \
    _SSLSetProtocolVersionMax \
    _SecItemImport \
    '_fstatat$INODE64' \
    _mkdirat \
    _objc_autoreleasePoolPop \
    _objc_autoreleasePoolPush \
    _objc_release \
    _objc_retain \
    _objc_retainAutoreleasedReturnValue \
    _posix_spawn_file_actions_addchdir_np \
    _proc_listchildpids \
    _proc_listpgrppids \
    _proc_pid_rusage \
    _kCFProxyAutoConfigurationJavaScriptKey \
    _kCFProxyTypeAutoConfigurationJavaScript \
    _unlinkat \
    _renameat \
    _fchmodat \
    _acl_get_permset_mask_np \
    _readlinkat \
    _linkat \
    _symlinkat \
    _fdopendir \
    _renamex_np \
    _clonefileat \
    _getattrlistbulk \
    _arc4random_buf \
    _os_unfair_lock_lock \
    _os_unfair_lock_unlock; do
    if printf '%s\n' "$undefined_symbols" | grep -Fx -- "$forbidden" >/dev/null; then
        echo "unresolved Snow Leopard-incompatible symbol: $forbidden" >&2
        exit 1
    fi
done

if printf '%s\n' "$undefined_symbols" |
   grep -E '^_(aws_lc_|ring_core_)' >/dev/null; then
    echo "unresolved i686 crypto implementation symbol" >&2
    printf '%s\n' "$undefined_symbols" |
        grep -E '^_(aws_lc_|ring_core_)' >&2
    exit 1
fi
if printf '%s\n' "$undefined_symbols" |
   grep -Ei '^_(OPENSSL_ia32cap|aes_|bn_|gcm_|sha[0-9_]|vpaes|chacha)' >/dev/null; then
    echo "unresolved unprefixed i686 crypto implementation symbol" >&2
    printf '%s\n' "$undefined_symbols" |
        grep -Ei '^_(OPENSSL_ia32cap|aes_|bn_|gcm_|sha[0-9_]|vpaes|chacha)' >&2
    exit 1
fi

dependencies=$($otool -L "$binary" | sed '1d' | awk 'NF { print $1 }')
while IFS= read -r dependency; do
    [[ -z "$dependency" ]] && continue
    case "$dependency" in
        @*)
            echo "relative dynamic dependency is unsupported: $dependency" >&2
            exit 1
            ;;
        /System/*|/usr/lib/*)
            if [[ ! -e "$sdkroot$dependency" ]]; then
                echo "dependency is absent from the Mac OS X 10.6 SDK: $dependency" >&2
                exit 1
            fi
            ;;
        /*)
            echo "non-system absolute dynamic dependency: $dependency" >&2
            exit 1
            ;;
        *)
            echo "unrecognized dynamic dependency: $dependency" >&2
            exit 1
            ;;
    esac
done <<<"$dependencies"

echo "architecture=$architecture"
echo "minimum_macos=$minimum_version"
printf '%s\n' "$dependencies"
if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$binary"
else
    shasum -a 256 "$binary"
fi
echo "verify-snow-leopard-binary: PASS"
