from __future__ import annotations

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
AT_FAMILY = ("unlinkat", "renameat", "fchmodat")


class LatestCompatSources(unittest.TestCase):
    def test_at_family_stays_out_of_the_recipe_pinned_source(self) -> None:
        # Historical recipes pin compat/getentropy.c by digest, so entry points
        # that only newer toolchains need live in their own translation unit.
        pinned = (ROOT / "compat" / "getentropy.c").read_text(encoding="utf-8")
        at_family = (ROOT / "compat" / "at_family.c").read_text(encoding="utf-8")
        for name in AT_FAMILY:
            with self.subTest(function=name):
                self.assertRegex(at_family, rf"(?m)^int {name}\(")
                self.assertIsNone(re.search(rf"(?m)^int {name}\(", pinned))

    def test_latest_builders_compile_both_sources(self) -> None:
        for script in ("build-latest-cross.sh", "build-toolchain-compat.sh"):
            with self.subTest(script=script):
                text = (ROOT / "scripts" / script).read_text(encoding="utf-8")
                self.assertRegex(text, r"for \w+ in getentropy at_family[ ;]")
                self.assertIn('rm -f -- "$', text)

    def test_codex_also_gets_the_acl_mask_that_only_it_calls(self) -> None:
        # The standard library does not use ACLs, so the toolchain's archive
        # stays as it was built; Codex links one more entry point.
        shim = (ROOT / "compat" / "acl_permset_mask.c").read_text(encoding="utf-8")
        self.assertRegex(shim, r"(?m)^int acl_get_permset_mask_np\(")
        codex = (ROOT / "scripts" / "build-latest-cross.sh").read_text(encoding="utf-8")
        toolchain = (ROOT / "scripts" / "build-toolchain-compat.sh").read_text(encoding="utf-8")
        self.assertIn("in getentropy at_family acl_permset_mask; do", codex)
        self.assertNotIn("acl_permset_mask", toolchain)
        verifier = (ROOT / "scripts" / "verify-snow-leopard-binary.sh").read_text(encoding="utf-8")
        self.assertIn("_acl_get_permset_mask_np", verifier)

    def test_rust_199_bootstrap_links_the_rebuilt_archive(self) -> None:
        config = (
            ROOT / "toolchains" / "bootstrap.rust-1.99.1.container.toml"
        ).read_text(encoding="utf-8")
        flags = [line for line in config.splitlines() if line.startswith("rustflags")]
        self.assertEqual(
            flags,
            ['rustflags = ["-Clink-arg=/work/toolchain-compat/libcodex_sl_compat.a"]'],
        )

    def test_verifier_rejects_unresolved_at_family(self) -> None:
        verifier = (
            ROOT / "scripts" / "verify-snow-leopard-binary.sh"
        ).read_text(encoding="utf-8")
        for name in AT_FAMILY:
            with self.subTest(function=name):
                self.assertIn(f"    _{name} \\\n", verifier)


if __name__ == "__main__":
    unittest.main()
