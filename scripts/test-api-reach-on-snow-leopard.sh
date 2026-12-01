#!/bin/sh
# Check on Mac OS X 10.6 that a Codex binary reaches the service.
#
# The other checks never send a request to the API: a binary can show its
# sign-in screen, store a key and print completions, and still fail every
# real request, because 10.6's own TLS ends at version 1.0. This check stores
# a key that is not valid in a private temporary home, asks for one turn, and
# reads who refused it. An HTTP 401 from the service means name lookup, TCP,
# TLS and HTTP all worked over the HTTPS client; "error sending request"
# means the request never left. Nothing of the owner's own profile is read
# or written, and nothing here can sign in.
#
# A release can also say nothing at all: rust-v0.23.0 answers a refused key by
# asking again at once, without an end and without a word (its request loop
# continues on a 401 before it looks at its retry limit; 0.24.0 has the
# limit). There the answer is read from the line the client itself logs for
# each response when it is asked to, and Codex is stopped as soon as that
# line is there. Any other release that stays silent until the limit is
# asked once more in the same way.
#
#   test-api-reach-on-snow-leopard.sh /path/to/codex expected-version
set -eu
# What Codex prints is read as bytes, whatever the session's locale is.
LC_ALL=C
export LC_ALL

if [ "$#" -ne 2 ]; then
    echo "usage: $0 /path/to/codex expected-version" >&2
    exit 2
fi

binary=$1
expected_version=$2
tmp_base=${TMPDIR:-/tmp}
limit=${CODEX_SL_REACH_LIMIT:-120}
umask 077
suite_root=$(mktemp -d "$tmp_base/codex-sl-reach.XXXXXX") || exit 70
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
        "$tmp_base"/codex-sl-reach.*) rm -rf -- "$suite_root" ;;
        *) echo "refusing to remove unexpected test path: $suite_root" >&2 ;;
    esac
}
trap cleanup 0 1 2 15

if [ ! -x "$binary" ]; then
    echo "not executable: $binary" >&2
    exit 1
fi
# The request is made from a directory of its own, so a path given relative
# to this one has to be made absolute first.
case "$binary" in
    /*|[A-Za-z]:/*) ;;
    *) binary="$(pwd)/$binary" ;;
esac

# What is kept of the output: no key, and of a URL only scheme and host.
redact() {
    sed -E \
        -e 's#sk-[A-Za-z0-9_*.-]+#<API_KEY_REDACTED>#g' \
        -e 's#((https?|wss?)://[^/[:space:])]+)[^[:space:])]*#\1/...#g'
}

fail_with_output() {
    message=$1
    output_file=$2
    echo "$message" >&2
    if [ -s "$output_file" ]; then
        if redact <"$output_file" | grep -E -i 'error|status|warning|retry|reconnect' >/dev/null; then
            redact <"$output_file" | grep -E -i 'error|status|warning|retry|reconnect' | cut -c1-300 | head -12 >&2
        else
            # Nothing that looks like a failure: show how it ended instead.
            redact <"$output_file" | cut -c1-300 | tail -n 6 >&2
        fi
    fi
    exit 1
}

home="$suite_root/home"
work="$suite_root/work"
mkdir -m 700 "$home" "$home/.codex" "$work"

run_isolated() {
    env -i \
        PATH=/usr/bin:/bin:/usr/sbin:/sbin \
        HOME="$home" \
        CODEX_HOME="$home/.codex" \
        TMPDIR="$tmp_base" \
        LANG=C \
        LC_ALL=C \
        "$@"
}

version_out="$suite_root/version.out"
if ! run_isolated "$binary" --version >"$version_out" 2>&1; then
    fail_with_output "codex --version failed" "$version_out"
fi
if ! grep -Eq "(^|[[:space:]])$expected_version([[:space:]]|$)" "$version_out"; then
    fail_with_output "unexpected Codex version" "$version_out"
fi

# The key is deliberately not valid and exists only in this private directory.
dummy_key='sk-codex-snow-leopard-reach-test-not-valid'
help_out="$suite_root/login-help.out"
run_isolated "$binary" login --help >"$help_out" 2>&1 || true
key_out="$suite_root/key.out"
key_environment=CODEX_SL_REACH_NO_KEY_IN_ENVIRONMENT=1
if grep -Fq -- '--with-api-key' "$help_out"; then
    key_given=stdin
    if ! printf '%s\n' "$dummy_key" | run_isolated "$binary" login \
        -c 'cli_auth_credentials_store="file"' --with-api-key >"$key_out" 2>&1; then
        fail_with_output "the key for the request could not be stored" "$key_out"
    fi
elif grep -Fq -- '--api-key' "$help_out"; then
    key_given=argument
    if ! run_isolated "$binary" login --api-key "$dummy_key" >"$key_out" 2>&1; then
        fail_with_output "the key for the request could not be stored" "$key_out"
    fi
else
    # The earliest releases read the key from the environment and nowhere else.
    key_given=environment
    key_environment="OPENAI_API_KEY=$dummy_key"
fi

exec_help="$suite_root/exec-help.out"
run_isolated "$binary" exec --help >"$exec_help" 2>&1 || true
skip_git_check=
if grep -Fq -- '--skip-git-repo-check' "$exec_help"; then
    skip_git_check=--skip-git-repo-check
fi

# One request: run_request OUTPUT LOG STOP. LOG is a logging filter for Codex
# or nothing. With STOP, Codex is stopped as soon as its output has a line
# that matches it; otherwise it runs until it ends or the limit is reached.
# env execs Codex in place, so $! is the process to stop; 10.6 has no pkill.
run_request() {
    request_out=$1
    request_log=$2
    request_stop=$3
    cd "$work"
    # shellcheck disable=SC2086  # the flag and the filter are one word or nothing
    env -i \
        PATH=/usr/bin:/bin:/usr/sbin:/sbin \
        HOME="$home" \
        CODEX_HOME="$home/.codex" \
        TMPDIR="$tmp_base" \
        LANG=C \
        LC_ALL=C \
        "$key_environment" \
        ${request_log:+"RUST_LOG=$request_log"} \
        "$binary" exec $skip_git_check "Say hi" </dev/null >"$request_out" 2>&1 &
    active_pid=$!
    waited=0
    while [ "$waited" -lt "$limit" ] && kill -0 "$active_pid" >/dev/null 2>&1; do
        if [ -n "$request_stop" ] && grep -Eq "$request_stop" "$request_out" 2>/dev/null; then
            break
        fi
        sleep 1
        waited=$((waited + 1))
    done
    if kill -0 "$active_pid" >/dev/null 2>&1; then
        ended=stopped
        stop_active
    else
        ended=exited
        wait "$active_pid" >/dev/null 2>&1 || true
        active_pid=
    fi
}

# What the client logs for each response when it is asked to:
# "... TRACE codex_core::client: Response status: 401 Unauthorized, ...".
trace_filter='error,codex_core::client=trace'
trace_line='TRACE codex_core::client: '
trace_status="${trace_line}Response status: [0-9][0-9][0-9]"
# The status of the first response in a trace, or nothing.
traced_status() {
    sed -n -E "s/.*${trace_line}Response status: ([0-9][0-9][0-9]).*/\\1/p" "$1" | head -n 1
}

