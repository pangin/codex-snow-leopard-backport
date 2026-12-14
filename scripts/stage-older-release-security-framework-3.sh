#!/usr/bin/env bash
# Stage an older release whose native-tls uses security-framework 3.x.
#
# Every older release links native-tls through security-framework 2.11.1,
# which stage-older-cross.sh replaces with the kit's SecureTransport source,
# except rust-v0.105.0: it locks native-tls 0.2.18, and that uses
# security-framework 3.7.0 beside 2.11.1. 3.x calls SecureTransport and trust
# functions Mac OS X 10.6 does not have, so the CLI does not link. This script
# stages such a release as the codex-client script or stage-older-release.sh
# does, then stages security-framework 3.7.0 as a second local crate with
# patches/older/security-framework-3.7.0-snow-leopard.patch and adds it to the
# workspace's [patch.crates-io] table under its own key.
#
# It is a script of its own, and not a change to stage-older-cross.sh,
# because every older recipe pins that script: changing it would give every
# older recipe a new digest and send each back to its physical canary.
#
#   CODEX_TAG=rust-vX CODEX_COMMIT=OID stage-older-release-security-framework-3.sh /path/to/codex-checkout
#   CODEX_TAG=rust-vX CODEX_COMMIT=OID stage-older-release-security-framework-3.sh --print-selection /path/to/repository
#
# --print-selection prints what stage-older-release-codex-client.sh prints
# and, for a release whose native-tls uses security-framework 3.x, one line
# more: security-framework-3=VERSION. A 3.x the kit has no patch for is
# refused. Like the other stage scripts it reads only the release's commit.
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
supported=3.7.0
crate_patch="$script_root/patches/older/security-framework-$supported-snow-leopard.patch"
key=security-framework-3

if ! git -C "$codex_root" cat-file -e "$CODEX_COMMIT^{commit}" 2>/dev/null; then
    echo "not a repository that has $CODEX_TAG commit $CODEX_COMMIT: $codex_root" >&2
    exit 2
fi
release_lock=$(git -C "$codex_root" show "$CODEX_COMMIT:codex-rs/Cargo.lock" 2>/dev/null) || {
    echo "$CODEX_TAG has no codex-rs/Cargo.lock" >&2
    exit 1
}

# The security-framework every locked native-tls depends on, one per line.
# A dependency written without a version names the only one locked.
native_tls_security_framework() {
    awk '
        /^\[\[package\]\]$/ { name = ""; deps = 0; next }
        /^name = / { name = $0; gsub(/^name = "|"$/, "", name); next }
        /^version = / && name == "security-framework" {
            v = $0; gsub(/^version = "|"$/, "", v); locked[++n] = v; next
        }
        /^dependencies = \[$/ { deps = (name == "native-tls"); next }
        deps && /^\]$/ { deps = 0; next }
        deps && /^ "security-framework( [^"]*)?",$/ {
            d = $0; gsub(/^ "security-framework ?|",$/, "", d); split(d, parts, " ")
            wanted[++w] = parts[1]
        }
        END {
            for (i = 1; i <= w; i++) {
                if (wanted[i] != "") { print wanted[i] }
                else if (n == 1) { print locked[1] }
                else { print "ambiguous"; }
            }
        }
    ' <<< "$release_lock"
}

version=
while IFS= read -r used; do
    [[ -z "$used" ]] && continue
    if [[ "$used" == ambiguous ]]; then
        echo "unsupported: native-tls of $CODEX_TAG names security-framework without a version, and several are locked" >&2
        exit 1
    fi
    [[ "$used" == 3.* ]] || continue
    if [[ "$used" != "$supported" ]]; then
        echo "unsupported: native-tls of $CODEX_TAG uses security-framework $used; the kit has a Mac OS X 10.6 patch for $supported only" >&2
        exit 1
    fi
    version=$used
done < <(native_tls_security_framework)

