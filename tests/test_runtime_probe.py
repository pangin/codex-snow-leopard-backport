from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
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
        self.assertIn("limit=${CODEX_SL_COMPLETION_LIMIT:-120}", script)


class CompletionProbeOutcomes(unittest.TestCase):
    """Run the probe with stand-ins for the Mac's tools and for Codex."""

    def setUp(self) -> None:
        git_bash = Path("C:/Program Files/Git/bin/bash.exe")
        self.bash = str(git_bash) if os.name == "nt" and git_bash.is_file() else shutil.which("bash")
        if not self.bash:
            self.skipTest("Bash unavailable")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        tools = self.base / "tools"
        tools.mkdir()
        self.write(tools / "sw_vers", "#!/bin/sh\necho 10.6.8\n")
        self.write(tools / "uname", "#!/bin/sh\necho i386\n")
        self.tools = tools

    @staticmethod
    def write(path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8", newline="\n")
        path.chmod(0o755)

    def probe(self, codex: str, limit: int) -> subprocess.CompletedProcess[str]:
        binary = self.base / "codex"
        self.write(binary, codex)
        environment = dict(
            os.environ,
            PATH=self.tools.as_posix() + os.pathsep + os.environ["PATH"],
            TMPDIR=self.base.as_posix(),
            CODEX_SL_COMPLETION_LIMIT=str(limit),
        )
        # Put the stand-ins first, in the shell's own spelling of the path.
        script = (
            'tools=$1; shift; '
            'if command -v cygpath >/dev/null 2>&1; then tools=$(cygpath -u "$tools"); fi; '
            'PATH="$tools:$PATH"; export PATH; exec sh "$@"'
        )
        return subprocess.run(
            [self.bash, "-c", script, "probe", self.tools.as_posix(), PROBE.as_posix(), binary.as_posix()],
            capture_output=True, text=True, check=False, timeout=120, env=environment,
        )

    def test_a_codex_that_prints_and_exits_passes(self) -> None:
        result = self.probe('#!/bin/sh\necho "complete -F _codex codex"\n', limit=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("completion_marker=present", result.stdout)
        self.assertIn("functional-probe:PASS", result.stdout)

    def test_a_codex_that_prints_everything_and_never_exits_fails_within_the_limit(self) -> None:
        result = self.probe(
            '#!/bin/sh\necho "complete -F _codex codex"\nexec sleep 300\n', limit=3
        )
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("completion bash did not exit within 3 seconds; it had written", result.stderr)
        self.assertIn("classification: the process does not terminate", result.stderr)
        self.assertNotIn("functional-probe:PASS", result.stdout)

    def test_a_codex_that_fails_is_reported_with_its_status(self) -> None:
        result = self.probe('#!/bin/sh\necho broken >&2\nexit 9\n', limit=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn("completion bash failed with exit status 9", result.stderr)
        self.assertIn("broken", result.stderr)


if __name__ == "__main__":
    unittest.main()
