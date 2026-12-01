from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "install-on-snow-leopard.sh"


@unittest.skipIf(os.name == "nt", "the installer manages POSIX symlinks")
@unittest.skipUnless(shutil.which("shasum"), "shasum unavailable")
class InstallOnSnowLeopard(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.link = self.home / ".local/bin/codex"
        self.root = self.home / ".local/share/codex-snow-leopard"

    def binary(self, name: str, version: str) -> tuple[Path, str]:
        path = self.home / name
        path.write_text(f"#!/bin/sh\necho 'codex-cli {version}'\n", encoding="utf-8")
        path.chmod(0o755)
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def install(self, candidate: Path, version: str, digest: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(SCRIPT), str(candidate), version, digest],
            env={"HOME": str(self.home), "PATH": os.environ["PATH"]},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_promotes_a_candidate_and_reports_the_previous_default(self) -> None:
        old, old_digest = self.binary("old", "0.1.0")
        first = self.install(old, "0.1.0", old_digest)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("previous_target=none", first.stdout)

        new, new_digest = self.binary("new", "0.2.0")
        second = self.install(new, "0.2.0", new_digest)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn(f"previous_target={self.root}/v0.1.0/codex", second.stdout)
        self.assertIn("install-on-snow-leopard: PASS", second.stdout)
        self.assertEqual(os.readlink(self.link), f"{self.root}/v0.2.0/codex")
        # The previous version stays on disk until the caller has archived it.
        self.assertTrue((self.root / "v0.1.0/codex").is_file())
        self.assertEqual(
            subprocess.check_output([str(self.link), "--version"], text=True).strip(),
            "codex-cli 0.2.0",
        )

    def test_a_second_build_of_the_installed_release_goes_beside_the_first(self) -> None:
        first, first_digest = self.binary("first", "0.2.0")
        self.assertEqual(self.install(first, "0.2.0", first_digest).returncode, 0)
        # The same version, another file: the release was built again.
        rebuilt = self.home / "rebuilt"
        rebuilt.write_text("#!/bin/sh\n# built again\necho 'codex-cli 0.2.0'\n", encoding="utf-8")
        rebuilt.chmod(0o755)
        rebuilt_digest = hashlib.sha256(rebuilt.read_bytes()).hexdigest()
        second = self.install(rebuilt, "0.2.0", rebuilt_digest)
        self.assertEqual(second.returncode, 0, second.stderr)
        beside = self.root / f"v0.2.0-{rebuilt_digest[:12]}" / "codex"
        self.assertEqual(os.readlink(self.link), str(beside))
        self.assertIn(f"previous_target={self.root}/v0.2.0/codex", second.stdout)
        self.assertIn(f"installed_sha256={rebuilt_digest}", second.stdout)
        # The first build is untouched and can be linked again.
        self.assertEqual(hashlib.sha256((self.root / "v0.2.0/codex").read_bytes()).hexdigest(),
                         first_digest)
        # Installing either of them again changes nothing but the link.
        again = self.install(rebuilt, "0.2.0", rebuilt_digest)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertEqual(os.readlink(self.link), str(beside))
        back = self.install(first, "0.2.0", first_digest)
        self.assertEqual(back.returncode, 0, back.stderr)
        self.assertEqual(os.readlink(self.link), f"{self.root}/v0.2.0/codex")

    def test_rejects_a_wrong_hash_or_version_without_touching_the_default(self) -> None:
        old, old_digest = self.binary("old", "0.1.0")
        self.assertEqual(self.install(old, "0.1.0", old_digest).returncode, 0)
        new, new_digest = self.binary("new", "0.2.0")
        for version, digest, message in (
            ("0.2.0", "0" * 64, "SHA-256 mismatch"),
            ("0.3.0", new_digest, "unexpected version"),
        ):
            with self.subTest(message=message):
                process = self.install(new, version, digest)
                self.assertNotEqual(process.returncode, 0)
                self.assertIn(message, process.stderr)
                self.assertEqual(os.readlink(self.link), f"{self.root}/v0.1.0/codex")
        self.assertFalse((self.root / "v0.2.0").exists())
        self.assertFalse((self.root / "v0.3.0").exists())


if __name__ == "__main__":
    unittest.main()
