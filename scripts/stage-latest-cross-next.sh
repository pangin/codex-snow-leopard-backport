#!/usr/bin/env bash
set -euo pipefail

mode=full
if [[ $# -eq 2 && ( "$1" == "--print-patch-selection" || "$1" == "--source-only" ) ]]; then
    mode=$1
    checkout_arg=$2
elif [[ $# -eq 1 ]]; then
    checkout_arg=$1
else
    echo "usage: $0 [--print-patch-selection | --source-only] /path/to/codex-checkout" >&2
    exit 2
fi

codex_root=$(cd -- "$checkout_arg" && pwd -P)
script_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd -P)
codex_rs="$codex_root/codex-rs"
expected_tag=${CODEX_TAG:-rust-v0.155.1}
expected_commit=${CODEX_COMMIT:-be2951ea34f0d295ed0becf97079f92fa5f6950e}
cargo_home=${CARGO_HOME:-"${HOME}/.cargo"}
registry_root="$cargo_home/registry/src"

select_compatibility_patches() {
    local source_root=$1
    local legacy_process=false
    local modern_process=false
    local macos_child_process=false
    local launchers=0
    local auth_source="$source_root/login/src/auth/default_client.rs"
    local client_builder="$source_root/http-client/src/client_builder.rs"
    local http_modules="$source_root/http-client/src/lib.rs"

    # Each release has at most one native child launcher, and the file it
    # lives in names the layout.
    if [[ -f "$source_root/rmcp-client/src/macos_stdio.rs" ]]; then
        legacy_process=true
        launchers=$((launchers + 1))
    fi
    if [[ -f "$source_root/utils/pty/src/posix_child.rs" ]]; then
        modern_process=true
        launchers=$((launchers + 1))
    fi
    if [[ -f "$source_root/utils/pty/src/macos_child.rs" ]]; then
        macos_child_process=true
        launchers=$((launchers + 1))
    fi
    if [[ "$launchers" -eq 1 && "$legacy_process" == true ]]; then
        snow_leopard_api_patch="$script_root/patches/latest/codex-snow-leopard-api.patch"
    elif [[ "$launchers" -eq 1 && "$modern_process" == true ]]; then
        snow_leopard_api_patch="$script_root/patches/latest/codex-snow-leopard-api-modern.patch"
    elif [[ "$launchers" -eq 1 && "$macos_child_process" == true ]]; then
        snow_leopard_api_patch="$script_root/patches/latest/codex-snow-leopard-api-macos-child.patch"
    elif [[ "$launchers" -eq 0 && -f "$source_root/http-client/src/outbound_proxy/macos.rs" ]] &&
         ! grep -rqs --include='*.rs' posix_spawn_file_actions_addchdir_np "$source_root"; then
        # Before Codex spawned children natively, the system proxy lookup was
        # the only code naming an API that Mac OS X 10.6 lacks.
        snow_leopard_api_patch="$script_root/patches/latest/codex-snow-leopard-api-proxy-only.patch"
    else
        echo "unsupported or ambiguous Codex process-launch source layout for $expected_tag" >&2
        return 1
    fi

    if [[ ! -f "$auth_source" ]]; then
        echo "missing Codex authentication client source for $expected_tag" >&2
        return 1
    fi
    local legacy_auth=false
    local modern_auth=false
    grep -Fq '.http_client_factory()' "$auth_source" && legacy_auth=true
    grep -Fq '.authentication_factory(endpoint)' "$auth_source" && modern_auth=true
    if [[ "$modern_auth" == true ]]; then
        rustls_auth_patch="$script_root/patches/latest/codex-snow-leopard-rustls-auth-modern.patch"
    elif [[ "$legacy_auth" == true ]]; then
        rustls_auth_patch="$script_root/patches/latest/codex-snow-leopard-rustls-auth.patch"
    else
        echo "unsupported Codex authentication client layout for $expected_tag" >&2
        return 1
    fi

    if [[ ! -f "$client_builder" ]]; then
        echo "missing Codex HTTP client builder source for $expected_tag" >&2
        return 1
    fi
    if [[ -f "$source_root/http-client/src/client_tls.rs" ]]; then
        if ! grep -Fq 'TransportClient::new' "$client_builder"; then
            echo "unsupported modern Codex HTTP client layout for $expected_tag" >&2
            return 1
        fi
        if [[ -f "$source_root/http-client/src/native_roots.rs" ]]; then
            if grep -Fxq 'mod header_map;' "$http_modules" 2>/dev/null; then
                # From 0.175 the module this patch adds goes after header_map.
                autorelease_patch="$script_root/patches/latest-next/codex-macos-autorelease-pool-header-map.patch"
            elif [[ -f "$http_modules" ]] && ! grep -Fxq 'mod openai_endpoints;' "$http_modules"; then
                # 0.164 and 0.165 declare one module fewer next to the one
                # this patch adds; the change itself is the same.
                autorelease_patch="$script_root/patches/latest/codex-macos-autorelease-pool-native-roots-early.patch"
            else
                autorelease_patch="$script_root/patches/latest/codex-macos-autorelease-pool-native-roots.patch"
            fi
        else
            autorelease_patch="$script_root/patches/latest/codex-macos-autorelease-pool-modern.patch"
        fi
    else
        if ! grep -Fq 'HttpClient::from_parts' "$client_builder"; then
            echo "unsupported legacy Codex HTTP client layout for $expected_tag" >&2
            return 1
        fi
        if grep -Fxq 'mod network_policy;' "$http_modules" 2>/dev/null; then
            # 0.156 declares one module more next to the one this patch adds.
            autorelease_patch="$script_root/patches/latest/codex-macos-autorelease-pool-network-policy.patch"
        else
            autorelease_patch="$script_root/patches/latest/codex-macos-autorelease-pool.patch"
        fi
    fi

    verification_rewrite=false
    if [[ ! -e "$source_root/user-verification" ]]; then
        # Releases that predate the crate have nothing to exclude.
        verification_selection=none
        verification_patches=()
    elif [[ -f "$source_root/user-verification/src/platform_macos/enrollment_diagnostics.rs" ]]; then
        verification_selection=i686-patch
        verification_patches=(
            "$script_root/patches/latest/codex-snow-leopard-user-verification-i686.patch"
        )
    elif grep -q '^block2 = ' "$source_root/user-verification/Cargo.toml" 2>/dev/null; then
        # Between the two patched layouts the crate needs the same edit as
        # the i686 patch, whose context lines do not match. Apply it by rule.
        verification_selection=cfg-rule
        verification_patches=()
        verification_rewrite=true
    else
        verification_selection=feature-patches
        verification_patches=(
            "$script_root/patches/latest/codex-snow-leopard-user-verification.patch"
            "$script_root/patches/latest/codex-snow-leopard-user-verification-modules.patch"
        )
    fi

    # From 0.157 the terminal UI starts a shared background server by default
    # and installs it from "this CLI's complete package". A single ported
    # binary is not such a package, and the UI ends with that error before
    # its first screen. Where the default is on it is turned off for 32-bit
    # macOS, and the UI runs its server in-process, as with --no-daemon.
    local daemon_default
    daemon_default=$(awk '
        /id: Feature::DaemonAutoStart,/ { inside = 1; next }
        inside && /default_enabled:/ {
            sub(/^.*default_enabled: */, ""); sub(/,.*$/, ""); print; exit
        }
        inside && /^    },/ { exit }
    ' "$source_root/features/src/lib.rs" 2>/dev/null || true)
    daemon_patches=()
    case "$daemon_default" in
        true)
            daemon_auto_start=default-off
            daemon_patches=(
                "$script_root/patches/latest/codex-disable-daemon-auto-start-i686-macos.patch"
            )
            ;;
        false)
            daemon_auto_start=none
            ;;
        "")
            if grep -rqs --include='*.rs' 'codex_app_server_daemon::start' "$source_root/tui/src"; then
                echo "the terminal UI of $expected_tag starts a background server that no known feature turns off" >&2
                return 1
            fi
            daemon_auto_start=none
            ;;
        *)
            echo "unsupported default for the background server of $expected_tag: $daemon_default" >&2
            return 1
            ;;
    esac

    # mio's Darwin waker. Up to 1.2.0 it registers an EVFILT_USER event once
    # and triggers it on every wake, which Mac OS X 10.6 handles. 1.2.4 adds
    # a one-shot event and triggers it in the same change; 10.6 does not
    # trigger in the change that adds, so every other wake is lost and a
    # Tokio runtime stalls whenever the lost one was the only one. A version
    # that is not listed has to be read before anything is built with it.
    local locked_mio
    locked_mio=$(awk '
        $0 == "name = \"mio\"" { found = 1; next }
        found && /^version = / { gsub(/^version = "|"$/, ""); print }
        { found = 0 }
    ' "$source_root/Cargo.lock" 2>/dev/null | paste -sd, -)
    case "$locked_mio" in
        1.2.0) mio_waker=none ;;
        1.2.4) mio_waker=wake-twice ;;
        *)
            echo "unsupported mio for $expected_tag: '$locked_mio'; read how its Darwin waker wakes before building with it" >&2
            return 1
            ;;
    esac

    # Every HTTP client starts with the system's TLS, which on Mac OS X 10.6
    # ends at version 1.0: no request reaches the service, and only the
    # WebSocket transport, which has its own TLS, still connects. The rule
    # sends 32-bit macOS down the release's own Rustls path. It refuses a
    # client builder it was not written for, and so does the staging.
    local rustls_rule
    if ! rustls_rule=$(python3 "$script_root/scripts/use-rustls-by-default.py" --check \
            "$source_root/http-client" 2>&1); then
        echo "the HTTP client of $expected_tag does not choose its TLS stack the way the Rustls rule expects: ${rustls_rule#use-rustls-by-default: }" >&2
        return 1
    fi
    default_tls=rustls

    # Two things the binary needs that Mac OS X 10.6's C library lacks.
    # From 0.174 the CLI links rustix's readlinkat, and 10.6 has none of the
    # *at file functions: the link fails with an undefined _readlinkat. And
    # the standard library clones descriptors with fcntl F_DUPFD_CLOEXEC
    # (10.7); from 0.175 `codex exec` clones stdout and stderr when it
    # starts, and 10.6's ENOTTY ended it before its first request. The patch
    # gives the CLI its own readlinkat and an fcntl that duplicates with
    # F_DUPFD and then sets FD_CLOEXEC. It goes next to a module the CLI has
    # declared since before 0.173, and a release without it is read first.
    if ! grep -Fxqs 'mod daemon_update_tests;' "$source_root/cli/src/main.rs"; then
        echo "the CLI of $expected_tag has no place the C library patch was written for" >&2
        return 1
    fi
    libc_patch="$script_root/patches/latest-next/codex-snow-leopard-libc-i686-macos.patch"

    # The update check asks GitHub for the latest openai/codex release, and
    # the notice sends the reader there; none of those builds runs on 10.6.
    # The rule points both at this kit's own releases. It knows every
    # literal it rewrites and refuses a release where one differs.
    local feed_rule
    if ! feed_rule=$(python3 "$script_root/scripts/use-snow-leopard-release-feed.py" --check \
            "$source_root" 2>&1); then
        echo "the update check of $expected_tag is not the one the release feed rule was written for: ${feed_rule#use-snow-leopard-release-feed: }" >&2
        return 1
    fi

    # Questions the TUI asks macOS through AppKit or Foundation when it
    # starts. Two of them use selectors that Mac OS X 10.6 does not have,
    # which raises an Objective-C exception that ends the process, and none
    # runs inside an autorelease pool. Each file has a fallback for platforms
    # it cannot ask, and 32-bit macOS is sent there.
    native_probe_files=()
    local probe
    for probe in \
        "system_motion.rs:accessibilityDisplayShouldReduceMotion" \
        "screen_reader.rs:isVoiceOverEnabled" \
        "clock_format.rs:NSDateFormatter"; do
        if grep -Fqs -- "${probe#*:}" "$source_root/tui/src/${probe%%:*}"; then
            native_probe_files+=("src/${probe%%:*}")
        fi
    done
    # A selector that 10.6 lacks is found by neither the compiler nor the
    # linker, only by the Mac. So every other place where the workspace
    # itself speaks Objective-C has to be one that was read for 10.6, and a
    # new one stops the staging.
    local objc_site
    while IFS= read -r objc_site; do
        case "$objc_site" in
            user-verification/*) continue ;;  # not built for this target
            */tests/*|*_tests.rs) continue ;;
            tui/src/clipboard_paste/macos.rs) continue ;;  # 10.6 API, in its own pool
        esac
        if [[ "$objc_site" == tui/src/* &&
              " ${native_probe_files[*]-} " == *" src/${objc_site#tui/src/} "* ]]; then
            continue
        fi
        echo "unreviewed Objective-C call site for $expected_tag: codex-rs/$objc_site" >&2
        return 1
    done < <(cd -- "$source_root" && grep -rlE --include='*.rs' 'objc2(_[a-z_]+)?::|msg_send!' . |
        sed 's#^\./##' | LC_ALL=C sort)
}

if [[ "$mode" == "--print-patch-selection" ]]; then
    select_compatibility_patches "$codex_rs"
    printf 'snow_leopard_api_patch=%s\n' "$(basename -- "$snow_leopard_api_patch")"
    printf 'rustls_auth_patch=%s\n' "$(basename -- "$rustls_auth_patch")"
    printf 'autorelease_patch=%s\n' "$(basename -- "$autorelease_patch")"
    printf 'libc_patch=%s\n' "$(basename -- "$libc_patch")"
    printf 'verification=%s\n' "$verification_selection"
    printf 'daemon_auto_start=%s\n' "$daemon_auto_start"
    printf 'mio_waker=%s\n' "$mio_waker"
    printf 'default_tls=%s\n' "$default_tls"
    printf 'native_probes=%s\n' "$(IFS=+; echo "${native_probe_files[*]-}" | sed 's/^$/none/')"
    exit 0
fi

if ! git -C "$codex_root" rev-parse --is-inside-work-tree >/dev/null 2>&1 ||
   [[ ! -f "$codex_rs/Cargo.toml" ]]; then
    echo "not a Codex checkout: $codex_root" >&2
    exit 2
fi

if [[ -n "$(git -C "$codex_root" status --porcelain --untracked-files=normal)" ]]; then
    echo "refusing to stage over an already modified checkout" >&2
    exit 1
fi

actual_commit=$(git -C "$codex_root" rev-parse HEAD)
if [[ "$actual_commit" != "$expected_commit" ]]; then
    echo "expected $expected_tag commit $expected_commit, found $actual_commit" >&2
    exit 1
fi

stage_source() {
    local source_patch
    for source_patch in \
        "$script_root/patches/latest/codex-i686-source.patch" \
        "$snow_leopard_api_patch" \
        "${verification_patches[@]}" \
        "$rustls_auth_patch" \
        "$autorelease_patch" \
        "$libc_patch" \
        "$script_root/patches/latest/codex-disable-code-mode-host-i686-macos.patch" \
        "${daemon_patches[@]}" \
        "$script_root/patches/latest/aws-lc-no-asm-profile.patch" \
        "$script_root/patches/latest/manifest-serial2.patch" \
        "$script_root/patches/latest/manifest-legacy-crates.patch" \
        "$script_root/patches/latest/manifest-webbrowser.patch" \
        "$script_root/patches/latest/manifest-os-info.patch"; do
        git -C "$codex_root" apply --check "$source_patch"
        git -C "$codex_root" apply "$source_patch"
    done
    if [[ "$verification_rewrite" == true ]]; then
        python3 "$script_root/scripts/exclude-x86-from-macos-cfg.py" \
            "$codex_rs/user-verification"
    fi
    if [[ "${#native_probe_files[@]}" -gt 0 ]]; then
        python3 "$script_root/scripts/exclude-x86-from-macos-files.py" \
            "$codex_rs/tui" "${native_probe_files[@]}"
    fi
    # After the patches: one of them adds to the client builder too.
    python3 "$script_root/scripts/use-rustls-by-default.py" "$codex_rs/http-client"
    python3 "$script_root/scripts/use-snow-leopard-release-feed.py" "$codex_rs"
}

select_compatibility_patches "$codex_rs"
if [[ "$mode" == "--source-only" ]]; then
    stage_source
    echo "applied Snow Leopard source patches in $codex_root"
    exit 0
fi

# The build binds the release's lock to the local crates by name and version,
# so each one must be the version this release locks.
release_lock=$(git -C "$codex_root" show "${expected_commit}:codex-rs/Cargo.lock")
locked_versions() {
    awk -v name="$1" '
        $0 == "name = \"" name "\"" { found = 1; next }
        found && /^version = / { gsub(/^version = "|"$/, ""); print }
        { found = 0 }
    ' <<< "$release_lock"
}
require_locked() {
    if ! locked_versions "$1" | grep -Fxq -- "$2"; then
        echo "$expected_tag does not lock $1 $2, which this recipe replaces" >&2
        exit 1
    fi
}
# The crate patches and the kit's own copies are written for these versions.
require_locked ring 0.17.14
require_locked security-framework 2.11.1
require_locked tokio 1.52.3
require_locked serial2 0.2.33
require_locked webbrowser 1.2.4
require_locked os_info 3.14.0
# The mio patch is known to apply to 1.2.0 and 1.2.4; use the locked release.
mio_version=$(locked_versions mio)
if [[ ! "$mio_version" =~ ^1\.2\.[0-9]+$ ]]; then
    echo "expected one locked mio 1.2 release at $expected_tag, found: ${mio_version//$'\n'/ }" >&2
    exit 1
fi

find_crate() {
    local package=$1
    local match
    match=$(find "$registry_root" -type d -path "*/$package" -print -quit 2>/dev/null || true)
    if [[ -z "$match" ]]; then
        echo "missing cached crate $package; run cargo fetch first" >&2
        exit 1
    fi
    printf '%s\n' "$match"
}

