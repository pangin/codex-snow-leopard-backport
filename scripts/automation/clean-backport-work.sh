#!/usr/bin/env bash
# Remove what one build by run-backport-release.sh leaves behind: the checkout
# of the release and its intermediate objects. The archived binary, its
# manifest and the logs stay where they are.
#
# The workflow runs this after it has uploaded a build, whether the build
# succeeded or not: several gigabytes per release would otherwise stay on the
# builder for good, and another attempt at a failed release starts from a
# fresh checkout instead of half-built objects.
#
#   clean-backport-work.sh rust-vX.Y.Z RUN_ID RUN_ATTEMPT
set -euo pipefail

if [[ $# -ne 3 ]]; then
    echo "usage: $0 rust-vX.Y.Z RUN_ID RUN_ATTEMPT" >&2
    exit 2
fi
release_ref=$1
run_id=$2
run_attempt=$3
# The names are joined into paths that are then removed: nothing but a plain
# tag and a plain run suffix gets that far.
if [[ ! "$release_ref" =~ ^rust-v[0-9A-Za-z][0-9A-Za-z._+-]*$ || "$release_ref" == *..* ]]; then
    echo "refusing to clean up after an unusual release ref: $release_ref" >&2
    exit 2
fi
if [[ ! "$run_id" =~ ^[A-Za-z0-9._-]{1,40}$ || "$run_id" == *..* ||
      ! "$run_attempt" =~ ^[0-9]{1,6}$ ]]; then
    echo "refusing to clean up after an unusual run: $run_id $run_attempt" >&2
    exit 2
fi

: "${CODEX_SL_UPSTREAM_REPO:?set CODEX_SL_UPSTREAM_REPO on the selected runner}"
: "${CODEX_SL_WORK_ROOT:?set CODEX_SL_WORK_ROOT on the selected runner}"
if [[ ! -d "$CODEX_SL_WORK_ROOT" ]]; then
    exit 0
fi
upstream=$(cd -- "$CODEX_SL_UPSTREAM_REPO" && pwd -P)
work_root=$(cd -- "$CODEX_SL_WORK_ROOT" && pwd -P)
case "$work_root" in
    /|/home|/Users) echo "unsafe work root: $work_root" >&2; exit 2 ;;
esac
target_root=
if [[ -n "${CODEX_SL_TARGET_ROOT:-}" && -d "$CODEX_SL_TARGET_ROOT" ]]; then
    target_root=$(cd -- "$CODEX_SL_TARGET_ROOT" && pwd -P)
    case "$target_root" in
        /|/home|/Users|"$work_root"|"$upstream")
            echo "unsafe target root: $target_root" >&2; exit 2 ;;
    esac
fi

# Everything was checked; from here on things are removed.
checkout="$work_root/$release_ref-$run_id-$run_attempt"
# The stage step downloads into a second worktree beside the checkout and
# removes it itself; a step that was killed can leave it.
for worktree in "$checkout.deps" "$checkout"; do
    if [[ -e "$worktree" ]]; then
        git -C "$upstream" worktree remove --force "$worktree" >/dev/null 2>&1 ||
            rm -rf -- "${worktree:?}"
        echo "removed $worktree"
    fi
done
git -C "$upstream" worktree prune

if [[ -n "$target_root" ]]; then
    target="$target_root/$release_ref"
    if [[ -e "$target" ]]; then
        rm -rf -- "${target:?}"
        echo "removed $target"
    fi
fi
