#!/usr/bin/env python3
"""Make every HTTP client of a Codex release start with Rustls on 32-bit macOS.

Codex builds its HTTP clients in ``codex-rs/http-client/src/client_builder.rs``.
A builder starts with the transport's own TLS stack, which on macOS is the
system's, and switches to Rustls only where a caller asks for it. On Mac OS X
10.6 the system's TLS ends at version 1.0, which the service no longer
accepts. A request then fails before it is sent ("error sending request"):
the model list cannot be refreshed, and the HTTPS transport that the
WebSocket one falls back on never connects. On the Mac the same binary
reaches the service on every route once its clients are built with Rustls.

This rewrites the one line that sets a builder's starting choice, so that
32-bit macOS starts with Rustls. That is a path the release already has: it
installs the crypto provider and calls ``use_rustls_tls()``. Every other
target is unchanged. The file is refused unless it has exactly that line and
that path, so a release that builds its clients another way is read first.

    use-rustls-by-default.py [--check] CODEX_RS/http-client
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys


SOURCE = "src/client_builder.rs"
DEFAULT_LINE = re.compile(r"^(?P<indent>[ \t]*)tls_backend: TlsBackend::TransportDefault,[ \t]*$", re.M)
BACKENDS = re.compile(r"\benum TlsBackend \{(?P<body>[^{}]*)\}")
# Where the builder turns its choice into the transport's setting.
RUSTLS_PATH = re.compile(
    r"if self\.tls_backend == TlsBackend::Rustls\b[^{}]*\{[^{}]*"
    r"ensure_rustls_crypto_provider\(\);[^{}]*\.use_rustls_tls\(\)",
)
TARGET = 'all(target_os = "macos", target_arch = "x86")'


class RewriteError(ValueError):
    pass


def rewritten(text: str, name: str) -> str:
    if "target_arch" in text:
        raise RewriteError(f"{name}: already distinguishes architectures; review by hand")
    backends = BACKENDS.search(text)
    if backends is None or not {"TransportDefault", "Rustls"} <= set(
            re.findall(r"\b[A-Z][A-Za-z]+\b", backends.group("body"))):
        raise RewriteError(f"{name}: no TlsBackend with the choices TransportDefault and Rustls")
    if RUSTLS_PATH.search(text) is None:
        raise RewriteError(
            f"{name}: the builder does not install the crypto provider and call "
            "use_rustls_tls() where its choice is Rustls"
        )
    defaults = DEFAULT_LINE.findall(text)
    if len(defaults) != 1:
        raise RewriteError(
            f"{name}: expected one line that starts a builder with "
            f"TlsBackend::TransportDefault, found {len(defaults)}"
        )

    def replacement(match: re.Match[str]) -> str:
        indent = match.group("indent")
        lines = (
            "// Mac OS X 10.6's own TLS ends at version 1.0, which the service no",
            "// longer accepts: there every client starts with Rustls.",
            f"tls_backend: if cfg!({TARGET}) {{",
            "    TlsBackend::Rustls",
            "} else {",
            "    TlsBackend::TransportDefault",
            "},",
        )
        return "\n".join(indent + line for line in lines)

    return DEFAULT_LINE.sub(replacement, text)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("crate", type=Path, help="crate directory, codex-rs/http-client")
    parser.add_argument("--check", action="store_true", help="say whether the rule fits; write nothing")
    args = parser.parse_args(argv)
    path = args.crate / SOURCE
    try:
        if not (args.crate / "Cargo.toml").is_file():
            raise RewriteError(f"{args.crate}: not a crate")
        if not path.is_file() or path.is_symlink():
            raise RewriteError(f"{path}: no such source file")
        text = rewritten(path.read_bytes().decode("utf-8"), str(path))
    except (RewriteError, OSError, UnicodeError) as exc:
        print(f"use-rustls-by-default: {exc}", file=sys.stderr)
        return 1
    if not args.check:
        path.write_bytes(text.encode("utf-8"))
        print(f"{SOURCE}: every client starts with Rustls on 32-bit macOS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
