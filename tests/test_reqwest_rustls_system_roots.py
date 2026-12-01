"""A reqwest that a release builds without Rustls gets it, with the system's roots."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "reqwest-rustls-system-roots.py"
SPEC = importlib.util.spec_from_file_location("reqwest_rustls_system_roots_under_test", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
rule = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rule)

TARGET = 'all(target_os = "macos", target_arch = "x86")'
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
MANIFEST = (
    '[package]\nname = "reqwest"\nversion = "0.12.23"\n\n[features]\n'
    + rule.PROVIDER_BEFORE
    + 'default = [\n    "default-tls",\n]\n'
    + rule.FEATURE_BEFORE
    + 'rustls-tls-manual-roots = [\n    "__rustls",\n    "__rustls-ring",\n]\n'
    '\n[dependencies.log]\nversion = "0.4"\n'
)
CLIENT = (
    "struct Config {\n    tls_built_in_root_certs: bool,\n}\n\nfn build() {\n"
    + rule.CLIENT_BEFORE
    + "\n                    // Set TLS versions.\n}\n"
)


def lock(reqwest: list[str], *, version: str = "0.12.23", rustls: list[str] | None = None,
         without: tuple[str, ...] = (), extra: tuple[tuple[str, str], ...] = ()) -> str:
    packages = [
        ("hyper-rustls", "0.27.7", ["rustls", "tokio-rustls"]),
        ("native-tls", "0.2.14", ["security-framework"]),
        ("reqwest", version, reqwest),
        ("ring", "0.17.14", []),
        ("rustls", "0.23.29", rustls if rustls is not None else ["rustls-pki-types", "rustls-webpki"]),
        ("rustls-pki-types", "1.12.0", []),
        ("rustls-webpki", "0.103.4", ["ring", "rustls-pki-types"]),
        ("security-framework", "2.11.1", []),
        ("tokio-rustls", "0.26.2", ["rustls"]),
        *((name, version, []) for name, version in extra),
    ]
    lines = ["version = 4", ""]
    for name, package_version, dependencies in sorted(packages):
        if name in without:
            continue
        lines += ["[[package]]", f'name = "{name}"', f'version = "{package_version}"',
                  f'source = "{REGISTRY}"', 'checksum = "00"']
        if dependencies:
            lines += ["dependencies = [", *(f' "{item}",' for item in dependencies), "]"]
        lines.append("")
    return "\n".join(lines)


class Rewrite(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.crate = Path(directory.name) / "reqwest"
        (self.crate / "src" / "async_impl").mkdir(parents=True)
        self.manifest = self.crate / "Cargo.toml"
        self.tls = self.crate / "src" / "tls.rs"
        self.client = self.crate / "src" / "async_impl" / "client.rs"
        self.manifest.write_bytes(MANIFEST.encode())
        self.tls.write_bytes(("// before\n" + rule.by_default.BACKEND_BEFORE + "// after\n").encode())
        self.client.write_bytes(CLIENT.encode())

    def run_rule(self, *arguments: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *arguments],
            input=stdin, capture_output=True, text=True, check=False,
        )

    def apply(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return self.run_rule(*arguments, str(self.crate))

    def test_the_feature_a_release_builds_with_also_brings_rustls(self) -> None:
        self.assertEqual(self.apply().returncode, 0)
        manifest = self.manifest.read_text(encoding="utf-8")
        self.assertIn('    "dep:tokio-native-tls",\n    "rustls-tls-manual-roots",\n]\n', manifest)
        # The system's roots are read through a crate the release already locks.
        self.assertTrue(manifest.endswith(
            f"\n[target.'cfg({TARGET})'.dependencies.security-framework]\nversion = \"2.11\"\n"))
        # ring is selected without naming quinn, which would put HTTP/3's
        # packages into the release's lock though nothing builds them.
        self.assertIn('__rustls-ring = [\n    "hyper-rustls?/ring",\n    "tokio-rustls?/ring",\n'
                      '    "rustls?/ring",\n]\n', manifest)
        self.assertNotIn("quinn", manifest)
        # Nothing else of the manifest changed.
        added = [line for line in manifest.splitlines() if line not in MANIFEST.splitlines()]
        self.assertEqual(added, ['    "rustls-tls-manual-roots",',
                                 f"[target.'cfg({TARGET})'.dependencies.security-framework]",
                                 'version = "2.11"'])
        removed = [line for line in MANIFEST.splitlines() if line not in manifest.splitlines()]
        self.assertEqual(removed, ['    "quinn?/ring",'])

    def test_a_client_starts_with_rustls_on_32_bit_macos_or_the_build_stops(self) -> None:
        self.assertEqual(self.apply().returncode, 0)
        tls = self.tls.read_text(encoding="utf-8")
        self.assertIn(f"        #[cfg({TARGET})]\n        {{\n            TlsBackend::Rustls\n        }}", tls)
        self.assertIn(f'#[cfg(all({TARGET}, not(feature = "__rustls")))]\ncompile_error!(', tls)
        self.assertTrue(tls.startswith("// before\n"))

    def test_the_roots_are_the_ones_the_system_trusts(self) -> None:
        self.assertEqual(self.apply().returncode, 0)
        tls = self.tls.read_text(encoding="utf-8")
        function = tls[tls.index("pub(crate) fn add_system_roots"):]
        self.assertIn(f'#[cfg(all({TARGET}, feature = "__rustls"))]\npub(crate) fn add_system_roots', tls)
        # The user's settings decide before the administrator's and the system's.
        self.assertIn("for domain in [Domain::User, Domain::Admin, Domain::System] {", function)
        self.assertIn("decided.entry(certificate.to_der()).or_insert(trusted);", function)
        # Only what is trusted as a root is added; a denied certificate is not.
        self.assertIn("TrustSettingsForCertificate::TrustRoot | TrustSettingsForCertificate::TrustAsRoot",
                      function)
        self.assertNotIn("Deny", function)
        # Everything is read inside an autorelease pool that a destructor pops.
        self.assertLess(function.index("objc_autoreleasePoolPush()"), function.index("TrustSettings::new"))
        self.assertIn("impl Drop for Pool", function)
        # Nothing here turns verification off.
        for forbidden in ("danger", "NoVerifier", "accept_invalid"):
            self.assertNotIn(forbidden, function)

    def test_a_rustls_client_trusts_them_unless_told_to_leave_built_in_roots_out(self) -> None:
        self.assertEqual(self.apply().returncode, 0)
        client = self.client.read_text(encoding="utf-8")
        call = (f"                    #[cfg({TARGET})]\n"
                "                    if config.tls_built_in_root_certs {\n"
                "                        crate::tls::add_system_roots(&mut root_cert_store)?;\n"
                "                    }\n")
        self.assertEqual(client.count(call), 1)
        # After the certificates the caller gave, which stay as they were.
        self.assertLess(client.index("cert.add_to_rustls(&mut root_cert_store)?;"), client.index(call))
        self.assertLess(client.index(call), client.index("// Set TLS versions."))

    def test_check_writes_nothing_and_a_second_rewrite_is_refused(self) -> None:
        before = [path.read_bytes() for path in (self.manifest, self.tls, self.client)]
        self.assertEqual(self.apply("--check").returncode, 0)
        self.assertEqual([path.read_bytes() for path in (self.manifest, self.tls, self.client)], before)
        self.assertEqual(self.apply().returncode, 0)
        again = self.apply()
        self.assertEqual(again.returncode, 1)
        self.assertIn("already names what this rule adds", again.stderr)

    def test_a_copy_that_reads_differently_is_refused_and_left_alone(self) -> None:
        cases = {
            "the default-tls feature is not written the way":
                (self.manifest, MANIFEST.replace('    "__tls",\n    "dep:tokio-native-tls",\n', "")),
            "no feature that starts 'rustls-tls-manual-roots = ['":
                (self.manifest, MANIFEST.replace("rustls-tls-manual-roots = [", "rustls-tls = [")),
            "the feature that selects ring is not written the way":
                (self.manifest, MANIFEST.replace('    "quinn?/ring",\n', '    "quinn?/ring",\n    "h3?/ring",\n')),
            "the default TLS backend is not written the way": (self.tls, "// another reqwest\n"),
            "the root certificates of a Rustls client is not written the way":
                (self.client, "struct Config {\n    tls_built_in_root_certs: bool,\n}\n"),
            "the client's configuration has no tls_built_in_root_certs":
                (self.client, CLIENT.replace("tls_built_in_root_certs: bool,", "other: bool,")),
            "not a copy of reqwest": (self.manifest, MANIFEST.replace('"reqwest"', '"hyper"')),
        }
        files = (self.manifest, self.tls, self.client)
        for message, (path, content) in cases.items():
            with self.subTest(message=message):
                kept = {file: file.read_bytes() for file in files}
                path.write_bytes(content.encode())
                changed = {file: file.read_bytes() for file in files}
                result = self.apply()
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                # No file is written when one of them does not fit.
                self.assertEqual({file: file.read_bytes() for file in files}, changed)
                for file, content_before in kept.items():
                    file.write_bytes(content_before)

    def edges(self, text: str) -> subprocess.CompletedProcess[str]:
        return self.run_rule("--edges", "-", stdin=text)

    def test_names_the_edges_it_adds_to_a_releases_lock(self) -> None:
        # reqwest 0.12.22 and 0.12.23: the certificate types come with TLS itself.
        newer = self.edges(lock(["hyper-rustls", "native-tls", "rustls-pki-types"]))
        self.assertEqual(newer.returncode, 0, newer.stderr)
        self.assertEqual(newer.stdout.split(), [
            "reqwest@0.12.23>rustls@0.23.29",
            "reqwest@0.12.23>tokio-rustls@0.26.2",
            "reqwest@0.12.23>security-framework@2.11.1",
            "rustls@0.23.29>ring@0.17.14",
        ])
        # reqwest 0.12.15 reads PEM with rustls-pemfile and gets the types with Rustls.
        older = self.edges(lock(["hyper-rustls", "native-tls", "rustls-pemfile"], version="0.12.15",
                                extra=(("rustls-pemfile", "2.2.0"),)))
        self.assertEqual(older.returncode, 0, older.stderr)
        self.assertEqual(older.stdout.split(), [
            "reqwest@0.12.15>rustls@0.23.29",
            "reqwest@0.12.15>rustls-pki-types@1.12.0",
            "reqwest@0.12.15>tokio-rustls@0.26.2",
            "reqwest@0.12.15>security-framework@2.11.1",
            "rustls@0.23.29>ring@0.17.14",
        ])
        # The same from a file.
        path = self.crate.parent / "Cargo.lock"
        path.write_bytes(lock(["hyper-rustls", "native-tls", "rustls-pki-types"]).encode())
        self.assertEqual(self.run_rule("--edges", str(path)).stdout, newer.stdout)

    def test_a_lock_it_cannot_turn_rustls_on_in_is_refused(self) -> None:
        cases = {
            "reqwest already depends on rustls": lock(["hyper-rustls", "rustls"]),
            "hyper-rustls is locked 0 times": lock(["native-tls"], without=("hyper-rustls",)),
            "ring is locked 0 times": lock(["hyper-rustls"], without=("ring",)),
            "security-framework is locked 2 times":
                lock(["hyper-rustls"], extra=(("security-framework", "3.5.1"),)),
            "reqwest 0.12 is locked 0 times": lock(["hyper-rustls"], version="0.13.4"),
        }
        for message, text in cases.items():
            with self.subTest(message=message):
                result = self.edges(text)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
