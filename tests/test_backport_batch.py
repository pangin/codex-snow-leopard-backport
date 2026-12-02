"""The batch driver's ledger: what is recorded and what is skipped."""

from __future__ import annotations

import contextlib
import csv
import importlib.util
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "automation" / "backport-batch.py"
SPEC = importlib.util.spec_from_file_location("backport_batch", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
batch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(batch)

FETCHED = "fetched locked dependencies of rust-v0.170.0 for i686-apple-darwin and x86_64-unknown-linux-gnu\n"
DOWNLOAD_CHECK = "lock agrees with the release lock apart from 0 local crates\n"
STAGED = "staged Snow Leopard patches in /work/backports/rust-v0.170.0-batch-1\n"
LOCKED = "lock agrees with the release lock apart from 6 local crates\n"
COMPILED = "    Finished `release` profile [optimized] target(s) in 41m 02s\n"
VERIFIED = "verify-snow-leopard-binary: PASS\n"


class FailureClassification(unittest.TestCase):
    def test_names_the_first_step_that_did_not_finish(self) -> None:
        cases = {
            "fetch": "error: failed to download from `https://index.crates.io/config.json`\n",
            "stage": FETCHED + DOWNLOAD_CHECK
            + "error: patch failed: codex-rs/http-client/src/lib.rs:9\n"
            + "error: codex-rs/http-client/src/lib.rs: patch does not apply\n",
            "lock": FETCHED + DOWNLOAD_CHECK + STAGED
            + "lock-local-crates: the lock drifted from the release lock:\n"
            + "  hyper-util 0.1.20 gained socket2 0.5.10\n",
            "compile": FETCHED + DOWNLOAD_CHECK + STAGED + LOCKED
            + "   Compiling codex-tui v0.170.0\n"
            + "error[E0425]: cannot find function `posix_spawn_file_actions_addchdir_np`\n"
            + "error: could not compile `codex-utils-pty` (lib) due to 1 previous error\n",
            "verify": FETCHED + DOWNLOAD_CHECK + STAGED + LOCKED + COMPILED
            + "forbidden undefined symbol: _fchmodat\n",
            "archive": FETCHED + DOWNLOAD_CHECK + STAGED + LOCKED + COMPILED + VERIFIED
            + "build did not produce the reported binary: \n",
        }
        for step, log in cases.items():
            with self.subTest(step=step):
                self.assertEqual(batch.failure(log)[0], step)

    def test_reports_the_first_error_or_else_the_last_line(self) -> None:
        log = (
            FETCHED + DOWNLOAD_CHECK + STAGED + LOCKED
            + "warning: unused import\n"
            + "error[E0433]: failed to resolve: use of undeclared crate\n"
            + "error: could not compile `codex-core` (lib) due to 1 previous error\n"
        )
        self.assertEqual(
            batch.failure(log),
            ("compile", "error[E0433]: failed to resolve: use of undeclared crate"),
        )
        # The scripts' own refusals are not prefixed; they are the last line.
        refusal = FETCHED + DOWNLOAD_CHECK + "rust-v0.147.0 does not lock webbrowser 1.2.4, which this recipe replaces\n\n"
        self.assertEqual(
            batch.failure(refusal),
            ("stage", "rust-v0.147.0 does not lock webbrowser 1.2.4, which this recipe replaces"),
        )
        self.assertEqual(batch.failure(""), ("fetch", "no output"))
        self.assertLessEqual(len(batch.failure("error: " + "x" * 1000)[1]), 300)


CRASH = ("error: rustc interrupted by SIGSEGV, printing backtrace\n"
         "/toolchain/lib/librustc_driver.so(+0x1afcdf6)[0x7cf2ba7e2df6]\n"
         "error: could not compile `codex-core` (lib)\n")


class CompilerCrash(unittest.TestCase):
    def test_a_compiler_that_died_on_a_signal_is_told_from_a_release_that_does_not_compile(self) -> None:
        for text in (
            CRASH,
            "process didn't exit successfully: `rustc --crate-name x` (signal: 11, SIGSEGV: invalid memory reference)",
            "error: rustc interrupted by SIGBUS, printing backtrace",
        ):
            self.assertIsNotNone(batch.CRASHED_RE.search(text), text)
        for text in (
            "error[E0432]: unresolved import `crate::missing`\nerror: could not compile `codex-core` (lib)",
            # Killed by the kernel for lack of memory: the build script's own case.
            "process didn't exit successfully: `rustc --crate-name x` (signal: 9, SIGKILL: kill)",
            "a compiler was killed for lack of memory; finishing with one job",
            # Words of a test or a comment, not of a compiler that died.
            "test tool_reports_sigsegv ... ok",
        ):
            self.assertIsNone(batch.CRASHED_RE.search(text), text)


class CrashRetry(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.ledger = self.root / "ledger.tsv"
        self.refs = self.root / "refs.txt"
        self.attempts: list[tuple[str, int]] = []

    def run_batch(self, refs: list[str], outcomes: dict[str, list[dict[str, object]]],
                  *arguments: str) -> str:
        """Run the batch with a build step that returns the given rows in turn."""
        self.refs.write_text("\n".join(refs) + "\n", encoding="utf-8")

        def build_one(ref, args, scratch):
            self.attempts.append((ref, args.attempt))
            return dict(outcomes[ref].pop(0), ref=ref)

        environment = {name: str(self.root) for name in
                       ("CODEX_SL_UPSTREAM_REPO", "CODEX_SL_WORK_ROOT", "CODEX_SL_TARGET_ROOT", "CARGO_HOME")}
        printed = io.StringIO()
        with mock.patch.object(batch, "build_one", build_one), \
                mock.patch.dict(os.environ, environment), contextlib.redirect_stdout(printed):
            status = batch.main([str(self.refs), "--ledger", str(self.ledger), "--run-id", "t", *arguments])
        self.assertEqual(status, 0)
        return printed.getvalue()

    def rows(self) -> list[dict[str, str]]:
        with self.ledger.open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream, delimiter="\t"))

    CRASHED = {"result": "failed", "stage": "compile", "compiler_crashed": True,
               "detail": "exit 1: error: rustc interrupted by SIGSEGV, printing backtrace"}
    BROKEN = {"result": "failed", "stage": "compile", "compiler_crashed": False,
              "detail": "exit 101: error[E0432]: unresolved import"}
    BUILT = {"result": "built", "stage": "archive", "binary_sha256": "b" * 64}

    def test_a_release_whose_compiler_crashed_is_built_once_more(self) -> None:
        printed = self.run_batch(
            ["rust-v0.63.0", "rust-v0.62.0"],
            {"rust-v0.63.0": [self.CRASHED, self.BUILT], "rust-v0.62.0": [self.BUILT]},
        )
        # From a new checkout: the attempt is part of every path of a build.
        self.assertEqual(self.attempts, [("rust-v0.63.0", 1), ("rust-v0.63.0", 2), ("rust-v0.62.0", 1)])
        # The crash stays on record, before the build that followed it.
        self.assertEqual([(row["ref"], row["result"]) for row in self.rows()],
                         [("rust-v0.63.0", "failed"), ("rust-v0.63.0", "built"), ("rust-v0.62.0", "built")])
        self.assertIn("SIGSEGV", self.rows()[0]["detail"])
        self.assertNotIn("compiler_crashed", self.rows()[0])
        self.assertIn("rust-v0.63.0\tthe compiler died on a signal; building once more", printed)
        self.assertIn("built: 2; compiler crashed, built again: 1", printed)

    def test_it_is_built_again_once_and_no_more(self) -> None:
        self.run_batch(["rust-v0.63.0"], {"rust-v0.63.0": [self.CRASHED, self.CRASHED, self.BUILT]})
        self.assertEqual(self.attempts, [("rust-v0.63.0", 1), ("rust-v0.63.0", 2)])
        self.assertEqual([row["result"] for row in self.rows()], ["failed", "failed"])

    def test_a_release_that_does_not_compile_is_not_built_again(self) -> None:
        self.run_batch(["rust-v0.63.0"], {"rust-v0.63.0": [self.BROKEN, self.BUILT]})
        self.assertEqual(self.attempts, [("rust-v0.63.0", 1)])
        self.assertEqual([row["result"] for row in self.rows()], ["failed"])

    def test_the_retry_can_be_turned_off(self) -> None:
        self.run_batch(["rust-v0.63.0"], {"rust-v0.63.0": [self.CRASHED, self.BUILT]}, "--crash-retries", "0")
        self.assertEqual(self.attempts, [("rust-v0.63.0", 1)])


