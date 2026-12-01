"""A local reqwest 0.12 starts its clients with Rustls on 32-bit macOS."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "reqwest-rustls-by-default.py"
SPEC = importlib.util.spec_from_file_location("reqwest_rustls_by_default_under_test", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
rule = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rule)

TARGET = 'all(target_os = "macos", target_arch = "x86")'


class Rewrite(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.crate = Path(directory.name) / "reqwest"
        (self.crate / "src" / "async_impl").mkdir(parents=True)
        (self.crate / "Cargo.toml").write_bytes(b'[package]\nname = "reqwest"\nversion = "0.12.23"\n')
        self.tls = self.crate / "src" / "tls.rs"
        self.client = self.crate / "src" / "async_impl" / "client.rs"
        self.tls.write_bytes(
            ("// before\n#[allow(clippy::derivable_impls)]\n" + rule.BACKEND_BEFORE + "// after\n").encode())
        self.client.write_bytes(("fn build() {\n" + rule.ROOTS_BEFORE + "}\n").encode())

    def run_rule(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *arguments, str(self.crate)],
            capture_output=True, text=True, check=False,
        )

    def test_the_backend_a_client_starts_with_is_rustls_only_on_32_bit_macos(self) -> None:
        self.assertEqual(self.run_rule().returncode, 0)
        tls = self.tls.read_text(encoding="utf-8")
        # The attribute that was on the impl is still on the impl.
        self.assertIn("#[allow(clippy::derivable_impls)]\nimpl Default for TlsBackend {", tls)
        self.assertIn(f"        #[cfg({TARGET})]\n        {{\n            TlsBackend::Rustls\n        }}", tls)
        # Everywhere else the choice is made exactly as before.
        self.assertIn(f'            not({TARGET}),\n            feature = "default-tls",\n'
                      '            not(feature = "http3")', tls)
        self.assertIn(f'            not({TARGET}),\n            any(\n'
                      '                all(feature = "__rustls", not(feature = "default-tls")),\n'
                      '                feature = "http3"', tls)
        self.assertEqual(tls.count("TlsBackend::Default"), 1)
        self.assertTrue(tls.startswith("// before\n") and tls.endswith("// after\n"))

    def test_a_32_bit_macos_build_without_rustls_does_not_compile(self) -> None:
        self.assertEqual(self.run_rule().returncode, 0)
        tls = self.tls.read_text(encoding="utf-8")
        self.assertIn(f'#[cfg(all({TARGET}, not(feature = "__rustls")))]\ncompile_error!(', tls)

    def test_the_systems_roots_are_read_inside_an_autorelease_pool(self) -> None:
        self.assertEqual(self.run_rule().returncode, 0)
        client = self.client.read_text(encoding="utf-8")
        self.assertIn(f"#[cfg(not({TARGET}))]\n"
                      "                        let load_results = rustls_native_certs::load_native_certs();",
                      client)
        pooled = client[client.index(f"#[cfg({TARGET})]"):]
        self.assertLess(pooled.index("objc_autoreleasePoolPush()"),
                        pooled.index("rustls_native_certs::load_native_certs()"))
        # The pool is popped by a destructor, so also when loading unwinds.
        self.assertIn("impl Drop for Pool", pooled)
        self.assertEqual(client.count("rustls_native_certs::load_native_certs()"), 2)

    def test_check_writes_nothing_and_a_second_rewrite_is_refused(self) -> None:
        before = (self.tls.read_bytes(), self.client.read_bytes())
        self.assertEqual(self.run_rule("--check").returncode, 0)
        self.assertEqual((self.tls.read_bytes(), self.client.read_bytes()), before)
        self.assertEqual(self.run_rule().returncode, 0)
        again = self.run_rule()
        self.assertEqual(again.returncode, 1)
        self.assertIn("already distinguishes 32-bit targets", again.stderr)

    def test_a_copy_that_reads_differently_is_refused_and_left_alone(self) -> None:
        cases = {
            "the default TLS backend is not written the way": (self.tls, b"// another reqwest\n"),
            "the reading of the system's root certificates is not written the way":
                (self.client, b"fn build() {}\n"),
        }
        for message, (path, content) in cases.items():
            with self.subTest(message=message):
                kept = path.read_bytes()
                other = self.client if path is self.tls else self.tls
                other_kept = other.read_bytes()
                path.write_bytes(content)
                result = self.run_rule()
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                # Neither file is written when one of them does not fit.
                self.assertEqual(other.read_bytes(), other_kept)
                path.write_bytes(kept)

    def test_only_reqwest_is_rewritten(self) -> None:
        (self.crate / "Cargo.toml").write_bytes(b'[package]\nname = "hyper"\nversion = "1.0.0"\n')
        result = self.run_rule("--check")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not a copy of reqwest", result.stderr)


if __name__ == "__main__":
    unittest.main()
