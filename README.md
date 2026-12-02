# Codex Rust on Mac OS X 10.6 Snow Leopard (i686)

This repository is a backport kit for running OpenAI Codex CLI releases on a 32-bit Intel Mac with Mac OS X 10.6.8. It contains patches and build automation only; it does not redistribute the Codex source tree, Apple SDK files, or built binaries.

## Status

<!-- status:begin -->
As of 2026-12-02:

- **Installed on the Mac: `rust-v0.172.0`**, the latest upstream release (commit `3d86e43b075adeba2193ec5c22ac92f55afd82e6`, tag object `fc3036dba44468096953f0e832f3fecd3adc0228`), cross-built with the patched Rust 1.99.1 through its recipe `latest-slf18-rust1.99.1-172f680f`: 341,324,672 bytes, SHA-256 `803c6ef265e1caf94ebfa8712d573a2911f221b73392114e80faaa59e6554533`. On the Mac this file passed the compatibility and kqueue probes, `--version` and `--help`, the terminal UI check (sign-in screen, the device-code screen with a one-time code from the real service, Escape back, Ctrl-C), the sign-in checks (clean `login status`, an API key stored in a file, the browser sign-in waiting for its callback, device authorisation polling), a request to the API with a key that is not valid, which the service refused with 401 on the HTTPS client and on the WebSocket, and shell completion. It was installed only after that, on 2026-12-02, and a new login shell resolves `codex` to it. No check signs in to an account: that is the owner's step and has not been done by the kit.
- **What it replaced** is the first build of the same release (SHA-256 `5ed7bbb050e7e0dc21b7ff531ce3b8320f527799ed13b0ca0bf7910677bdd950`), installed a day earlier. That one is kept on the builder for rollback and is still on the Mac beside the new one, as is `rust-v0.155.1` from before.
- **Until 2026-12-02 no build reached the service over HTTPS from the Mac.** Mac OS X 10.6's own TLS ends at version 1.0, which the service no longer accepts, and only the sign-in client of the latest track had been built with Rustls. With a key that is not valid, `rust-v0.4.0` and `rust-v0.46.0` failed every request before it was sent (`error sending request`); the first build of `rust-v0.172.0` was answered on its WebSocket transport and failed on every HTTPS request: the model list, and the HTTPS transport that the WebSocket one falls back on. The device checks had never sent a request to the API, so all of these binaries had passed them. The checks now send one (`test-api-reach-on-snow-leopard.sh`), and a release counts as run on the Mac only with it.
- **The latest track is fixed and is being built again.** From 0.148 every HTTP client starts with Rustls on 32-bit macOS (`scripts/use-rustls-by-default.py`), and `os_info`, which logged an autorelease leak from every thread that asked for the system version, asks `sw_vers` there. Both were found by the new check. They come on top of the three faults the first device run of 0.172.0 found (lost wakeups from 0.167, the terminal UI's AppKit calls from 0.156, the background server from 0.157); "What the kit changes" describes each.
- **The older track is fixed for every release, and is being built again.** From 0.42 the releases compile Rustls into `reqwest`; `scripts/reqwest-rustls-by-default.py` makes it the backend a client starts with on 32-bit macOS. Before 0.42 no release asks `reqwest` for Rustls, but every one of them locks a whole Rustls stack, because `reqwest` names one for features the release leaves off. `scripts/reqwest-rustls-system-roots.py` turns those features on in the local copy and has a client trust the certificates of the Mac's own trust settings, which is what the release's own TLS would have trusted. That adds four or five edges between packages of the release's lock and no package; staging declares the edges and a build accepts exactly those. A build of `rust-v0.41.0` made that way (26,391,228 bytes, SHA-256 `c2ab342e7e6a2fc5a058dce84ad4b6d70429f07b9aa88921ea5523a14bb4aa60`, a trial outside the batch) passed every device check on 2026-12-02: with a key that is not valid, the earlier builds of these releases failed every request before it was sent, and this one was refused by the service with 401 over HTTPS. Both rules live in scripts that every recipe of the track pins, so every older recipe changed on 2026-12-02 and the four older releases that had already run on the Mac (0.42.0, 0.44.0, 0.45.0 and 0.46.0) are built and checked again.
- **Every final release has a recipe.** All 187 route to one: the 42 from 0.149.0 to 0.172.0 through the latest track, 145 older ones (0.2.0 to 0.148.0) through the older track described below. Having a recipe means the release stages against its own commit; it says nothing yet about the binary. The builds run as batches and each release is recorded in a ledger: `rust-release-status.tsv` has the current row per release, with the binary digest where one was built and the step and first error where one failed.
- <!-- device-runs:begin -->**22 releases have run on the Mac and reached the service**: 7 of the latest track built with the current recipes (0.167.2 to 0.172.0), 12 of the older track (0.4.0, 0.10.0 to 0.11.0, 0.21.0, 0.23.0, 0.41.0, 0.44.0, 0.63.0, 0.77.0, 0.87.0, 0.147.0 to 0.148.0) and earlier binaries of 0.42.0, 0.45.0 and 0.46.0.<!-- device-runs:end --> `rust-release-physical.tsv` has those runs. The 45 runs made before the checks sent a request to the API are in `rust-release-physical-before-api-check.tsv`, with what each consisted of; they show that those binaries start, draw their first screen and keep a key, not that they can be used. From 0.35.0 a run of releases answers `login status` without credentials with an error about the auth file it did not find where the others say "Not logged in"; that is upstream's code, the same in the official builds, and the sign-in check records it under its own name (`no-auth-file`).
- **Three builds ended with the compiler crashing**, all on 2026-12-02: `rustc` received SIGSEGV while it compiled `codex-tui` of `rust-v0.45.0`, `codex-core` of `rust-v0.169.1` and `codex-core` of `rust-v0.63.0`. The first two died inside LLVM, in two different passes, the third in the compiler's own type context; they were in three containers, none of them short of memory. A second build of `rust-v0.45.0` from the same inputs succeeded and that binary passed the device checks; nothing in the sources or the kit explains the crashes, and no build log before that day has one. The batch therefore records such a failure and builds the release once more, from a new checkout and an empty target directory (`backport-batch.py`); a release that does not compile is not built again. The builder is the same PC whose operating system recorded thirteen sudden restarts in the ninety days before, so a fault of the machine is likely and is not established. Because a machine that crashes a compiler could also write a wrong file, the installed `rust-v0.172.0` was built a second time on 2026-12-02, five hours after the first, from the same kit snapshot and with its checkout, target directory and Cargo home at the same paths. The second file is the first, byte for byte: 341,324,672 bytes, SHA-256 `803c6ef265e1caf94ebfa8712d573a2911f221b73392114e80faaa59e6554533`. So a build is reproducible when those three paths are the same, and the binary on the Mac is not the product of a passing fault. The other binaries have not been built twice.
- **Sandboxed commands do not run on 10.6**, in any release (below).

`RELEASE_MATRIX.md` has the per-release record and the rules for calling a release complete.
<!-- status:end -->

The official repository has 1,549 `rust-v*` tags as of 2026-11-30; 187 of them are final GitHub releases (`rust-v0.2.0` to `rust-v0.172.0`). `rust-release-catalog.tsv` lists every tag with its release kind, `rust-release-classification.tsv` its dependency and source surface, and `BACKPORT_FAMILIES.md` the 18 compatibility families they fall into.

`codex-code-mode-host` is not built for this target and is reported separately from the CLI. It needs rusty_v8 with the V8 sandbox, which requires a 64-bit pointer-compression cage; upstream publishes no `i686-apple-darwin` archive and has no macOS x86 source build. The backport turns the feature off by default on 32-bit macOS only, and every build records `unsupported-rusty-v8-sandbox-i686-apple-darwin`. The ordinary CLI and its direct tool path are unaffected.

From 0.117 to 0.146 there is no separate helper to leave out: the CLI itself links V8 through `codex-code-mode`. For those releases the kit removes the code that drives the engine and replaces the `v8` crate by a stand-in (see the older track below); running a code-mode cell then reports `code mode is unavailable in this build`. Releases before 0.117 have no code mode, and their builds record `not-in-this-release` for the helper.

**Sandboxed commands do not run on 10.6.** Codex runs the commands of a session under `sandbox-exec` with a Seatbelt profile written for current macOS, and 10.6 refuses that profile at its first newer form (`unbound variable: same-sandbox`). On the Mac, `codex sandbox /bin/echo hello` fails that way before the command starts. The kit does not change the profile, so this holds for every release: a session can run commands only in a mode without the OS sandbox (`--sandbox danger-full-access`), which gives up that protection and is the owner's decision. `tests/seatbelt-forms-probe.sh` lists what the 10.6 profile language accepts. It is enough for a closed profile with writable folders and no network, so a profile for 10.6 can be written; it has not been.

## What the kit changes

- `toolchains/rust-<version>-snow-leopard.patch` builds a Rust compiler and standard library with a 10.6 deployment target, a Core Duo (`yonah`) baseline, no native thread-local storage, and `std::fs` fallbacks. Patches exist for Rust 1.95.0 and 1.99.1, the two releases that Codex 0.149 to 0.172 pin.
- `toolchains/i686-apple-darwin-clang*` rewrites links to subframeworks into their Snow Leopard umbrella frameworks.
- `compat/` supplies C entry points that 10.6 lacks: random, clock, `*at`, process queries, the Objective-C ARC runtime, and optional Security.framework symbols. `at_family.c` holds the three that Rust 1.99's `std` added (`unlinkat`, `renameat`, `fchmodat`).
- `patches/latest/` holds the Codex source patches. Upstream moved the affected code several times, so most patches come in variants; `scripts/stage-latest-cross.sh` picks one per release from the source layout and refuses a layout it does not know.
  - 32-bit integer widths (`codex-i686-source.patch`).
  - Child processes: 10.6 has no `posix_spawn_file_actions_addchdir_np`, so the native launcher reports "unsupported" and Codex uses its existing fallback (`codex-snow-leopard-api*.patch`, four layouts). The same patches keep the system proxy lookup off two CFNetwork constants that 10.6 lacks.
  - Sign-in: the `webbrowser` crate calls an `NSWorkspace` selector that does not exist on 10.6 and aborts; the local copy uses `/usr/bin/open`. The auth client uses Rustls, and the entry point runs inside an autorelease pool (`codex-macos-autorelease-pool*.patch`, five layouts).
  - User verification binds LocalAuthentication, which has no 32-bit form. From 0.164 the kit narrows the crate's `target_os = "macos"` predicates to exclude x86 (`scripts/exclude-x86-from-macos-cfg.py`, or the equivalent reviewed patch for 0.171 and later); earlier releases use a feature gate.
  - Terminal UI: from 0.156 the TUI asks macOS three things when it starts, through AppKit and Foundation: whether motion should be reduced, whether VoiceOver is on, and how the clock is written. The first two use selectors that arrived in 10.12 and 10.13. On 10.6 sending them raises an Objective-C exception that nothing catches, and `codex` ends before it has drawn anything. Each of the three files has a fallback for platforms it cannot ask; `scripts/exclude-x86-from-macos-files.py` narrows those files' `target_os = "macos"` predicates so that 32-bit macOS takes it, and the rest of the crate keeps its macOS code. A selector that 10.6 lacks is found by neither the compiler nor the linker, only by the Mac, so the staging also refuses every place in the workspace that speaks Objective-C and has not been read for 10.6.
  - Background server: from 0.157 the terminal UI starts a shared app-server daemon by default and installs it from the CLI's own package directory. A single ported binary is not such a package, and the UI ends with `this CLI has no complete local package` before its first screen. `codex-disable-daemon-auto-start-i686-macos.patch` turns that default off for 32-bit macOS only; the UI then runs its server in-process, as it does with `--no-daemon`. Commands that are about the daemon itself (`codex agents`, `codex remote-control`, `codex app-server daemon`) still need a package.
  - Wakeups: mio 1.2.4, which Codex locks from 0.167, wakes the thread that polls for I/O by adding a one-shot `EVFILT_USER` event with `NOTE_TRIGGER` set in the same change. 10.6 does not trigger in the change that adds the event: one wake only creates it, the next triggers it, its delivery removes it, and every other wake is lost. A Tokio runtime then stalls whenever the lost wake was the only one, most visibly at exit, where the worker parked on the driver is woken exactly once (`codex completion bash` printed everything on the Mac and never returned). `mio-wake-twice-snow-leopard.patch` sends the change twice in one `kevent()` call. `tests/kqueue-wake-probe.c` measures it on the device: the published form loses two of four wakes, the doubled change and the set-up form of mio up to 1.2.0 lose none in 50,000 from one, two or four threads. The staging knows mio 1.2.0 and 1.2.4 and refuses any other version until its waker has been read.
  - TLS: a Codex HTTP client starts with the transport's own TLS stack, which on macOS is the system's, and 10.6's ends at TLS 1.0. Only the sign-in client had been switched to Rustls, so signing in worked and nothing after it did over HTTPS: `failed to refresh available models: Connection failed: error sending request`, and `Reconnecting... waiting for network` once the WebSocket transport had given way to the HTTPS one. `scripts/use-rustls-by-default.py` rewrites the one line of `http-client/src/client_builder.rs` that sets a builder's starting choice, so that 32-bit macOS starts with Rustls, the path the release already has. It fits 0.148 to 0.172 and refuses a client builder laid out any other way.
  - System version: `os_info` 3.14.0 reads `SystemVersion.plist` through Foundation. Codex asks for it from three threads that have no autorelease pool (user agent, analytics, metrics), and on 10.6 each call logs `__NSAutoreleaseNoPool(): ... just leaking` to standard error. The local copy asks `sw_vers` on 32-bit macOS, which is the crate's own fallback (`os-info-sw-vers-i686-macos.patch`).
  - `ring`, `mio`, `tokio`, `serial2`, `security-framework`, `webbrowser` and `os_info` are replaced by patched local copies of exactly the versions the release locks.
- `patches/older/` and `scripts/stage-older-cross.sh` make the same changes for the releases before 0.149, whose manifests and sources are arranged in too many ways for context patches. Nothing there depends on a manifest layout:
  - The replaced crates are copied from the downloaded registry at exactly the locked version, after each archive was checked against the checksum in the release's own `Cargo.lock`, and patched in place. `scripts/patch-local-crates.py` adds their `[patch.crates-io]` entries and proves that the manifest changed in no other way.
  - `webbrowser` before 1.2 gets the same `/usr/bin/open` replacement without the option it does not have yet. `aws-lc-sys` 0.37.0 (0.99 to 0.116) links and runs a test program in its build script even in a cross build; it is replaced by a copy with the fix `aws-lc-sys` made in 0.39.
  - 0.105 to 0.139 have voice input, which brings three crates that do not compile here as published: `coreaudio-sys` generates its bindings from the SDK's headers, and its users name three constants the 10.6 SDK does not have yet (two are 10.6 values under newer names, the third a flag 10.6 never sets); `mach2` 0.4 re-exports for both Intel architectures a module it only declares for the 64-bit one; `cpal` 0.15 assigns format flags, which the 10.6 headers declare in a plain enum, to an unsigned field. Each gets a patch of a few lines.
  - 0.119 to 0.139: the TUI links WebRTC through `codex-realtime-webrtc`, whose macOS backend is a prebuilt library with no 32-bit form. The crate has a path for platforms without one; `scripts/exclude-x86-from-macos-cfg.py`, the rule the latest track uses for user verification, sends this target down it.
  - 0.136 to 0.146: the MCP client's HTTP stack verifies certificates through `rustls-platform-verifier`, which hands a stapled OCSP response to the system with `SecTrustSetOCSPResponse`. That function arrived in OS X 10.9. `compat/sec_trust_ocsp.c` accepts the call and passes nothing on: the system's own evaluation of the chain, host name and dates is unchanged, and only the stapled response, which 10.6 cannot use, is not used.
  - 0.143 to 0.148 read the system proxy settings natively. They get the proxy, Rustls and autorelease-pool changes of the latest track, recut for the ways that code was arranged before 0.149 and chosen by what the tree contains. Before 0.148 the client could not be told to use Rustls at all; the patch brings that switch with it and, like upstream from 0.148, installs the Rustls crypto provider first.
  - 0.117 to 0.146: `scripts/stub-v8-for-code-mode.py` keeps the message types of `code-mode/src/runtime/mod.rs` and the signature of `spawn_runtime`, which now returns an error, and drops everything that drove an isolate. The `v8` crate becomes `patches/older/v8-stub`, which spells the few names the remaining code still mentions and keeps the real crate's dependency declarations so that the lock does not move. The rule is checked against the release's commit before anything is edited.
  - TLS, 0.42 to 0.148: `reqwest` picks a TLS backend per client, and with its default features that is the system's, which on 10.6 ends at TLS 1.0. From 0.42 the workspace also compiles Rustls into `reqwest`, which shows in the release's lock as a dependency of `reqwest` on `rustls`. `scripts/reqwest-rustls-by-default.py` rewrites two places of the local copy for 32-bit macOS only: `TlsBackend::default()` is Rustls, with a compile error where that target would be built without it, and the system's root certificates, where a release reads them, are read inside an autorelease pool. Both places are byte for byte the same in `reqwest` 0.12.15 to 0.12.28, and a copy that reads differently is refused.
  - TLS before 0.42: nothing asks `reqwest` for Rustls, and the lock names `hyper-rustls`, `rustls`, `tokio-rustls`, `rustls-pki-types` and `ring` only because `reqwest` mentions them for features that are off. `scripts/reqwest-rustls-system-roots.py` turns them on in the local copy: `default-tls`, the feature a release builds `reqwest` with, also brings `rustls-tls-manual-roots`, and the feature that selects ring no longer names `quinn` (Cargo locks a crate that an active feature so much as mentions, and HTTP/3's would arrive with everything it depends on). The default backend becomes Rustls exactly as from 0.42. No package with root certificates is locked, so a client trusts the certificates of the Mac's trust settings: the user's, the administrator's and the system's, the first of them that has a certificate deciding, read through `security-framework` the way `rustls-native-certs` reads them and inside an autorelease pool. That is what the release's own TLS would have trusted; only the protocol is another, and nothing about verification is relaxed. The three places are byte for byte the same in `reqwest` 0.12.15, 0.12.22 and 0.12.23, the versions these releases lock. A release whose lock has no Rustls to turn on is refused instead of being built with a TLS that reaches nothing. Which hosts such a client verifies depends on the Mac, because the root certificates Mac OS X 10.6 came with are from 2011. On 2026-12-02 the API host presented a chain that ends at the GlobalSign Root CA of 1998, through a cross-signature that expires in January 2028; 10.6 has that root. The sign-in host presented one that ends at ISRG Root X1, which 10.6 does not have. The Mac here has it, and Google's roots, in its System keychain with the administrator's trust settings. The device checks reach the API host. No check signs in, so the sign-in host has not been reached by a release before 0.42.
  - 0.95 to 0.148 lock the `os_info` that asks Foundation for the system version; they get the same `sw_vers` change as the latest track.
  - Every older release is compiled with the patched Rust 1.95, whatever it pins (1.88 to 1.93, or nothing), with lints that arrived since capped at warnings.
- `AWS_LC_SYS_NO_ASM=1` with `AWS_LC_SYS_CMAKE_BUILDER=0` selects AWS-LC's portable C implementation.
- The release profile uses eight code-generation units without LTO: one large unit exceeds i386 Mach-O's 24-bit scattered-relocation limit.

## Building one release

Builds run in the `docker/Dockerfile.rust-bootstrap` image with three mounts: this kit at `/kit`, a build volume at `/work`, and the OSXCross tree with the 10.6 SDK at `/mnt/d/codex-snowleopard-build`. The examples use the paths of the reference builder.

1. Patched toolchain, once per Rust release. Build the `library` alias: with `library/std` alone the sysroot has no `proc_macro` and every procedural macro fails to compile.

   ```sh
   bash /kit/scripts/build-toolchain-compat.sh /work/toolchain-compat
   cd /work/rustc-1.99.1-src && python3 x.py build \
       --config /kit/toolchains/bootstrap.rust-1.99.1.container.toml --stage 1 library
   ```

2. Download, stage and build. `CODEX_SL_TOOLCHAINS` maps each Rust pin to its patched toolchain; the scripts pick the one the release asks for.

   ```sh
   export CODEX_TAG=rust-v0.172.0 CODEX_COMMIT=3d86e43b075adeba2193ec5c22ac92f55afd82e6
   export CARGO_HOME=/work/codex-cargo-home CARGO_TARGET_DIR=/work/codex-target/$CODEX_TAG
   export CODEX_SL_TOOLCHAINS='1.95.0=/mnt/d/codex-snowleopard-build/rust-build;1.99.1=/work/rust-build,/work/official-rustup/toolchains/1.99.1-x86_64-unknown-linux-gnu/bin/cargo'
   bash /kit/scripts/stage-latest-release.sh /work/checkout   # a clean checkout of the tag
   bash /kit/scripts/build-latest-release.sh /work/checkout
   bash /kit/scripts/verify-snow-leopard-binary.sh /work/codex-target/$CODEX_TAG/i686-apple-darwin/release/codex
   ```

The build prints the path of the binary and `code-mode-host-status`. Three things it does are worth knowing:

- **The lock is derived, not resolved.** `scripts/lock-local-crates.py` takes the release's own `Cargo.lock`, drops only the registry source of the replaced crates, lets Cargo normalise the file, and then proves that nothing else moved. `cargo update -p` is not used: it re-resolves everything those crates depend on against whatever happens to be downloaded. Where staging turns on a feature that a release leaves off (Rustls before 0.42), the release's lock has the packages and lacks the edges between them. Staging declares each such edge (`codex-rs/patches/declared-lock-edges.txt`, for example `reqwest@0.12.23>rustls@0.23.29`), `scripts/lock-declared-edges.py` adds exactly those to the release's lock before the comparison and checks afterwards that each one is there. An edge nobody declared, a declared one that Cargo did not make, and any package the release did not lock still stop the build: the first build of `rust-v0.41.0` with Rustls stopped there, because the feature that selects ring names `quinn` and Cargo wanted to lock nine packages for it.
- **Memory.** The largest crate needs 7 GiB or more by itself. `scripts/memory-governor.py` lets one large compiler run alone and pauses the others while they are still small, so a high job count (`CODEX_SL_BUILD_JOBS`) is usable on a builder limited to about 11 GiB. If the kernel kills a compiler anyway, the build finishes the remaining crates with one job.
- **File times.** On a Windows drive shared into the container, timestamps that Cargo sets itself keep whole seconds only, and a second Cargo run would rebuild almost everything. The build gives all files in the target directory one common time before it reuses them.

Run a long build from a copy of the kit, not from a checkout you are editing.

## Checking and installing on the Mac

`scripts/verify-snow-leopard-binary.sh` checks a binary without the Mac: i386 Mach-O, minimum OS 10.6, only libraries the 10.6 SDK has, and none of a list of symbols that 10.6 lacks.

`scripts/run-device-checks.sh` runs the real checks from the Windows builder through PuTTY. It never authenticates: the owner opens a PuTTY window with connection sharing and logs in, and the script reuses that session. A reused session does no key exchange of its own, so the pinned fingerprint is compared with the key PuTTY has cached for the host (`scripts/putty-cached-hostkey.py`) and with the host keys the machine itself holds, before anything is sent.

```sh
CODEX_SL_DEVICE=user@mac CODEX_SL_DEVICE_HOSTKEY=SHA256:... \
    bash scripts/run-device-checks.sh path/to/codex 0.172.0 logs/0.172.0
```

It copies the candidate to `~/codex-candidates/<version>-<digest>/` and runs, with isolated homes that never touch `~/.codex`:

- the probes named in `CODEX_SL_PROBES`, built by `scripts/build-device-probes.sh`: the compatibility entry points of `compat/` and the kqueue wake forms;
- `smoke-test-on-snow-leopard.sh`: `--version` and `--help`, with loader and CPU faults classified;
- `test-tui-on-snow-leopard.sh`: the terminal UI itself, in a pseudo-terminal. The sign-in screen of a signed-out Codex has to appear and stay, its device-code entry has to obtain a one-time code from the real service and show it with its link, Escape has to lead back, and Ctrl-C has to end the process. Nothing else starts the UI: `--version`, `--help`, the login subcommands and `completion` all return before it exists, which is how a build whose UI died at its first AppKit call passed every other check. When the first screen does not come, the check also reports the Mac's load averages, free memory, swap and largest process: a release of 300 MB does not start within the 90 seconds while another job holds most of the Mac's 2 GB, which is what the first two device runs of `rust-v0.169.0` met on 2026-12-02 (the Claude Code port's own updater had 1.3 GB). Such a run says nothing about the binary and is repeated when the Mac is idle;
- `test-login-on-snow-leopard.sh`: a clean `login status`, an API-key login stored in a file, the browser sign-in waiting for its local callback (this opens the default browser once), and device authorisation reaching its polling state against the real service;
- `test-api-reach-on-snow-leopard.sh`: one request to the API with a key that is not valid, and who refused it. An HTTP 401 that names an `https://` URL means name lookup, TCP, TLS and HTTP all worked for the HTTPS client; a 401 from the WebSocket alone, or `error sending request`, fails the check. `rust-v0.23.0` says nothing at all when its key is refused: its request loop asks again at once and without an end (0.24.0 stops at its retry limit). For that release the answer is read from the line the client logs for each response when it is asked to (`RUST_LOG=error,codex_core::client=trace`), and Codex is stopped at the first one; any other release that stays silent until the limit is asked once more in the same way. No other check sends a request to the API, which is how binaries that could not reach it passed all of them;
- `test-completion-on-snow-leopard.sh`: shell completion output, and that the process exits afterwards (it is given two minutes).

No check completes a sign-in: nobody uses the one-time codes, and signing in to an account is the owner's step. What each check printed stays on the Mac under the candidate's `logs/`; the builder keeps a redacted copy and the digest the Mac computed for each file.

`scripts/automation/record-physical-canary.py` turns such a run and the record of the build (the ledger row of a batch, or the build receipt of a monitor run) into release-state records and a physical receipt. It writes nothing unless that record, the archived binary, the file the Mac checked, the machine and every check agree, and unless the run includes the request to the API. `import-physical-canary-gates.py` makes the receipt of a recipe's canary that recipe's gate. `scripts/automation/built-without-receipt.py KIT LEDGER` lists the builds of a batch that still wait for such a run: those made with the recipe the registry names today, and no others.

With `--install DIR`, and only after every check passed, it copies the currently installed binary back to `DIR`, compares digests, switches `~/.local/bin/codex` to the candidate with `install-on-snow-leopard.sh`, and confirms from a new login shell that `codex` is the candidate. Earlier versions stay on the Mac beside it, and so does an earlier build of the same version: the second build of a release goes into `v<version>-<first twelve digits of its SHA-256>`. Settings, credentials and history are not touched.

## Every release

The latest-track scripts stage all 42 final releases from 0.149.0 to 0.172.0. `scripts/survey-latest-stageability.sh` records, per release, the Rust pin, the locked versions of the replaced crates, and which patch variants apply; `scripts/automation/make-latest-recipes.py` turns releases that share all of that into one recipe each, with every script and patch pinned by digest.

`scripts/automation/backport-batch.py` builds a list of releases one after another through the same steps the monitor uses and appends one row per release to a ledger: commit, recipe, result, binary digest, verification level, or the step that failed and its first error. Checkouts and intermediate objects are removed after each release; the binaries are kept under `<work root>/artifacts/`. Nothing in the batch touches the Mac. A release whose compiler died on a signal is recorded as failed and built once more straight away; the ledger keeps both rows.

The older track covers the 145 final releases before 0.149. `scripts/survey-older-stageability.sh` asks `stage-older-cross.sh --print-selection` for each one; that reads nothing but the release's commit, so the whole survey takes five minutes and checks nothing out. `rust-release-older-layouts.tsv` is its result: all 145 stage. `scripts/automation/make-older-recipes.py` groups them into 26 recipes. `rust-v0.11.0`, the first release that was backported, is one of them since 2026-12-02: the reviewed recipe that built it (`scripts/recipes/family-02-2350987e`) has no TLS that 10.6 can still use, and is kept as history without an entry in the registry. A recipe of this track pins the patches its own releases take and no others, so work on one group does not change the recipes of the rest.

One release of the track is built like this:

```sh
export CODEX_TAG=rust-v0.63.0 CODEX_COMMIT=$(git -C /work/checkout rev-parse HEAD)
export CARGO_HOME=/work/older/cargo-home CARGO_TARGET_DIR=/work/older/target/$CODEX_TAG
export CODEX_SL_TOOLCHAINS='1.95.0=/mnt/d/codex-snowleopard-build/rust-build'
bash /kit/scripts/stage-older-release.sh /work/checkout      # a clean checkout of the tag
bash /kit/scripts/build-older-cross.sh --check /work/checkout   # optional: type-check only, every failing crate
bash /kit/scripts/build-older-cross.sh /work/checkout
```

The early releases are small: 0.3.0 builds in seven minutes in a 3 GiB container. From about 0.117 a release needs as much memory as the latest ones. `rust-v0.4.0` and `rust-v0.11.0` were first built with the two family recipes (`scripts/stage-family-0N-cross.sh`, `scripts/build-family-cross.sh` and a reviewed lock patch per release). Those binaries ran on the Mac before the checks sent a request to the API, and they cannot reach the service.

`scripts/build-snow-leopard.sh` and the patch directories outside `patches/latest` and `patches/families` are the first, Rust 1.78-era backport of commit `31d0d7a305305ad557035a2edcab60b6be5018d8`. It is kept as a small known baseline and is not evidence for any release.

## New-release automation

`.github/workflows/codex-new-release.yml` runs every six hours and on demand.

1. **Detect** (hosted runner): inventory and classify the official tags, compare them with the stored state, and queue what is new. Only final releases are queued by default (`CODEX_SL_QUEUE_POLICY`, `stable` or `all`); any tag can be built by naming it as `target_ref`. A tag whose object or commit changed stops the run.
2. **Route**: each queued release needs a recipe from `scripts/automation/backport-recipes.json` whose family matches. A recipe lists the releases it was written for; the newest recipe of a family also takes later final releases of that family (`follows_family`). A release with no matching recipe, an unknown family, or a recipe whose physical canary is missing is parked for review, and the others go on. Parked releases are routed again when the registry changes.
3. **Backport** (self-hosted builder): `scripts/automation/run-backport-release.sh` re-checks the recipe's digests, fetches the exact tag, stages, builds, verifies and archives. The result is a build receipt; the release is `awaiting_physical` until a receipt from the Mac is imported.
4. **Finalize**: reconcile receipts and store the state for the next run.

`scripts/automation/start-runner.sh OWNER/REPO` starts the builder as a container that sees only the build volume. Repository variables: `CODEX_SL_RUNNER_LABEL`, `CODEX_SL_UPSTREAM_REPO`, `CODEX_SL_WORK_ROOT`, `CODEX_SL_TARGET_ROOT`, `CODEX_SL_AUTOBUILD=true` to let scheduled runs build, and `CODEX_SL_BUILD_SLOT_LOCK`.

**Large builds take turns.** A release of the latest track needs most of the builder's memory, and the builder shares its machine with the batches that build the old releases again. `run-backport-release.sh`, which the workflow and the batches both go through, waits for the lock file named in `CODEX_SL_BUILD_SLOT_LOCK` before it stages and compiles. So the builder and the batch for the large releases each have the whole allowance and never use it at once: a release that appears while a batch runs waits for at most the one build in progress. The lock is tied to the build's processes; a build that fails or is killed frees it.

**Completing a release** is the one step that needs the owner, because it needs the Mac. For the binary a run built (its artifact `codex-snow-leopard-...`, with the build log, and its build receipt `codex-release-receipt-build-...`):

```sh
# 1. The receipt must name the inventory the monitor holds now. The builder's
#    binaries have a state database of their own that follows that inventory.
db=artifacts/monitor-bridge/release-state.sqlite3
gh run download RUN --name codex-release-monitor-state --dir state
[ -f "$db" ] || python3 scripts/release-state.py init --db "$db"
python3 scripts/release-state.py import --db "$db" state/inventory.tsv
# 2. Run the checks on the Mac ("Checking and installing on the Mac"), then
#    record them against the build receipt.
python3 scripts/automation/record-physical-canary.py --ref rust-vX.Y.Z --db "$db" \
    --build-receipt receipt.json --artifact codex --build-log backport.log \
    --device-logs LOG_DIR --receipt physical.json
# 3. Hand the receipt to the monitor; nothing is built.
gh workflow run codex-new-release.yml -f dry_run=false -f run_backport=false \
    -f physical_receipt_base64="$(base64 -w0 physical.json)"
```

The monitor accepts the receipt only for the binary its own run built, from the recipe that run used, and for the inventory it holds: if upstream has tagged anything in between, the run fails and steps 1 to 3 are repeated. Importing an inventory carries the recorded runs over to it and checks their files again, so the binaries recorded in that database have to stay where they were. That is also why it is not the database of the batches (`artifacts/release-state.sqlite3`): that one holds the binary each batch built, which for a release built twice is another file, and the recorder refuses to record a second build of a release over a completed run of another.

The deployed workflow was exercised on 2026-11-30 and 2026-12-01 with these runs:

| Run | What it did | Result |
| --- | --- | --- |
| `46443592915` | First run: inventory and classify 1,549 tags on a hosted runner | All recorded as the baseline; nothing queued. Detection took 2.5 minutes |
| `46444877281` | Replay `rust-v0.11.0`, the one release whose recipe has a canary | Built on the self-hosted builder in 30 minutes; artifact SHA-256 `660dcc106e52177a377161ae6853a0d03588dc4beee851e1a1d5158a9f223552`, the same file a local batch build produced; state `awaiting_physical` |
| `46451305146` | Dispatch `rust-v0.172.0`, whose recipe has no canary yet | Routed to its recipe, parked as `canary_required`, run succeeded without building |
| `46609420044` | Scheduled run | Found seven new prerelease tags and recorded them without queueing them; routed the still pending `rust-v0.172.0`, still `canary_required`; nothing built |
| `46625865015` | Dispatch `rust-v0.172.0` after its recipe's canary had run on the Mac | Routed `ready`; built on the self-hosted builder in 72 minutes with the patched Rust 1.99.1; 341,356,916 bytes, SHA-256 `fc24b23b25d726249096b303d66c83c96674ec67f43949d504363ba600ef6128`, the same digest in the build receipt, in the uploaded artifact and on the build volume; state `awaiting_physical` |
| `46641034780` | Import the receipt of that binary's run on the Mac (probes, version, help, terminal UI, sign-in checks without the browser step, completion) | Receipt accepted against the build receipt and the inventory; `rust-v0.172.0` is `complete` in the stored state; nothing built |
| `46643897399` | Import the receipt of the Mac run of the `rust-v0.11.0` binary that run `46444877281` built | `rust-v0.11.0` is `complete`; no release is left `awaiting_physical` |
| `46644500788` | Dispatch `rust-v0.4.0` while a batch held the build slot | The builder waited 2,384 seconds for the slot and took it when the batch's build ended. The build then failed at once, `stage-older-release.sh: Permission denied`: the stage and build steps of the older track had been committed without the executable bit, which the batches, running from a copy on a Windows drive, never noticed. The release was stored as `pending` |
| `46652157631` | Run without a target, after the fix | Picked up the pending `rust-v0.4.0` by itself, waited 4,386 seconds for the slot while the batch built `rust-v0.170.0`, built in 4.5 minutes while the batch waited in turn; SHA-256 `f75dc86fd91b689e23d41fec8e1c9da7ef22b53702d5d1cea9bcbafa7354eec5`; state `awaiting_physical` |
| `46668193822` | Import the receipt of that binary's run on the Mac | `rust-v0.4.0` is `complete` |

The builder's `rust-v0.172.0` is not the file the batch built and the Mac has installed (`5ed7bbb0...`): the two have the same size and the same load commands, and differ because the path of the target directory, which the builder and the batches each have their own, reaches the binary through generated sources. The builder's `rust-v0.4.0` differs from the batch's because the two have different Cargo homes, and the source paths of the dependencies are in the binary 1,216 times. Each of these files was run on the Mac. `rust-v0.11.0`, which the builder and a batch built with the same Cargo home, came out identical: that release has no path of the target directory in it.

After its uploads the build job removes the checkout and the intermediate objects of its release (`scripts/automation/clean-backport-work.sh`), also when the build failed; the archived binary and its manifest stay under the work root.

A scheduled run costs about three minutes of hosted-runner time, four times a day.

The automation never installs anything on the Mac. A new build becomes the default `codex` only through `run-device-checks.sh --install`, run by the owner.

Credentials, Apple SDKs, cached crates, build outputs, and generated binaries stay outside this repository.

## Tests

```sh
python -m unittest discover -s tests -p 'test_*.py'
```

The memory-governor and installer tests need Linux and are skipped elsewhere; run them in the builder image. The test that compiles the V8 stand-in needs a `rustc` on the path. On Windows the scripts' `python3` must be Python 3.11 or newer.