class Scratch(unittest.TestCase):
    """Batches that share a work root do not share the router's output."""

    def scratch_of(self, run_id: str, root: Path) -> Path:
        refs = root / "refs.txt"
        refs.write_text("rust-v0.170.0\n", encoding="utf-8")
        seen: list[Path] = []

        def build_one(ref, args, scratch):
            seen.append(scratch)
            return {}

        environment = {name: str(root) for name in
                       ("CODEX_SL_UPSTREAM_REPO", "CODEX_SL_WORK_ROOT", "CODEX_SL_TARGET_ROOT", "CARGO_HOME")}
        with mock.patch.object(batch, "build_one", build_one), \
                mock.patch.dict(os.environ, environment), contextlib.redirect_stdout(io.StringIO()):
            status = batch.main([str(refs), "--ledger", str(root / "ledger.tsv"), "--run-id", run_id])
        self.assertEqual(status, 0)
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_each_batch_routes_in_a_directory_of_its_own(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        first = self.scratch_of("batch9", root)
        second = self.scratch_of("batch9b", root)
        self.assertEqual(first, root / "batch-scratch" / "batch9")
        self.assertEqual(second, root / "batch-scratch" / "batch9b")
        self.assertTrue(first.is_dir() and second.is_dir())


class Ledger(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ledger = Path(directory.name) / "nested" / "ledger.tsv"

    def rows(self) -> list[dict[str, str]]:
        with self.ledger.open(encoding="utf-8", newline="") as stream:
            return list(csv.DictReader(stream, delimiter="\t"))

    def test_appends_rows_and_keeps_one_header(self) -> None:
        batch.append(
            self.ledger,
            {"ref": "rust-v0.170.0", "recipe_digest": "a" * 64, "result": "failed",
             "stage": "compile", "detail": "error: one\tline\nwith breaks"},
        )
        batch.append(
            self.ledger,
            {"ref": "rust-v0.170.0", "recipe_digest": "a" * 64, "result": "built",
             "binary_sha256": "b" * 64, "verification": "static"},
        )
        rows = self.rows()
        self.assertEqual([row["result"] for row in rows], ["failed", "built"])
        # A reason can never break the table apart.
        self.assertEqual(rows[0]["detail"], "error: one line with breaks")
        self.assertEqual(tuple(rows[0]), batch.FIELDS)
        self.assertEqual(self.ledger.read_text(encoding="utf-8").count("finished_utc"), 1)

    def test_only_a_build_with_the_same_recipe_is_skipped(self) -> None:
        self.assertFalse(batch.already_built(self.ledger, "rust-v0.170.0", "a" * 64))
        batch.append(
            self.ledger,
            {"ref": "rust-v0.170.0", "recipe_digest": "a" * 64, "result": "failed"},
        )
        # A failure is tried again.
        self.assertFalse(batch.already_built(self.ledger, "rust-v0.170.0", "a" * 64))
        batch.append(
            self.ledger,
            {"ref": "rust-v0.170.0", "recipe_digest": "a" * 64, "result": "built"},
        )
        self.assertTrue(batch.already_built(self.ledger, "rust-v0.170.0", "a" * 64))
        # A changed recipe, or another release, is built.
        self.assertFalse(batch.already_built(self.ledger, "rust-v0.170.0", "c" * 64))
        self.assertFalse(batch.already_built(self.ledger, "rust-v0.169.1", "a" * 64))


if __name__ == "__main__":
    unittest.main()
