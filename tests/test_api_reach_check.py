"""Whether a binary reaches the service, as the check on the Mac decides it."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "scripts" / "test-api-reach-on-snow-leopard.sh"
RUNNER = ROOT / "scripts" / "run-device-checks.sh"
NEWLINE = chr(10)
KEY_TEXT = ("Incorrect API key provided: sk-codex-****************************alid. "
            "You can find your API key at https://platform.openai.com/account/api-keys.")

# A stand-in for codex. What `exec` prints, and whether it ends, is the test's.
STAND_IN = """#!/bin/sh
case "$1" in
    --version) echo "codex-cli 0.172.0" ;;
    login)
        case "$*" in
            *--help*) printf 'Usage: codex login [OPTIONS]@NL@      --with-api-key  Read the key from stdin@NL@' ;;
            *) cat >/dev/null; echo "Successfully logged in" ;;
        esac ;;
    exec)
        case "$*" in
            *--help*) echo "      --skip-git-repo-check" ;;
            *) cat "@OUTPUT@"; @THEN@ ;;
        esac ;;
    *) echo "unexpected: $*" >&2; exit 64 ;;
esac
"""

ANSWERED_ON_BOTH = NEWLINE.join((
    "ERROR codex_models_manager::manager: failed to refresh available models: unexpected status 401 "
    f"Unauthorized: {KEY_TEXT} url: https://chatgpt.com/backend-api/codex/models, cf-ray: 1-ICN",
    "ERROR codex_api::endpoint::responses_websocket: failed to connect to Responses WebSocket",
    "warning: Falling back from WebSockets to HTTPS transport. unexpected status 401 Unauthorized: "
    f"{KEY_TEXT} url: wss://api.openai.com/v1/responses, cf-ray: 2-ICN",
    f"ERROR: unexpected status 401 Unauthorized: {KEY_TEXT} url: https://api.openai.com/v1/responses",
))
# What rust-v0.172.0 printed on the Mac before its clients used Rustls: the
# WebSocket is answered, and the answer's own text has an https link in it.
WEBSOCKET_ONLY = NEWLINE.join((
    "ERROR codex_models_manager::manager: failed to refresh available models: Connection failed: "
    "error sending request",
    "warning: Falling back from WebSockets to HTTPS transport. unexpected status 401 Unauthorized: "
    f"{KEY_TEXT} url: wss://api.openai.com/v1/responses, cf-ray: 2-ICN",
    "ERROR: Reconnecting... waiting for network",
))
# What rust-v0.46.0 and rust-v0.4.0 printed on the Mac.
NEVER_SENT = NEWLINE.join((
    "stream error: error sending request for url (https://api.openai.com/v1/responses); retrying 1/5 in 202ms",
    "ERROR: error sending request for url (https://api.openai.com/v1/responses)",
))
# An early release that got through: it names the status and no URL.
ANSWERED_WITHOUT_URL = (
    'ERROR: unexpected status 401 Unauthorized: {"error": {"message": "' + KEY_TEXT + '"}}'
)


@unittest.skipUnless(shutil.which("sh"), "needs a POSIX shell")
class ApiReach(unittest.TestCase):
    def check(self, output: str, then: str = "exit 1", limit: str = "20",
              relative: bool = False) -> subprocess.CompletedProcess[str]:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        printed = base / "exec-output.txt"
        printed.write_text(output + NEWLINE, encoding="utf-8", newline=NEWLINE)
        binary = base / "codex"
        binary.write_text(
            STAND_IN.replace("@NL@", chr(92) + "n").replace("@OUTPUT@", printed.as_posix())
            .replace("@THEN@", then),
            encoding="utf-8", newline=NEWLINE,
        )
        binary.chmod(0o755)
        return subprocess.run(
            ["sh", CHECK.as_posix(), "codex" if relative else binary.as_posix(), "0.172.0"],
            env=os.environ | {"TMPDIR": base.as_posix(), "CODEX_SL_REACH_LIMIT": limit},
            cwd=base if relative else None,
            capture_output=True, text=True, check=False,
        )

    def test_an_answer_to_the_https_client_passes(self) -> None:
        result = self.check(ANSWERED_ON_BOTH)
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in ("key_given=stdin", "https_answer=401", "websocket_answer=401",
                     "transport_error_lines=0", "test-api-reach-on-snow-leopard: PASS"):
            self.assertIn(line + NEWLINE, result.stdout)

    def test_a_binary_named_relative_to_the_current_directory_is_still_found(self) -> None:
        # The device run names the candidate relative to the home directory,
        # and the request is made from a directory of its own.
        result = self.check(ANSWERED_ON_BOTH, relative=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("https_answer=401" + NEWLINE, result.stdout)

    def test_an_ending_that_names_no_failure_is_shown_as_it_is(self) -> None:
        result = self.check("codex: something this check has no word for")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("something this check has no word for", result.stderr)

    def test_an_answer_on_the_websocket_alone_does_not(self) -> None:
        result = self.check(WEBSOCKET_ONLY)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("https_answer=none" + NEWLINE, result.stdout)
        self.assertIn("websocket_answer=401" + NEWLINE, result.stdout)
        self.assertIn("the HTTPS client did not reach the service", result.stderr)
        self.assertNotIn("PASS", result.stdout)

    def test_a_request_that_never_left_fails(self) -> None:
        result = self.check(NEVER_SENT)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("https_answer=none" + NEWLINE, result.stdout)
        self.assertIn("the request failed before it was sent", result.stderr)

    def test_an_early_release_that_names_no_url_passes_on_its_answer(self) -> None:
        result = self.check(ANSWERED_WITHOUT_URL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("https_answer=401" + NEWLINE, result.stdout)
        self.assertIn("websocket_answer=none" + NEWLINE, result.stdout)

    def test_a_request_that_does_not_end_is_stopped_and_fails(self) -> None:
        result = self.check("ERROR: Reconnecting... 1/5", then="exec sleep 60", limit="3")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("request_ended=stopped" + NEWLINE, result.stdout)
        self.assertIn("no answer from the service to an HTTPS request within 3 seconds", result.stderr)

    def test_nothing_it_prints_has_the_key_or_a_whole_url_in_it(self) -> None:
        for output in (ANSWERED_ON_BOTH, WEBSOCKET_ONLY, NEVER_SENT):
            result = self.check(output)
            shown = result.stdout + result.stderr
            self.assertNotIn("sk-codex", shown)
            self.assertNotIn("/v1/responses", shown)
            self.assertNotIn("account/api-keys", shown)


class ApiReachPlacement(unittest.TestCase):
    def test_the_device_run_sends_the_check_and_runs_it(self) -> None:
        runner = RUNNER.read_text(encoding="utf-8")
        self.assertIn('"$script_root/scripts/test-api-reach-on-snow-leopard.sh"', runner)
        self.assertEqual(runner.count("run_check reach "), 1)
        # After the sign-in checks and before the installation is decided.
        self.assertLess(runner.index("run_check login "), runner.index("run_check reach "))
        self.assertLess(runner.index("run_check reach "),
                        runner.index("device check(s) failed; the installed codex was not changed"))

    def test_the_check_is_isolated_and_never_signs_in(self) -> None:
        check = CHECK.read_text(encoding="utf-8")
        self.assertIn("env -i", check)
        self.assertIn('CODEX_HOME="$home/.codex"', check)
        self.assertNotIn("$HOME/.codex", check)
        self.assertNotIn("--device-auth", check)
        self.assertIn("not-valid", check)
        # 10.6 has no pkill: the request is stopped by its own process id.
        self.assertNotIn("pkill", check.replace("no pkill", ""))


if __name__ == "__main__":
    unittest.main()
