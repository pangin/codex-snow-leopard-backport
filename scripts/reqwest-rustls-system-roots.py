#!/usr/bin/env python3
"""Give a local copy of reqwest 0.12 Rustls and the system's root certificates.

For a release that does not compile Rustls into reqwest (every one before
0.42). Such a release reaches its service through the system's TLS alone,
which on Mac OS X 10.6 ends at TLS 1.0: no service accepts it any more and
every request fails before it is sent ("error sending request").

The release's lock holds a whole Rustls stack all the same: hyper-rustls,
rustls, tokio-rustls, rustls-pki-types and ring are locked, at versions the
release chose, because reqwest names them for features the release leaves
off. This rule turns those features on in the local copy and nothing else is
added to the build:

- ``Cargo.toml``: ``default-tls``, the feature a release builds reqwest with,
  also turns on ``rustls-tls-manual-roots`` (Rustls with ring, and no root
  certificates of its own, for which the lock has no package). The feature
  that selects ring no longer names quinn: Cargo locks a crate that an
  active feature so much as mentions, and quinn, which only HTTP/3 uses and
  nothing here builds, would come into the lock with everything it depends
  on, none of which the release locked.
  32-bit macOS gets a dependency on security-framework, which the release
  locks for the system's TLS and the kit already replaces with its own copy.
- ``src/tls.rs``: ``TlsBackend::default()`` is Rustls on 32-bit macOS, exactly
  as reqwest-rustls-by-default.py makes it, with the same compile error for a
  build without Rustls. A function is added that reads the certificates the
  system trusts, the way rustls-native-certs reads them on macOS, inside an
  autorelease pool.
- ``src/async_impl/client.rs``: on 32-bit macOS a Rustls client that was not
  told to leave the built-in roots out trusts those certificates. So a client
  trusts what the release's own TLS would have trusted; only the protocol is
  another.

The edges this adds to the release's lock are printed by ``--edges``; the
build accepts exactly those (lock-declared-edges.py).

The places are byte-identical in reqwest 0.12.15, 0.12.22 and 0.12.23, the
versions these releases lock. A copy in which one reads differently is
refused.

    reqwest-rustls-system-roots.py [--check] PATH/TO/reqwest
    reqwest-rustls-system-roots.py --edges RELEASE/Cargo.lock    (- for standard input)
"""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path
import sys
import tomllib


_DEFAULT_RULE = Path(__file__).with_name("reqwest-rustls-by-default.py")
_spec = importlib.util.spec_from_file_location("reqwest_rustls_by_default", _DEFAULT_RULE)
assert _spec is not None and _spec.loader is not None
by_default = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(by_default)

TARGET = by_default.TARGET
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"

FEATURE_BEFORE = '''default-tls = [
    "dep:hyper-tls",
    "dep:native-tls-crate",
    "__tls",
    "dep:tokio-native-tls",
]
'''

FEATURE_AFTER = '''default-tls = [
    "dep:hyper-tls",
    "dep:native-tls-crate",
    "__tls",
    "dep:tokio-native-tls",
    "rustls-tls-manual-roots",
]
'''

PROVIDER_BEFORE = '''__rustls-ring = [
    "hyper-rustls?/ring",
    "tokio-rustls?/ring",
    "rustls?/ring",
    "quinn?/ring",
]
'''

PROVIDER_AFTER = '''__rustls-ring = [
    "hyper-rustls?/ring",
    "tokio-rustls?/ring",
    "rustls?/ring",
]
'''

DEPENDENCY = f'''
[target.'cfg({TARGET})'.dependencies.security-framework]
version = "2.11"
'''

