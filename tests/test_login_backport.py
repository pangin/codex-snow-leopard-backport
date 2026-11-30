from __future__ import annotations

import subprocess
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
WEBBROWSER = ROOT / "patches" / "latest" / "webbrowser"
USER_VERIFICATION_PATCH = (
    ROOT / "patches" / "latest" / "codex-snow-leopard-user-verification.patch"
)
RUSTLS_AUTH_PATCH = ROOT / "patches" / "latest" / "codex-snow-leopard-rustls-auth.patch"
USER_VERIFICATION_MODULES_PATCH = (
    ROOT
    / "patches"
    / "latest"
    / "codex-snow-leopard-user-verification-modules.patch"
)
MANIFEST_PATCH = ROOT / "patches" / "latest" / "manifest-legacy-crates.patch"
WEBBROWSER_MANIFEST_PATCH = ROOT / "patches" / "latest" / "manifest-webbrowser.patch"
CODE_MODE_HOST_PATCH = (
    ROOT / "patches" / "latest" / "codex-disable-code-mode-host-i686-macos.patch"
)
STAGE = ROOT / "scripts" / "stage-latest-cross.sh"
BUILD = ROOT / "scripts" / "build-latest-cross.sh"
RUN_RELEASE = ROOT / "scripts" / "automation" / "run-backport-release.sh"
LOGIN_TEST = ROOT / "scripts" / "test-login-on-snow-leopard.sh"


