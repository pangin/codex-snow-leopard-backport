"""Every HTTP client starts with Rustls on 32-bit macOS, by one rewritten line."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "use-rustls-by-default.py"
STAGE = ROOT / "scripts" / "stage-latest-cross.sh"
SPEC = importlib.util.spec_from_file_location("use_rustls_by_default_under_test", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
rule = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rule)

NEWLINE = chr(10)
# The parts of codex-rs/http-client/src/client_builder.rs the rule reads, as
# rust-v0.148.0 to rust-v0.172.0 have them.
BUILDER = """use codex_utils_rustls_provider::ensure_rustls_crypto_provider;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum TlsBackend {
    TransportDefault,
    Rustls,
}

impl HttpClientBuilder {
    pub(crate) fn with_rustls_tls(mut self) -> Self {
        self.tls_backend = TlsBackend::Rustls;
        self
    }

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


class Rule(unittest.TestCase):
    def test_only_the_starting_choice_changes_and_only_for_32_bit_macos(self) -> None:
        after = rule.rewritten(BUILDER, "client_builder.rs")
        before_lines = BUILDER.splitlines()
        after_lines = after.splitlines()
        changed = before_lines.index("            tls_backend: TlsBackend::TransportDefault,")
        self.assertEqual(after_lines[:changed], before_lines[:changed])
        self.assertEqual(after_lines[changed + 7:], before_lines[changed + 1:])
        self.assertEqual(after_lines[changed + 2:changed + 7], [
            '            tls_backend: if cfg!(all(target_os = "macos", target_arch = "x86")) {',
            "                TlsBackend::Rustls",
            "            } else {",
            "                TlsBackend::TransportDefault",
            "            },",
        ])
        # Both choices are still named, so neither becomes dead code anywhere.
        self.assertEqual(after.count("TlsBackend::TransportDefault"), 1)

    def test_a_builder_that_is_laid_out_differently_is_refused(self) -> None:
        cases = {
            "already distinguishes architectures": BUILDER + '#[cfg(target_arch = "x86")]' + NEWLINE,
            "no TlsBackend with the choices TransportDefault and Rustls":
                BUILDER.replace("    TransportDefault,\n    Rustls,\n", "    Native,\n"),
            "does not install the crypto provider":
                BUILDER.replace("            ensure_rustls_crypto_provider();\n", ""),
            "found 0": BUILDER.replace("            tls_backend: TlsBackend::TransportDefault,\n", ""),
            "found 2": BUILDER.replace(
                "            tls_backend: TlsBackend::TransportDefault,\n",
                "            tls_backend: TlsBackend::TransportDefault,\n" * 2),
        }
        for message, text in cases.items():
            with self.subTest(message=message):
                with self.assertRaises(rule.RewriteError) as refused:
                    rule.rewritten(text, "client_builder.rs")
                self.assertIn(message, str(refused.exception))


class CommandLine(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.crate = Path(directory.name) / "http-client"
        (self.crate / "src").mkdir(parents=True)
        (self.crate / "Cargo.toml").write_text('[package]\nname = "codex-http-client"\n', encoding="utf-8")
        self.source = self.crate / "src" / "client_builder.rs"
        self.source.write_bytes(BUILDER.encode("utf-8"))

    def run_rule(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *arguments, str(self.crate)],
            capture_output=True, text=True, check=False,
        )

    def test_check_writes_nothing_and_a_second_rewrite_is_refused(self) -> None:
        self.assertEqual(self.run_rule("--check").returncode, 0)
        self.assertEqual(self.source.read_bytes(), BUILDER.encode("utf-8"))
        written = self.run_rule()
        self.assertEqual(written.returncode, 0, written.stderr)
        self.assertIn("TlsBackend::Rustls\n            } else {", self.source.read_text(encoding="utf-8"))
        again = self.run_rule()
        self.assertEqual(again.returncode, 1)
        self.assertIn("already distinguishes architectures", again.stderr)

    def test_a_missing_file_is_an_error_not_a_pass(self) -> None:
        self.source.unlink()
        result = self.run_rule("--check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("no such source file", result.stderr)


class Staging(unittest.TestCase):
    def test_the_stage_step_selects_the_rule_and_applies_it_after_the_patches(self) -> None:
        stage = STAGE.read_text(encoding="utf-8")
        self.assertIn('use-rustls-by-default.py" --check', stage)
        self.assertIn("default_tls=rustls", stage)
        self.assertIn("printf 'default_tls=%s\\n' \"$default_tls\"", stage)
        source = stage[stage.index("stage_source() {"):stage.index("select_compatibility_patches \"$codex_rs\"\nif")]
        self.assertLess(source.index('git -C "$codex_root" apply "$source_patch"'),
                        source.index('use-rustls-by-default.py" "$codex_rs/http-client"'))

    def test_os_info_is_a_patched_local_crate(self) -> None:
        stage = STAGE.read_text(encoding="utf-8")
        self.assertIn("require_locked os_info 3.14.0", stage)
        self.assertIn("stage_crate os_info-3.14.0 os_info", stage)
        self.assertIn("manifest-os-info.patch", stage)
        patch = (ROOT / "patches/latest/os-info-sw-vers-i686-macos.patch").read_text(encoding="utf-8")
        added = [line[1:] for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")]
        removed = [line[1:] for line in patch.splitlines() if line.startswith("-") and not line.startswith("---")]
        # The property list is still read everywhere but on 32-bit macOS.
        self.assertIn('    if !cfg!(target_arch = "x86") {', added)
        self.assertEqual([line.strip() for line in removed],
                         [line.strip() for line in added if "product_version_from_file" in line
                          or "trace!" in line or "return Some(version);" in line])
        manifest = (ROOT / "patches/latest/manifest-os-info.patch").read_text(encoding="utf-8")
        self.assertIn('+os_info = { path = "patches/os_info" }', manifest)


if __name__ == "__main__":
    unittest.main()
