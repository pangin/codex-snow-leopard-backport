#!/usr/bin/env python3
"""Print the SHA256 fingerprints of the host keys PuTTY has cached for a host.

Plink and PSCP reuse the owner's open PuTTY session when connection sharing
is on. They then do no key exchange of their own, so ``-hostkey`` decides
nothing for them: the host was verified once, by the session that was shared,
against PuTTY's host-key cache. Reading the cached key back and comparing its
fingerprint with the pinned one closes that gap.

Only the public keys cached for the named host are read, never a session or
a private key. One line per key: ``ALGORITHM BITS SHA256:FINGERPRINT``.
Exit status 3 means this is not a system with a PuTTY cache to read.
"""

from __future__ import annotations

import base64
import hashlib
import struct
import sys

CACHE = r"Software\SimonTatham\PuTTY\SshHostKeys"


def mpint(value: int) -> bytes:
    raw = value.to_bytes((value.bit_length() + 8) // 8, "big") if value else b""
    return struct.pack(">I", len(raw)) + raw


def string(raw: bytes) -> bytes:
    return struct.pack(">I", len(raw)) + raw


def fingerprint(blob: bytes) -> str:
    return "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode().rstrip("=")


def describe(algorithm: str, data: str) -> tuple[int, str] | None:
    """Rebuild the SSH public-key blob from PuTTY's cache encoding."""
    if algorithm == "rsa2":
        exponent, modulus = (int(part, 16) for part in data.split(","))
        return modulus.bit_length(), fingerprint(
            string(b"ssh-rsa") + mpint(exponent) + mpint(modulus)
        )
    if algorithm == "dss":
        p, q, g, y = (int(part, 16) for part in data.split(","))
        return p.bit_length(), fingerprint(
            string(b"ssh-dss") + mpint(p) + mpint(q) + mpint(g) + mpint(y)
        )
    return None


def main(argv: list[str]) -> int:
    if len(argv) not in (2, 3):
        print(f"usage: {argv[0]} HOST [PORT]", file=sys.stderr)
        return 2
    host, port = argv[1], argv[2] if len(argv) == 3 else "22"
    try:
        import winreg
    except ImportError:
        print("no PuTTY host-key cache on this system", file=sys.stderr)
        return 3
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, CACHE)
    except OSError:
        print("PuTTY has no host-key cache for this user", file=sys.stderr)
        return 3
    found = 0
    index = 0
    with key:
        while True:
            try:
                name, data, _ = winreg.EnumValue(key, index)
            except OSError:
                break
            index += 1
            algorithm, _, where = name.partition("@")
            if where != f"{port}:{host}":
                continue
            described = describe(algorithm, str(data))
            if described is None:
                print(f"{algorithm} - not-computed")
            else:
                print(f"{algorithm} {described[0]} {described[1]}")
            found += 1
    if not found:
        print(f"PuTTY has cached no host key for {host} port {port}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
