#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    echo "usage: $0 /path/to/codex expected-version" >&2
    exit 2
fi

binary=$1
expected_version=$2
tmp_base=${TMPDIR:-/tmp}
umask 077
suite_root=$(mktemp -d "$tmp_base/codex-sl-login.XXXXXX") || exit 70
active_pid=

stop_active() {
    if [ -z "$active_pid" ]; then
        return
    fi

    stopped_pid=$active_pid
    if kill -0 "$stopped_pid" >/dev/null 2>&1; then
        kill -TERM "$stopped_pid" >/dev/null 2>&1 || true
        stop_wait=0
        while [ "$stop_wait" -lt 5 ] && kill -0 "$stopped_pid" >/dev/null 2>&1; do
            sleep 1
            stop_wait=$((stop_wait + 1))
        done
        if kill -0 "$stopped_pid" >/dev/null 2>&1; then
            kill -KILL "$stopped_pid" >/dev/null 2>&1 || true
        fi
    fi
    wait "$stopped_pid" >/dev/null 2>&1 || true
    active_pid=
}

cleanup() {
    stop_active
    case "$suite_root" in
        "$tmp_base"/codex-sl-login.*) rm -rf -- "$suite_root" ;;
        *) echo "refusing to remove unexpected test path: $suite_root" >&2 ;;
    esac
}
trap cleanup 0 1 2 15

if [ ! -x "$binary" ]; then
    echo "not executable: $binary" >&2
    exit 1
fi

redact() {
    sed -E \
        -e 's#https?://[^[:space:]]+#<URL_REDACTED>#g' \
        -e 's#[A-Z0-9]{4}-[A-Z0-9]{4}#<CODE_REDACTED>#g' \
        -e 's#sk-[A-Za-z0-9_-]+#<API_KEY_REDACTED>#g'
}

fail_with_output() {
    message=$1
    output_file=$2
    echo "$message" >&2
    if [ -s "$output_file" ]; then
        redact <"$output_file" | head -80 >&2
    fi
    exit 1
}

assert_no_runtime_faults() {
    output_file=$1
    if grep -Eiq \
        '__NSAutoreleaseNoPool|unrecognized selector|Terminating app|uncaught exception|dyld:|Library not loaded|Symbol not found|Illegal instruction|Bus error|Segmentation fault' \
        "$output_file"; then
        fail_with_output "legacy macOS runtime fault detected" "$output_file"
    fi
}

make_home() {
    name=$1
    test_home="$suite_root/$name"
    mkdir -m 700 "$test_home"
    # Codex validates CODEX_HOME before it starts; provision each isolated
    # profile explicitly so the suite never falls through to the real home.
    mkdir -m 700 "$test_home/.codex"
    printf '%s\n' "$test_home"
}

run_isolated() {
    test_home=$1
    shift
    env -i \
        PATH=/usr/bin:/bin:/usr/sbin:/sbin \
        HOME="$test_home" \
        CODEX_HOME="$test_home/.codex" \
        TMPDIR="$tmp_base" \
        LANG=C \
        LC_ALL=C \
        "$@"
}

# Start env itself in the background from the current shell. env then execs
# Codex in place, so $! remains the real Codex PID rather than a backgrounded
# shell-function subshell that could leave Codex orphaned.
start_isolated() {
    isolated_home=$1
    isolated_output=$2
    shift 2
    env -i \
        PATH=/usr/bin:/bin:/usr/sbin:/sbin \
        HOME="$isolated_home" \
        CODEX_HOME="$isolated_home/.codex" \
        TMPDIR="$tmp_base" \
        LANG=C \
        LC_ALL=C \
        "$@" >"$isolated_output" 2>&1 &
    active_pid=$!
}

version_home=$(make_home version)
version_out="$suite_root/version.out"
if ! run_isolated "$version_home" "$binary" --version >"$version_out" 2>&1; then
    fail_with_output "codex --version failed" "$version_out"
