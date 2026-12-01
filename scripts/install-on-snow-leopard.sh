#!/bin/sh
# Promote a verified candidate to the default `codex` on the Snow Leopard Mac.
# Run on the Mac after the smoke, login and completion probes have passed for
# the same candidate file. Login state, configuration and history live in
# ~/.codex and are not touched.
#
# The previous default is left in place and reported, so the caller can copy it
# off the Mac before removing it. A second build of a release that is already
# installed goes into v<version>-<first twelve digits of its SHA-256>.
set -eu

if [ "$#" -ne 3 ]; then
    echo "usage: $0 /path/to/candidate expected-version expected-sha256" >&2
    exit 2
fi

candidate=$1
expected_version=$2
expected_sha256=$3
install_root=${CODEX_SL_INSTALL_ROOT:-"$HOME/.local/share/codex-snow-leopard"}
link=${CODEX_SL_LINK:-"$HOME/.local/bin/codex"}
version_dir="$install_root/v$expected_version"
target="$version_dir/codex"

case "$expected_version" in
    ''|*[!0-9A-Za-z.+-]*) echo "invalid version: $expected_version" >&2; exit 2 ;;
esac
case "$expected_sha256" in
    *[!0-9a-f]*) echo "invalid SHA-256" >&2; exit 2 ;;
esac
if [ "${#expected_sha256}" -ne 64 ]; then
    echo "invalid SHA-256" >&2
    exit 2
fi

sha256_of() {
    shasum -a 256 "$1" | awk '{ print $1 }'
}

if [ ! -f "$candidate" ] || [ ! -x "$candidate" ]; then
    echo "candidate is not an executable file: $candidate" >&2
    exit 1
fi
actual_sha256=$(sha256_of "$candidate")
if [ "$actual_sha256" != "$expected_sha256" ]; then
    echo "candidate SHA-256 mismatch: $actual_sha256" >&2
    exit 1
fi
reported=$("$candidate" --version 2>&1) || {
    echo "candidate --version failed: $reported" >&2
    exit 1
}
case " $reported " in
    *" $expected_version "*) ;;
    *) echo "candidate reports an unexpected version: $reported" >&2; exit 1 ;;
esac

previous_target=
if [ -L "$link" ]; then
    previous_target=$(readlink "$link")
elif [ -e "$link" ]; then
    echo "refusing to replace a non-symlink: $link" >&2
    exit 1
fi

mkdir -p "$version_dir" "$(dirname "$link")"
if [ -e "$target" ] && [ "$(sha256_of "$target")" != "$expected_sha256" ]; then
    # The same release, built again. It goes beside the build that is there,
    # which stays where it is for a rollback, in a directory that also names
    # the new file.
    version_dir="$install_root/v$expected_version-$(printf '%s' "$expected_sha256" | cut -c1-12)"
    target="$version_dir/codex"
    mkdir -p "$version_dir"
    if [ -e "$target" ] && [ "$(sha256_of "$target")" != "$expected_sha256" ]; then
        echo "a different binary is already installed at $target" >&2
        exit 1
    fi
fi
if [ ! -e "$target" ]; then
    cp -p "$candidate" "$target.incoming"
    if [ "$(sha256_of "$target.incoming")" != "$expected_sha256" ]; then
        rm -f "$target.incoming"
        echo "copy into the install directory was corrupted" >&2
        exit 1
    fi
    mv "$target.incoming" "$target"
fi
chmod 755 "$target"

# Replace the link through a rename so `codex` never resolves to nothing.
ln -s "$target" "$link.new.$$"
mv -f "$link.new.$$" "$link"

echo "installed_path=$target"
echo "installed_sha256=$(sha256_of "$target")"
echo "link=$link -> $(readlink "$link")"
echo "previous_target=${previous_target:-none}"
"$link" --version
echo "install-on-snow-leopard: PASS"
