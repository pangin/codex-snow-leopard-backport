from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
PATCH_ROOT = ROOT / "patches" / "latest"
AUTORELEASE_PATCH = PATCH_ROOT / "codex-macos-autorelease-pool-modern.patch"
NATIVE_ROOTS_PATCH = PATCH_ROOT / "codex-macos-autorelease-pool-native-roots.patch"
VERIFICATION_I686_PATCH = PATCH_ROOT / "codex-snow-leopard-user-verification-i686.patch"
API_PATCH = PATCH_ROOT / "codex-snow-leopard-api-modern.patch"
RUSTLS_AUTH_PATCH = PATCH_ROOT / "codex-snow-leopard-rustls-auth-modern.patch"
STAGE = ROOT / "scripts" / "stage-latest-cross.sh"


EXPECTED_PATCH_PATHS = {
    AUTORELEASE_PATCH: {
        "codex-rs/http-client/src/lib.rs",
        "codex-rs/http-client/src/macos_autorelease.rs",
        "codex-rs/http-client/src/outbound_proxy/macos.rs",
        "codex-rs/http-client/src/custom_ca.rs",
        "codex-rs/http-client/src/client_builder.rs",
    },
    API_PATCH: {
        "codex-rs/utils/pty/src/posix_child.rs",
        "codex-rs/http-client/src/outbound_proxy/macos.rs",
    },
    RUSTLS_AUTH_PATCH: {
        "codex-rs/http-client/src/client_builder.rs",
        "codex-rs/login/src/auth/default_client.rs",
    },
    VERIFICATION_I686_PATCH: {
        "codex-rs/user-verification/Cargo.toml",
        "codex-rs/user-verification/src/lib.rs",
        "codex-rs/user-verification/src/lifecycle_lock.rs",
        "codex-rs/user-verification/src/platform_macos.rs",
    },
}
EXPECTED_PATCH_PATHS[NATIVE_ROOTS_PATCH] = EXPECTED_PATCH_PATHS[AUTORELEASE_PATCH] | {
    "codex-rs/http-client/src/native_roots.rs"
}


# The part of the release's client builder that chooses the TLS stack, as
# every release from 0.148 has it.
CLIENT_BUILDER_TLS = """
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum TlsBackend {
    TransportDefault,
    Rustls,
}

impl HttpClientBuilder {
    fn base_reqwest_builder(self) -> reqwest::ClientBuilder {
        let mut builder = reqwest::Client::builder();
        if self.tls_backend == TlsBackend::Rustls || self.tls.client_identity.is_some() {
            ensure_rustls_crypto_provider();
            builder = builder.use_rustls_tls();
        }
        builder
    }
}

impl Default for HttpClientBuilder {
    fn default() -> Self {
        Self {
            request_logging: RequestLogging::Enabled,
            tls_backend: TlsBackend::TransportDefault,
            tls: HttpClientTlsConfig::default(),
        }
    }
}
"""


def added_lines(patch: str) -> str:
    return "\n".join(
        line[1:]
        for line in patch.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )


def deleted_lines(patch: str) -> list[str]:
    return [
        line[1:].strip()
        for line in patch.splitlines()
        if line.startswith("-") and not line.startswith("---")
    ]


class LatestModernPatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fixture_root = (
            ROOT / "tests" / f".modern-patch-test-{uuid.uuid4().hex}"
        )
        self.fixture_root.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.fixture_root)

    def test_modern_patches_are_well_formed_and_path_scoped(self) -> None:
        for patch_path, expected_paths in EXPECTED_PATCH_PATHS.items():
            with self.subTest(patch=patch_path.name):
                process = subprocess.run(
                    ["git", "apply", "--numstat", "--", str(patch_path)],
                    cwd=ROOT,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(process.returncode, 0, process.stderr)
                numstat_paths = {
                    line.split("\t", 2)[2]
                    for line in process.stdout.splitlines()
                    if line.strip()
                }
                self.assertEqual(numstat_paths, expected_paths)

                patch = patch_path.read_text(encoding="utf-8")
                headers = re.findall(
                    r"^diff --git a/(\S+) b/(\S+)$", patch, flags=re.MULTILINE
                )
                self.assertTrue(headers)
                self.assertEqual({right for _left, right in headers}, expected_paths)
                for left, right in headers:
                    self.assertEqual(left, right)
                    self.assertFalse(left.startswith("/"))
                    self.assertNotIn("..", Path(left).parts)

    def test_modern_autorelease_patch_is_call_scoped_and_preserves_errors(self) -> None:
        patch = AUTORELEASE_PATCH.read_text(encoding="utf-8")
        added = added_lines(patch)

        self.assertIn('#[link(name = "objc")]', added)
        self.assertIn("fn autorelease_pool_push() -> *mut c_void;", added)
        self.assertIn("fn autorelease_pool_pop(context: *mut c_void);", added)
        self.assertIn("impl Drop for AutoreleasePool", added)
        self.assertIn("if !self.0.is_null()", added)
        self.assertIn("unsafe { autorelease_pool_pop(self.0) }", added)
        self.assertIn("f: impl FnOnce() -> T", added)
        self.assertIn("with_autorelease_pool(|| resolve_inner(request_url, origin))", added)
        self.assertIn("with_autorelease_pool(|| configuration_inner(request_url))", added)
        self.assertIn("with_autorelease_pool(|| builder.build())", added)
        self.assertIn(".map_err(BuildRouteAwareHttpClientError::ExplicitTls)?", patch)
        self.assertNotIn("danger_accept_invalid", patch)
        self.assertNotIn("dangerous()", patch)
        self.assertNotIn("mem::forget", patch)
        self.assertNotIn("ManuallyDrop", patch)

    def test_modern_api_patch_disables_only_unavailable_snow_leopard_apis(self) -> None:
        patch = API_PATCH.read_text(encoding="utf-8")
        added = added_lines(patch)

        self.assertIn('cfg(all(target_os = "macos", target_arch = "x86"))', added)
        self.assertIn(
            'cfg(not(all(target_os = "macos", target_arch = "x86")))', added
        )
        self.assertIn("let _ = request;", added)
        self.assertIn("Ok(None)", added)
        self.assertGreaterEqual(added.count('cfg(not(target_arch = "x86"))'), 3)
        self.assertIn("kCFProxyAutoConfigurationURLKey", patch)
        self.assertIn("kCFProxyTypeAutoConfigurationURL", patch)
        self.assertIn("execute_pac_url(&pac_url, target_url)", patch)
        self.assertNotIn(
            "return MacosSystemProxyConfiguration::Unavailable", added
        )
        self.assertNotIn("CFNetworkCopyProxiesForURL", deleted_lines(patch))

    def test_native_roots_still_load_and_legacy_verification_stays_unsupported(self) -> None:
        roots = NATIVE_ROOTS_PATCH.read_text(encoding="utf-8")
        self.assertIn(
            "with_autorelease_pool(rustls_native_certs::load_native_certs)",
            added_lines(roots),
        )
        self.assertNotIn("danger_accept_invalid", roots)

        verification = VERIFICATION_I686_PATCH.read_text(encoding="utf-8")
        added = added_lines(verification)
        native_target = 'all(target_os = "macos", not(target_arch = "x86"))'
        self.assertIn(f"[target.'cfg({native_target})'.dependencies]", added)
        self.assertIn(f"cfg!({native_target})", added)
        self.assertIn("Arc::new(unsupported::UnsupportedProvider)", verification)
        self.assertIn("mod enrollment_diagnostics;", verification)

    def test_modern_auth_patch_keeps_proxy_policy_and_tls_verification(self) -> None:
        patch = RUSTLS_AUTH_PATCH.read_text(encoding="utf-8")
        added = added_lines(patch)

        self.assertIn("build_rustls_client_without_request_logging", added)
        self.assertIn(".with_rustls_tls()", added)
        self.assertIn(".without_request_logging()", added)
        self.assertIn(".build_respecting_outbound_proxy_policy", added)
        self.assertIn(".authentication_factory(endpoint)", patch)
        self.assertIn("ClientRouteClass::Auth", patch)
        self.assertEqual(
            deleted_lines(patch),
            [
                ".build_client_without_request_logging(endpoint, ClientRouteClass::Auth)"
            ],
        )
        self.assertNotIn("danger_accept_invalid", patch)
        self.assertNotIn("dangerous()", patch)
        self.assertNotIn("no_proxy", patch)
        self.assertNotIn('"http://', patch)

    def test_stage_selection_is_explicit_and_fail_closed(self) -> None:
        stage = STAGE.read_text(encoding="utf-8")
        self.assertIn("select_compatibility_patches()", stage)
        self.assertIn("--print-patch-selection", stage)
        self.assertIn("legacy_process", stage)
        self.assertIn("modern_process", stage)
        self.assertIn("legacy_auth", stage)
        self.assertIn("modern_auth", stage)
        self.assertIn("unsupported or ambiguous Codex process-launch", stage)
        self.assertIn("unsupported Codex authentication", stage)
        self.assertIn("unsupported modern Codex HTTP client layout", stage)
        self.assertIn("unsupported legacy Codex HTTP client layout", stage)
        self.assertIn("TransportClient::new", stage)
        self.assertIn("HttpClient::from_parts", stage)
        self.assertEqual(
            stage.count('select_compatibility_patches "$codex_rs"'), 2
        )

    @staticmethod
    def _working_bash() -> str | None:
        candidates: list[str] = []
        git_bash = Path("C:/Program Files/Git/bin/bash.exe")
        if git_bash.is_file():
            candidates.append(str(git_bash))
        discovered = shutil.which("bash")
        if discovered and discovered not in candidates:
            candidates.append(discovered)
        for candidate in candidates:
            try:
                probe = subprocess.run(
                    [candidate, "-c", "exit 0"],
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if probe.returncode == 0:
                return candidate
        return None

    def _make_layout(self, name: str, *, modern: bool, mio: str = "1.2.0") -> Path:
        checkout = self.fixture_root / name
        source = checkout / "codex-rs"
        source.mkdir(parents=True)
        (source / "Cargo.lock").write_text(
            '[[package]]\nname = "mio"\nversion = "%s"\n\n'
            '[[package]]\nname = "miow"\nversion = "9.9.9"\n' % mio,
            encoding="utf-8",
        )
        if modern:
            (source / "utils" / "pty" / "src").mkdir(parents=True)
            (source / "utils" / "pty" / "src" / "posix_child.rs").write_text(
                "modern process launcher\n", encoding="utf-8"
            )
        else:
            (source / "rmcp-client" / "src").mkdir(parents=True)
            (source / "rmcp-client" / "src" / "macos_stdio.rs").write_text(
                "legacy process launcher\n", encoding="utf-8"
            )

        auth = source / "login" / "src" / "auth" / "default_client.rs"
        auth.parent.mkdir(parents=True)
        auth.write_text(
            (
                "auth_route_config.authentication_factory(endpoint)\n"
                if modern
                else "auth_route_config.http_client_factory()\n"
            ),
            encoding="utf-8",
        )
        builder = source / "http-client" / "src" / "client_builder.rs"
        builder.parent.mkdir(parents=True)
        (builder.parent.parent / "Cargo.toml").write_text(
            '[package]\nname = "codex-http-client"\n', encoding="utf-8"
        )
        builder.write_text(
            (
                "TransportClient::new(inner, logging, headers)\n"
                if modern
                else "HttpClient::from_parts(inner, logging)\n"
            )
            + CLIENT_BUILDER_TLS,
            encoding="utf-8",
            newline=chr(10),
        )
        if modern:
            (builder.parent / "client_tls.rs").write_text(
                "modern TLS layout\n", encoding="utf-8"
            )
        return checkout

    def _select(self, bash: str, checkout: Path) -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        environment.setdefault("HOME", str(self.fixture_root))
        return subprocess.run(
            [
                bash,
                STAGE.as_posix(),
                "--print-patch-selection",
                checkout.as_posix(),
            ],
            cwd=ROOT,
            env=environment,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
            timeout=20,
        )

    def test_stage_selection_matrix_uses_the_production_selector(self) -> None:
        bash = self._working_bash()
        if bash is None:
            self.skipTest("a usable local bash is not available")

        expected = {
            "legacy": {
                "snow_leopard_api_patch": "codex-snow-leopard-api.patch",
                "rustls_auth_patch": "codex-snow-leopard-rustls-auth.patch",
                "autorelease_patch": "codex-macos-autorelease-pool.patch",
                "verification": "none",
                "daemon_auto_start": "none",
                "mio_waker": "none",
                "default_tls": "rustls",
                "native_probes": "none",
            },
            "modern": {
                "snow_leopard_api_patch": "codex-snow-leopard-api-modern.patch",
                "rustls_auth_patch": "codex-snow-leopard-rustls-auth-modern.patch",
                "autorelease_patch": "codex-macos-autorelease-pool-modern.patch",
                "verification": "none",
                "daemon_auto_start": "none",
                "mio_waker": "none",
                "default_tls": "rustls",
                "native_probes": "none",
            },
        }
        for name, modern in (("legacy", False), ("modern", True)):
            with self.subTest(layout=name):
                checkout = self._make_layout(name, modern=modern)
                before = {
                    path.relative_to(checkout).as_posix(): path.read_bytes()
                    for path in checkout.rglob("*")
                    if path.is_file()
                }
                process = self._select(bash, checkout)
                self.assertEqual(process.returncode, 0, process.stderr)
                selected = dict(
                    line.split("=", 1)
                    for line in process.stdout.splitlines()
                    if "=" in line
                )
                self.assertEqual(selected, expected[name])
                after = {
                    path.relative_to(checkout).as_posix(): path.read_bytes()
                    for path in checkout.rglob("*")
                    if path.is_file()
                }
                self.assertEqual(after, before)

        # A terminal UI that starts a background server by default cannot
        # start at all from a single binary: the default is turned off where
        # it is on, left alone where it is off, and anything else is refused.
        spec = (
            "    FeatureSpec {\n        id: Feature::DaemonAutoStart,\n"
            '        key: "daemon_auto_start",\n%s    },\n'
        )
        cases = {
            "        stage: Stage::Stable,\n        default_enabled: true,\n": "default-off",
            ("        stage: Stage::Experimental {\n            name: \"Daemon\",\n        },\n"
             "        default_enabled: false,\n"): "none",
            "        stage: Stage::Stable,\n        default_enabled: cfg!(unix),\n": None,
        }
        for number, (body, expected_selection) in enumerate(cases.items()):
            with self.subTest(default=body.strip().splitlines()[-1]):
                daemon = self._make_layout(f"daemon-{number}", modern=True)
                features = daemon / "codex-rs" / "features" / "src" / "lib.rs"
                features.parent.mkdir(parents=True)
                features.write_text(
                    "    FeatureSpec {\n        id: Feature::CodeModeHost,\n"
                    "        default_enabled: true,\n    },\n" + spec % body,
                    encoding="utf-8",
                )
                process = self._select(bash, daemon)
                if expected_selection is None:
                    self.assertEqual(process.returncode, 1)
                    self.assertIn("unsupported default for the background server", process.stderr)
                else:
                    self.assertEqual(process.returncode, 0, process.stderr)
                    self.assertIn(f"daemon_auto_start={expected_selection}\n", process.stdout)
        unknown = self._make_layout("daemon-unconditional", modern=True)
        startup = unknown / "codex-rs" / "tui" / "src" / "startup_orchestration.rs"
        startup.parent.mkdir(parents=True)
        startup.write_text(
            "codex_app_server_daemon::start_with_features_classified(&Default::default())\n",
            encoding="utf-8",
        )
        process = self._select(bash, unknown)
        self.assertEqual(process.returncode, 1)
        self.assertIn("starts a background server that no known feature turns off", process.stderr)

        # mio 1.2.4 wakes with a one-shot event, which Mac OS X 10.6 loses
        # every other time; a version nobody has read is not built at all.
        one_shot = self._make_layout("one-shot-waker", modern=True, mio="1.2.4")
        process = self._select(bash, one_shot)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("mio_waker=wake-twice\n", process.stdout)
        for version in ("1.2.5", "1.3.0", "1.2.0\"\n\n[[package]]\nname = \"mio\"\nversion = \"1.2.4"):
            with self.subTest(mio=version):
                unknown = self._make_layout(f"mio-{abs(hash(version))}", modern=True, mio=version)
                process = self._select(bash, unknown)
                self.assertEqual(process.returncode, 1)
                self.assertIn("read how its Darwin waker wakes before building with it",
                              process.stderr)
                self.assertEqual(process.stdout, "")

        # The TUI's questions to AppKit and Foundation are answered by the
        # files' own fallbacks on 32-bit macOS.
        probes = self._make_layout("native-probes", modern=True)
        tui = probes / "codex-rs" / "tui" / "src"
        (tui / "clipboard_paste").mkdir(parents=True)
        (tui / "system_motion.rs").write_text(
            "objc2_app_kit::NSWorkspace::sharedWorkspace().accessibilityDisplayShouldReduceMotion()\n",
            encoding="utf-8")
        (tui / "clock_format.rs").write_text(
            "use objc2_foundation::NSDateFormatter;\n", encoding="utf-8")
        # Read for 10.6 and left as it is: 10.6 API inside its own pool.
        (tui / "clipboard_paste" / "macos.rs").write_text(
            "objc2::rc::autoreleasepool(|_| NSPasteboard::generalPasteboard())\n", encoding="utf-8")
        (tui / "clipboard_paste" / "macos_tests.rs").write_text(
            "use objc2::rc::Retained;\n", encoding="utf-8")
        verification = probes / "codex-rs" / "user-verification" / "src"
        verification.mkdir(parents=True)
        (verification / "provider.rs").write_text("use objc2::msg_send;\n", encoding="utf-8")
        process = self._select(bash, probes)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn("native_probes=src/system_motion.rs+src/clock_format.rs\n", process.stdout)

        # A place that speaks Objective-C and that nobody has read for 10.6
        # stops the staging: only the Mac would find a selector it lacks.
        for unread, body in (
            ("tui/src/notifications.rs", "objc2_app_kit::NSUserNotificationCenter::default()\n"),
            ("core/src/power.rs", "let _: () = unsafe { msg_send![object, beginActivity] };\n"),
            # A known file that no longer asks the known question was rewritten upstream.
            ("tui/src/screen_reader.rs", "objc2_app_kit::NSWorkspace::sharedWorkspace().isSwitchControlEnabled()\n"),
        ):
            with self.subTest(unread=unread):
                target = probes / "codex-rs" / unread
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(body, encoding="utf-8")
                process = self._select(bash, probes)
                self.assertEqual(process.returncode, 1)
                self.assertIn(f"unreviewed Objective-C call site for rust-v0.155.1: codex-rs/{unread}",
                              process.stderr)
                target.unlink()

        native_roots = self._make_layout("native-roots", modern=True)
        roots = native_roots / "codex-rs" / "http-client" / "src" / "native_roots.rs"
        roots.write_text("native root certificate loader\n", encoding="utf-8")
        process = self._select(bash, native_roots)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn(f"autorelease_patch={NATIVE_ROOTS_PATCH.name}", process.stdout)

        ambiguous = self._make_layout("ambiguous", modern=False)
        modern_process = ambiguous / "codex-rs" / "utils" / "pty" / "src"
        modern_process.mkdir(parents=True)
        (modern_process / "posix_child.rs").write_text("also modern\n", encoding="utf-8")
        process = self._select(bash, ambiguous)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("unsupported or ambiguous Codex process-launch", process.stderr)

        unknown_auth = self._make_layout("unknown-auth", modern=True)
        (
            unknown_auth
            / "codex-rs"
            / "login"
            / "src"
            / "auth"
            / "default_client.rs"
        ).write_text("future auth layout\n", encoding="utf-8")
        process = self._select(bash, unknown_auth)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("unsupported Codex authentication", process.stderr)

        mixed_auth = self._make_layout("mixed-auth", modern=True)
        mixed_auth_source = (
            mixed_auth
            / "codex-rs"
            / "login"
            / "src"
            / "auth"
            / "default_client.rs"
        )
        mixed_auth_source.write_text(
            "auth_route_config.authentication_factory(endpoint)\n"
            "another_config.http_client_factory()\n",
            encoding="utf-8",
        )
        process = self._select(bash, mixed_auth)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertIn(
            "rustls_auth_patch=codex-snow-leopard-rustls-auth-modern.patch",
            process.stdout,
        )

        unknown_http = self._make_layout("unknown-http", modern=True)
        (
            unknown_http
            / "codex-rs"
            / "http-client"
            / "src"
            / "client_builder.rs"
        ).write_text("future HTTP client layout\n", encoding="utf-8")
        process = self._select(bash, unknown_http)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn("unsupported modern Codex HTTP client layout", process.stderr)


if __name__ == "__main__":
    unittest.main()
