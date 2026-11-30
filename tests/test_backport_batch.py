"""The batch driver's ledger: what is recorded and what is skipped."""

from __future__ import annotations

import csv
import importlib.util
from pathlib import Path
import tempfile
import unittest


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
