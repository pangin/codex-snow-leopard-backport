#!/bin/sh
# Start the terminal UI of a candidate on the Mac and leave it again.
#
# `codex` without arguments is what its owner actually runs, and none of the
# other device checks starts it: --version, --help, the login subcommands and
# `completion` all return before the UI exists. This runs the binary in a
# pseudo-terminal with an isolated home and checks that the first screen of
# a signed-out Codex appears, that the process is still there a while later,
# and that it leaves when asked. The first screen is the sign-in menu; the
# earliest releases show a notice to run `codex login` first instead, and a
# few after them ask on a plain line whether to log in with ChatGPT.
#
# Where the screen offers "Sign in with Device Code" it also takes that path
# as far as it goes without an account: Codex asks the sign-in service for a
# one-time code and shows it with a link; Escape goes back. Nobody uses the
# code, no browser is opened, and the "Sign in with ChatGPT" entry is never
# chosen.
#
# The terminal output never leaves the Mac. What is printed, on failure, are
# the words that were on screen with links and codes removed.
set -eu

if [ "$#" -ne 1 ]; then
    echo "usage: $0 /path/to/codex" >&2
    exit 2
fi

binary=$1
tmp_base=${TMPDIR:-/tmp}
start_limit=${CODEX_SL_TUI_START_LIMIT:-90}
code_limit=${CODEX_SL_TUI_CODE_LIMIT:-120}
exit_limit=${CODEX_SL_TUI_EXIT_LIMIT:-30}
umask 077
root=$(mktemp -d "$tmp_base/codex-sl-tui.XXXXXX") || exit 70
capture="$root/typescript"
session_pid=
responder_pid=

cleanup() {
    if [ -n "$responder_pid" ]; then
        kill -KILL "$responder_pid" >/dev/null 2>&1 || true
        wait "$responder_pid" >/dev/null 2>&1 || true
    fi
    exec 3>&- 2>/dev/null || true
    if [ -n "$session_pid" ] && kill -0 "$session_pid" >/dev/null 2>&1; then
        pkill -KILL -f "$binary" >/dev/null 2>&1 || true
        kill -KILL "$session_pid" >/dev/null 2>&1 || true
        wait "$session_pid" >/dev/null 2>&1 || true
    fi
    case "$root" in
        "$tmp_base"/codex-sl-tui.*) rm -rf -- "$root" ;;
        *) echo "refusing to remove unexpected test path: $root" >&2 ;;
    esac
}
trap cleanup 0 1 2 15
# A key sent to a session that has just ended must not end this script.
trap '' PIPE

if [ ! -x "$binary" ]; then
    echo "not executable: $binary" >&2
    exit 1
fi
case "$binary" in
    /*) ;;
    *) binary=$(cd "$(dirname "$binary")" && pwd -P)/$(basename "$binary") ;;
esac

# What is on screen, as text: cursor moves become line breaks and every
# other control sequence is dropped.
screen_text() {
    # With an argument: only what was written after that many bytes.
    tail -c +"$((${1:-0} + 1))" "$capture" 2>/dev/null | perl -pe '
        s/\e\[[0-9]*;[0-9]*[Hf]/\n/g;
        s/\e\[[0-9]*[ABCDEFGd]/ /g;
        s/\e\[[0-9;?<>=]*[ -\/]*[@-~]//g;
        s/\e\][^\a\e]*(\a|\e\\)//g;
        s/\e[PX^_][^\e]*\e\\//g;
        s/\e[()][0-9A-Za-z]//g;
        s/\e[=>78cDEHMNOZ]//g;
        s/[\x00-\x08\x0b-\x1f\x7f]//g;
    ' 2>/dev/null || true
}

capture_bytes() {
    wc -c <"$capture" | tr -d ' '
}

# Wait until what was written after MARK matches PATTERN. 0: seen, 1: the
# time ran out, 2: the session ended.
wait_for_text() {
    wait_mark=$1
    wait_pattern=$2
    wait_limit=$3
    wait_seconds=0
    while [ "$wait_seconds" -lt "$wait_limit" ]; do
        if screen_text "$wait_mark" | tr '\n' ' ' | grep -E -q "$wait_pattern"; then
            return 0
        fi
        if ! kill -0 "$session_pid" >/dev/null 2>&1; then
            return 2
        fi
        sleep 1
        wait_seconds=$((wait_seconds + 1))
    done
    return 1
}

runtime_faults() {
    grep -a -c -E \
        'panicked at|__NSAutoreleaseNoPool|unrecognized selector|Terminating app|uncaught exception|dyld:|Library not loaded|Symbol not found|Illegal instruction|Bus error|Segmentation fault' \
        "$capture" 2>/dev/null || true
}

# How busy the machine is. A first screen that does not come is far more
# often a Mac that is swapping than a binary that hangs: on 2026-12-02 a
# 300 MB release took more than 90 seconds to start while another build held
# 1.3 GB of the Mac's 2 GB.
machine_state() {
    echo "load_averages=$(uptime 2>/dev/null | sed -e 's/.*load averages*: *//')"
    if command -v vm_stat >/dev/null 2>&1; then
        echo "free_memory_pages=$(vm_stat 2>/dev/null | awk '/^Pages free:/ { gsub(/[.]/, "", $3); print $3 }')"
        echo "swap_usage=$(sysctl -n vm.swapusage 2>/dev/null | sed -e 's/  */ /g')"
    fi
    echo "largest_process=$(ps -A -c -o rss= -o comm= 2>/dev/null | sort -rn | head -n 1 |
        awk '{ printf "%d MiB %s", $1 / 1024, $2 }')"
}

