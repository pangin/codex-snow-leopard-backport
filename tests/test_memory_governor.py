"""The memory governor pauses the youngest compilers instead of losing one."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import textwrap
import unittest


ROOT = Path(__file__).resolve().parents[1]
GOVERNOR = ROOT / "scripts" / "memory-governor.py"
BUILD = ROOT / "scripts" / "build-latest-cross.sh"
MIB = 1 << 20

# Stands in for rustc: holds some memory for a while, then records that it
# finished and whether the governor ever stopped it. The interpreter is named
# directly: through /usr/bin/env the process would be called python3, and the
# governor finds compilers by their process name.
FAKE_COMPILER = f"#!{sys.executable}\n" + """\
import sys, time
megabytes, seconds, marker = int(sys.argv[1]), float(sys.argv[2]), sys.argv[3]
block = bytearray(megabytes << 20)
for offset in range(0, len(block), 4096):
    block[offset] = 1
started = time.monotonic()
# Work in small steps: while the process is stopped none of them elapse, so a
# pause shows up as extra wall-clock time.
for _ in range(round(seconds / 0.05)):
    time.sleep(0.05)
open(marker, "w").write(f"{time.monotonic() - started:.2f} {time.time():.2f}\\n")
"""


@unittest.skipUnless(sys.platform == "linux", "process control through /proc is Linux-only")
class MemoryGovernor(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.compiler = self.root / "rustc"
        self.compiler.write_text(FAKE_COMPILER, encoding="utf-8")
        self.compiler.chmod(0o755)

    def govern(self, *arguments: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(GOVERNOR), "--interval", "0.1", *arguments],
            capture_output=True, text=True, check=False, timeout=timeout,
        )

    def build_command(self, megabytes: int | tuple[int, int, int], seconds: float) -> list[str]:
        # Three compilers, started a little apart, as Cargo would run them.
        sizes = (megabytes,) * 3 if isinstance(megabytes, int) else megabytes
        script = textwrap.dedent(
            f"""\
            sizes=({sizes[0]} {sizes[1]} {sizes[2]})
            for index in 1 2 3; do
                "{self.compiler}" "${{sizes[index - 1]}}" {seconds} "{self.root}/done-$index" &
                sleep 0.4
            done
            wait
            """
        )
        return ["--", "bash", "-c", script]

    def finished(self) -> dict[int, tuple[float, float]]:
        result = {}
        for index in (1, 2, 3):
            slept, at = (self.root / f"done-{index}").read_text(encoding="utf-8").split()
            result[index] = (float(slept), float(at))
        return result

    def test_pauses_the_youngest_and_lets_every_compiler_finish(self) -> None:
        # Three compilers of ~50 MiB each against a 100 MiB high mark. None
        # counts as large here, so only their sum matters.
        result = self.govern(
            "--limit-bytes", str(200 * MIB), "--high", "0.5", "--low", "0.3", "--large", "1",
            *self.build_command(40, 2.0),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("memory-governor: paused rustc", result.stderr)
        self.assertIn("above 100 MiB", result.stderr)
        self.assertIn("memory-governor: resumed rustc", result.stderr)
        finished = self.finished()
        # The oldest was never stopped. The youngest waited for memory: left
        # alone it would finish 0.8 s after the oldest. (It may be stopped
        # before it starts its own clock, so compare finishing times.)
        self.assertLess(finished[1][0], 2.6)
        self.assertGreater(finished[3][1] - finished[1][1], 1.5)

    def test_a_large_compiler_runs_alone_even_with_memory_to_spare(self) -> None:
        # The first compiler holds ~70 MiB of a 200 MiB limit, the others
        # almost nothing. Their sum stays far below the high mark, but the
        # small ones are stopped at once so that they cannot grow beside it.
        result = self.govern(
            "--limit-bytes", str(200 * MIB), "--high", "0.9", "--low", "0.8", "--large", "0.3",
            *self.build_command((60, 2, 2), 2.0),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("is large"), 2, result.stderr)
        self.assertNotIn("above", result.stderr)
        finished = self.finished()
        self.assertLess(finished[1][0], 2.6)
        # Unpaused they would finish 0.4 s and 0.8 s after the first.
        self.assertGreater(finished[2][1] - finished[1][1], 1.0)
        self.assertGreater(finished[3][1] - finished[1][1], 1.0)
        # Once the large one is gone the small ones run side by side again.
        self.assertLess(abs(finished[3][1] - finished[2][1]), 1.0)

    def test_never_stops_a_compiler_on_its_way_to_becoming_the_linker(self) -> None:
        # rustc starts the linker by forking: for an instant the child is a
        # second "rustc" as large as its parent. Stopped then, it would be
        # the linker, stopped for good, and the build would never end.
        linking = self.root / "rustc-that-links"
        linking.mkdir()
        compiler = linking / "rustc"
        compiler.write_text(
            f"#!{sys.executable}\n"
            + textwrap.dedent(
                """\
                import os, sys, time
                block = bytearray(60 << 20)
                for offset in range(0, len(block), 4096):
                    block[offset] = 1
                time.sleep(0.5)
                child = os.fork()
                if child == 0:
                    time.sleep(1.0)  # still called rustc, still holding the pages
                    os.execvp("sleep", ["sleep", "1"])
                os.waitpid(child, 0)
                open(sys.argv[1], "w").write("linked\\n")
                """
            ),
            encoding="utf-8",
        )
        compiler.chmod(0o755)
        done = self.root / "linked"
        # The shell stays the parent, as Cargo is of a real compiler.
        try:
            result = self.govern(
                "--limit-bytes", str(200 * MIB), "--large", "0.15", "--",
                "bash", "-c", f'"{compiler}" "{done}"; exit $?', timeout=30,
            )
        except subprocess.TimeoutExpired:
            self.fail("the build hung: the child was stopped and never resumed")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(done.read_text(encoding="utf-8"), "linked\n")
        self.assertNotIn("paused", result.stderr)

    def test_leaves_a_build_alone_below_the_mark(self) -> None:
        result = self.govern(
            "--limit-bytes", str(4096 * MIB), *self.build_command(8, 0.5)
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("paused", result.stderr)
        self.assertTrue(all(slept < 1.5 for slept, _ in self.finished().values()))

    def test_keeps_a_lone_compiler_running_whatever_it_uses(self) -> None:
        result = self.govern(
            "--limit-bytes", str(32 * MIB), "--", str(self.compiler), "40", "0.5",
            str(self.root / "done-1"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("paused", result.stderr)

    def test_returns_the_status_of_the_command(self) -> None:
        self.assertEqual(self.govern("--", "bash", "-c", "exit 7").returncode, 7)
        self.assertEqual(self.govern("--", "bash", "-c", "kill -KILL $$").returncode, 137)
        self.assertEqual(self.govern("--high", "0.4", "--low", "0.5", "--", "true").returncode, 2)
        self.assertEqual(self.govern().returncode, 2)


class GovernedBuild(unittest.TestCase):
    def test_the_release_build_runs_cargo_under_the_governor(self) -> None:
        build = BUILD.read_text(encoding="utf-8")
        self.assertIn('python3 "$script_root/scripts/memory-governor.py" -- \\\n', build)
        governed = build.index("memory-governor.py")
        self.assertLess(governed, build.index("--bin \"$binary\""))
        # Losing a compiler to the kernel is still handled, as the last resort.
        self.assertIn("signal: 9, SIGKILL", build)


if __name__ == "__main__":
    unittest.main()
