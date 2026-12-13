"""Safety properties of the scripts that reach the Mac and GitHub."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
DEVICE = ROOT / "scripts" / "run-device-checks.sh"
RUNNER = ROOT / "scripts" / "automation" / "start-runner.sh"
ENTRYPOINT = ROOT / "docker" / "actions-runner-entrypoint.sh"
HOSTKEY = "SHA256:" + "A" * 43


def code(path: Path) -> str:
    """The script without its comment lines."""
    return "\n".join(
        line for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


class DeviceChecks(unittest.TestCase):
    def test_never_authenticates_and_never_prompts(self) -> None:
        script = code(DEVICE)
        # No password, password file or private key is ever handed to PuTTY.
        for option in ("-pw", "-pwfile", "-i ", "-agent", "-A "):
            self.assertNotIn(f" {option}", script, option)
        # Every Plink and PSCP call is non-interactive, so a missing session
        # fails instead of asking for a password.
        calls = re.findall(r'^\s*(?:if !\s+)?"\$(?:plink|pscp)" [^\n]*', script, re.M)
        self.assertEqual(len(calls), 4, calls)
        for call in calls:
            self.assertIn("-batch", call, call)
        self.assertIn('-shareexists "$CODEX_SL_DEVICE"', script)

    def test_installs_only_after_every_check_passed_and_a_rollback_copy_exists(self) -> None:
        script = code(DEVICE)
        refusal = script.index('if [[ "$failures" -ne 0 ]]; then')
        stop_without_install = script.index('[[ -n "$rollback_dir" ]] || exit 0')
        rollback_verified = script.index('if [[ "$kept_sha" != "$current_sha" ]]; then')
        install = script.index("install-on-snow-leopard.sh' '$remote_binary'")
        self.assertLess(refusal, stop_without_install)
        self.assertLess(stop_without_install, rollback_verified)
        self.assertLess(rollback_verified, install)
        # The checks run from the candidate's own directory with isolated homes.
        self.assertIn('remote_dir="codex-candidates/$version-${sha:0:12}"', script)
        self.assertNotIn(".codex", script)

    def test_the_host_is_checked_against_the_pinned_key_before_anything_is_sent(self) -> None:
        script = code(DEVICE)
        # A shared session does no key exchange of its own, so the pinned
        # fingerprint is compared with the key PuTTY cached for the host and
        # with the keys the machine at the other end holds.
        cache = script.index('python "$(local_path "$script_root/scripts/putty-cached-hostkey.py")"')
        cache_refusal = script.index("the host key PuTTY cached for this host is not the pinned one")
        device_refusal = script.index("the machine in this session does not hold the pinned host key")
        first_upload = script.index("remote \"mkdir -p '$remote_dir' && chmod 700")
        self.assertLess(cache, cache_refusal)
        self.assertLess(cache_refusal, device_refusal)
        self.assertLess(device_refusal, first_upload)
        self.assertIn('grep -Fxq -- "$CODEX_SL_DEVICE_HOSTKEY" <<< "$device_keys"', script)
        # Only public host keys are read on the device.
        self.assertIn("/etc/ssh_host_*_key.pub", script)
        self.assertNotIn("_key ", script)
        for field in ("hardware_model=", "host_key_on_device=match", "host_key_in_putty_cache="):
            self.assertIn(field, script)

    def test_what_a_check_printed_stays_on_the_mac_with_the_digest_the_mac_computed(self) -> None:
        script = code(DEVICE)
        self.assertIn("> '$remote_dir/logs/$name.log' 2>&1; status=\\$?", script)
        self.assertIn("shasum -a 256 '$remote_dir/logs/$name.log'", script)
        self.assertIn('> "$log_dir/remote-logs.tsv"', script)
        self.assertIn('>> "$log_dir/results.tsv"', script)
        # The digests are taken after the last check has run.
        self.assertLess(script.index("run_check completion"), script.index("remote-logs.tsv"))

    def test_the_terminal_ui_itself_is_started_on_the_mac(self) -> None:
        script = code(DEVICE)
        # Uploaded with the candidate and run after the smoke check, before
        # anything is installed.
        self.assertIn('"$script_root/scripts/test-tui-on-snow-leopard.sh"', script)
        smoke = script.index("run_check smoke")
        tui = script.index("run_check tui \"sh '$remote_dir/test-tui-on-snow-leopard.sh' '$remote_binary'\"")
        self.assertLess(smoke, tui)
        self.assertLess(tui, script.index('if [[ "$failures" -ne 0 ]]; then'))
        check = (ROOT / "scripts" / "test-tui-on-snow-leopard.sh").read_text(encoding="utf-8")
        # Its own home, its own terminal, nothing selected on the sign-in screen.
        for expected in ('HOME="$root/home"', 'CODEX_HOME="$root/home/.codex"', "script -q",
                         "Sign in with ChatGPT", "unrecognized selector", "__NSAutoreleaseNoPool",
                         "test-tui-on-snow-leopard: PASS"):
            self.assertIn(expected, check)
        self.assertNotIn("$HOME/.codex", check)
        # The only keys it sends: down to the device-code entry, Enter, Escape
        # back, and Ctrl-C twice. Enter never follows anything but that one
        # move down, so the entry that opens a browser is never chosen.
        keys = [line.strip().split("'")[1] for line in check.splitlines()
                if "printf '" in line and ">&3" in line and "printf 'q'" not in line
                and "printf 'n" not in line]
        # Besides keys, it answers the terminal's own question about the
        # cursor position, which is not a key anybody presses.
        self.assertEqual(keys.count("\\033[1;1R"), 1)
        keys.remove("\\033[1;1R")
        self.assertEqual(keys, ["\\033[B", "\\r", "\\033", "\\003"])
        # Ctrl-C is repeated until the process has gone: one may only close
        # a menu or arm "press again to quit".
        self.assertIn("while [ \"$waited\" -lt \"$exit_limit\" ]; do", check)
        for screen in ("sign-in", "login-prompt", "login-required"):
            self.assertIn(f"first_screen={screen}", check)
        # The notice of the earliest releases is left with q, sent only there.
        self.assertIn('if [ "$first_screen" = login-required ] && [ "$waited" -eq 5 ]; then', check)
        self.assertEqual(check.count("printf 'q' >&3"), 1)
        # The plain-line question of a few early releases is declined, once.
        self.assertEqual(check.count("printf 'n\\n' >&3"), 1)
        self.assertIn("'> *2" + chr(92) + ". +Sign in with Device Code'", check)
        self.assertIn("tui_device_code=$device_code", check)
        # Closing the terminal stands in for the keys only where upstream's
        # sign-in screen ignored them (0.56 and 0.57), only after the keys
        # had their full time, and the report says which way it left.
        hangup = check.index('kill -HUP "$session_pid"')
        self.assertLess(hangup, check.index("fail \"the terminal UI did not leave within"))
        gate = check.index('if [ -z "$left" ] && [ "$first_screen" = sign-in ] &&')
        self.assertLess(check.index('while [ "$waited" -lt "$exit_limit" ]; do'), gate)
        self.assertLess(gate, hangup)
        self.assertIn("grep -E -q '^codex-cli 0\\.5[67]\\.[0-9]+$'", check)
        self.assertEqual(check.count("kill -HUP"), 1)
        self.assertIn("tui_exit_by=$exit_by", check)

    def test_logs_kept_on_this_machine_are_redacted(self) -> None:
        script = code(DEVICE)
        self.assertIn("redact > \"$log_dir/$name.log\"", script)
        for pattern in ("https?://", "sk-[A-Za-z0-9_-]+", "<CODE_REDACTED>"):
            self.assertIn(pattern, script)

    def test_rejects_bad_arguments_before_touching_the_network(self) -> None:
        git_bash = Path("C:/Program Files/Git/bin/bash.exe")
        bash = str(git_bash) if os.name == "nt" and git_bash.is_file() else shutil.which("bash")
        if not bash:
            self.skipTest("Bash unavailable")
        cases = (
            ({"CODEX_SL_DEVICE": "user@host", "CODEX_SL_DEVICE_HOSTKEY": HOSTKEY},
             [DEVICE.as_posix(), "missing-binary", "0.172.0", "logs"], "missing candidate binary"),
            ({"CODEX_SL_DEVICE": "user@host", "CODEX_SL_DEVICE_HOSTKEY": HOSTKEY},
             [DEVICE.as_posix(), DEVICE.as_posix(), "v0.172", "logs"], "invalid version"),
            ({"CODEX_SL_DEVICE": "user@host;rm", "CODEX_SL_DEVICE_HOSTKEY": HOSTKEY},
             [DEVICE.as_posix(), DEVICE.as_posix(), "0.172.0", "logs"], "invalid device address"),
            ({"CODEX_SL_DEVICE": "user@host", "CODEX_SL_DEVICE_HOSTKEY": "SHA256:short"},
             [DEVICE.as_posix(), DEVICE.as_posix(), "0.172.0", "logs"], "invalid device address"),
            ({"CODEX_SL_DEVICE": "user@host", "CODEX_SL_DEVICE_HOSTKEY": HOSTKEY},
             [DEVICE.as_posix(), DEVICE.as_posix(), "0.172.0"], "usage:"),
        )
        for extra, arguments, message in cases:
            with self.subTest(message=message, arguments=arguments[1:]):
                environment = {k: v for k, v in os.environ.items() if not k.startswith("CODEX_SL_")}
                result = subprocess.run(
                    [bash, *arguments], env=environment | extra | {"PUTTY_DIR": "/nonexistent"},
                    capture_output=True, text=True, check=False, timeout=30,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn(message, result.stderr)


class RunnerScripts(unittest.TestCase):
    def test_the_registration_token_never_reaches_a_log_or_the_container_settings(self) -> None:
        launcher, entrypoint = code(RUNNER), code(ENTRYPOINT)
        # The token goes from gh straight into a private file.
        self.assertIn('> "$state/registration-token"', launcher)
        self.assertIn("umask 077", launcher)
        self.assertNotIn("RUNNER_TOKEN=", launcher)
        self.assertNotRegex(launcher, r"echo[^\n]*token\)")
        # The container reads the file, deletes it, and never exports the value.
        read = entrypoint.index('registration_token=$(tr -d')
        removed = entrypoint.index('rm -f -- "$RUNNER_TOKEN_FILE"')
        registered = entrypoint.index("./config.sh")
        self.assertLess(read, removed)
        self.assertLess(removed, registered)
        self.assertNotIn("export registration_token", entrypoint)
        self.assertNotIn("set -x", launcher + entrypoint)

    def test_the_builder_is_confined_and_capped(self) -> None:
        launcher = code(RUNNER)
        self.assertIn('--memory "${CODEX_SL_RUNNER_MEMORY:-11g}"', launcher)
        self.assertIn(':/mnt/d/codex-snowleopard-build:ro"', launcher)
        self.assertNotIn("--privileged", launcher)
        self.assertNotIn("docker.sock", launcher)
        # Only named folders of the build volume, never the whole of it.
        self.assertNotIn('"$CODEX_SL_BUILD_VOLUME:/work"', launcher)
        self.assertEqual(launcher.count(" -v "), 1)
        self.assertEqual(launcher.count('mounts+=(-v '), 2)
        self.assertIn('"${mounts[@]}" \\', launcher)
        writable = launcher[launcher.index("writable_folders=("):launcher.index("readonly_folders=(")]
        readonly = launcher[launcher.index("readonly_folders=("):launcher.index("mounts=()")]
        self.assertIn('"ci-runner-cargo-home:/work/codex-cargo-home"', writable,
                      "the runner has a Cargo home of its own")
        for kept_out in ("backports:", "backports-older", "candidates", "rollback",
                         "next-track", "kit-snapshots", '"codex-cargo-home:'):
            self.assertNotIn(kept_out, writable + readonly)
        self.assertIn('"rust-build:/work/rust-build"', readonly)
        self.assertIn('${entry#*:}:ro"', launcher)


if __name__ == "__main__":
    unittest.main()