fail() {
    echo "$1" >&2
    echo "runtime_fault_lines=$(runtime_faults)" >&2
    machine_state >&2
    echo "--- words on screen" >&2
    screen_text |
        sed -E -e 's#https?://[^[:space:]]+#<URL_REDACTED>#g' \
            -e 's#[A-Z0-9]{4}-[A-Z0-9]{4,5}#<CODE_REDACTED>#g' \
            -e 's#0x[0-9a-f]+#0x…#g' |
        grep -E '[A-Za-z]{3,}' | sed 's/[[:space:]][[:space:]]*/ /g' | awk '!seen[$0]++' |
        cut -c1-160 | tail -n 40 >&2
    exit 1
}

mkdir -m 700 "$root/home" "$root/home/.codex" "$root/work"
mkfifo "$root/keys"
cd "$root/work"
# script gives Codex a terminal of its own; the keys it reads come from the
# pipe below, so nothing here depends on the terminal this check runs in.
# -t 0 writes the capture as output arrives instead of every thirty seconds.
env -i \
    PATH=/usr/bin:/bin:/usr/sbin:/sbin \
    HOME="$root/home" \
    CODEX_HOME="$root/home/.codex" \
    TMPDIR="$tmp_base" \
    TERM=xterm-256color \
    LANG=en_US.UTF-8 \
    LC_ALL=en_US.UTF-8 \
    script -q -t 0 "$capture" sh -c 'stty rows 40 cols 120; exec "$0"' "$binary" \
    <"$root/keys" >/dev/null 2>&1 &
session_pid=$!
exec 3>"$root/keys"

# A terminal answers when it is asked where the cursor is, and older
# releases give up at startup when nothing does. Answer each such question
# once, the way a terminal with the cursor at the top left would.
(
    answered=0
    while kill -0 "$session_pid" >/dev/null 2>&1; do
        asked=$(perl -0777 -ne 'print scalar(() = /\e\[6n/g)' "$capture" 2>/dev/null || echo 0)
        while [ "$answered" -lt "${asked:-0}" ]; do
            printf '\033[1;1R' >&3 2>/dev/null || true
            answered=$((answered + 1))
        done
        sleep 0.2
    done
) &
responder_pid=$!

started=
first_screen=
waited=0
while [ "$waited" -lt "$start_limit" ]; do
    words=$(screen_text | tr '\n' ' ')
    case "$words" in
        *"Sign in with ChatGPT"*) first_screen=sign-in ;;
        *"Login with your ChatGPT account?"*) first_screen=login-prompt ;;
        *) if printf '%s\n' "$words" | grep -E -q 'Login +using +.codex +login.'; then
               first_screen=login-required
           fi ;;
    esac
    if [ -n "$first_screen" ]; then
        started=$waited
        break
    fi
    if ! kill -0 "$session_pid" >/dev/null 2>&1; then
        wait "$session_pid" >/dev/null 2>&1 || true
        session_pid=
        fail "the terminal UI ended while it was starting"
    fi
    sleep 1
    waited=$((waited + 1))
done
if [ -z "$started" ]; then
    fail "the terminal UI did not show its first screen within $start_limit seconds"
fi

# It has to stay: a UI that draws one frame and dies is not a UI.
sleep 5
if ! kill -0 "$session_pid" >/dev/null 2>&1; then
    wait "$session_pid" >/dev/null 2>&1 || true
    session_pid=
    fail "the terminal UI showed its first screen and then ended by itself"
fi