ROOTS_FUNCTION = f'''
/// Snow Leopard backport. This reqwest has Rustls and no root certificates of
/// its own, so a client trusts what the system trusts: the certificates of
/// the user's, the administrator's and the system's trust settings, read the
/// way rustls-native-certs reads them on macOS.
#[cfg(all({TARGET}, feature = "__rustls"))]
pub(crate) fn add_system_roots(store: &mut rustls::RootCertStore) -> crate::Result<()> {{
    use security_framework::trust_settings::{{Domain, TrustSettings, TrustSettingsForCertificate}};
    use std::collections::HashMap;

    // Security.framework autoreleases what it hands out, and the thread that
    // builds a client has no pool: without one Mac OS X 10.6 logs a leak for
    // every object.
    #[link(name = "objc")]
    extern "C" {{
        fn objc_autoreleasePoolPush() -> *mut std::ffi::c_void;
        fn objc_autoreleasePoolPop(pool: *mut std::ffi::c_void);
    }}
    struct Pool(*mut std::ffi::c_void);
    impl Drop for Pool {{
        fn drop(&mut self) {{
            // SAFETY: the token of the push below, on the same thread.
            unsafe {{ objc_autoreleasePoolPop(self.0) }}
        }}
    }}
    // SAFETY: popped by Drop before this function returns.
    let _pool = Pool(unsafe {{ objc_autoreleasePoolPush() }});

    // "Per-user Trust Settings override locally administered Trust Settings,
    // which in turn override the System Trust Settings": the first domain
    // that has a certificate decides about it.
    let mut decided = HashMap::new();
    let mut errors = Vec::new();
    for domain in [Domain::User, Domain::Admin, Domain::System] {{
        let settings = TrustSettings::new(domain);
        let certificates = match settings.iter() {{
            Ok(certificates) => certificates,
            Err(err) => {{
                errors.push(format!("{{domain:?}} trust settings: {{err}}"));
                continue;
            }}
        }};
        for certificate in certificates {{
            // A certificate without a setting of its own is trusted as a root.
            let trusted = match settings.tls_trust_settings_for_certificate(&certificate) {{
                Ok(trusted) => trusted.unwrap_or(TrustSettingsForCertificate::TrustRoot),
                Err(err) => {{
                    errors.push(format!("{{domain:?}} trust settings of a certificate: {{err}}"));
                    continue;
                }}
            }};
            decided.entry(certificate.to_der()).or_insert(trusted);
        }}
    }}

    let mut valid = 0usize;
    let mut invalid = 0usize;
    for (der, trusted) in decided {{
        if !matches!(
            trusted,
            TrustSettingsForCertificate::TrustRoot | TrustSettingsForCertificate::TrustAsRoot
        ) {{
            continue;
        }}
        // An old store holds certificates that Rustls does not parse; those
        // are left out, as reqwest leaves them out of a native root store.
        match store.add(rustls::pki_types::CertificateDer::from(der)) {{
            Ok(()) => valid += 1,
            Err(err) => {{
                invalid += 1;
                log::debug!("rustls failed to parse a system root certificate: {{err:?}}");
            }}
        }}
    }}
    if valid == 0 && (invalid > 0 || !errors.is_empty()) {{
        let mut message = String::from("no usable root certificate in the system's trust settings");
        for error in errors {{
            message.push_str("; ");
            message.push_str(&error);
        }}
        return Err(crate::error::builder(message));
    }}
    Ok(())
}}
'''

CLIENT_BEFORE = '''                    // Set root certificates.
                    let mut root_cert_store = rustls::RootCertStore::empty();
                    for cert in config.root_certs {
                        cert.add_to_rustls(&mut root_cert_store)?;
                    }
'''

CLIENT_AFTER = CLIENT_BEFORE + f'''
                    // Snow Leopard backport: this build has no root certificates
                    // of its own; a client trusts what the system trusts.
                    #[cfg({TARGET})]
                    if config.tls_built_in_root_certs {{
                        crate::tls::add_system_roots(&mut root_cert_store)?;
                    }}
'''

# What "rustls-tls-manual-roots" makes reqwest depend on. A release locks the
# ones its reqwest names; the others do not exist for it.
RUSTLS_DEPENDENCIES = ("hyper-rustls", "rustls", "rustls-pemfile", "rustls-pki-types", "tokio-rustls")
SYSTEM_ROOTS_DEPENDENCY = "security-framework"
PROVIDER = "ring"


class RewriteError(ValueError):
    pass


def read(path: Path) -> str:
    if not path.is_file() or path.is_symlink():
        raise RewriteError(f"{path}: no such source file")
    return path.read_bytes().decode("utf-8")


def replace_once(path: Path, text: str, before: str, after: str, what: str) -> str:
    if text.count(before) != 1:
        raise RewriteError(
            f"{path}: {what} is not written the way reqwest 0.12.15 to 0.12.23 write it"
        )
    return text.replace(before, after)


