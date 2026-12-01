#!/usr/bin/env python3
"""Make a local copy of reqwest 0.12 start every client with Rustls on 32-bit macOS.

reqwest picks a TLS backend per client. With its default features the choice
is the system's TLS, which on macOS is Secure Transport, and on Mac OS X 10.6
that ends at TLS 1.0: no service accepts it any more, and every request of a
Codex built that way fails before it is sent ("error sending request"). Where
a release compiles Rustls into reqwest as well, the other backend is already
there and only has to be the one a new client starts with.

Two places of the crate are rewritten, each only for 32-bit macOS:

- ``src/tls.rs``: ``TlsBackend::default()`` is Rustls. A build of that target
  without Rustls stops with a compile error instead of producing a binary
  that cannot reach anything.
- ``src/async_impl/client.rs``: the system's root certificates, which reqwest
  reads when a release also asks for native roots, are read inside an
  autorelease pool. The objects Security.framework hands out are autoreleased
  and the thread that builds a client has no pool; without one 10.6 logs
  ``__NSAutoreleaseNoPool(): ... just leaking`` for each of them.

Both places are byte-identical in reqwest 0.12.15, 0.12.22, 0.12.23 and
0.12.28. A copy in which either reads differently is refused.

    reqwest-rustls-by-default.py [--check] PATH/TO/reqwest
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


TARGET = 'all(target_os = "macos", target_arch = "x86")'

BACKEND_BEFORE = '''impl Default for TlsBackend {
    fn default() -> TlsBackend {
        #[cfg(all(feature = "default-tls", not(feature = "http3")))]
        {
            TlsBackend::Default
        }

        #[cfg(any(
            all(feature = "__rustls", not(feature = "default-tls")),
            feature = "http3"
        ))]
        {
            TlsBackend::Rustls
        }
    }
}
'''

BACKEND_AFTER = f'''impl Default for TlsBackend {{
    fn default() -> TlsBackend {{
        #[cfg({TARGET})]
        {{
            TlsBackend::Rustls
        }}

        #[cfg(all(
            not({TARGET}),
            feature = "default-tls",
            not(feature = "http3")
        ))]
        {{
            TlsBackend::Default
        }}

        #[cfg(all(
            not({TARGET}),
            any(
                all(feature = "__rustls", not(feature = "default-tls")),
                feature = "http3"
            )
        ))]
        {{
            TlsBackend::Rustls
        }}
    }}
}}

// Mac OS X 10.6's own TLS ends at version 1.0, which no service accepts any
// more. A 32-bit macOS build has to bring its own.
#[cfg(all({TARGET}, not(feature = "__rustls")))]
compile_error!("reqwest is built without Rustls for 32-bit macOS: no request would reach a server");
'''

ROOTS_BEFORE = "                        let load_results = rustls_native_certs::load_native_certs();\n"

ROOTS_AFTER = f'''                        #[cfg(not({TARGET}))]
                        let load_results = rustls_native_certs::load_native_certs();
                        // Mac OS X 10.6: Security.framework autoreleases what it hands
                        // out, and the thread that builds a client has no pool.
                        #[cfg({TARGET})]
                        let load_results = {{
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
                            // SAFETY: popped by Drop before this block is left.
                            let _pool = Pool(unsafe {{ objc_autoreleasePoolPush() }});
                            rustls_native_certs::load_native_certs()
                        }};
'''

EDITS = (
    ("src/tls.rs", BACKEND_BEFORE, BACKEND_AFTER, "the default TLS backend"),
    ("src/async_impl/client.rs", ROOTS_BEFORE, ROOTS_AFTER, "the reading of the system's root certificates"),
)


class RewriteError(ValueError):
    pass


def rewritten(crate: Path) -> list[tuple[Path, str]]:
    manifest = crate / "Cargo.toml"
    if not manifest.is_file() or 'name = "reqwest"' not in manifest.read_text(encoding="utf-8"):
        raise RewriteError(f"{crate}: not a copy of reqwest")
    results = []
    for relative, before, after, what in EDITS:
        path = crate / relative
        if not path.is_file() or path.is_symlink():
            raise RewriteError(f"{path}: no such source file")
        text = path.read_bytes().decode("utf-8")
        if 'target_arch = "x86"' in text:
            raise RewriteError(f"{path}: already distinguishes 32-bit targets; review by hand")
        if text.count(before) != 1:
            raise RewriteError(
                f"{path}: {what} is not written the way reqwest 0.12.15 to 0.12.28 write it"
            )
        results.append((path, text.replace(before, after)))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("crate", type=Path, help="directory of the local reqwest copy")
    parser.add_argument("--check", action="store_true", help="say whether the rule fits; write nothing")
    args = parser.parse_args(argv)
    try:
        results = rewritten(args.crate)
    except (RewriteError, OSError, UnicodeError) as exc:
        print(f"reqwest-rustls-by-default: {exc}", file=sys.stderr)
        return 1
    if not args.check:
        for path, text in results:
            path.write_bytes(text.encode("utf-8"))
        print("reqwest: every client starts with Rustls on 32-bit macOS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
