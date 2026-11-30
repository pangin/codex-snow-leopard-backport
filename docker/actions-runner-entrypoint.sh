#!/usr/bin/env bash
# Register this container as a repository runner once, then serve jobs.
#
# The registration lives in RUNNER_STATE_DIR on the build volume, so a
# recreated container reuses it and needs no new token. The short-lived
# registration token is read from RUNNER_TOKEN_FILE on the first start and the
# file is removed; it is never put in the container's environment, where
# `docker inspect` would keep showing it, and never written to the log.
set -euo pipefail

: "${RUNNER_REPOSITORY_URL:?set the repository URL, e.g. https://github.com/OWNER/REPO}"
: "${RUNNER_NAME:?set the runner name}"
: "${RUNNER_LABELS:?set the comma-separated custom labels}"
: "${RUNNER_STATE_DIR:?set a persistent directory for the runner registration}"

runner_home=/opt/actions-runner
mkdir -p -- "$RUNNER_STATE_DIR" "${RUNNER_WORK_DIR:=$RUNNER_STATE_DIR/_work}"
cd -- "$runner_home"

state_files=(.runner .credentials .credentials_rsaparams)
restore_state() {
    local file
    for file in "${state_files[@]}"; do
        [[ -f "$RUNNER_STATE_DIR/$file" ]] || return 1
    done
    for file in "${state_files[@]}"; do
        cp -- "$RUNNER_STATE_DIR/$file" "$runner_home/$file"
    done
}

if ! restore_state; then
    : "${RUNNER_TOKEN_FILE:?first start needs a registration token in the file RUNNER_TOKEN_FILE}"
    if [[ ! -s "$RUNNER_TOKEN_FILE" ]]; then
        echo "registration token file is missing or empty: $RUNNER_TOKEN_FILE" >&2
        exit 1
    fi
    registration_token=$(tr -d '\r\n' < "$RUNNER_TOKEN_FILE")
    rm -f -- "$RUNNER_TOKEN_FILE"
    ./config.sh \
        --unattended \
        --url "$RUNNER_REPOSITORY_URL" \
        --token "$registration_token" \
        --name "$RUNNER_NAME" \
        --labels "$RUNNER_LABELS" \
        --work "$RUNNER_WORK_DIR" \
        --replace
    unset registration_token
    for file in "${state_files[@]}"; do
        cp -- "$runner_home/$file" "$RUNNER_STATE_DIR/$file"
    done
    chmod 600 "$RUNNER_STATE_DIR/.credentials" "$RUNNER_STATE_DIR/.credentials_rsaparams"
fi

exec ./run.sh
