from __future__ import annotations

import json
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
OVERLAYS = ROOT / "patches" / "families" / "slf-02-52eca26f8470" / "overlays"
PROVENANCE = OVERLAYS / "provenance.json"


class Family02OverlayTests(unittest.TestCase):
    def test_patch_files_are_valid_and_minimal(self) -> None:
        expected = {
            "mio-1.0.4-fdupfd-snow-leopard.patch": (
                "10\t1\tsrc/sys/unix/selector/kqueue.rs"
            ),
            "tokio-1.46.1-fdupfd-snow-leopard.patch": (
                "14\t4\tsrc/runtime/signal/mod.rs"
            ),
        }
        for name, numstat in expected.items():
            patch = OVERLAYS / name
            process = subprocess.run(
                ["git", "apply", "--numstat", "--", str(patch)],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertEqual(process.stdout.strip(), numstat)

    def test_mio_patch_preserves_cloexec_and_closes_on_failure(self) -> None:
        patch = (OVERLAYS / "mio-1.0.4-fdupfd-snow-leopard.patch").read_text(
            encoding="utf-8"
        )
        self.assertIn("libc::F_DUPFD, 0", patch)
        self.assertIn("libc::F_SETFD, libc::FD_CLOEXEC", patch)
        self.assertIn("libc::close(fd)", patch)
        self.assertIn("OwnedFd::from_raw_fd(fd)", patch)
        self.assertNotIn("+        self.kq.try_clone()", patch)

    def test_tokio_patch_preserves_cloexec_and_closes_on_failure(self) -> None:
        patch = (OVERLAYS / "tokio-1.46.1-fdupfd-snow-leopard.patch").read_text(
            encoding="utf-8"
        )
        self.assertIn("libc::F_DUPFD, 0", patch)
        self.assertIn("libc::F_SETFD, libc::FD_CLOEXEC", patch)
        self.assertIn("libc::close(cloned_fd)", patch)
        self.assertIn("UnixStream::from_raw_fd(cloned_fd)", patch)
        self.assertNotIn("+        use std::mem::ManuallyDrop", patch)
        self.assertNotIn("+            ManuallyDrop::new", patch)

    def test_provenance_pins_exact_family_sources_and_reuse(self) -> None:
        data = json.loads(PROVENANCE.read_text(encoding="utf-8"))
        self.assertEqual(data["family_id"], "slf-02-52eca26f8470")
        self.assertEqual(data["release_ref"], "rust-v0.11.0")
        self.assertEqual(
            data["release_commit"], "c3e5de0e13a6013a5e4af25e853282065c74f2c1"
        )
        expected = {
            "mio": (
                "1.0.4",
                "78bed444cc8a2160f01cbcf811ef18cac863ad68ae8ca62092e8db51d51c761c",
            ),
            "tokio": (
                "1.46.1",
                "0cc3a2344dafbe23a245241fe8b09735b521110d30fcefbbd5feb1797ca35d17",
            ),
            "ring": (
                "0.17.14",
                "a4689e6c2294d81e88dc6261c768b63bc4fcdb852be6d1352498b114f61383b7",
            ),
            "security-framework": (
                "2.11.1",
                "897b2245f0b511c87893af39b033e5ca9cce68824c4d7e7630b5a1d339658d02",
            ),
        }
        for name, (version, archive_sha256) in expected.items():
            self.assertEqual(data["crates"][name]["version"], version)
            self.assertEqual(data["crates"][name]["archive_sha256"], archive_sha256)

        for name in ("ring", "security-framework"):
            self.assertTrue((ROOT / data["crates"][name]["reuse"]).exists())


if __name__ == "__main__":
    unittest.main()
