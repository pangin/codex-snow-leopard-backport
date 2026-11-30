from __future__ import annotations

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / "scripts" / "stage-family-02-cross.sh"


class Family02StageTests(unittest.TestCase):
    def test_stage_is_identity_and_archive_bound(self) -> None:
        script = STAGE.read_text(encoding="utf-8")
        self.assertIn('[[ "$actual_commit" != "$CODEX_COMMIT" ]]', script)
        self.assertIn("slf-02-52eca26f8470", script)
        for name, version, checksum in (
            (
                "ring",
                "0.17.14",
                "a4689e6c2294d81e88dc6261c768b63bc4fcdb852be6d1352498b114f61383b7",
            ),
            (
                "security-framework",
                "2.11.1",
                "897b2245f0b511c87893af39b033e5ca9cce68824c4d7e7630b5a1d339658d02",
            ),
            (
                "mio",
                "1.0.4",
                "78bed444cc8a2160f01cbcf811ef18cac863ad68ae8ca62092e8db51d51c761c",
            ),
            (
                "tokio",
                "1.46.1",
                "0cc3a2344dafbe23a245241fe8b09735b521110d30fcefbbd5feb1797ca35d17",
            ),
        ):
            self.assertIn(f"{name}-{version}", script)
            self.assertIn(checksum, script)

    def test_stage_preserves_lock_and_uses_exact_family_overlays(self) -> None:
        script = STAGE.read_text(encoding="utf-8")
        self.assertIn("manifest-local-crates.patch", script)
        self.assertIn("lock-local-crates.patch", script)
        self.assertIn("mio-1.0.4-fdupfd-snow-leopard.patch", script)
        self.assertIn("tokio-1.46.1-fdupfd-snow-leopard.patch", script)
        self.assertIn("ring-i686-apple-darwin.patch", script)
        self.assertIn('git -C "$codex_root" diff --check', script)
        self.assertNotIn("cargo update", script)


if __name__ == "__main__":
    unittest.main()
