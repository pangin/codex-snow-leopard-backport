#!/usr/bin/env bash
# Start the self-hosted builder for the `backport` job on this Windows PC.
#
# The runner is a container with the build tools. A job runs whatever code
# its workflow names, so the container sees only the folders of the build
# volume that the backport job needs, each at its usual path under /work:
# its registration, its own Cargo home, the upstream clone, its work and
# target roots and the build-slot locks, and read-only the patched
# toolchains and the OSXCross tree. It does not see the batch builds, their
# ledgers, the install candidates or the rollback copies, so a job cannot
# change a binary that goes to the Mac. It registers itself with the
# repository on its first start and keeps that registration on the build
# volume, so removing and recreating the container needs no new token.
#
#   start-runner.sh OWNER/REPO
#
# Environment (defaults in parentheses):
#   CODEX_SL_BUILD_VOLUME   Windows path of the build volume (folders of it go under /work)
#   CODEX_SL_OSXCROSS_ROOT  Windows path mounted read-only at /mnt/d/codex-snowleopard-build
#   CODEX_SL_RUNNER_LABEL   custom label the workflow selects (codex-snow-leopard)
#   CODEX_SL_RUNNER_MEMORY  memory limit of the container (11g)
#   CODEX_SL_TOOLCHAINS     patched toolchains by Rust pin, see scripts/latest-toolchain.sh
#   CODEX_SL_BUILD_JOBS     Cargo jobs; the memory governor keeps them in the limit (6)
#
# A first start asks GitHub for a one-hour registration token with `gh` and
# hands it to the container in a file that the container deletes. The token
# is not printed and is not stored in the container's configuration.
set -euo pipefail

if [[ $# -ne 1 || ! "$1" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
    echo "usage: $0 OWNER/REPO" >&2
    exit 2
fi
repository=$1
: "${CODEX_SL_BUILD_VOLUME:?set the Windows path of the build volume, e.g. G:\\Codex-Snow-Leopard-Build}"
: "${CODEX_SL_OSXCROSS_ROOT:?set the Windows path of the OSXCross tree, e.g. D:\\codex-snowleopard-build}"
: "${CODEX_SL_TOOLCHAINS:?list the patched toolchains, see scripts/latest-toolchain.sh}"
label=${CODEX_SL_RUNNER_LABEL:-codex-snow-leopard}
name=codex-sl-runner
image=codex-sl-cross:actions-runner
state_windows="$CODEX_SL_BUILD_VOLUME\\actions-runner"
state=$(cygpath -u "$state_windows")

if docker inspect "$name" >/dev/null 2>&1; then
    echo "the container $name already exists; remove it first to change its settings:" >&2
    echo "    docker rm -f $name" >&2
    exit 1
fi
docker image inspect "$image" >/dev/null

mkdir -p -- "$state"

# Folder of the build volume -> path in the container. The Cargo home is the
# runner's own: the batch builds share theirs, and a job must not be able to
# change the crate sources they compile. The repository variables name the
# upstream clone, work root, target root and slot lock under these paths.
writable_folders=(
    "actions-runner:/work/actions-runner"
    "ci-runner-cargo-home:/work/codex-cargo-home"
    "upstream:/work/upstream"
    "backports-ci:/work/backports-ci"
    "codex-target-ci:/work/codex-target-ci"
    "locks:/work/locks"
)
readonly_folders=(
    "rust-build:/work/rust-build"
    "official-rustup:/work/official-rustup"
)
mounts=()
for entry in "${writable_folders[@]}"; do
    mkdir -p -- "$(cygpath -u "$CODEX_SL_BUILD_VOLUME\\${entry%%:*}")"
    mounts+=(-v "$CODEX_SL_BUILD_VOLUME\\${entry%%:*}:${entry#*:}")
done
for entry in "${readonly_folders[@]}"; do
    [[ -d "$(cygpath -u "$CODEX_SL_BUILD_VOLUME\\${entry%%:*}")" ]] || {
        echo "missing toolchain folder: $CODEX_SL_BUILD_VOLUME\\${entry%%:*}" >&2
        exit 1
    }
    mounts+=(-v "$CODEX_SL_BUILD_VOLUME\\${entry%%:*}:${entry#*:}:ro")
done

token_arguments=()
if [[ ! -f "$state/.runner" || ! -f "$state/.credentials" || ! -f "$state/.credentials_rsaparams" ]]; then
    ( umask 077
      gh api -X POST "repos/$repository/actions/runners/registration-token" --jq .token \
          > "$state/registration-token" )
    token_arguments=(-e RUNNER_TOKEN_FILE=/work/actions-runner/registration-token)
    echo "requested a registration token for $repository"
fi

# Docker is a Windows program here: keep MSYS from rewriting the container
# paths in the arguments.
MSYS_NO_PATHCONV=1 docker run -d --name "$name" \
    --restart unless-stopped \
    --memory "${CODEX_SL_RUNNER_MEMORY:-11g}" --memory-swap "${CODEX_SL_RUNNER_MEMORY:-11g}" \
    "${mounts[@]}" \
    -v "$CODEX_SL_OSXCROSS_ROOT:/mnt/d/codex-snowleopard-build:ro" \
    -e RUNNER_REPOSITORY_URL="https://github.com/$repository" \
    -e RUNNER_NAME="$name" \
    -e RUNNER_LABELS="$label" \
    -e RUNNER_STATE_DIR=/work/actions-runner \
    "${token_arguments[@]}" \
    -e CARGO_HOME=/work/codex-cargo-home \
    -e CODEX_SL_TOOLCHAINS="$CODEX_SL_TOOLCHAINS" \
    -e CODEX_SL_BUILD_JOBS="${CODEX_SL_BUILD_JOBS:-6}" \
    "$image" >/dev/null
echo "started $name with the label $label"
echo "stop it with:   docker stop $name"
echo "remove it with: docker rm -f $name   (then delete it under the repository's Actions runners)"
