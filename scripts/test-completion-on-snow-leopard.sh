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
# Printing the script takes a few seconds on this machine. A process that is
# still there after this long is not slow: it cannot exit.
limit=${CODEX_SL_COMPLETION_LIMIT:-120}
probe_pid=

cleanup() {
    if [ -n "$probe_pid" ]; then
        kill -KILL "$probe_pid" >/dev/null 2>&1 || true
    fi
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

# env execs Codex in place, so $! is Codex itself and not a shell around it.
env -i \
    PATH="${PATH:-/usr/bin:/bin}" \
    HOME="$probe_home" \
    TMPDIR="$probe_home" \
    LANG=C \
    LC_ALL=C \
    "$binary" completion bash >"$completion_output" 2>"$probe_home/stderr.log" &
probe_pid=$!
waited=0
while kill -0 "$probe_pid" >/dev/null 2>&1; do
    if [ "$waited" -ge "$limit" ]; then
        written=$(wc -c <"$completion_output" | tr -d ' ')
        kill -TERM "$probe_pid" >/dev/null 2>&1 || true
        sleep 1
        kill -KILL "$probe_pid" >/dev/null 2>&1 || true
        wait "$probe_pid" >/dev/null 2>&1 || true
        probe_pid=
        echo "completion bash did not exit within $limit seconds; it had written $written bytes" >&2
        echo "classification: the process does not terminate (with complete output: a runtime that cannot shut down)" >&2
        sed -n '1,80p' "$probe_home/stderr.log" >&2 || true
        exit 1
    fi
    sleep 1
    waited=$((waited + 1))
done
if wait "$probe_pid"; then
    probe_pid=
else
    status=$?
    probe_pid=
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
echo "completion_seconds=$waited"
echo "completion_bytes=$completion_bytes"
echo "completion_marker=present"
echo "functional-probe:PASS"
