# Sourced by the latest-track release scripts; not executable on its own.
#
# A release must be built with the patched Rust that matches its own
# rust-toolchain pin. CODEX_SL_TOOLCHAINS lists what this builder has, one
# entry per patched toolchain, separated by ';':
#
#   PIN=RUST_BUILD_ROOT[,CARGO_BIN]
#
# for example
#
#   1.95.0=/mnt/d/codex-snowleopard-build/rust-build;1.99.1=/work/rust-build,/work/official-rustup/toolchains/1.99.1-x86_64-unknown-linux-gnu/bin/cargo
#
# CARGO_BIN is only needed when the build root has no stage1 Cargo of its
# own. Without CODEX_SL_TOOLCHAINS the caller's RUST_BUILD_ROOT and CARGO_BIN
# are used as they are; build-latest-cross.sh still rejects a mismatch.

# Print the numeric Rust release that COMMIT pins in CHECKOUT.
latest_rust_pin() {
    local checkout=$1 commit=$2 pin
    pin=$(git -C "$checkout" show "$commit:codex-rs/rust-toolchain.toml" |
        sed -nE 's/^[[:space:]]*channel[[:space:]]*=[[:space:]]*"([0-9]+\.[0-9]+\.[0-9]+)"[[:space:]]*$/\1/p')
    if [[ ! "$pin" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        echo "missing or ambiguous numeric Rust toolchain pin at $commit" >&2
        return 1
    fi
    printf '%s\n' "$pin"
}

# Export RUST_BUILD_ROOT (and CARGO_BIN, when the entry names one) for the
# Rust release that COMMIT pins.
select_latest_toolchain() {
    local checkout=$1 commit=$2 pin entry
    local -a entries
    pin=$(latest_rust_pin "$checkout" "$commit") || return 1
    if [[ -z "${CODEX_SL_TOOLCHAINS:-}" ]]; then
        return 0
    fi
    IFS=';' read -r -a entries <<< "$CODEX_SL_TOOLCHAINS"
    for entry in "${entries[@]}"; do
        [[ "$entry" == "$pin="* ]] || continue
        entry=${entry#*=}
        if [[ "${entry%%,*}" != /* || ( "$entry" == *,* && "${entry#*,}" != /* ) ]]; then
            echo "CODEX_SL_TOOLCHAINS entry for Rust $pin must use absolute paths" >&2
            return 1
        fi
        export RUST_BUILD_ROOT=${entry%%,*}
        if [[ "$entry" == *,* ]]; then
            export CARGO_BIN=${entry#*,}
        else
            unset CARGO_BIN
        fi
        return 0
    done
    echo "no patched toolchain is configured for Rust $pin; add it to CODEX_SL_TOOLCHAINS" >&2
    return 1
}
