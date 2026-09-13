# Codex Rust on macOS 10.6 Snow Leopard (i686)

This repository is a reproducible patch kit for building the early Rust Codex CLI on an Intel 32-bit MacBook1,1 running Snow Leopard 10.6.8.

It targets the first Rust implementation of Codex (`31d0d7a305305ad557035a2edcab60b6be5018d8`, 2025-04-24). Current Codex requires Rust 1.95/edition 2024 and macOS 12+, so current `main` is not a viable native target for this machine.

## What is included

- `patches/codex-rust-source.patch` — Rust 1.78-compatible Codex source and lockfile changes.
- `patches/env-flags/` — local `env-flags` 0.1.0 patch without the Rust 1.80 gate and with `OnceLock`.
- `patches/security-framework/src/secure_transport.rs` — uses Snow Leopard's `SSLNewContext`/`SSLDisposeContext` API. AquaTransport remains responsible for modern TLS inside the patched Security.framework.
- `patches/mio/kqueue.rs` and `patches/tokio/signal.rs` — replace unsupported `F_DUPFD_CLOEXEC` with `F_DUPFD` plus `FD_CLOEXEC`.
- `compat/getentropy.c` — supplies `getentropy` and `clock_gettime`, including Snow Leopard's `CLOCK_UPTIME_RAW` ID used by Rust's `Instant`.

## Build

Install Rust 1.78 for `i686-apple-darwin`, Cargo, and a Clang capable of targeting the MacOSX10.6 SDK. AquaTransport should already be installed on the Mac if HTTPS endpoints require modern TLS.

```sh
./scripts/build-snow-leopard.sh /Users/pangin/codex
```

The argument is a checkout of the Codex repository. The script checks out the historical Rust implementation, applies the source patch, overlays the compatibility files into Cargo's cached crate sources, builds the compatibility archive, and runs:

```sh
cargo build --bin codex --locked --ignore-rust-version -j1
```

The resulting binary is `codex-rs/target/debug/codex`. Verify with:

```sh
codex-rs/target/debug/codex --version
codex-rs/target/debug/codex --help
```

The old CLI uses API-key authentication and is not the current ChatGPT login client. Keep credentials out of this repository.

## Compatibility notes

This is a 32-bit legacy build. It is intended for experimentation and local use, not as a supported current Codex release. The repository contains source patches only; it does not redistribute the Codex source tree or Apple's framework binaries.
