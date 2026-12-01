#!/usr/bin/env bash
# Stage one release whose mio wakes its poller with a one-shot event.
#
# This is the stage step of the latest-track recipes for mio 1.2.4, which
# Codex locks from 0.167.0 on. It stages the release exactly as
# stage-latest-release.sh does and then patches the staged copy of mio.
#
# Why: a thread that wants the I/O driver's attention calls mio's waker.
# Up to mio 1.2.0 the Darwin waker registers an EVFILT_USER event once and
# triggers it on every wake. mio 1.2.4 registers nothing in advance: each
# wake adds a one-shot event with NOTE_TRIGGER set in the same change. Mac
# OS X 10.6 does not trigger in the change that adds the event, so the first
# wake only creates it, the second triggers it, its delivery removes it, and
# so on: every other wake is lost. A Tokio runtime then stalls whenever the
# lost wake was the only one, most visibly at exit, where the worker parked
# on the driver is woken exactly once (`codex completion bash` printed its
# output on the Mac and never returned). tests/kqueue-wake-probe.c shows the
# kernel behaviour and that sending the change twice loses nothing.
set -euo pipefail

if [[ $# -ne 1 ]]; then
    echo "usage: CODEX_TAG=rust-vX CODEX_COMMIT=OID $0 /path/to/codex-checkout" >&2
    exit 2
fi

script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
checkout=$(cd -- "$1" && pwd -P)
waker_patch="$script_root/patches/mio-waker/mio-wake-twice-snow-leopard.patch"
if [[ ! -f "$waker_patch" ]]; then
    echo "missing waker patch: $waker_patch" >&2
    exit 2
fi

bash "$script_root/scripts/stage-latest-release.sh" "$checkout"

# The patch is written against the one-shot wake and is applied without
# fuzz. A staged mio that wakes any other way is not what this recipe was
# written for: stop rather than build a runtime that may lose wakes.
staged_mio="$checkout/codex-rs/patches/mio"
if ! patch --dry-run --fuzz=0 -d "$staged_mio" -p1 < "$waker_patch" >/dev/null; then
    echo "the mio staged for ${CODEX_TAG:-this release} does not have the one-shot wake that this recipe patches" >&2
    exit 1
fi
patch --fuzz=0 --no-backup-if-mismatch -d "$staged_mio" -p1 < "$waker_patch"
echo "patched the staged mio: each wake is sent twice"