# The releases that are known to say nothing about a refused key.
silent_on_refusal=no
case "$expected_version" in
    0.23.0) silent_on_refusal=yes ;;
esac

exec_out="$suite_root/exec.out"
if [ "$silent_on_refusal" = yes ]; then
    run_request "$exec_out" "$trace_filter" "$trace_status"
else
    run_request "$exec_out" "" ""
fi

# A trace has the whole request in it: text that is not Codex's own words.
plain="$suite_root/exec.plain"
grep -v "$trace_line" "$exec_out" >"$plain" || true
redacted="$suite_root/exec.redacted"
redact <"$plain" >"$redacted"
runtime_faults='__NSAutoreleaseNoPool|unrecognized selector|Terminating app|uncaught exception|dyld:|Library not loaded|Symbol not found|Illegal instruction|Bus error|Segmentation fault'
if grep -Eiq "$runtime_faults" "$plain"; then
    echo "legacy macOS runtime fault detected" >&2
    # The same message can come many times: each is shown once, with its count.
    grep -Ei "$runtime_faults" "$redacted" | sed -E 's/^[0-9TZ:. -]+ //; s/0x[0-9a-fA-F]+/0x.../g' |
        cut -c1-240 | sort | uniq -c | sort -rn | head -8 >&2
    exit 1
fi

# The service's own refusal of the key, by transport. A refusal names the
# status and, in the releases that have two transports, the URL it came from
# ("url: https://..." or "url: wss://..."). The text of the refusal itself
# has a link in it, so only the "url:" field says which client was answered.
https_answer=none
websocket_answer=none
if grep -E '401' "$redacted" | grep -Fq 'url: https://'; then
    https_answer=401
fi
if grep -E '401' "$redacted" | grep -Fq 'url: wss://'; then
    websocket_answer=401
fi
if [ "$https_answer" = none ] && [ "$websocket_answer" = none ] &&
   grep -Eq '401' "$redacted" && ! grep -Fq 'url: ' "$redacted" &&
   ! grep -Eiq 'error sending request' "$redacted"; then
    # A release with the HTTPS client only, which names no URL: any answer
    # from the service came through that client.
    https_answer=401
fi
transport_errors=$(grep -Eic 'error sending request|waiting for network' "$redacted" || true)

# Where Codex itself said nothing, the client's trace says what came back.
answer_source=output
traced=
if [ "$https_answer" = none ] && [ "$websocket_answer" = none ] && [ "$transport_errors" = 0 ]; then
    if [ "$silent_on_refusal" = yes ]; then
        traced=$(traced_status "$exec_out")
    elif [ "$ended" = stopped ]; then
        run_request "$suite_root/exec-trace.out" "$trace_filter" "$trace_status"
        traced=$(traced_status "$suite_root/exec-trace.out")
    fi
    if [ "$traced" = 401 ]; then
        https_answer=401
        answer_source=client-trace
    fi
fi

echo "version=$expected_version"
echo "key_given=$key_given"
echo "request_seconds=$waited"
echo "request_ended=$ended"
echo "https_answer=$https_answer"
echo "https_answer_source=$answer_source"
echo "websocket_answer=$websocket_answer"
echo "transport_error_lines=$transport_errors"
if [ "$https_answer" != 401 ]; then
    if grep -Eiq 'error sending request' "$redacted" || grep -Eiq 'waiting for network' "$redacted"; then
        fail_with_output "the HTTPS client did not reach the service: the request failed before it was sent" "$plain"
    fi
    if [ -n "$traced" ]; then
        fail_with_output "the service answered the HTTPS client with status $traced, not with a refusal of the key" "$plain"
    fi
    fail_with_output "no answer from the service to an HTTPS request within $limit seconds" "$plain"
fi
echo "test-api-reach-on-snow-leopard: PASS"
