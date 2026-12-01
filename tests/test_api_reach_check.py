"""Whether a binary reaches the service, as the check on the Mac decides it."""

from __future__ import annotations

import os
from pathlib import Path
import re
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
    --version) echo "codex-cli @VERSION@" ;;
    login)
        case "$*" in
            *--help*) printf 'Usage: codex login [OPTIONS]@NL@      --with-api-key  Read the key from stdin@NL@' ;;
            *) cat >/dev/null; echo "Successfully logged in" ;;
        esac ;;
    exec)
        case "$*" in
            *--help*) echo "      --skip-git-repo-check" ;;
            *) if [ -n "${RUST_LOG:-}" ]; then
                   echo "$RUST_LOG" >> "@OUTPUT@.filters"; cat "@OUTPUT@.trace"
               else
                   cat "@OUTPUT@"
               fi
               @THEN@ ;;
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
# What rust-v0.23.0 printed on the Mac for two minutes: it asks again at once
# whenever its key is refused, and says nothing.
SILENT = NEWLINE.join(("sandbox: read-only", "--------", "User instructions:", "Say hi"))
# The same request with the client's trace. The request itself is in it.
TRACED_REFUSAL = NEWLINE.join((
    SILENT,
    "2026-12-01T22:20:30.123456Z TRACE codex_core::client: POST to https://api.openai.com/v1/responses: "
    '{"instructions":"If a tool ends with Segmentation fault, say so.","input":"sk-codex-not-a-key"}',
    "2026-12-01T22:20:31.000001Z TRACE codex_core::client: Response status: 401 Unauthorized, request-id: req_1",
    "2026-12-01T22:20:31.200001Z TRACE codex_core::client: Response status: 401 Unauthorized, request-id: req_2",
))
FOREVER = "while :; do sleep 1; done"


@unittest.skipUnless(shutil.which("sh"), "needs a POSIX shell")
class ApiReach(unittest.TestCase):
    def check(self, output: str, then: str = "exit 1", limit: str = "20",
              relative: bool = False, trace: str | None = None,
              version: str = "0.172.0") -> subprocess.CompletedProcess[str]:
        """Run the check on a stand-in. ``trace`` is what it prints when it is asked to log."""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        base = Path(directory.name)
        printed = base / "exec-output.txt"
        printed.write_text(output + NEWLINE, encoding="utf-8", newline=NEWLINE)
        (base / "exec-output.txt.trace").write_text(
            (output if trace is None else trace) + NEWLINE, encoding="utf-8", newline=NEWLINE)
        self.filters = base / "exec-output.txt.filters"
        binary = base / "codex"
        binary.write_text(
            STAND_IN.replace("@NL@", chr(92) + "n").replace("@OUTPUT@", printed.as_posix())
            .replace("@THEN@", then).replace("@VERSION@", version),
            encoding="utf-8", newline=NEWLINE,
        )
        binary.chmod(0o755)
        return subprocess.run(
            ["sh", CHECK.as_posix(), "codex" if relative else binary.as_posix(), version],
            env=os.environ | {"TMPDIR": base.as_posix(), "CODEX_SL_REACH_LIMIT": limit},
            cwd=base if relative else None,
            capture_output=True, text=True, check=False,
        )

    def asked_to_log(self) -> list[str]:
        """The logging filters the stand-in was started with, one per request."""
        return self.filters.read_text(encoding="utf-8").split() if self.filters.exists() else []

    def test_an_answer_to_the_https_client_passes(self) -> None:
        result = self.check(ANSWERED_ON_BOTH)
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in ("key_given=stdin", "https_answer=401", "https_answer_source=output",
                     "websocket_answer=401", "transport_error_lines=0",
                     "test-api-reach-on-snow-leopard: PASS"):
            self.assertIn(line + NEWLINE, result.stdout)
        # Codex said it itself: it was not asked to log anything.
        self.assertEqual(self.asked_to_log(), [])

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

    def test_a_release_that_says_nothing_about_a_refusal_is_read_from_its_clients_trace(self) -> None:
        # rust-v0.23.0 would go on asking for as long as it is left to.
        result = self.check(SILENT, then=FOREVER, trace=TRACED_REFUSAL, version="0.23.0", limit="40")
        self.assertEqual(result.returncode, 0, result.stderr)
        for line in ("https_answer=401", "https_answer_source=client-trace", "request_ended=stopped",
                     "transport_error_lines=0", "test-api-reach-on-snow-leopard: PASS"):
            self.assertIn(line + NEWLINE, result.stdout)
        # It is asked once, with the trace, and stopped at the first response.
        self.assertEqual(self.asked_to_log(), ["error,codex_core::client=trace"])
        seconds = int(re.search(r"request_seconds=([0-9]+)", result.stdout).group(1))
        self.assertLess(seconds, 20)

    def test_what_a_request_carries_is_not_read_as_codex_speaking(self) -> None:
        # The traced request has the words of a runtime fault and a key-like
        # string in it; neither is Codex's own, and neither is shown.
        result = self.check(SILENT, then=FOREVER, trace=TRACED_REFUSAL, version="0.23.0", limit="40")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("legacy macOS runtime fault", result.stderr)
        self.assertNotIn("sk-codex", result.stdout + result.stderr)

    def test_any_other_release_that_stays_silent_is_asked_once_more_with_the_trace(self) -> None:
        result = self.check(SILENT, then=FOREVER, trace=TRACED_REFUSAL, limit="3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("https_answer=401" + NEWLINE, result.stdout)
        self.assertIn("https_answer_source=client-trace" + NEWLINE, result.stdout)
        self.assertEqual(self.asked_to_log(), ["error,codex_core::client=trace"])

    def test_a_trace_with_another_status_is_no_refusal_of_the_key(self) -> None:
        other = TRACED_REFUSAL.replace("401 Unauthorized", "503 Service Unavailable")
        result = self.check(SILENT, then=FOREVER, trace=other, limit="3")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("https_answer=none" + NEWLINE, result.stdout)
        self.assertIn("the service answered the HTTPS client with status 503", result.stderr)
        self.assertNotIn("PASS", result.stdout)

    def test_silence_in_the_trace_as_well_is_no_answer(self) -> None:
        result = self.check(SILENT, then=FOREVER, trace=SILENT, limit="3")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("no answer from the service to an HTTPS request within 3 seconds", result.stderr)
        # A request that failed before it was sent is not asked again.
        never = self.check(NEVER_SENT, then=FOREVER, limit="3")
        self.assertEqual(never.returncode, 1, never.stdout)
        self.assertIn("the request failed before it was sent", never.stderr)
        self.assertEqual(self.asked_to_log(), [])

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
