#!/bin/sh
set -eu

if [ "$#" -lt 2 ] || [ "$#" -gt 3 ]; then
    echo "usage: $0 /path/to/codex expected-version [/path/to/codex-code-mode-host]" >&2
    exit 2
fi

binary=$1
expected_version=$2
code_mode_host=${3:-}
umask 077
smoke_home=$(mktemp -d "${TMPDIR:-/tmp}/codex-sl-smoke.XXXXXX")
trap 'rmdir "$smoke_home" >/dev/null 2>&1 || true' 0 1 2 15

if [ ! -x "$binary" ]; then
    echo "not executable: $binary" >&2
    exit 1
fi
if [ -n "$code_mode_host" ] && [ ! -x "$code_mode_host" ]; then
    echo "code-mode host is not executable: $code_mode_host" >&2
    exit 1
fi

report_failure() {
    operation=$1
    status=$2
    output=$3

    echo "$operation failed with exit status $status" >&2
    [ -z "$output" ] || printf '%s\n' "$output" >&2
    case "$status" in
        126) echo "classification: executable format, permission, or loader failure" >&2 ;;
        132) echo "classification: illegal CPU instruction (SIGILL)" >&2 ;;
    esac
    case "$output" in
        *dyld:*|*"Library not loaded"*|*"Symbol not found"*)
            echo "classification: dynamic loader failure" >&2
            ;;
    esac
    exit 1
}

run_clean() {
    env -i \
        PATH="${PATH:-/usr/bin:/bin}" \
        HOME="$smoke_home" \
        TMPDIR="${TMPDIR:-/tmp}" \
        LANG=C \
        LC_ALL=C \
        "$@"
}

echo "os_version=$(sw_vers -productVersion 2>/dev/null || echo unknown)"
echo "os_build=$(sw_vers -buildVersion 2>/dev/null || echo unknown)"
echo "machine=$(uname -m 2>/dev/null || echo unknown)"
file "$binary" 2>/dev/null || true
otool -L "$binary" 2>/dev/null || true
if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$binary"
elif command -v openssl >/dev/null 2>&1; then
    openssl dgst -sha256 "$binary"
fi

if actual_version=$(run_clean "$binary" --version 2>&1); then
    :
else
    status=$?
    report_failure "--version" "$status" "$actual_version"
fi

if ! printf '%s\n' "$actual_version" | awk -v expected="$expected_version" '
    { for (i = 1; i <= NF; i++) if ($i == expected) found = 1 }
    END { exit(found ? 0 : 1) }
'; then
    echo "unexpected version: $actual_version (expected token: $expected_version)" >&2
    exit 1
fi

if help_output=$(run_clean "$binary" --help 2>&1); then
    :
else
    status=$?
    report_failure "--help" "$status" "$help_output"
fi
if [ -z "$help_output" ]; then
    echo "empty --help output" >&2
    exit 1
fi

if [ -n "$code_mode_host" ]; then
    file "$code_mode_host" 2>/dev/null || true
    if host_help=$(run_clean "$code_mode_host" --help 2>&1); then
        :
    else
        status=$?
        report_failure "codex-code-mode-host --help" "$status" "$host_help"
    fi
    if [ -z "$host_help" ]; then
        echo "empty codex-code-mode-host --help output" >&2
        exit 1
    fi
    echo "code_mode_host_help_bytes=$(printf '%s' "$host_help" | wc -c | tr -d ' ')"
fi
if ! printf '%s\n' "$help_output" | grep -Eiq 'usage|codex'; then
    echo "--help output lacks an expected usage marker" >&2
    printf '%s\n' "$help_output" >&2
    exit 1
fi

echo "$actual_version"
echo "help_bytes=$(printf '%s' "$help_output" | wc -c | tr -d ' ')"
# The subcommands this release has, for the checks that depend on one.
echo "subcommands=$(printf '%s\n' "$help_output" | awk '
    /^Commands:/ { inside = 1; next }
    inside && /^[^ ]/ { inside = 0 }
    inside && /^  [a-z]/ { printf "%s%s", separator, $1; separator = " " }')"
echo "smoke-test-on-snow-leopard: PASS"
