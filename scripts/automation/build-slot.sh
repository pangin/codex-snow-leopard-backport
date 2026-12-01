# Sourced by run-backport-release.sh.
#
# One large build at a time. A release of the latest track needs most of the
# builder's memory, and the scheduled builder shares the machine with batches
# that build old releases again. Each of them is allowed all of that memory,
# and they take turns through one lock: a file every one of them can see,
# named in CODEX_SL_BUILD_SLOT_LOCK. Without that variable nothing is locked.
#
# The lock belongs to the calling shell and the processes it starts. It is
# released when the last of them has ended, however the build ended, so a
# build that was killed leaves nothing to clean up.
take_build_slot() {
    local lock=${CODEX_SL_BUILD_SLOT_LOCK:-}
    local started
    if [[ -z "$lock" ]]; then
        return 0
    fi
    case "$lock" in
        /*) ;;
        *) echo "CODEX_SL_BUILD_SLOT_LOCK must be an absolute path: $lock" >&2
           return 2 ;;
    esac
    if ! command -v flock >/dev/null 2>&1; then
        echo "CODEX_SL_BUILD_SLOT_LOCK is set but this builder has no flock" >&2
        return 2
    fi
    mkdir -p -- "$(dirname -- "$lock")"
    exec {build_slot_fd}>>"$lock"
    if flock --nonblock "$build_slot_fd"; then
        echo "build slot taken: $lock" >&2
        return 0
    fi
    echo "waiting for the build slot: $lock" >&2
    started=$SECONDS
    flock "$build_slot_fd"
    echo "build slot taken after waiting $((SECONDS - started)) seconds: $lock" >&2
}