def rewritten(crate: Path) -> list[tuple[Path, str]]:
    manifest_path = crate / "Cargo.toml"
    manifest = read(manifest_path)
    if 'name = "reqwest"' not in manifest:
        raise RewriteError(f"{crate}: not a copy of reqwest")
    if manifest.count("\nrustls-tls-manual-roots = [") != 1:
        raise RewriteError(f"{manifest_path}: no feature that starts 'rustls-tls-manual-roots = ['")
    if "security-framework" in manifest or 'target_arch = "x86"' in manifest:
        raise RewriteError(f"{manifest_path}: already names what this rule adds; review by hand")
    manifest = replace_once(
        manifest_path, manifest, FEATURE_BEFORE, FEATURE_AFTER, "the default-tls feature"
    )
    manifest = replace_once(
        manifest_path, manifest, PROVIDER_BEFORE, PROVIDER_AFTER, "the feature that selects ring"
    )
    if not manifest.endswith("\n"):
        manifest += "\n"
    manifest += DEPENDENCY

    tls_path = crate / "src" / "tls.rs"
    client_path = crate / "src" / "async_impl" / "client.rs"
    tls, client = read(tls_path), read(client_path)
    for path, text in ((tls_path, tls), (client_path, client)):
        if 'target_arch = "x86"' in text:
            raise RewriteError(f"{path}: already distinguishes 32-bit targets; review by hand")
    tls = replace_once(
        tls_path, tls, by_default.BACKEND_BEFORE, by_default.BACKEND_AFTER, "the default TLS backend"
    )
    if not tls.endswith("\n"):
        tls += "\n"
    tls += ROOTS_FUNCTION
    if client.count("tls_built_in_root_certs: bool,") != 1:
        raise RewriteError(f"{client_path}: the client's configuration has no tls_built_in_root_certs")
    client = replace_once(
        client_path, client, CLIENT_BEFORE, CLIENT_AFTER, "the root certificates of a Rustls client"
    )
    return [(manifest_path, manifest), (tls_path, tls), (client_path, client)]


def edges(release_lock: Path) -> list[str]:
    """The edges the rule adds to a release's lock, as lock-declared-edges.py takes them.

    ``-`` reads the lock from standard input.
    """
    try:
        if str(release_lock) == "-":
            release_lock = Path("the release's lock")
            text = sys.stdin.buffer.read().decode("utf-8")
        else:
            text = release_lock.read_text(encoding="utf-8")
        packages = tomllib.loads(text).get("package", [])
    except tomllib.TOMLDecodeError as exc:
        raise RewriteError(f"{release_lock}: {exc}") from exc

    def only(name: str, required: bool = True) -> dict | None:
        found = [package for package in packages if package.get("name") == name]
        if not found and not required:
            return None
        if len(found) != 1 or found[0].get("source") != REGISTRY:
            raise RewriteError(
                f"{release_lock}: {name} is locked {len(found)} times as a crates.io package; "
                "this rule needs exactly one"
            )
        return found[0]

    def names(package: dict) -> set[str]:
        return {dependency.split(" ")[0] for dependency in package.get("dependencies", [])}

    reqwest_packages = [
        package for package in packages
        if package.get("name") == "reqwest" and str(package.get("version", "")).startswith("0.12.")
    ]
    if len(reqwest_packages) != 1 or reqwest_packages[0].get("source") != REGISTRY:
        raise RewriteError(f"{release_lock}: reqwest 0.12 is locked {len(reqwest_packages)} times")
    reqwest = reqwest_packages[0]
    if "rustls" in names(reqwest):
        raise RewriteError(f"{release_lock}: reqwest already depends on rustls; this rule is not for it")
    result = []
    for name in (*RUSTLS_DEPENDENCIES, SYSTEM_ROOTS_DEPENDENCY):
        # rustls-pemfile is a dependency of the older reqwest only.
        package = only(name, required=name != "rustls-pemfile")
        if package is not None and name not in names(reqwest):
            result.append(f"reqwest@{reqwest['version']}>{name}@{package['version']}")
    rustls, provider = only("rustls"), only(PROVIDER)
    if PROVIDER not in names(rustls):
        result.append(f"rustls@{rustls['version']}>{PROVIDER}@{provider['version']}")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("path", type=Path, help="the local reqwest copy, or with --edges the release's Cargo.lock")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="say whether the rule fits; write nothing")
    mode.add_argument("--edges", action="store_true", help="print the lock edges the rule adds")
    args = parser.parse_args(argv)
    try:
        if args.edges:
            print("\n".join(edges(args.path)))
            return 0
        results = rewritten(args.path)
    except (RewriteError, OSError, UnicodeError) as exc:
        print(f"reqwest-rustls-system-roots: {exc}", file=sys.stderr)
        return 1
    if not args.check:
        for path, text in results:
            path.write_bytes(text.encode("utf-8"))
        print("reqwest: Rustls with the system's root certificates on 32-bit macOS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
