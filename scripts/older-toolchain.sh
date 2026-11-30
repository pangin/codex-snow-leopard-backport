# Sourced by the older-track release scripts; not executable on its own.
#
# Releases older than the latest track pin Rust versions for which no patched
# compiler exists (1.88 to 1.93, or none at all). They are all built with one
# patched compiler, the oldest this kit maintains, which is newer than every
# one of those pins. CODEX_SL_TOOLCHAINS lists what the builder has, in the
# format latest-toolchain.sh describes:
#
#   PIN=RUST_BUILD_ROOT[,CARGO_BIN];...
#
# Without CODEX_SL_TOOLCHAINS the caller's RUST_BUILD_ROOT and CARGO_BIN are
# used as they are; build-older-cross.sh still rejects any other compiler.

# The patched Rust release every older-track recipe is built with.
OLDER_TRACK_RUST=1.95.0

# Print the numeric Rust release COMMIT pins in CHECKOUT, or nothing when the
# release has no toolchain file. A pin this script cannot read is an error.
older_release_rust_pin() {
    local checkout=$1 commit=$2 toolchain pin
    if ! toolchain=$(git -C "$checkout" show "$commit:codex-rs/rust-toolchain.toml" 2>/dev/null); then
        return 0
    fi
    pin=$(sed -nE 's/^[[:space:]]*channel[[:space:]]*=[[:space:]]*"([0-9]+\.[0-9]+(\.[0-9]+)?)"[[:space:]]*$/\1/p' <<< "$toolchain")
    if [[ ! "$pin" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]]; then
        echo "missing or ambiguous numeric Rust toolchain pin at $commit" >&2
        return 1
    fi
    printf '%s\n' "$pin"
}

# Succeed when dotted version $1 is not newer than $2.
older_version_at_most() {
    [[ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | head -n 1)" == "$1" ]]
}

# Export RUST_BUILD_ROOT (and CARGO_BIN, when the entry names one) for the
# older track's compiler, after checking that COMMIT does not pin a newer one.
select_older_toolchain() {
    local checkout=$1 commit=$2 pin entry
    local -a entries
    pin=$(older_release_rust_pin "$checkout" "$commit") || return 1
    if [[ -n "$pin" ]] && ! older_version_at_most "$pin" "$OLDER_TRACK_RUST"; then
        echo "this release pins Rust $pin, newer than the older track's $OLDER_TRACK_RUST" >&2
        return 1
    fi
    if [[ -z "${CODEX_SL_TOOLCHAINS:-}" ]]; then
        return 0
    fi
    IFS=';' read -r -a entries <<< "$CODEX_SL_TOOLCHAINS"
    for entry in "${entries[@]}"; do
        [[ "$entry" == "$OLDER_TRACK_RUST="* ]] || continue
        entry=${entry#*=}
        if [[ "${entry%%,*}" != /* || ( "$entry" == *,* && "${entry#*,}" != /* ) ]]; then
            echo "CODEX_SL_TOOLCHAINS entry for Rust $OLDER_TRACK_RUST must use absolute paths" >&2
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
    echo "no patched toolchain is configured for Rust $OLDER_TRACK_RUST; add it to CODEX_SL_TOOLCHAINS" >&2
    return 1
}