class LoginBackportTests(unittest.TestCase):
    def test_browser_launcher_uses_snow_leopard_api_without_a_shell(self) -> None:
        source = (WEBBROWSER / "src" / "macos.rs").read_text(encoding="utf-8")
        self.assertIn('const OPEN: &str = "/usr/bin/open";', source)
        self.assertIn("Command::new(OPEN)", source)
        self.assertIn("command.arg(url)", source)
        self.assertNotIn("NSWorkspace", source.replace("`NSWorkspace", ""))
        self.assertNotIn("sh -c", source)
        self.assertNotIn("Command::new(\"sh\")", source)

    def test_vendored_browser_crate_has_no_appkit_dependency(self) -> None:
        for name in ("Cargo.toml", "Cargo.toml.orig"):
            manifest = (WEBBROWSER / name).read_text(encoding="utf-8")
            self.assertNotIn("objc2-app-kit", manifest)
            self.assertNotIn('cfg(target_os = "macos")', manifest)

    def test_user_verification_patch_is_well_formed_and_disables_only_native_provider(self) -> None:
        process = subprocess.run(
            ["git", "apply", "--numstat", "--", str(USER_VERIFICATION_PATCH)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        patch = USER_VERIFICATION_PATCH.read_text(encoding="utf-8")
        self.assertIn('default = ["native-macos"]', patch)
        self.assertIn("default-features = false", patch)
        self.assertIn('not(feature = "native-macos")', patch)
        self.assertIn("UnsupportedProvider", patch)
        self.assertNotIn("codex-login", patch)

    def test_auth_transport_patch_is_well_formed_and_keeps_proxy_routing(self) -> None:
        process = subprocess.run(
            ["git", "apply", "--numstat", "--", str(RUSTLS_AUTH_PATCH)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        patch = RUSTLS_AUTH_PATCH.read_text(encoding="utf-8")
        self.assertIn("with_rustls_tls()", patch)
        self.assertIn("build_respecting_outbound_proxy_policy", patch)
        self.assertIn("ClientRouteClass::Auth", patch)
        self.assertNotIn("danger_accept_invalid", patch)

    def test_all_native_user_verification_modules_share_the_feature_gate(self) -> None:
        process = subprocess.run(
            [
                "git",
                "apply",
                "--numstat",
                "--",
                str(USER_VERIFICATION_MODULES_PATCH),
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        patch = USER_VERIFICATION_MODULES_PATCH.read_text(encoding="utf-8")
        self.assertEqual(patch.count('feature = "native-macos"'), 4)
        for module in ("lifecycle_lock", "native_operation", "platform_macos"):
            self.assertIn(f"mod {module};", patch)

    def test_stage_script_pins_both_login_compatibility_changes(self) -> None:
        stage = STAGE.read_text(encoding="utf-8")
        self.assertIn('patches/latest/webbrowser', stage)
        self.assertIn('codex-snow-leopard-user-verification.patch', stage)
        self.assertIn('codex-snow-leopard-user-verification-modules.patch', stage)
        self.assertIn('codex-snow-leopard-rustls-auth.patch', stage)
        manifest = WEBBROWSER_MANIFEST_PATCH.read_text(encoding="utf-8")
        self.assertIn('webbrowser = { path = "patches/webbrowser" }', manifest)

    def test_release_build_marks_unsupported_code_mode_host_explicitly(self) -> None:
        build = BUILD.read_text(encoding="utf-8")
        self.assertIn("build_binary codex-cli codex", build)
        self.assertNotIn("build_binary codex-code-mode-host", build)
        self.assertIn(
            "unsupported-rusty-v8-sandbox-i686-apple-darwin", build
        )
        release = RUN_RELEASE.read_text(encoding="utf-8")
        self.assertIn("verify-snow-leopard-binary.sh\" \"$code_mode_host", release)
        self.assertIn('if [[ -f "$code_mode_host" ]]', release)
        self.assertIn("code_mode_host_status=%s", release)
        self.assertIn("artifact_dir=%s", release)

    def test_i686_macos_disables_only_the_v8_backed_host_default(self) -> None:
        process = subprocess.run(
            ["git", "apply", "--numstat", "--", str(CODE_MODE_HOST_PATCH)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(process.returncode, 0, process.stderr)
        patch = CODE_MODE_HOST_PATCH.read_text(encoding="utf-8")
        self.assertIn('key: "code_mode_host"', patch)
        self.assertIn('target_os = "macos"', patch)
        self.assertIn('target_arch = "x86"', patch)
        self.assertIn("default_enabled: !cfg!", patch)
        stage = STAGE.read_text(encoding="utf-8")
        self.assertIn(CODE_MODE_HOST_PATCH.name, stage)

    def test_runtime_login_suite_is_isolated_and_checks_all_auth_paths(self) -> None:
        script = LOGIN_TEST.read_text(encoding="utf-8")
        self.assertIn("CODEX_HOME=", script)
        self.assertIn('mkdir -m 700 "$test_home/.codex"', script)
        self.assertIn("env -i", script)
        self.assertIn("cli_auth_credentials_store", script)
        self.assertIn("--with-api-key", script)
        self.assertIn("login --device-auth", script)
        self.assertIn(
            'start_isolated "$browser_home" "$browser_out" "$binary" login',
            script,
        )
        self.assertIn("unrecognized selector", script)
        self.assertIn("__NSAutoreleaseNoPool", script)
        self.assertIn("<URL_REDACTED>", script)
        self.assertNotIn("$HOME/.codex", script)

    def test_runtime_login_suite_tracks_and_reaps_the_real_codex_pid(self) -> None:
        script = LOGIN_TEST.read_text(encoding="utf-8")
        start_body = script.split("start_isolated() {", 1)[1].split("\n}", 1)[0]
        stop_body = script.split("stop_active() {", 1)[1].split("\n}", 1)[0]
        cleanup_body = script.split("cleanup() {", 1)[1].split("\n}", 1)[0]

        # Backgrounding run_isolated would make $! name a function subshell,
        # not the env/Codex process that must be terminated and reaped.
        self.assertNotIn('run_isolated "$browser_home"', script)
        self.assertNotIn('run_isolated "$device_home"', script)
        self.assertIn("env -i", start_body)
        self.assertIn('"$@" >"$isolated_output" 2>&1 &', start_body)
        self.assertIn("active_pid=$!", start_body)

        self.assertIn('kill -TERM "$stopped_pid"', stop_body)
        self.assertIn('kill -KILL "$stopped_pid"', stop_body)
        self.assertIn('wait "$stopped_pid"', stop_body)
        self.assertIn("active_pid=", stop_body)
        self.assertIn("stop_active", cleanup_body)
        self.assertEqual(script.count('start_isolated "$browser_home"'), 1)
        self.assertEqual(script.count('start_isolated "$device_home"'), 1)


if __name__ == "__main__":
    unittest.main()
