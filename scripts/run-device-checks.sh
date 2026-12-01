#!/usr/bin/env bash
# Run the on-device checks for a candidate binary from the Windows build host.
#
# This never authenticates. The owner opens a PuTTY window to the Mac with
# connection sharing enabled and logs in; Plink and PSCP then reuse that
# session, and every call fails instead of prompting when it is gone.
#
#   CODEX_SL_DEVICE=user@host CODEX_SL_DEVICE_HOSTKEY=SHA256:... \
#       run-device-checks.sh CANDIDATE VERSION LOG_DIR [--install ROLLBACK_DIR]
#
# Optional: PUTTY_DIR (default /d/PuTTY), CODEX_SL_PROBES (probe binaries to
# run first, separated by ':').
#
# The candidate is copied to its own directory on the Mac and exercised with
# isolated homes. What each check printed stays on the Mac under that
# directory's logs/, and LOG_DIR/remote-logs.tsv records the digest the Mac
# computed for each of those files: that is the evidence a physical receipt
# cites. Without --install nothing the owner uses is touched. With
# --install, and only after every check passed, the binary that `codex`
# currently resolves to is first copied back to ROLLBACK_DIR and compared by
# digest, and then the command is switched to the candidate.
set -euo pipefail

usage() {
    echo "usage: $0 CANDIDATE VERSION LOG_DIR [--install ROLLBACK_DIR]" >&2
    exit 2
}
[[ $# -eq 3 || ( $# -eq 5 && "$4" == "--install" ) ]] || usage
candidate=$1
version=$2
log_dir=$3
rollback_dir=${5:-}
: "${CODEX_SL_DEVICE:?set CODEX_SL_DEVICE to user@host}"
: "${CODEX_SL_DEVICE_HOSTKEY:?set CODEX_SL_DEVICE_HOSTKEY to the pinned SHA256 fingerprint}"
if [[ ! "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "invalid version: $version" >&2
    exit 2
fi
if [[ ! "$CODEX_SL_DEVICE" =~ ^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+$ ||
      ! "$CODEX_SL_DEVICE_HOSTKEY" =~ ^SHA256:[A-Za-z0-9+/]{43}$ ]]; then
    echo "invalid device address or host key fingerprint" >&2
    exit 2
fi
if [[ ! -f "$candidate" ]]; then
    echo "missing candidate binary: $candidate" >&2
    exit 2
fi

script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
putty_dir=${PUTTY_DIR:-/d/PuTTY}
plink="$putty_dir/plink.exe"
pscp="$putty_dir/pscp.exe"
for tool in "$plink" "$pscp"; do
    if [[ ! -x "$tool" ]]; then
        echo "missing PuTTY tool: $tool" >&2
        exit 2
    fi
done

# PSCP and Plink are Windows programs: hand them Windows paths and keep MSYS
# from rewriting the remote "user@host:path" arguments.
export MSYS_NO_PATHCONV=1
local_path() { cygpath -w -- "$1"; }
remote() {
    "$plink" -batch -share -hostkey "$CODEX_SL_DEVICE_HOSTKEY" "$CODEX_SL_DEVICE" "$@"
}
upload() {
    local destination=$1 source
    shift
    for source in "$@"; do
        "$pscp" -batch -share -q -hostkey "$CODEX_SL_DEVICE_HOSTKEY" \
            "$(local_path "$source")" "$CODEX_SL_DEVICE:$destination/"
    done
}
# The on-device scripts already redact; this is a second net for anything
# that reaches a log on this machine.
redact() {
    sed -E \
        -e 's#https?://[^[:space:]]+#<URL_REDACTED>#g' \
        -e 's#[A-Z0-9]{4}-[A-Z0-9]{4,5}#<CODE_REDACTED>#g' \
        -e 's#sk-[A-Za-z0-9_-]+#<API_KEY_REDACTED>#g'
}

if ! "$plink" -batch -shareexists "$CODEX_SL_DEVICE" >/dev/null 2>&1; then
    cat >&2 <<EOF
no shared PuTTY session to $CODEX_SL_DEVICE.
Open one and log in yourself, then leave the window open:
    $(local_path "$putty_dir/putty.exe") -ssh -share $CODEX_SL_DEVICE
EOF
    exit 3
fi

mkdir -p -- "$log_dir"

# Plink reuses the owner's session, so it does no key exchange of its own and
# -hostkey decides nothing here. The pinned fingerprint is checked two other
# ways: against the key PuTTY has cached for this host, which is what the
# owner's session was verified with, and against the host keys the machine at
# the other end of the session holds.
putty_cache=unchecked
cache_status=0
# A Windows program: it needs a Windows path, like Plink and PSCP.
cached_keys=$(python "$(local_path "$script_root/scripts/putty-cached-hostkey.py")" \
    "${CODEX_SL_DEVICE#*@}" 2>/dev/null) || cache_status=$?
if [[ "$cache_status" -eq 0 ]]; then
    if ! grep -Fq -- " $CODEX_SL_DEVICE_HOSTKEY" <<< "$cached_keys"; then
        echo "refusing to continue: the host key PuTTY cached for this host is not the pinned one" >&2
        exit 1
    fi
    putty_cache=match
elif [[ "$cache_status" -eq 1 ]]; then
    echo "refusing to continue: PuTTY has cached no host key for this host" >&2
    exit 1
fi
device_keys=$(remote 'for key in /etc/ssh_host_*_key.pub /etc/ssh/ssh_host_*_key.pub; do
    [ -f "$key" ] || continue
    awk "\$1 ~ /^(ssh|ecdsa)-/ { print \$2 }" "$key" | fold -w 64 | openssl base64 -d |
        openssl dgst -sha256 -binary | openssl base64
done' | tr -d '\r=' | sed 's/^/SHA256:/')
if ! grep -Fxq -- "$CODEX_SL_DEVICE_HOSTKEY" <<< "$device_keys"; then
    echo "refusing to continue: the machine in this session does not hold the pinned host key" >&2
    exit 1
fi

identity=$(remote 'uname -m; sw_vers -productVersion' | tr -d '\r' | tr '\n' ' ')
echo "device: $identity (host key: pinned fingerprint held by the device; PuTTY cache: $putty_cache)"
if [[ "$identity" != "i386 10.6."* ]]; then
    echo "refusing to continue: this is not the 32-bit Mac OS X 10.6 device" >&2
    exit 1
fi

sha=$(sha256sum -- "$candidate" | awk '{ print $1 }')
remote_dir="codex-candidates/$version-${sha:0:12}"
remote "mkdir -p '$remote_dir' && chmod 700 codex-candidates '$remote_dir'"
upload "$remote_dir" "$candidate" \
    "$script_root/scripts/smoke-test-on-snow-leopard.sh" \
    "$script_root/scripts/test-tui-on-snow-leopard.sh" \
    "$script_root/scripts/test-login-on-snow-leopard.sh" \
    "$script_root/scripts/test-api-reach-on-snow-leopard.sh" \
    "$script_root/scripts/test-completion-on-snow-leopard.sh" \
    "$script_root/scripts/install-on-snow-leopard.sh"
remote_name=$(basename -- "$candidate")
remote_binary="$remote_dir/$remote_name"
remote_sha=$(remote "shasum -a 256 '$remote_binary'" | tr -d '\r' | awk '{ print $1 }')
if [[ "$remote_sha" != "$sha" ]]; then
    echo "candidate digest changed in transit: $remote_sha != $sha" >&2
    exit 1
fi
remote "chmod 700 '$remote_binary'"
echo "candidate: ~/$remote_binary sha256=$sha"

# Which machine this was, for the release records. The session is the
# owner's own login to a host whose key matched the pinned fingerprint.
machine_id=$(remote 'ioreg -rd1 -c IOPlatformExpertDevice' | tr -d '\r' |
    awk -F'"' '/IOPlatformUUID/ { print $4 }')
{
    printf 'machine_id=%s\n' "$machine_id"
    printf 'architecture=%s\n' "$(remote 'uname -m' | tr -d '\r')"
    printf 'os_version=%s\n' "$(remote 'sw_vers -productVersion' | tr -d '\r')"
    printf 'os_build=%s\n' "$(remote 'sw_vers -buildVersion' | tr -d '\r')"
    printf 'hardware_model=%s\n' "$(remote 'sysctl -n hw.model' | tr -d '\r')"
    printf 'candidate_location=%s\n' "$remote_binary"
    printf 'candidate_sha256=%s\n' "$remote_sha"
    printf 'candidate_bytes=%s\n' "$(remote "wc -c < '$remote_binary'" | tr -d '\r ')"
    printf 'host_key=%s\n' "$CODEX_SL_DEVICE_HOSTKEY"
    printf 'host_key_on_device=match\n'
    printf 'host_key_in_putty_cache=%s\n' "$putty_cache"
    printf 'verified_at=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "$log_dir/device.txt"

failures=0
checks=()
remote "mkdir -p '$remote_dir/logs' && chmod 700 '$remote_dir/logs'"
run_check() {
    local name=$1 status=0
    shift
    # The check writes its log on the Mac; what comes back is a copy of it.
    remote "{ $*; } > '$remote_dir/logs/$name.log' 2>&1; status=\$?; cat '$remote_dir/logs/$name.log'; exit \$status" 2>&1 |
        tr -d '\r' | redact > "$log_dir/$name.log" || status=$?
    checks+=("$name")
    if [[ "$status" -eq 0 ]]; then
        echo "PASS  $name"
    else
        echo "FAIL  $name (exit $status); see $log_dir/$name.log"
        tail -n 15 -- "$log_dir/$name.log" | sed 's/^/      /'
        failures=$((failures + 1))
    fi
    printf '%s\t%s\n' "$name" "$status" >> "$log_dir/results.tsv"
}
: > "$log_dir/results.tsv"

IFS=: read -r -a probes <<< "${CODEX_SL_PROBES:-}"
for probe in "${probes[@]}"; do
    [[ -n "$probe" ]] || continue
    probe_name=$(basename -- "$probe")
    upload "$remote_dir" "$probe"
    run_check "probe-$probe_name" "chmod 700 '$remote_dir/$probe_name' && '$remote_dir/$probe_name'"
done
run_check smoke "sh '$remote_dir/smoke-test-on-snow-leopard.sh' '$remote_binary' '$version'"
# The terminal UI itself, in a pseudo-terminal: nothing else starts it.
run_check tui "sh '$remote_dir/test-tui-on-snow-leopard.sh' '$remote_binary'"
# Opens the default browser once on the Mac and contacts the sign-in service;
# it never completes a sign-in.
run_check login "CODEX_SL_LOGIN_BROWSER='${CODEX_SL_LOGIN_BROWSER:-run}' sh '$remote_dir/test-login-on-snow-leopard.sh' '$remote_binary' '$version'"
# One request to the API with a key that is not valid. No other check sends
# one, and only this one shows whether a request leaves the Mac at all: the
# service's refusal is the proof that it did.
run_check reach "sh '$remote_dir/test-api-reach-on-snow-leopard.sh' '$remote_binary' '$version'"
# The earliest releases have no `completion`; the smoke check lists what there is.
if grep -Eq '^subcommands=(.* )?completion( |$)' "$log_dir/smoke.log"; then
    run_check completion "sh '$remote_dir/test-completion-on-snow-leopard.sh' '$remote_binary'"
else
    echo "N/A   completion (this release has no such subcommand)"
    printf 'completion\tnot-in-this-release\n' >> "$log_dir/results.tsv"
fi

# The digest and size of every log as the Mac itself reports them.
{
    printf 'check\tsha256\tbytes\tlocation\n'
    for name in "${checks[@]}"; do
        remote "shasum -a 256 '$remote_dir/logs/$name.log' && wc -c < '$remote_dir/logs/$name.log'" |
            tr -d '\r' | awk -v name="$name" -v location="$remote_dir/logs/$name.log" '
                NR == 1 { digest = $1 }
                NR == 2 { printf "%s\t%s\t%d\t%s\n", name, digest, $1, location }'
    done
} > "$log_dir/remote-logs.tsv"

if [[ "$failures" -ne 0 ]]; then
    echo "$failures device check(s) failed; the installed codex was not changed" >&2
    exit 1
fi
echo "all device checks passed for $version"
[[ -n "$rollback_dir" ]] || exit 0

# Keep the binary that `codex` resolves to today off the Mac before switching.
current=$(remote 'target=$(readlink "$HOME/.local/bin/codex") && printf "%s\n" "$target"' | tr -d '\r')
if [[ -z "$current" || "$current" != /* ]]; then
    echo "~/.local/bin/codex is not a link to an absolute path; not installing" >&2
    exit 1
fi
current_sha=$(remote "shasum -a 256 '$current'" | tr -d '\r' | awk '{ print $1 }')
mkdir -p -- "$rollback_dir"
kept="$rollback_dir/codex-$current_sha"
if [[ ! -f "$kept" ]]; then
    "$pscp" -batch -share -q -hostkey "$CODEX_SL_DEVICE_HOSTKEY" \
        "$CODEX_SL_DEVICE:$current" "$(local_path "$rollback_dir")\\codex-$current_sha.incoming"
    mv -- "$rollback_dir/codex-$current_sha.incoming" "$kept"
fi
kept_sha=$(sha256sum -- "$kept" | awk '{ print $1 }')
if [[ "$kept_sha" != "$current_sha" ]]; then
    echo "rollback copy does not match the installed binary: $kept_sha != $current_sha" >&2
    exit 1
fi
printf '%s  %s\n' "$current_sha" "$current" > "$rollback_dir/codex-$current_sha.source"
echo "rollback copy: $kept (was $current)"

remote "sh '$remote_dir/install-on-snow-leopard.sh' '$remote_binary' '$version' '$sha'" |
    tr -d '\r' | redact | tee "$log_dir/install.log"
# A new login shell must find the candidate, by digest, as `codex`.
remote 'bash -lc '\''path=$(command -v codex) && echo "command=$path" && codex --version && shasum -a 256 "$path"'\''' |
    tr -d '\r' | tee "$log_dir/post-install.log"
if ! grep -q "^$sha " "$log_dir/post-install.log"; then
    echo "a new shell does not resolve codex to the candidate" >&2
    exit 1
fi
echo "installed $version as the default codex; rollback copy kept at $kept"