if [[ "$mode" == "--print-selection" ]]; then
    selection=$(bash "$script_root/scripts/stage-older-release-codex-client.sh" --print-selection "$codex_root")
    printf '%s\n' "$selection"
    if [[ -n "$version" ]]; then
        if grep -q '^codex-client-source=' <<< "$selection"; then
            echo "unsupported: $CODEX_TAG needs both the codex-client and the security-framework 3 stage scripts" >&2
            exit 1
        fi
        printf '%s=%s\n' "$key" "$version"
    fi
    exit 0
fi

if [[ -z "$version" ]]; then
    echo "$CODEX_TAG does not link security-framework 3 through native-tls: stage it with stage-older-release.sh" >&2
    exit 1
fi
: "${CARGO_HOME:?set the Cargo home that the build will read offline}"

bash "$script_root/scripts/stage-older-release.sh" "$codex_root"

codex_rs="$codex_root/codex-rs"
manifest="$codex_rs/Cargo.toml"
destination="$codex_rs/patches/$key"
package="security-framework-$version"

# The crate as the registry unpacked it, after proving its archive is the one
# the release locked (stage-older-release.sh downloaded it with the rest).
expected=$(awk -v version="$version" '
    /^\[\[package\]\]$/ { n = ""; v = "" }
    /^name = / { n = $0; gsub(/^name = "|"$/, "", n) }
    /^version = / { v = $0; gsub(/^version = "|"$/, "", v) }
    /^checksum = / && n == "security-framework" && v == version {
        c = $0; gsub(/^checksum = "|"$/, "", c); print c
    }
' <<< "$release_lock")
if [[ ! "$expected" =~ ^[0-9a-f]{64}$ ]]; then
    echo "$CODEX_TAG locks no crates.io checksum for $package" >&2
    exit 1
fi
archive=$(find "$CARGO_HOME/registry/cache" -type f -name "$package.crate" -print -quit 2>/dev/null || true)
source=$(find "$CARGO_HOME/registry/src" -mindepth 2 -maxdepth 2 -type d -name "$package" -print -quit 2>/dev/null || true)
if [[ -z "$archive" || -z "$source" ]]; then
    echo "missing downloaded crate $package; fetch the release's dependencies first" >&2
    exit 1
fi
actual=$(sha256sum "$archive" | awk '{ print $1 }')
if [[ "$actual" != "$expected" ]]; then
    echo "$package archive is $actual, but $CODEX_TAG locks $expected" >&2
    exit 1
fi
if [[ -e "$destination" ]]; then
    echo "$destination already exists; refusing to stage over it" >&2
    exit 1
fi
cp -R -- "$source" "$destination"
if ! patch -d "$destination" -p1 --dry-run < "$crate_patch" >/dev/null; then
    echo "$(basename -- "$crate_patch") does not apply to the $package this release locks" >&2
    exit 1
fi
patch -d "$destination" -p1 < "$crate_patch"

# Add the second copy under its own key. The edit is textual, so the rest of
# the manifest stays as staged; then prove it parses to exactly that plus the
# one entry.
python3 - "$manifest" "$key" <<'PY'
import sys
import tomllib
from pathlib import Path

path, key = Path(sys.argv[1]), sys.argv[2]
text = path.read_text(encoding="utf-8")
before = tomllib.loads(text)
table = before.get("patch", {}).get("crates-io", {})
if "security-framework" not in table:
    sys.exit("the staged manifest does not patch security-framework 2.11.1")
if key in table:
    sys.exit(f"the staged manifest already has {key}")
header = "[patch.crates-io]\n"
if text.count(header) != 1:
    sys.exit("the staged manifest has no single [patch.crates-io] header")
entry = f'{key} = {{ path = "patches/{key}", package = "security-framework" }}\n'
after_text = text.replace(header, header + entry)
after = tomllib.loads(after_text)
expected = before
expected["patch"]["crates-io"][key] = {"path": f"patches/{key}", "package": "security-framework"}
if after != expected:
    sys.exit("adding the security-framework 3 entry changed more than that entry")
path.write_text(after_text, encoding="utf-8", newline="\n")
PY
echo "staged security-framework $version for Mac OS X 10.6 in $codex_root"
