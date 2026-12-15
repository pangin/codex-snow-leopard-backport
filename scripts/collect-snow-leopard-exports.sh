#!/usr/bin/env bash
# Record what the libraries of Mac OS X 10.6.8 export, from the real Mac,
# for check-snow-leopard-macho.py. Run it from the Windows build host, through
# the owner's open, shared PuTTY session (it never logs in by itself), with
# the codex binaries whose libraries should be covered:
#
#   CODEX_SL_DEVICE=user@host CODEX_SL_DEVICE_HOSTKEY=SHA256:... \
#       collect-snow-leopard-exports.sh BINARY...
#
# Writes scripts/automation/snow-leopard-exports.json.gz. Optional: PUTTY_DIR
# (default /d/PuTTY), PYTHON (default python3).
set -euo pipefail
[[ $# -ge 1 ]] || { echo "usage: $0 BINARY..." >&2; exit 2; }
: "${CODEX_SL_DEVICE:?set CODEX_SL_DEVICE to user@host}"
: "${CODEX_SL_DEVICE_HOSTKEY:?set CODEX_SL_DEVICE_HOSTKEY to the pinned SHA256 fingerprint}"
here=$(cd "$(dirname "$0")" && pwd)
putty_dir=${PUTTY_DIR:-/d/PuTTY}
python=${PYTHON:-python3}
output="$here/automation/snow-leopard-exports.json.gz"

if ! "$putty_dir/plink.exe" -batch -shareexists "$CODEX_SL_DEVICE" >/dev/null 2>&1; then
    echo "no shared PuTTY session to $CODEX_SL_DEVICE is open; open one and log in first" >&2
    exit 3
fi
remote() {
    "$putty_dir/plink.exe" -batch -share -hostkey "$CODEX_SL_DEVICE_HOSTKEY" "$CODEX_SL_DEVICE" "$@"
}

mapfile -t libraries < <(
    for binary in "$@"; do
        "$python" "$here/automation/check-snow-leopard-macho.py" --list-libraries "$binary"
    done | tr -d '\r' | sort -u
)
[[ ${#libraries[@]} -gt 0 ]] || { echo "the binaries link no libraries" >&2; exit 1; }
for library in "${libraries[@]}"; do
    [[ "$library" =~ ^/[A-Za-z0-9._/+-]+$ ]] || { echo "unexpected library path: $library" >&2; exit 1; }
done

workdir=$(remote 'mkdir -p "$HOME/.codex-sl-exports" && cd "$HOME/.codex-sl-exports" && pwd')
"$putty_dir/pscp.exe" -batch -share -q -hostkey "$CODEX_SL_DEVICE_HOSTKEY" \
    "$(cygpath -w "$here/collect-snow-leopard-exports.py" 2>/dev/null || echo "$here/collect-snow-leopard-exports.py")" \
    "$CODEX_SL_DEVICE:$workdir/collect.py"
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
remote "/usr/bin/python '$workdir/collect.py' ${libraries[*]}; status=\$?; rm -rf '$workdir'; exit \$status" > "$tmp"
"$python" - "$tmp" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
assert data["schema_version"] == 1 and data["libraries"], "empty export list"
print(f"{len(data['libraries'])} libraries, "
      f"{sum(len(v['symbols']) for v in data['libraries'].values())} symbols "
      f"from Mac OS X {data['source']['os_version']} ({data['source']['os_build']})")
PY
gzip -9 -n -c "$tmp" > "$output"
echo "wrote $output"
