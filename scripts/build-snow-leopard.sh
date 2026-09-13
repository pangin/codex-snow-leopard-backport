#!/bin/bash
set -eu

CODEX_ROOT=${1:-}
if [ -z "$CODEX_ROOT" ] || [ ! -d "$CODEX_ROOT" ]; then
    echo "usage: $0 /path/to/codex-checkout" >&2
    exit 2
fi

SCRIPT_ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
PATCH_ROOT="$SCRIPT_ROOT/patches"
REGISTRY_ROOT=${CARGO_HOME:-"$HOME/.cargo"}/registry/src
export CC=${CC:-/opt/local/bin/clang-mp-11}
export CXX=${CXX:-/opt/local/bin/clang++-mp-11}
export SDKROOT=${SDKROOT:-/Developer/SDKs/MacOSX10.6.sdk}

if [ ! -d "$CODEX_ROOT/.git" ]; then
    echo "not a git checkout: $CODEX_ROOT" >&2
    exit 2
fi

cd "$CODEX_ROOT"
git checkout --detach 31d0d7a305305ad557035a2edcab60b6be5018d8
git apply --check "$PATCH_ROOT/codex-rust-source.patch"
git apply "$PATCH_ROOT/codex-rust-source.patch"

mkdir -p codex-rs/patches
rm -rf codex-rs/patches/env-flags
cp -R "$PATCH_ROOT/env-flags" codex-rs/patches/env-flags
mkdir -p codex-rs/.cargo
cp "$PATCH_ROOT/cargo-config.toml" codex-rs/.cargo/config.toml

find_crate_dir() {
    find "$REGISTRY_ROOT" -type d -path "*/$1" -print 2>/dev/null | head -1
}

SF_DIR=$(find_crate_dir security-framework-2.11.1)
MIO_DIR=$(find_crate_dir mio-1.0.3)
TOKIO_DIR=$(find_crate_dir tokio-1.44.2)
for dir in "$SF_DIR" "$MIO_DIR" "$TOKIO_DIR"; do
    if [ -z "$dir" ] || [ ! -d "$dir" ]; then
        echo "missing cached crate source; run cargo fetch first" >&2
        exit 1
    fi
done

# The Cargo patch entry needs a complete crate. Start with Cargo's copy, then
# overlay the one source file changed by this kit.
rm -rf codex-rs/patches/security-framework
cp -R "$SF_DIR" codex-rs/patches/security-framework
cp "$PATCH_ROOT/security-framework/src/secure_transport.rs" codex-rs/patches/security-framework/src/secure_transport.rs
cp "$PATCH_ROOT/mio/kqueue.rs" "$MIO_DIR/src/sys/unix/selector/kqueue.rs"
cp "$PATCH_ROOT/tokio/signal.rs" "$TOKIO_DIR/src/runtime/signal/mod.rs"

mkdir -p compat
"$CC" -arch i386 -mmacosx-version-min=10.6 \
    -isysroot "$SDKROOT" \
    -c "$SCRIPT_ROOT/compat/getentropy.c" -o compat/getentropy.o
ar rcs compat/libgetentropy.a compat/getentropy.o

export PATH="/opt/local/bin:/opt/local/sbin:$PATH"
export MACOSX_DEPLOYMENT_TARGET=10.6
export RUSTFLAGS="${RUSTFLAGS:-} -C link-arg=$CODEX_ROOT/compat/libgetentropy.a"
cargo build --bin codex --locked --ignore-rust-version -j1
