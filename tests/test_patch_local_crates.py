"""Local crates are added to a workspace manifest without touching the rest."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "patch-local-crates.py"

# The shape of the oldest releases: no patch table at all.
BARE = '[workspace]\nmembers = ["cli", "core"]\n\n[profile.release]\nlto = "fat"\n'
# The shape of most releases: the table exists and patches something else.
PATCHED = (
    '[workspace]\nmembers = ["cli"]\n\n[profile.release]\nstrip = "symbols"\n\n'
    "[patch.crates-io]\n"
    '# ratatui = { path = "../../ratatui" }\n'
    'ratatui = { git = "https://example.invalid/ratatui", branch = "patch" }\n'
)


class PatchLocalCrates(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.manifest = Path(directory.name) / "Cargo.toml"

    def run_tool(self, *names: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--manifest", str(self.manifest), *names],
            capture_output=True, text=True, check=False,
        )

    def test_creates_the_table_when_the_release_has_none(self) -> None:
        self.manifest.write_bytes(BARE.encode())
        result = self.run_tool("ring", "mio")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.manifest.read_bytes().decode()
        # The release's own text is still there, byte for byte, in front.
        self.assertTrue(text.startswith(BARE))
        self.assertEqual(
            tomllib.loads(text)["patch"]["crates-io"],
            {"ring": {"path": "patches/ring"}, "mio": {"path": "patches/mio"}},
        )

    def test_adds_to_an_existing_table_and_keeps_its_entries(self) -> None:
        self.manifest.write_bytes(PATCHED.encode())
        result = self.run_tool("tokio", "security-framework")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = self.manifest.read_bytes().decode()
        parsed = tomllib.loads(text)
        self.assertEqual(
            parsed["patch"]["crates-io"],
            {
                "tokio": {"path": "patches/tokio"},
                "security-framework": {"path": "patches/security-framework"},
                "ratatui": {"git": "https://example.invalid/ratatui", "branch": "patch"},
            },
        )
        self.assertEqual(parsed["profile"], {"release": {"strip": "symbols"}})
        # Only lines were inserted; none of the release's lines changed.
        added = [line for line in text.splitlines() if line not in PATCHED.splitlines()]
        self.assertEqual(
            added,
            ['tokio = { path = "patches/tokio" }',
             'security-framework = { path = "patches/security-framework" }'],
        )

    def test_keeps_windows_line_ends(self) -> None:
        self.manifest.write_bytes(PATCHED.replace("\n", "\r\n").encode())
        self.assertEqual(self.run_tool("mio").returncode, 0)
        data = self.manifest.read_bytes()
        self.assertIn(b'mio = { path = "patches/mio" }\r\n', data)
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))

    def test_refuses_what_it_cannot_do_safely(self) -> None:
        cases = {
            "a crate the release patches itself": (PATCHED, ("ratatui",), "already patches ratatui"),
            "a repeated name": (BARE, ("mio", "mio"), "exactly once"),
            "a name that is not a crate": (BARE, ("../mio",), "invalid crate name"),
            "a manifest that is no workspace": ('[package]\nname = "x"\n', ("mio",), "not a workspace"),
            "a table in another spelling": (
                '[workspace]\n\n[patch]\ncrates-io = { a = { path = "a" } }\n',
                ("mio",), "not written as a plain table header",
            ),
            "broken TOML": ("[workspace\n", ("mio",), "does not parse"),
        }
        for label, (text, names, message) in cases.items():
            with self.subTest(label):
                self.manifest.write_bytes(text.encode())
                result = self.run_tool(*names)
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)
                # A refusal leaves the manifest exactly as it was.
                self.assertEqual(self.manifest.read_bytes(), text.encode())


if __name__ == "__main__":
    unittest.main()