device_code=not-offered
code_seconds=
if screen_text | tr '\n' ' ' | grep -E -q '2\. +Sign in with Device Code'; then
    mark=$(capture_bytes)
    printf '\033[B' >&3 2>/dev/null || true
    status=0
    wait_for_text "$mark" '> *2\. +Sign in with Device Code' 15 || status=$?
    if [ "$status" -ne 0 ]; then
        fail "the sign-in screen did not move to its device-code entry"
    fi
    mark=$(capture_bytes)
    printf '\r' >&3 2>/dev/null || true
    status=0
    wait_for_text "$mark" 'Open this link.*one-time +code' "$code_limit" || status=$?
    code_seconds=$wait_seconds
    if [ "$status" -eq 2 ]; then
        wait "$session_pid" >/dev/null 2>&1 || true
        session_pid=
        fail "the terminal UI ended while it was asking for a device code"
    elif [ "$status" -ne 0 ]; then
        fail "the terminal UI did not show a device code within $code_limit seconds"
    fi
    device_code=shown
    mark=$(capture_bytes)
    printf '\033' >&3 2>/dev/null || true
    status=0
    # The terminal UI redraws only the cells that change, so what it writes
    # after Escape is the difference between the two screens: where the
    # device-code screen said "Press Esc to cancel", rust-v0.94.0 wrote only
    # "nter to continue". Either text that only the sign-in choices have,
    # written after Escape, shows that they are back.
    wait_for_text "$mark" 'nter to continue|Sign in with ChatGPT' 20 || status=$?
    if [ "$status" -ne 0 ]; then
        fail "Escape did not lead back from the device-code screen to the sign-in choices"
    fi
fi

# Releases differ in how often they want to be asked: one Ctrl-C may only
# close the sign-in menu or arm "Ctrl+C again to quit". Ask once a second
# until the process has gone.
left=
waited=0
while [ "$waited" -lt "$exit_limit" ]; do
    if ! kill -0 "$session_pid" >/dev/null 2>&1; then
        left=$waited
        break
    fi
    if [ "$first_screen" = login-prompt ]; then
        # A question on a plain line, read as a line: Ctrl-C is only echoed
        # there. Declining it is how one leaves.
        if [ "$waited" -eq 0 ]; then
            printf 'n\n' >&3 2>/dev/null || true
        fi
    else
        printf '\003' >&3 2>/dev/null || true
    fi
    if [ "$first_screen" = login-required ] && [ "$waited" -eq 5 ]; then
        # The notice of the earliest releases is left with q.
        printf 'q' >&3 2>/dev/null || true
    fi
    sleep 1
    waited=$((waited + 1))
done
exit_by=keys
if [ -z "$left" ] && [ "$first_screen" = sign-in ] &&
    "$binary" --version 2>/dev/null | grep -E -q '^codex-cli 0\.5[67]\.[0-9]+$'; then
    # rust-v0.56.0 made the sign-in screen ignore Ctrl-C, Ctrl-D and q while
    # the sign-in step is in progress, which it is from the first screen on
    # (onboarding_screen.rs, is_auth_in_progress); rust-v0.58.0 made them
    # leave the app again. On every platform a signed-out user of those two
    # releases leaves by closing the terminal, so that is what is checked:
    # the terminal goes away and Codex has to follow it.
    codex_pid=$(ps -A -o pid= -o ppid= | awk -v parent="$session_pid" '$2 == parent { print $1; exit }')
    kill -HUP "$session_pid" >/dev/null 2>&1 || true
    hung_up=0
    while [ "$hung_up" -lt 10 ]; do
        if ! kill -0 "$session_pid" >/dev/null 2>&1 &&
            { [ -z "$codex_pid" ] || ! kill -0 "$codex_pid" >/dev/null 2>&1; }; then
            left=$((waited + hung_up))
            exit_by=hangup
            break
        fi
        sleep 1
        hung_up=$((hung_up + 1))
    done
fi
if [ -z "$left" ]; then
    fail "the terminal UI did not leave within $exit_limit seconds of being asked to"
fi
wait "$session_pid" >/dev/null 2>&1 || true
session_pid=

faults=$(runtime_faults)
if [ "$faults" != 0 ]; then
    fail "the terminal UI printed $faults line(s) of runtime faults"
fi

echo "tui_first_screen=$first_screen"
echo "tui_start_seconds=$started"
echo "tui_device_code=$device_code"
if [ -n "$code_seconds" ]; then
    echo "tui_device_code_seconds=$code_seconds"
fi
echo "tui_exit_seconds=$left"
echo "tui_exit_by=$exit_by"
echo "tui_output_bytes=$(wc -c <"$capture" | tr -d ' ')"
echo "test-tui-on-snow-leopard: PASS"
