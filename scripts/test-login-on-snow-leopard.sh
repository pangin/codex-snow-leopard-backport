#!/bin/sh
# Sign-in checks for a candidate on the Mac, as far as they go without an
# account: every step runs with a home of its own and none completes a
# sign-in.
#
# What `login` offers changed over the releases: the earliest have only the
# browser sign-in, `login status` and an API key option came next, then the
# key read from standard input and device authorisation. Each step is run
# where the release's own `login --help` offers it, and reported as
# not-in-this-release where it does not.
#
# CODEX_SL_LOGIN_BROWSER=skip leaves out the one step that opens the default
# browser on the Mac.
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

help_home=$(make_home help)
help_out="$suite_root/login-help.out"
run_isolated "$help_home" "$binary" login --help >"$help_out" 2>&1 || true
assert_no_runtime_faults "$help_out"
has_status=no
if grep -Eq '^ +status( |$)' "$help_out"; then
    has_status=yes
fi
api_key_option=none
if grep -Fq -- '--with-api-key' "$help_out"; then
    api_key_option=stdin
elif grep -Fq -- '--api-key' "$help_out"; then
    api_key_option=argument
fi
has_device_auth=no
if grep -Fq -- '--device-auth' "$help_out"; then
    has_device_auth=yes
fi

login_status=not-in-this-release
if [ "$has_status" = yes ]; then
    status_home=$(make_home status)
    status_out="$suite_root/status.out"
    set +e
    run_isolated "$status_home" "$binary" login status >"$status_out" 2>&1
    status_rc=$?
    set -e
    assert_no_runtime_faults "$status_out"
    # Without credentials the command ends with status 1. Most releases say
    # "Not logged in". From 0.35.0 a run of releases, the official builds
    # included, reports the auth file it did not find as an error instead;
    # that is reported here under its own name.
    if [ "$status_rc" -eq 1 ] && grep -Fq 'Not logged in' "$status_out"; then
        login_status=not-logged-in
    elif [ "$status_rc" -eq 1 ] &&
         grep -Fq 'Error checking login status: No such file or directory' "$status_out"; then
        login_status=no-auth-file
    else
        fail_with_output "clean login status did not report the expected unauthenticated state" "$status_out"
    fi
fi

# Exercise credential persistence without touching the user's real profile or Keychain.
# The value is deliberately invalid and exists only inside this private temporary directory.
api_key_login=not-in-this-release
auth_mode=none
if [ "$api_key_option" != none ]; then
    api_home=$(make_home api-key)
    api_out="$suite_root/api-key.out"
    dummy_key='sk-codex-snow-leopard-login-test-not-valid'
    if [ "$api_key_option" = stdin ]; then
        if ! printf '%s\n' "$dummy_key" | run_isolated "$api_home" "$binary" login \
            -c 'cli_auth_credentials_store="file"' --with-api-key >"$api_out" 2>&1; then
            fail_with_output "isolated API-key login failed" "$api_out"
        fi
    else
        # Releases before the key was read from standard input take it as an argument.
        if ! run_isolated "$api_home" "$binary" login --api-key "$dummy_key" >"$api_out" 2>&1; then
            fail_with_output "isolated API-key login failed" "$api_out"
        fi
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
    if [ "$has_status" = yes ]; then
        api_status_out="$suite_root/api-status.out"
        if ! run_isolated "$api_home" "$binary" login status >"$api_status_out" 2>&1; then
            fail_with_output "stored API-key login was not readable by a fresh process" "$api_status_out"
        fi
        assert_no_runtime_faults "$api_status_out"
    fi
    api_key_login=stored
fi

# Browser OAuth should remain alive waiting for localhost:1455/1457 instead of
# crashing in an unavailable NSWorkspace selector. This opens the default browser once.
browser_oauth=skipped
if [ "${CODEX_SL_LOGIN_BROWSER:-run}" != skip ]; then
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
    browser_oauth=callback_waiting
fi

# Device auth performs a real request to auth.openai.com. A healthy invocation
# prints its instructions and remains in the polling loop until the user acts.
device_auth=not-in-this-release
if [ "$has_device_auth" = yes ]; then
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
    device_auth=polling
fi

echo "version=$expected_version"
echo "login_status=$login_status"
echo "api_key_login=$api_key_login"
echo "api_key_file_mode=$auth_mode"
echo "browser_oauth=$browser_oauth"
echo "device_auth=$device_auth"
echo "test-login-on-snow-leopard: PASS"