stage_crate() {
    local package=$1
    local name=$2
    local source
    local destination="$codex_rs/patches/$name"
    source=$(find_crate "$package")
    case "$destination" in
        "$codex_rs"/patches/*) ;;
        *) echo "invalid staging path: $destination" >&2; exit 1 ;;
    esac
    rm -rf -- "$destination"
    cp -R -- "$source" "$destination"
}

mkdir -p -- "$codex_rs/patches"
stage_crate ring-0.17.14 ring
stage_crate security-framework-2.11.1 security-framework
stage_crate "mio-$mio_version" mio
stage_crate tokio-1.52.3 tokio
stage_crate os_info-3.14.0 os_info

rm -rf -- "$codex_rs/patches/serial2"
cp -R -- "$script_root/patches/latest/serial2" "$codex_rs/patches/serial2"
rm -rf -- "$codex_rs/patches/webbrowser"
cp -R -- "$script_root/patches/latest/webbrowser" "$codex_rs/patches/webbrowser"
cp -- "$script_root/patches/security-framework/src/secure_transport.rs" \
    "$codex_rs/patches/security-framework/src/secure_transport.rs"

patch -d "$codex_rs/patches/ring" -p1 < \
    "$script_root/patches/latest/ring-i686-apple-darwin.patch"
patch -d "$codex_rs/patches/mio" -p1 < \
    "$script_root/patches/latest/mio-fdupfd-snow-leopard.patch"
# The waker patch is written against the one-shot wake and applied without
# fuzz; a copy that was expected to wake the old way must really do so.
if [[ "$mio_waker" == wake-twice ]]; then
    patch --fuzz=0 --no-backup-if-mismatch -d "$codex_rs/patches/mio" -p1 < \
        "$script_root/patches/latest/mio-wake-twice-snow-leopard.patch"
elif grep -Fq 'libc::EV_ADD | libc::EV_ONESHOT' \
        "$codex_rs/patches/mio/src/sys/unix/selector/kqueue.rs"; then
    echo "mio $mio_version wakes with a one-shot event, which Mac OS X 10.6 loses every other time" >&2
    exit 1
fi
patch -d "$codex_rs/patches/tokio" -p1 < \
    "$script_root/patches/latest/tokio-fdupfd-snow-leopard.patch"
# os_info reads the system version through Foundation, from whichever thread
# asks first and without an autorelease pool; on Mac OS X 10.6 every such
# call logs a leak to standard error. 32-bit macOS asks sw_vers instead.
patch --fuzz=0 --no-backup-if-mismatch -d "$codex_rs/patches/os_info" -p1 < \
    "$script_root/patches/latest/os-info-sw-vers-i686-macos.patch"

stage_source

echo "staged Snow Leopard patches in $codex_root"
echo "the build script will refresh Cargo.lock offline for the local crate patches"
