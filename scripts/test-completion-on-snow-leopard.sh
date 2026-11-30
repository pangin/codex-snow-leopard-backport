#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    echo "usage: $0 /path/to/codex" >&2
    exit 2
fi

binary=$1
umask 077
probe_parent=${TMPDIR:-/tmp}
probe_home=$(mktemp -d "$probe_parent/codex-sl-completion.XXXXXX")
completion_output="$probe_home/completion.bash"

cleanup() {
    case "$probe_home" in
        "$probe_parent"/codex-sl-completion.*)
            rm -rf "$probe_home"
            ;;
        *)
            echo "refusing to remove unexpected probe path: $probe_home" >&2
            ;;
    esac
}
trap cleanup 0 1 2 15

if [ ! -x "$binary" ]; then
    echo "not executable: $binary" >&2
    exit 1
fi

os_version=$(sw_vers -productVersion 2>/dev/null || echo unknown)
machine=$(uname -m 2>/dev/null || echo unknown)
if [ "$os_version" != "10.6.8" ] || [ "$machine" != "i386" ]; then
    echo "functional probe requires physical Mac OS X 10.6.8 i386" >&2
    echo "observed os_version=$os_version machine=$machine" >&2
    exit 1
fi

if env -i \
    PATH="${PATH:-/usr/bin:/bin}" \
    HOME="$probe_home" \
    TMPDIR="$probe_home" \
    LANG=C \
    LC_ALL=C \
    "$binary" completion bash >"$completion_output" 2>"$probe_home/stderr.log"; then
    :
else
    status=$?
    echo "completion bash failed with exit status $status" >&2
    sed -n '1,80p' "$probe_home/stderr.log" >&2 || true
    exit 1
fi

completion_bytes=$(wc -c <"$completion_output" | tr -d ' ')
if [ "$completion_bytes" -le 0 ]; then
    echo "completion bash produced empty output" >&2
    exit 1
fi
if ! grep -Eiq 'codex' "$completion_output"; then
    echo "completion output lacks a Codex marker" >&2
    exit 1
fi

echo "completion_shell=bash"
echo "completion_bytes=$completion_bytes"
echo "completion_marker=present"
echo "functional-probe:PASS"
