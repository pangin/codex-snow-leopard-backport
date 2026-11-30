from __future__ import annotations

from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "scripts" / "test-completion-on-snow-leopard.sh"


class HistoricalRuntimeProbeTests(unittest.TestCase):
    def test_completion_probe_is_physical_isolated_and_bounded(self) -> None:
        script = PROBE.read_text(encoding="utf-8")
        self.assertIn('os_version" != "10.6.8"', script)
        self.assertIn('machine" != "i386"', script)
        self.assertIn("env -i", script)
        self.assertIn('HOME="$probe_home"', script)
        self.assertIn('TMPDIR="$probe_home"', script)
        self.assertIn('"$binary" completion bash', script)
        self.assertIn("completion_bytes=", script)
        self.assertIn("functional-probe:PASS", script)
        self.assertIn('case "$probe_home" in', script)
        self.assertNotIn("$HOME/.codex", script)


if __name__ == "__main__":
    unittest.main()
