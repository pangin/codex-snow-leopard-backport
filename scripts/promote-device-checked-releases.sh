#!/usr/bin/env bash
# Second stage of publishing: run the device checks on the real Mac for every
# prerelease the release monitor published automatically, and make each one
# that passes them a release. Run it on the Windows build host, as often as
# you like: it does nothing while no prerelease waits, while no shared PuTTY
# session to the Mac is open (it never logs in by itself), or while the Mac
# is busy.
#
#   GH_REPO=owner/name CODEX_SL_CHECK_ON_MAC=/path/to/check-on-mac.sh \
#   CODEX_SL_PROMOTE_DIR=/path/to/workdir CODEX_SL_DEVICE=user@host \
#   CODEX_SL_DEVICE_HOSTKEY=SHA256:... \
#       promote-device-checked-releases.sh [--install-newest]
#
# check-on-mac.sh is the build host's wrapper around run-device-checks.sh
# (VERSION BINARY [--install]); it prints "logs: DIR" first and leaves
# DIR/results.tsv. With --install-newest a release that becomes the newest is
# checked with --install, so it also becomes the Mac's codex (with the old
# binary kept for rollback) when, and only when, every check passes.
#
# A prerelease that fails the device checks three times is marked as failed
# in its notes and stays a prerelease. Exit status: 0 when nothing failed.
set -uo pipefail
: "${GH_REPO:?set GH_REPO to owner/name}"
: "${CODEX_SL_CHECK_ON_MAC:?set CODEX_SL_CHECK_ON_MAC to the build host check-on-mac.sh}"
: "${CODEX_SL_PROMOTE_DIR:?set CODEX_SL_PROMOTE_DIR to a work directory}"
: "${CODEX_SL_DEVICE:?set CODEX_SL_DEVICE to user@host}"
: "${CODEX_SL_DEVICE_HOSTKEY:?set CODEX_SL_DEVICE_HOSTKEY to the pinned SHA256 fingerprint}"
install_newest=no
[[ $# -eq 0 || ( $# -eq 1 && "$1" == "--install-newest" ) ]] || {
    echo "usage: $0 [--install-newest]" >&2; exit 2; }
[[ $# -eq 1 ]] && install_newest=yes
putty_dir=${PUTTY_DIR:-/d/PuTTY}
python=${PYTHON:-python3}
max_attempts=${CODEX_SL_PROMOTE_ATTEMPTS:-3}
busy_mib=${CODEX_SL_BUSY_MIB:-700}
here=$(cd "$(dirname "$0")" && pwd)
work=$CODEX_SL_PROMOTE_DIR
stamp() { date '+%m-%d %H:%M:%S'; }

mkdir -p "$work"
if ! mkdir "$work/.lock" 2>/dev/null; then
    echo "$(stamp) another promotion run holds $work/.lock; leaving it"
    exit 0
fi
trap 'rmdir "$work/.lock"' EXIT

mapfile -t pending < <(
    gh api --paginate "repos/$GH_REPO/releases?per_page=100" --jq \
        '.[] | select(.prerelease and (.body // "" | contains("<!-- snow-leopard-device-check: pending -->"))) | .tag_name' |
        tr -d '\r' | grep -E '^rust-v[0-9]+\.[0-9]+\.[0-9]+$' | sed 's/^rust-v//' | sort -V | sed 's/^/rust-v/'
)
if [[ ${#pending[@]} -eq 0 ]]; then
    exit 0
fi
echo "$(stamp) awaiting the device checks: ${pending[*]}"
if ! "$putty_dir/plink.exe" -batch -shareexists "$CODEX_SL_DEVICE" >/dev/null 2>&1; then
    echo "$(stamp) no shared PuTTY session to $CODEX_SL_DEVICE is open; trying again next time"
    exit 0
fi
busy=$(MSYS_NO_PATHCONV=1 "$putty_dir/plink.exe" -batch -share -hostkey "$CODEX_SL_DEVICE_HOSTKEY" \
    "$CODEX_SL_DEVICE" "ps -A -c -o rss= -o comm= | sort -rn | head -n 1 | awk '{ printf \"%d %s\", \$1 / 1024, \$2 }'" \
    2>/dev/null | tr -d '\r')
if [[ ! "$busy" =~ ^([0-9]+)\ (.+)$ ]] || (( BASH_REMATCH[1] >= busy_mib )); then
    echo "$(stamp) the Mac is busy (largest process: ${busy:-unknown}); trying again next time"
    exit 0
fi

newest_released() {
    gh api --paginate "repos/$GH_REPO/releases?per_page=100" --jq \
        '.[] | select(.prerelease | not) | select(.draft | not) | .tag_name' |
        tr -d '\r' | grep -E '^rust-v[0-9]+\.[0-9]+\.[0-9]+$' | sed 's/^rust-v//' | sort -V | tail -n 1
}
attempts_file="$work/attempts.tsv"
touch "$attempts_file"
failed=0
for ref in "${pending[@]}"; do
    version=${ref#rust-v}
    dir="$work/$ref"
    rm -rf "${dir:?}"; mkdir -p "$dir"
    if ! gh release download "$ref" -R "$GH_REPO" -D "$dir" >/dev/null; then
        echo "$(stamp) $ref: could not download its files"; failed=1; continue
    fi
    archive="codex-$version-i386-apple-darwin.tar.gz"
    if ! (cd "$dir" && grep -F "  $archive" SHA256SUMS | sha256sum -c --quiet -); then
        echo "$(stamp) $ref: the archive does not match SHA256SUMS"; failed=1; continue
    fi
    tar -xzf "$dir/$archive" -C "$dir" codex
    want=$(awk '$2 == "codex" { print $1 }' "$dir/SHA256SUMS")
    have=$(sha256sum "$dir/codex" | cut -c1-64)
    if [[ -z "$want" || "$want" != "$have" ]]; then
        echo "$(stamp) $ref: the codex in the archive does not match SHA256SUMS"; failed=1; continue
    fi

    newest=$(newest_released)
    is_newest=no
    if [[ -z "$newest" || "$(printf '%s\n%s\n' "$newest" "$version" | sort -V | tail -n 1)" == "$version" ]]; then
        is_newest=yes
    fi
    args=("$version" "$(cygpath -u "$dir/codex" 2>/dev/null || echo "$dir/codex")")
    [[ "$is_newest" == yes && "$install_newest" == yes ]] && args+=(--install)
    echo "$(stamp) $ref: device checks of codex $have${args[2]:+, installing it if every check passes}"
    bash "$CODEX_SL_CHECK_ON_MAC" "${args[@]}" > "$dir/device.txt" 2>&1
    status=$?
    logs=$(sed -n 's/^logs: //p' "$dir/device.txt" | head -n 1 | tr -d '\r')
    results="$logs/results.tsv"
    passed=no
    if [[ $status -eq 0 && -s "$results" ]] &&
       awk -F'\t' 'NF && $2 != "0" && $2 != "not-in-this-release" { bad = 1 } END { exit bad }' "$results"; then
        passed=yes
    fi

    if [[ "$passed" == yes ]]; then
        gh release view "$ref" -R "$GH_REPO" --json body --jq .body > "$dir/body.md"
        "$python" "$here/automation/device-check-notes.py" passed "$dir/body.md" "$results" \
            --older "$([[ $is_newest == yes ]] && echo no || echo yes)" --repo "$GH_REPO" > "$dir/NOTES.md"
        if gh release edit "$ref" -R "$GH_REPO" --prerelease=false \
                --latest="$([[ $is_newest == yes ]] && echo true || echo false)" \
                --notes-file "$dir/NOTES.md" >/dev/null; then
            echo "$(stamp) $ref: passed every device check; now a release$([[ $is_newest == yes ]] && echo ' (Latest)')"
            sed -i "/^$ref\t/d" "$attempts_file"
            rm -f "$dir/codex" "$dir/$archive"
        else
            echo "$(stamp) $ref: passed, but the release could not be updated"; failed=1
        fi
        continue
    fi

    count=$(( $(awk -F'\t' -v r="$ref" '$1 == r { print $2 }' "$attempts_file") + 1 ))
    sed -i "/^$ref\t/d" "$attempts_file"
    printf '%s\t%s\n' "$ref" "$count" >> "$attempts_file"
    echo "$(stamp) $ref: device checks failed (exit $status, attempt $count of $max_attempts; log $dir/device.txt)"
    failed=1
    if (( count >= max_attempts )); then
        gh release view "$ref" -R "$GH_REPO" --json body --jq .body > "$dir/body.md"
        "$python" "$here/automation/device-check-notes.py" failed "$dir/body.md" "${results:-/dev/null}" \
            --repo "$GH_REPO" > "$dir/NOTES.md" &&
            gh release edit "$ref" -R "$GH_REPO" --notes-file "$dir/NOTES.md" >/dev/null &&
            echo "$(stamp) $ref: marked as failing the device checks; it stays a prerelease"
    fi
done
exit $failed