fi
assert_no_runtime_faults "$version_out"
if ! grep -Eq "(^|[[:space:]])$expected_version([[:space:]]|$)" "$version_out"; then
    fail_with_output "unexpected Codex version" "$version_out"
fi

status_home=$(make_home status)
status_out="$suite_root/status.out"
set +e
run_isolated "$status_home" "$binary" login status >"$status_out" 2>&1
status_rc=$?
set -e
assert_no_runtime_faults "$status_out"
if [ "$status_rc" -ne 1 ] || ! grep -Fq 'Not logged in' "$status_out"; then
    fail_with_output "clean login status did not report the expected unauthenticated state" "$status_out"
fi

# Exercise credential persistence without touching the user's real profile or Keychain.
# The value is deliberately invalid and exists only inside this private temporary directory.
api_home=$(make_home api-key)
api_out="$suite_root/api-key.out"
dummy_key='sk-codex-snow-leopard-login-test-not-valid'
if ! printf '%s\n' "$dummy_key" | run_isolated "$api_home" "$binary" login \
    -c 'cli_auth_credentials_store="file"' --with-api-key >"$api_out" 2>&1; then
    fail_with_output "isolated API-key login failed" "$api_out"
fi
assert_no_runtime_faults "$api_out"
if grep -Fq "$dummy_key" "$api_out"; then
    fail_with_output "API key was echoed to login output" "$api_out"
fi
auth_file="$api_home/.codex/auth.json"
if [ ! -f "$auth_file" ]; then
    fail_with_output "file credential store did not create auth.json" "$api_out"
fi
auth_mode=$(stat -f '%Lp' "$auth_file" 2>/dev/null || echo unknown)
case "$auth_mode" in
    600|400) ;;
    *) echo "unsafe auth.json permissions: $auth_mode" >&2; exit 1 ;;
esac
api_status_out="$suite_root/api-status.out"
if ! run_isolated "$api_home" "$binary" login status >"$api_status_out" 2>&1; then
    fail_with_output "stored API-key login was not readable by a fresh process" "$api_status_out"
fi
assert_no_runtime_faults "$api_status_out"

# Browser OAuth should remain alive waiting for localhost:1455/1457 instead of
# crashing in an unavailable NSWorkspace selector. This opens the default browser once.
browser_home=$(make_home browser)
browser_out="$suite_root/browser.out"
start_isolated "$browser_home" "$browser_out" "$binary" login
i=0
while [ "$i" -lt 10 ] && kill -0 "$active_pid" 2>/dev/null; do
    sleep 1
    i=$((i + 1))
done
if ! kill -0 "$active_pid" 2>/dev/null; then
    wait "$active_pid" >/dev/null 2>&1 || true
    active_pid=
    assert_no_runtime_faults "$browser_out"
    fail_with_output "browser login exited before it could receive the OAuth callback" "$browser_out"
fi
assert_no_runtime_faults "$browser_out"
stop_active

# Device auth performs a real request to auth.openai.com. A healthy invocation
# prints its instructions and remains in the polling loop until the user acts.
device_home=$(make_home device)
device_out="$suite_root/device.out"
start_isolated "$device_home" "$device_out" "$binary" login --device-auth
i=0
while [ "$i" -lt 20 ] && kill -0 "$active_pid" 2>/dev/null; do
    sleep 1
    i=$((i + 1))
done
if ! kill -0 "$active_pid" 2>/dev/null; then
    wait "$active_pid" >/dev/null 2>&1 || true
    active_pid=
    assert_no_runtime_faults "$device_out"
    fail_with_output "device authorization did not reach its polling state" "$device_out"
fi
assert_no_runtime_faults "$device_out"
if ! grep -Eiq 'device code authorization|one-time code|Open this link' "$device_out"; then
    fail_with_output "device authorization produced no user instructions" "$device_out"
fi
stop_active

echo "version=$expected_version"
echo "api_key_file_mode=$auth_mode"
echo "browser_oauth=callback_waiting"
echo "device_auth=polling"
echo "test-login-on-snow-leopard: PASS"
