"""Staging an older release: decided from the commit, crates proven by the lock."""

from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
STAGE = ROOT / "scripts" / "stage-older-cross.sh"
CODEX_CLIENT_STAGE = ROOT / "scripts" / "stage-older-release-codex-client.sh"
SECURITY_FRAMEWORK_3_STAGE = ROOT / "scripts" / "stage-older-release-security-framework-3.sh"
SECURITY_FRAMEWORK_3_PATCH = ROOT / "patches/older/security-framework-3.7.0-snow-leopard.patch"
SURVEY = ROOT / "scripts" / "survey-older-stageability.sh"
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
CRATE_PATCHES = {
    "aws-lc-sys": ROOT / "patches/older/aws-lc-sys-skip-memcmp-check-when-cross.patch",
    "coreaudio-sys": ROOT / "patches/older/coreaudio-sys-names-newer-than-10.6.patch",
    "mach2": ROOT / "patches/older/mach2-thread-status-on-32-bit-x86.patch",
    "cpal": ROOT / "patches/older/cpal-format-flags-from-10.6-headers.patch",
    "ring": ROOT / "patches/latest/ring-i686-apple-darwin.patch",
    "mio": ROOT / "patches/latest/mio-fdupfd-snow-leopard.patch",
    "tokio": ROOT / "patches/latest/tokio-fdupfd-snow-leopard.patch",
    "serial2": ROOT / "patches/older/serial2-ioctl-request-width.patch",
    "os_info": ROOT / "patches/latest/os-info-sw-vers-i686-macos.patch",
}
REQWEST_RULE = ROOT / "scripts" / "reqwest-rustls-by-default.py"
HUNK_RE = re.compile(r"@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@")
_RULE_SPEC = importlib.util.spec_from_file_location("older_stage_test_reqwest_rule", REQWEST_RULE)
assert _RULE_SPEC is not None and _RULE_SPEC.loader is not None
reqwest_rule = importlib.util.module_from_spec(_RULE_SPEC)
_RULE_SPEC.loader.exec_module(reqwest_rule)
_ROOTS_SPEC = importlib.util.spec_from_file_location(
    "older_stage_test_system_roots_rule", ROOT / "scripts" / "reqwest-rustls-system-roots.py")
assert _ROOTS_SPEC is not None and _ROOTS_SPEC.loader is not None
system_roots_rule = importlib.util.module_from_spec(_ROOTS_SPEC)
_ROOTS_SPEC.loader.exec_module(system_roots_rule)


def preimage(*patches: Path) -> dict[str, str]:
    """Build, for each file the patches touch, a file they all apply to.

    Every hunk's old lines are put where the hunk expects them, or below the
    hunk before when that place is taken. Patches that are applied one after
    another only work here when their hunks touch different regions, which
    Git then finds again after the earlier ones moved them.
    """
    regions: dict[str, list[tuple[int, list[str]]]] = {}
    current: list[str] | None = None
    for patch in patches:
        for line in patch.read_text(encoding="utf-8").splitlines():
            if line.startswith("--- "):
                current = None
                name = line[len("--- a/"):] if line.startswith("--- a/") else None
            elif line.startswith(("diff ", "+++ ", "index ", "new file mode ")):
                current = None
            elif (hunk := HUNK_RE.match(line)) and name is not None:
                current = []
                regions.setdefault(name, []).append((int(hunk.group(1)), current))
            elif current is not None and line[:1] in (" ", "-"):
                current.append(line[1:])
            elif current is not None and line == "":
                current.append("")
    files: dict[str, str] = {}
    for name, hunks in regions.items():
        lines: list[str] = []
        for start, old in sorted(hunks, key=lambda hunk: hunk[0]):
            # Patches cut from different versions of a file may name the same
            # lines; such a hunk goes right below the one before it, where
            # Git still finds it by its context.
            lines.extend("// filler" for _ in range(max(1, start - 1 - len(lines))))
            lines.extend(old)
        files[name] = "\n".join(lines) + "\n"
    return files


def v8_fixture():
    """The sample runtime module of the V8 stand-in's own tests."""
    spec = importlib.util.spec_from_file_location(
        "stub_v8_fixture", Path(__file__).with_name("test_stub_v8_for_code_mode.py")
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class OlderTrackStage(unittest.TestCase):
    def setUp(self) -> None:
        git_bash = Path("C:/Program Files/Git/bin/bash.exe")
        self.bash = str(git_bash) if os.name == "nt" and git_bash.is_file() else shutil.which("bash")
        if not self.bash or not shutil.which("patch", path=self.tool_path()):
            self.skipTest("Bash or patch unavailable")
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.checkout = self.root / "codex"
        self.cargo_home = self.root / "cargo-home"
        (self.checkout / "codex-rs" / "cli").mkdir(parents=True)
        # The scripts call python3, which a Windows Python does not provide.
        shims = self.root / "shims"
        shims.mkdir()
        (shims / "python3").write_text(
            f'#!/bin/sh\nexec "{Path(sys.executable).as_posix()}" "$@"\n', encoding="utf-8", newline="\n"
        )
        (shims / "python3").chmod(0o755)
        self.shims = shims
        self.git("init", "-q")

    @staticmethod
    def tool_path() -> str:
        extra = "C:/Program Files/Git/usr/bin" if os.name == "nt" else ""
        return os.pathsep.join(filter(None, [os.environ.get("PATH", ""), extra]))

    def git(self, *arguments: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "commit.gpgSign=false", "-c", "core.autocrlf=false", *arguments],
            cwd=cwd or self.checkout, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def add_crate(self, name: str, version: str, files: dict[str, str]) -> str:
        """Put one downloaded crate into the Cargo home; return its checksum."""
        archive = self.cargo_home / "registry/cache/index" / f"{name}-{version}.crate"
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(f"archive of {name} {version}\n".encode())
        source = self.cargo_home / "registry/src/index" / f"{name}-{version}"
        for relative, text in {"Cargo.toml": f'[package]\nname = "{name}"\nversion = "{version}"\n',
                               **files}.items():
            path = source / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())
        return hashlib.sha256(archive.read_bytes()).hexdigest()

    def release(self, crates: dict[str, str | list[str]], *, extra: dict[str, str] | None = None,
                manifest: str = '[workspace]\nmembers = ["cli"]\n',
                depends: dict[str, list[str]] | None = None) -> str:
        """Commit a release that locks the given crates; return the commit.

        ``depends`` gives the dependencies the lock records for a crate.
        """
        lock = ["# This file is automatically @generated by Cargo.", "version = 4", ""]
        for name, versions in sorted(crates.items()):
            for version in [versions] if isinstance(versions, str) else versions:
                files = {"src/secure_transport.rs": "// upstream\n"} if name == "security-framework" else {}
                if name == "security-framework" and version == "3.7.0":
                    files = preimage(SECURITY_FRAMEWORK_3_PATCH)
                if name == "webbrowser":
                    options = "dont_switch: bool," if version >= "1.2" else ""
                    files = {"src/macos.rs": "// upstream Launch Services code\n",
                             "src/lib.rs": f"pub struct BrowserOptions {{ dry_run: bool, {options} }}\n"}
                if name in CRATE_PATCHES:
                    files = preimage(CRATE_PATCHES[name])
                if name == "reqwest":
                    # The places the two Rustls rules rewrite, as reqwest has them.
                    files = {
                        "Cargo.toml": (
                            f'[package]\nname = "reqwest"\nversion = "{version}"\n\n[features]\n'
                            + system_roots_rule.PROVIDER_BEFORE
                            + system_roots_rule.FEATURE_BEFORE
                            + 'rustls-tls-manual-roots = [\n    "__rustls-ring",\n]\n'),
                        "src/tls.rs": "// tls\n" + reqwest_rule.BACKEND_BEFORE,
                        "src/async_impl/client.rs": (
                            "struct Config {\n    tls_built_in_root_certs: bool,\n}\nfn build() {\n"
                            + system_roots_rule.CLIENT_BEFORE + reqwest_rule.ROOTS_BEFORE + "}\n"),
                    }
                checksum = self.add_crate(name, version, files)
                lock += ["[[package]]", f'name = "{name}"', f'version = "{version}"',
                         f'source = "{REGISTRY}"', f'checksum = "{checksum}"']
                if depends and name in depends:
                    lock += ["dependencies = [", *(f' "{item}",' for item in depends[name]), "]"]
                lock.append("")
        rs = self.checkout / "codex-rs"
        (rs / "Cargo.lock").write_bytes("\n".join(lock).encode())
        (rs / "Cargo.toml").write_bytes(manifest.encode())
        (rs / "cli" / "Cargo.toml").write_bytes(b'[package]\nname = "codex-cli"\nversion = "0.0.0"\n')
        for relative, text in (extra or {}).items():
            path = rs / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())
        self.git("add", "-A")
        self.git("commit", "-qm", "release")
        return self.git("rev-parse", "HEAD")

    def stage(self, commit: str, *arguments: str, repository: Path | None = None,
              ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.bash, STAGE.as_posix(), *arguments, (repository or self.checkout).as_posix()],
            env=os.environ | {
                "CODEX_TAG": "rust-v0.30.0", "CODEX_COMMIT": commit,
                "CARGO_HOME": self.cargo_home.as_posix(),
                "PATH": self.shims.as_posix() + os.pathsep + os.environ["PATH"],
            },
            capture_output=True, text=True, check=False, timeout=120,
        )

    EARLY = {"ring": "0.17.14", "security-framework": "2.11.1", "mio": "1.0.4", "tokio": "1.46.1"}
    FULL = EARLY | {"serial2": "0.2.31", "webbrowser": "1.0.5",
                    "security-framework": ["2.11.1", "3.5.1"]}

    def test_stages_the_locked_crates_and_binds_the_manifest_to_them(self) -> None:
        commit = self.release(self.FULL)
        result = self.stage(commit)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("staged Snow Leopard patches in", result.stdout)
        patches = self.checkout / "codex-rs" / "patches"
        self.assertEqual(sorted(path.name for path in patches.iterdir()),
                         ["mio", "ring", "security-framework", "serial2", "tokio", "webbrowser"])
        self.assertIn("libc::F_DUPFD, 0", (patches / "mio/src/sys/unix/selector/kqueue.rs").read_text())
        self.assertIn("libc::F_SETFD, libc::FD_CLOEXEC",
                      (patches / "tokio/src/runtime/signal/mod.rs").read_text())
        self.assertIn("IOCTL_IOSSIOSPEED: libc::c_ulong",
                      (patches / "serial2/src/sys/unix/apple.rs").read_text())
        self.assertIn('perlasm_format: "macosx"', (patches / "ring/build.rs").read_text())
        # Whole files the kit owns replace the crate's.
        self.assertEqual(
            (patches / "security-framework/src/secure_transport.rs").read_bytes(),
            (ROOT / "patches/security-framework/src/secure_transport.rs").read_bytes(),
        )
        # webbrowser 1.0.5 has no dont_switch option, so it gets the replacement
        # that does not read one.
        staged_macos = (patches / "webbrowser/src/macos.rs").read_bytes()
        self.assertEqual(staged_macos, (ROOT / "patches/older/webbrowser-open-command.rs").read_bytes())
        self.assertIn(b'const OPEN: &str = "/usr/bin/open";', staged_macos)
        self.assertNotIn(b"dont_switch", staged_macos)
        # The copy of security-framework is the replaced 2.11.1, not 3.x.
        self.assertIn('version = "2.11.1"', (patches / "security-framework/Cargo.toml").read_text())
        manifest = tomllib.loads((self.checkout / "codex-rs/Cargo.toml").read_text())
        self.assertEqual(
            manifest["patch"]["crates-io"],
            {name: {"path": f"patches/{name}"}
             for name in ("ring", "security-framework", "mio", "tokio", "serial2", "webbrowser")},
        )
        # A staged checkout is not staged twice.
        again = self.stage(commit)
        self.assertEqual(again.returncode, 1)
        self.assertIn("refusing to stage over an already modified checkout", again.stderr)

    def test_a_newer_webbrowser_gets_the_latest_tracks_replacement(self) -> None:
        commit = self.release(self.FULL | {"webbrowser": "1.2.4"})
        self.assertEqual(self.stage(commit).returncode, 0)
        staged = (self.checkout / "codex-rs/patches/webbrowser/src/macos.rs").read_bytes()
        latest = (ROOT / "patches/latest/webbrowser/src/macos.rs").read_bytes()
        self.assertEqual(staged, latest)
        # The two replacements differ in nothing but that one option.
        older = (ROOT / "patches/older/webbrowser-open-command.rs").read_text(encoding="utf-8")
        removed = [line for line in latest.decode().splitlines() if line not in older.splitlines()]
        self.assertEqual(removed, ["    if options.dont_switch {", '        command.arg("-g");'])

    def test_an_aws_lc_sys_that_cannot_cross_compile_gets_its_fix(self) -> None:
        commit = self.release(self.FULL | {"aws-lc-sys": "0.37.0"})
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertIn("aws-lc-sys=0.37.0", selection.stdout.split())
        self.assertEqual(self.stage(commit).returncode, 0)
        rs = self.checkout / "codex-rs"
        builder = (rs / "patches/aws-lc-sys/builder/cc_builder.rs").read_text(encoding="utf-8")
        self.assertIn('if cargo_env("HOST") != target() {\n            return;', builder)
        manifest = tomllib.loads((rs / "Cargo.toml").read_text(encoding="utf-8"))
        self.assertEqual(manifest["patch"]["crates-io"]["aws-lc-sys"], {"path": "patches/aws-lc-sys"})

        # From 0.39 the crate skips the check itself and stays as locked.
        for version in ("0.39.0", "0.45.0"):
            with self.subTest(version):
                commit = self.release(self.FULL | {"aws-lc-sys": version})
                selection = self.stage(commit, "--print-selection")
                self.assertEqual(selection.returncode, 0, selection.stderr)
                self.assertIn("aws-lc-sys=none", selection.stdout.split())
        # Another old version has no fix here and is not guessed at.
        refused = self.stage(self.release(self.FULL | {"aws-lc-sys": "0.36.0"}), "--print-selection")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("locks aws-lc-sys 0.36.0, whose build script cannot cross-compile", refused.stderr)

    def test_the_audio_bindings_get_the_names_the_old_sdk_lacks(self) -> None:
        commit = self.release(self.FULL | {"coreaudio-sys": "0.2.17"})
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertIn("coreaudio-sys=0.2.17", selection.stdout.split())
        self.assertEqual(self.stage(commit).returncode, 0)
        bindings = (self.checkout / "codex-rs/patches/coreaudio-sys/src/lib.rs").read_text(encoding="utf-8")
        # The values are the ones Mac OS X 10.6 has under its older names.
        self.assertIn("pub const kAudioObjectPropertyScopeInput: ::std::os::raw::c_uint = 0x696e_7074;", bindings)
        self.assertIn("pub const kAudioObjectPropertyScopeOutput: ::std::os::raw::c_uint = 0x6f75_7470;", bindings)
        self.assertEqual((0x696E7074).to_bytes(4, "big"), b"inpt")
        self.assertEqual((0x6F757470).to_bytes(4, "big"), b"outp")
        self.assertIn("pub const kAudioUnitRenderAction_DoNotCheckRenderArgs: ::std::os::raw::c_uint = 1 << 9;",
                      bindings)
        # The same voice input brings mach2 0.4, which needs its module on
        # x86, and is cpal 0.15, which needs one cast.
        commit = self.release(self.FULL | {"coreaudio-sys": "0.2.17", "mach2": "0.4.3", "cpal": "0.15.3"})
        selection = self.stage(commit, "--print-selection").stdout.split()
        self.assertIn("mach2=0.4.3", selection)
        self.assertIn("cpal=0.15.3", selection)
        self.assertEqual(self.stage(commit).returncode, 0)
        status = (self.checkout / "codex-rs/patches/mach2/src/thread_status.rs").read_text(encoding="utf-8")
        self.assertIn('#[cfg(any(target_arch = "x86", target_arch = "x86_64"))]\nmod x86_64 {', status)
        audio = (self.checkout / "codex-rs/patches/cpal/src/host/coreaudio/mod.rs").read_text(encoding="utf-8")
        self.assertIn("mFormatFlags: format_flags as _,", audio)
        # A later cpal is left as locked, like a later mach2.
        self.assertIn("cpal=none",
                      self.stage(self.release(self.FULL | {"cpal": "0.18.2"}), "--print-selection").stdout.split())
        # A later mach2 is left as locked.
        later = self.stage(self.release(self.FULL | {"mach2": "0.6.0"}), "--print-selection")
        self.assertIn("mach2=none", later.stdout.split())
        # Bindings of another generation are not patched by guesswork.
        refused = self.stage(self.release(self.FULL | {"coreaudio-sys": "0.3.0"}), "--print-selection")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("locks coreaudio-sys 0.3.0, which this track has no patch for", refused.stderr)

    WEBRTC = {
        "tui/Cargo.toml": '[dependencies]\ncodex-realtime-webrtc = { workspace = true }\n',
        "realtime-webrtc/Cargo.toml": (
            '[package]\nname = "codex-realtime-webrtc"\n\n'
            "[target.'cfg(target_os = \"macos\")'.dependencies]\nlibwebrtc = \"0.3\"\n"
        ),
        "realtime-webrtc/src/lib.rs": (
            '#[cfg(target_os = "macos")]\nmod native;\n\n'
            'pub fn start() -> Result<(), String> {\n'
            '    #[cfg(target_os = "macos")]\n    return native::start();\n'
            '    #[cfg(not(target_os = "macos"))]\n    Err("unsupported".to_string())\n}\n'
        ),
        "realtime-webrtc/src/native.rs": "pub fn start() -> Result<(), String> { Ok(()) }\n",
    }

    def test_a_tui_that_links_webrtc_takes_the_path_without_it(self) -> None:
        commit = self.release(self.FULL, extra=self.WEBRTC)
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertIn("realtime-webrtc=cfg-rule", selection.stdout.split())
        result = self.stage(commit)
        self.assertEqual(result.returncode, 0, result.stderr)
        crate = self.checkout / "codex-rs/realtime-webrtc"
        narrowed = 'all(target_os = "macos", not(target_arch = "x86"))'
        self.assertIn(f"[target.'cfg({narrowed})'.dependencies]", (crate / "Cargo.toml").read_text())
        source = (crate / "src/lib.rs").read_text(encoding="utf-8")
        self.assertEqual(source.count(narrowed), 3)
        self.assertIn(f"#[cfg(not({narrowed}))]", source)

        # Once the TUI no longer depends on the crate, it is left alone.
        without = dict(self.WEBRTC, **{"tui/Cargo.toml": "[dependencies]\nserde = \"1\"\n"})
        self.git("reset", "-q", "--hard")
        self.git("clean", "-qfd")
        later = self.stage(self.release(self.FULL, extra=without), "--print-selection")
        self.assertIn("realtime-webrtc=none", later.stdout.split())
        # A crate that keeps its macOS backend elsewhere is not rewritten by guesswork.
        odd = dict(self.WEBRTC, **{"realtime-webrtc/Cargo.toml": "[dependencies]\nlibwebrtc = \"0.3\"\n"})
        refused = self.stage(self.release(self.FULL, extra=odd), "--print-selection")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("links WebRTC, and codex-realtime-webrtc does not keep its macOS backend", refused.stderr)

    def test_a_release_without_the_optional_crates_gets_only_the_four(self) -> None:
        commit = self.release(self.EARLY)
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertEqual(
            selection.stdout.split(),
            ["mio=1.0.4", "tokio=1.46.1", "serial2=none", "webbrowser=none", "aws-lc-sys=none",
             "coreaudio-sys=none", "mach2=none", "cpal=none", "reqwest=none", "reqwest-roots=none",
             "lock-edges=none", "os_info=none", "v8=none", "realtime-webrtc=none", "source=none"],
        )
        self.assertEqual(self.stage(commit).returncode, 0)
        self.assertEqual(
            sorted(path.name for path in (self.checkout / "codex-rs/patches").iterdir()),
            ["mio", "ring", "security-framework", "tokio"],
        )

    def test_the_selection_is_read_from_the_commit_alone(self) -> None:
        old = self.release(self.EARLY)
        new = self.release(self.FULL)
        # A repository with no files checked out answers for any commit in it.
        bare = self.root / "bare.git"
        self.git("clone", "-q", "--bare", self.checkout.as_posix(), bare.as_posix(), cwd=self.root)
        for commit, serial in ((old, "serial2=none"), (new, "serial2=0.2.31")):
            result = self.stage(commit, "--print-selection", repository=bare)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(serial, result.stdout.split())
        # The survey runs the same script for every ref it is given.
        self.git("tag", "rust-v0.9.0", old)
        self.git("tag", "rust-v0.30.0", new)
        self.git("fetch", "-q", self.checkout.as_posix(), "refs/tags/*:refs/tags/*", cwd=bare)
        output = self.root / "survey.tsv"
        survey = subprocess.run(
            [self.bash, SURVEY.as_posix(), bare.as_posix(), output.as_posix()],
            input="rust-v0.9.0\nrust-v0.30.0\n", capture_output=True, text=True, check=False,
            timeout=120,
        )
        self.assertEqual(survey.returncode, 0, survey.stderr)
        header, first, second = output.read_text(encoding="utf-8").splitlines()
        self.assertEqual(header.split("\t")[:3], ["ref", "commit", "rust_pin"])
        self.assertEqual(first.split("\t")[:2], ["rust-v0.9.0", old])
        self.assertEqual(first.split("\t")[9:11],
                         ["mio=1.0.4;tokio=1.46.1;serial2=none;webbrowser=none;aws-lc-sys=none;"
                          "coreaudio-sys=none;mach2=none;cpal=none;reqwest=none;reqwest-roots=none;"
                          "lock-edges=none;os_info=none;v8=none;realtime-webrtc=none;source=none", "ok"])
        self.assertEqual(second.split("\t")[4], "2.11.1,3.5.1")
        self.assertIn("serial2=0.2.31;webbrowser=1.0.5", second.split("\t")[9])

    def test_a_release_with_rustls_in_reqwest_starts_its_clients_with_it(self) -> None:
        # From 0.42 the lock records that reqwest depends on rustls: some
        # crate of the workspace asks reqwest for it.
        crates = self.EARLY | {"reqwest": "0.12.23", "rustls": "0.23.29"}
        commit = self.release(crates, depends={"reqwest": ["hyper-rustls", "native-tls", "rustls"]})
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertIn("reqwest=0.12.23\nreqwest-roots=none\nlock-edges=none\n", selection.stdout)
        staged = self.stage(commit)
        self.assertEqual(staged.returncode, 0, staged.stderr)
        patches = self.checkout / "codex-rs" / "patches"
        # The release's lock already has every edge the build needs.
        self.assertFalse((patches / "declared-lock-edges.txt").exists())
        self.assertNotIn("rustls-tls-manual-roots\",\n]",
                         (patches / "reqwest/Cargo.toml").read_text(encoding="utf-8"))
        backend = (patches / "reqwest/src/tls.rs").read_text(encoding="utf-8")
        self.assertNotIn("add_system_roots", backend)
        self.assertIn('#[cfg(all(target_os = "macos", target_arch = "x86"))]\n        {\n'
                      "            TlsBackend::Rustls", backend)
        # A build of this target without Rustls is an error, not a binary.
        self.assertIn("compile_error!", backend)
        self.assertIn("objc_autoreleasePoolPush",
                      (patches / "reqwest/src/async_impl/client.rs").read_text(encoding="utf-8"))
        manifest = (self.checkout / "codex-rs" / "Cargo.toml").read_text(encoding="utf-8")
        self.assertIn('reqwest = { path = "patches/reqwest" }', manifest)

    RUSTLS_STACK = {"hyper-rustls": "0.27.7", "rustls": "0.23.29", "tokio-rustls": "0.26.2",
                    "rustls-pki-types": "1.12.0"}

    def test_a_release_without_rustls_in_reqwest_gets_it_with_the_systems_roots(self) -> None:
        # Before 0.42 reqwest is locked with hyper-rustls only as a name: no
        # crate asks for Rustls. The stack is locked all the same.
        crates = self.EARLY | self.RUSTLS_STACK | {"reqwest": "0.12.22"}
        commit = self.release(crates, depends={
            "reqwest": ["hyper-rustls", "native-tls", "rustls-pki-types"],
            "hyper-rustls": ["rustls", "tokio-rustls"],
            "rustls": ["rustls-pki-types"],
            "tokio-rustls": ["rustls"],
        })
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        edges = ("reqwest@0.12.22>rustls@0.23.29,reqwest@0.12.22>tokio-rustls@0.26.2,reqwest@0"
                 ".12.22>security-framework@2.11.1,rustls@0.23.29>ring@0.17.14")
        self.assertIn(f"reqwest=0.12.22\nreqwest-roots=system\nlock-edges={edges}\n", selection.stdout)
        staged = self.stage(commit)
        self.assertEqual(staged.returncode, 0, staged.stderr)
        patches = self.checkout / "codex-rs" / "patches"
        # Rustls is turned on in the local copy, with the system's roots.
        manifest = (patches / "reqwest/Cargo.toml").read_text(encoding="utf-8")
        self.assertIn('    "dep:tokio-native-tls",\n    "rustls-tls-manual-roots",\n]\n', manifest)
        self.assertIn(".dependencies.security-framework]", manifest)
        backend = (patches / "reqwest/src/tls.rs").read_text(encoding="utf-8")
        self.assertIn('#[cfg(all(target_os = "macos", target_arch = "x86"))]\n        {\n'
                      "            TlsBackend::Rustls", backend)
        self.assertIn("compile_error!", backend)
        self.assertIn("pub(crate) fn add_system_roots", backend)
        client = (patches / "reqwest/src/async_impl/client.rs").read_text(encoding="utf-8")
        self.assertIn("crate::tls::add_system_roots(&mut root_cert_store)?;", client)
        # The rule for a reqwest that reads native roots itself is not this one.
        self.assertNotIn("objc_autoreleasePoolPush", client)
        # What the build may then find in the lock beyond the release's own edges.
        self.assertEqual((patches / "declared-lock-edges.txt").read_text(encoding="utf-8"),
                         edges.replace(",", "\n") + "\n")
        self.assertIn('reqwest = { path = "patches/reqwest" }',
                      (self.checkout / "codex-rs" / "Cargo.toml").read_text(encoding="utf-8"))

    def test_a_release_whose_lock_has_no_rustls_to_turn_on_is_refused(self) -> None:
        # Such a build could start and store a key, and nothing it sent would
        # leave the Mac: it gets no binary.
        crates = self.EARLY | {"reqwest": "0.12.22"}
        commit = self.release(crates, depends={"reqwest": ["native-tls"]})
        for arguments in (("--print-selection",), ()):
            result = self.stage(commit, *arguments)
            self.assertEqual(result.returncode, 1)
            self.assertIn("unsupported: rust-v0.30.0 builds reqwest without Rustls and its lock has no "
                          "Rustls to turn on: the release's lock: hyper-rustls is locked 0 times",
                          result.stderr)
        self.assertFalse((self.checkout / "codex-rs" / "patches").exists())

    def test_a_second_reqwest_of_another_series_is_left_alone(self) -> None:
        crates = self.EARLY | {"reqwest": ["0.11.27", "0.12.28", "0.13.4"]}
        commit = self.release(crates, depends={"reqwest": ["rustls", "webpki-roots"]})
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertIn("reqwest=0.12.28\n", selection.stdout)

    def test_a_reqwest_the_rule_was_not_written_for_stops_the_staging(self) -> None:
        crates = self.EARLY | {"reqwest": "0.12.23"}
        commit = self.release(crates, depends={"reqwest": ["rustls"]})
        source = self.cargo_home / "registry/src/index/reqwest-0.12.23/src/tls.rs"
        source.write_text("// a reqwest that chooses its backend some other way\n", encoding="utf-8")
        staged = self.stage(commit)
        self.assertNotEqual(staged.returncode, 0)
        self.assertIn("the default TLS backend is not written the way", staged.stderr)

    def test_the_os_info_that_asks_foundation_asks_sw_vers_instead(self) -> None:
        commit = self.release(self.EARLY | {"os_info": "3.14.0"})
        selection = self.stage(commit, "--print-selection")
        self.assertIn("os_info=3.14.0\n", selection.stdout)
        self.assertEqual(self.stage(commit).returncode, 0)
        patched = (self.checkout / "codex-rs/patches/os_info/src/macos/mod.rs").read_text(encoding="utf-8")
        self.assertIn('if !cfg!(target_arch = "x86") {', patched)
        # The version before it has no such call and is not replaced.
        self.git("reset", "-q", "--hard")
        self.git("clean", "-qfdx")
        earlier = self.release(self.EARLY | {"os_info": "3.12.0"})
        self.assertIn("os_info=none\n", self.stage(earlier, "--print-selection").stdout)

    def v8_release(self, runtime: str | None = None) -> str:
        """A release whose CLI links V8 through codex-code-mode."""
        fixture = v8_fixture()
        return self.release(
            self.FULL | {"v8": "146.4.0"},
            extra={
                "code-mode/Cargo.toml": '[dependencies]\nv8 = { workspace = true }\n',
                "code-mode/src/runtime/mod.rs": fixture.RUNTIME if runtime is None else runtime,
                "code-mode/src/runtime/callbacks.rs": "fn call(scope: &mut v8::PinScope) {}\n",
                "code-mode/src/runtime/globals.rs": "fn install(scope: &mut v8::PinScope) {}\n",
                "code-mode/src/runtime/value.rs": "fn json_to_v8(scope: &mut v8::PinScope) {}\n",
                "code-mode/src/service.rs": fixture.SERVICE,
            },
        )

    def test_a_cli_that_links_v8_gets_the_stand_in(self) -> None:
        commit = self.v8_release()
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertIn("v8=146.4.0", selection.stdout.split())

        result = self.stage(commit)
        self.assertEqual(result.returncode, 0, result.stderr)
        rs = self.checkout / "codex-rs"
        # The crate is the kit's stand-in under the locked version.
        self.assertEqual((rs / "patches/v8/src/lib.rs").read_bytes(),
                         (ROOT / "patches/older/v8-stub/lib.rs").read_bytes())
        self.assertIn('version = "146.4.0"', (rs / "patches/v8/Cargo.toml").read_text(encoding="utf-8"))
        manifest = tomllib.loads((rs / "Cargo.toml").read_text(encoding="utf-8"))
        self.assertEqual(manifest["patch"]["crates-io"]["v8"], {"path": "patches/v8"})
        runtime = (rs / "code-mode/src/runtime/mod.rs").read_text(encoding="utf-8")
        self.assertIn("code mode is unavailable in this build", runtime)
        self.assertNotIn("v8::Isolate::new", runtime)

    def test_refuses_a_cli_whose_v8_cannot_be_taken_out(self) -> None:
        commit = self.v8_release(runtime="pub(crate) fn start() {}\n")
        for arguments in (("--print-selection",), ()):
            result = self.stage(commit, *arguments)
            self.assertEqual(result.returncode, 1)
            self.assertIn("links V8, which has no 32-bit macOS build, and it cannot be taken out: ",
                          result.stderr)
            self.assertIn("declares spawn_runtime 0 times", result.stderr)
        self.assertFalse((self.checkout / "codex-rs/patches").exists())
        # Once V8 lives in a helper of its own, the CLI needs none of this.
        commit = self.release(
            self.FULL, extra={"code-mode/Cargo.toml": "[dependencies]\nserde = \"1\"\n",
                              "code-mode-runtime/Cargo.toml": "[dependencies]\nv8 = \"150\"\n"},
        )
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertIn("v8=none", selection.stdout.split())

    PROXY_ERA = (
        ROOT / "patches/older/codex-snow-leopard-api-proxy-only-early.patch",
        ROOT / "patches/latest/codex-snow-leopard-rustls-auth.patch",
        ROOT / "patches/older/codex-macos-autorelease-pool-early.patch",
        ROOT / "patches/latest/codex-disable-code-mode-host-i686-macos.patch",
    )

    def proxy_era_sources(self) -> dict[str, str]:
        """The sources of a release like 0.148, whose builder has the Rustls switch."""
        sources = {name[len("codex-rs/"):]: text for name, text in preimage(*self.PROXY_ERA).items()}
        builder = sources["http-client/src/client_builder.rs"]
        sources["http-client/src/client_builder.rs"] = builder.replace(
            "// filler", "// pub(crate) fn with_rustls_tls(mut self) -> Self {", 1
        )
        return sources

    def test_a_client_builder_without_the_rustls_switch_gets_it_with_the_patch(self) -> None:
        # 0.146 and 0.147: the same files as 0.148, but the builder cannot
        # yet be told to use Rustls.
        latest_auth = self.PROXY_ERA[1]
        switch = ROOT / "patches/older/codex-snow-leopard-rustls-auth-client-builder.patch"
        # The older patch is the switch followed by the latest track's change.
        self.assertTrue(switch.read_text(encoding="utf-8").endswith(latest_auth.read_text(encoding="utf-8")))
        only_switch = self.root / "switch-only.patch"
        only_switch.write_text(
            switch.read_text(encoding="utf-8")[: -len(latest_auth.read_text(encoding="utf-8"))],
            encoding="utf-8", newline="\n",
        )
        patches = (self.PROXY_ERA[0], only_switch, latest_auth, *self.PROXY_ERA[2:])
        sources = {name[len("codex-rs/"):]: text for name, text in preimage(*patches).items()}
        commit = self.release(self.FULL, extra=sources)
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertIn("codex-snow-leopard-rustls-auth-client-builder.patch", selection.stdout)
        self.assertEqual(self.stage(commit).returncode, 0)
        builder = (self.checkout / "codex-rs/http-client/src/client_builder.rs").read_text(encoding="utf-8")
        self.assertIn("pub(crate) fn with_rustls_tls(mut self) -> Self {", builder)
        self.assertLess(builder.index("ensure_rustls_crypto_provider();"), builder.index(".use_rustls_tls();"))
        self.assertIn(".with_rustls_tls()", builder)

    def test_a_release_that_reads_system_proxies_gets_its_source_patches(self) -> None:
        commit = self.release(self.FULL, extra=self.proxy_era_sources())
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertEqual(
            selection.stdout.split()[-1],
            "source=" + ",".join(patch.name for patch in self.PROXY_ERA),
        )
        # The same answer comes from a repository with nothing checked out.
        bare = self.root / "bare.git"
        self.git("clone", "-q", "--bare", self.checkout.as_posix(), bare.as_posix(), cwd=self.root)
        self.assertEqual(self.stage(commit, "--print-selection", repository=bare).stdout, selection.stdout)

        result = self.stage(commit)
        self.assertEqual(result.returncode, 0, result.stderr)
        rs = self.checkout / "codex-rs"
        proxy = (rs / "http-client/src/outbound_proxy/macos.rs").read_text(encoding="utf-8")
        # The two symbols Mac OS X 10.6 lacks are no longer declared for it.
        self.assertEqual(proxy.count('#[cfg(not(target_arch = "x86"))]'), 3)
        self.assertIn("with_autorelease_pool(|| resolve_inner(request_url, origin))", proxy)
        self.assertTrue((rs / "http-client/src/macos_autorelease.rs").is_file())
        self.assertIn("build_rustls_client_without_request_logging",
                      (rs / "login/src/auth/default_client.rs").read_text(encoding="utf-8"))
        self.assertIn('default_enabled: !cfg!(all(target_os = "macos", target_arch = "x86"))',
                      (rs / "features/src/lib.rs").read_text(encoding="utf-8"))

    def test_the_releases_whose_proxy_factory_builds_the_clients_get_their_own_patches(self) -> None:
        older = ROOT / "patches/older"
        api = older / "codex-snow-leopard-api-proxy-only-early.patch"
        pool = older / "codex-macos-autorelease-pool-factory.patch"
        disable = ROOT / "patches/latest/codex-disable-code-mode-host-i686-macos.patch"
        # 0.145: the factory builds the auth client. 0.143 and 0.144: the
        # login crate hands the factory a builder.
        layouts = {
            "the factory builds the auth client": older / "codex-snow-leopard-rustls-auth-factory.patch",
            "login hands over a builder": older / "codex-snow-leopard-rustls-auth-factory-reqwest.patch",
        }
        for label, auth in layouts.items():
            with self.subTest(label):
                patches = (api, auth, pool, disable)
                sources = {name[len("codex-rs/"):]: text for name, text in preimage(*patches).items()}
                self.assertNotIn("http-client/src/client_builder.rs", sources)
                if auth.name.endswith("-factory.patch"):
                    # The function the factory layout is recognised by lies
                    # above the lines its patch quotes.
                    login_source = sources["login/src/auth/default_client.rs"]
                    sources["login/src/auth/default_client.rs"] = login_source.replace(
                        "// filler", "// pub(crate) fn create_raw_auth_client(", 1
                    )
                commit = self.release(self.FULL, extra=sources)
                selection = self.stage(commit, "--print-selection")
                self.assertEqual(selection.returncode, 0, selection.stderr)
                self.assertEqual(selection.stdout.split()[-1],
                                 "source=" + ",".join(patch.name for patch in patches))
                result = self.stage(commit)
                self.assertEqual(result.returncode, 0, result.stderr)
                rs = self.checkout / "codex-rs"
                self.assertIn("build_rustls_", (rs / "login/src/auth/default_client.rs").read_text())
                # Rustls is asked for only after its crypto provider is installed.
                factory = (rs / "http-client/src/outbound_proxy.rs").read_text(encoding="utf-8")
                self.assertLess(factory.index("ensure_rustls_crypto_provider();"),
                                factory.index(".use_rustls_tls()"))
                self.git("reset", "-q", "--hard")
                self.git("clean", "-qfd")

    def test_the_code_mode_helper_is_only_turned_off_where_it_is_on(self) -> None:
        sources = self.proxy_era_sources()
        # 0.143 still ships the helper switched off, so there is nothing to change.
        sources["features/src/lib.rs"] = (
            "    FeatureSpec {\n        id: Feature::CodeModeHost,\n        key: \"code_mode_host\",\n"
            "        stage: Stage::UnderDevelopment,\n        default_enabled: false,\n    },\n"
            "    FeatureSpec {\n        id: Feature::CodeModeOnly,\n        key: \"code_mode_only\",\n"
            "        stage: Stage::UnderDevelopment,\n        default_enabled: true,\n    },\n"
        )
        commit = self.release(self.FULL, extra=sources)
        selection = self.stage(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertEqual(
            selection.stdout.split()[-1],
            "source=" + ",".join(patch.name for patch in self.PROXY_ERA[:3]),
        )

    CODEX_CLIENT = (
        ROOT / "patches/older/codex-snow-leopard-api-proxy-only-codex-client.patch",
        ROOT / "patches/older/codex-snow-leopard-rustls-auth-codex-client.patch",
        ROOT / "patches/older/codex-macos-autorelease-pool-codex-client.patch",
    )

    def stage_codex_client(self, commit: str, *arguments: str, kit: Path = ROOT,
                           ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.bash, (kit / CODEX_CLIENT_STAGE.relative_to(ROOT)).as_posix(), *arguments,
             self.checkout.as_posix()],
            env=os.environ | {
                "CODEX_TAG": "rust-v0.142.5", "CODEX_COMMIT": commit,
                "CARGO_HOME": self.cargo_home.as_posix(),
                "PATH": self.shims.as_posix() + os.pathsep + os.environ["PATH"],
            },
            capture_output=True, text=True, check=False, timeout=120,
        )

    def codex_client_sources(self) -> dict[str, str]:
        """The sources of a release like 0.142.5: the 0.143 code, in codex-client."""
        return {name[len("codex-rs/"):]: text for name, text in preimage(*self.CODEX_CLIENT).items()}

    def test_a_release_that_keeps_its_client_in_codex_client_gets_the_changes_there(self) -> None:
        commit = self.release(self.FULL, extra=self.codex_client_sources())
        plain = self.stage(commit, "--print-selection")
        self.assertEqual(plain.returncode, 0, plain.stderr)
        # stage-older-cross.sh looks for the code in http-client only.
        self.assertEqual(plain.stdout.split()[-1], "source=none")
        selection = self.stage_codex_client(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertEqual(
            selection.stdout,
            plain.stdout + "codex-client-source="
            + ",".join(patch.name for patch in self.CODEX_CLIENT) + "\n",
        )

        # Staged with a copy of the kit whose stage-older-release.sh does only
        # what stage-older-cross.sh does: the downloads need a real builder.
        kit = self.root / "kit"
        (kit / "scripts").mkdir(parents=True)
        shutil.copy2(CODEX_CLIENT_STAGE, kit / "scripts")
        for name in ("stage-older-cross.sh", "stage-older-release.sh"):
            (kit / "scripts" / name).write_text(
                f'#!/usr/bin/env bash\nexec bash "{STAGE.as_posix()}" "$@"\n',
                encoding="utf-8", newline="\n",
            )
        for patch in self.CODEX_CLIENT:
            target = kit / patch.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(patch, target)
        result = self.stage_codex_client(commit, kit=kit)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("staged Snow Leopard patches in", result.stdout)
        self.assertIn("made the codex-client changes for Mac OS X 10.6", result.stdout)
        rs = self.checkout / "codex-rs"
        proxy = (rs / "codex-client/src/outbound_proxy/macos.rs").read_text(encoding="utf-8")
        # The two symbols Mac OS X 10.6 lacks are no longer declared for it.
        for symbol in ("kCFProxyAutoConfigurationJavaScriptKey", "kCFProxyTypeAutoConfigurationJavaScript"):
            self.assertIn(f'#[cfg(not(target_arch = "x86"))]\n    static {symbol}: CFStringRef;', proxy)
        self.assertTrue((rs / "codex-client/src/macos_autorelease.rs").is_file())
        # Rustls is asked for only after its crypto provider is installed.
        factory = (rs / "codex-client/src/outbound_proxy.rs").read_text(encoding="utf-8")
        self.assertLess(factory.index("ensure_rustls_crypto_provider();"), factory.index(".use_rustls_tls()"))
        self.assertIn("build_rustls_", (rs / "login/src/auth/default_client.rs").read_text(encoding="utf-8"))

    def test_any_other_release_is_answered_as_stage_older_cross_answers_and_not_staged(self) -> None:
        for label, extra in (("no proxy code", {}), ("proxy code in http-client", self.proxy_era_sources())):
            with self.subTest(label):
                commit = self.release(self.FULL, extra=extra)
                plain = self.stage(commit, "--print-selection")
                self.assertEqual(plain.returncode, 0, plain.stderr)
                selection = self.stage_codex_client(commit, "--print-selection")
                self.assertEqual((selection.returncode, selection.stdout), (0, plain.stdout))
                refused = self.stage_codex_client(commit)
                self.assertEqual(refused.returncode, 1)
                self.assertIn("does not keep its HTTP client in codex-client", refused.stderr)

    def stage_security_framework_3(self, commit: str, *arguments: str, kit: Path = ROOT,
                                   ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [self.bash, (kit / SECURITY_FRAMEWORK_3_STAGE.relative_to(ROOT)).as_posix(), *arguments,
             self.checkout.as_posix()],
            env=os.environ | {
                "CODEX_TAG": "rust-v0.105.0", "CODEX_COMMIT": commit,
                "CARGO_HOME": self.cargo_home.as_posix(),
                "PATH": self.shims.as_posix() + os.pathsep + os.environ["PATH"],
            },
            capture_output=True, text=True, check=False, timeout=120,
        )

    def native_tls_release(self, version: str, dependency: str | None = None) -> str:
        """A release like 0.105.0: native-tls on a second security-framework."""
        return self.release(
            self.FULL | {"security-framework": ["2.11.1", version], "native-tls": "0.2.18"},
            depends={"native-tls": [dependency or f"security-framework {version}",
                                    "security-framework-sys"]},
        )

    def test_a_native_tls_on_security_framework_3_7_0_gets_a_second_patched_copy(self) -> None:
        commit = self.native_tls_release("3.7.0")
        plain = self.stage_codex_client(commit, "--print-selection")
        self.assertEqual(plain.returncode, 0, plain.stderr)
        selection = self.stage_security_framework_3(commit, "--print-selection")
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertEqual(selection.stdout, plain.stdout + "security-framework-3=3.7.0\n")

        # Staged with a copy of the kit whose stage-older-release.sh does only
        # what stage-older-cross.sh does: the downloads need a real builder.
        kit = self.root / "kit"
        (kit / "scripts").mkdir(parents=True)
        shutil.copy2(SECURITY_FRAMEWORK_3_STAGE, kit / "scripts")
        for name in ("stage-older-cross.sh", "stage-older-release.sh"):
            (kit / "scripts" / name).write_text(
                f'#!/usr/bin/env bash\nexec bash "{STAGE.as_posix()}" "$@"\n',
                encoding="utf-8", newline="\n",
            )
        target = kit / SECURITY_FRAMEWORK_3_PATCH.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SECURITY_FRAMEWORK_3_PATCH, target)
        result = self.stage_security_framework_3(commit, kit=kit)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("staged Snow Leopard patches in", result.stdout)
        self.assertIn("staged security-framework 3.7.0 for Mac OS X 10.6", result.stdout)
        rs = self.checkout / "codex-rs"
        second = rs / "patches/security-framework-3"
        self.assertIn('version = "3.7.0"', (second / "Cargo.toml").read_text())
        transport = (second / "src/secure_transport.rs").read_text(encoding="utf-8")
        self.assertIn("SSLNewContext(", transport)
        self.assertIn('snow_leopard_symbol(b"SSLSetALPNProtocols\\0")', transport)
        self.assertIn('b"SecTrustEvaluateWithError\\0"', (second / "src/trust.rs").read_text(encoding="utf-8"))
        # 2.11.1 is staged as before.
        self.assertIn('version = "2.11.1"', (rs / "patches/security-framework/Cargo.toml").read_text())
        manifest = tomllib.loads((rs / "Cargo.toml").read_text())
        table = manifest["patch"]["crates-io"]
        self.assertEqual(table["security-framework"], {"path": "patches/security-framework"})
        self.assertEqual(table["security-framework-3"],
                         {"path": "patches/security-framework-3", "package": "security-framework"})
        # The build lists both copies as the crates it replaces.
        listed = subprocess.run(
            [sys.executable, str(ROOT / "scripts/lock-local-crates.py"), "list",
             "--manifest", str(rs / "Cargo.toml")],
            capture_output=True, text=True, check=True,
        ).stdout.split()
        self.assertIn("security-framework@2.11.1", listed)
        self.assertIn("security-framework@3.7.0", listed)

    def test_a_native_tls_on_a_security_framework_3_without_a_patch_is_refused(self) -> None:
        commit = self.native_tls_release("3.5.1")
        for arguments in (("--print-selection",), ()):
            result = self.stage_security_framework_3(commit, *arguments)
            self.assertEqual(result.returncode, 1)
            self.assertIn("native-tls of rust-v0.105.0 uses security-framework 3.5.1", result.stderr)
        self.assertFalse((self.checkout / "codex-rs/patches").exists())

    def test_any_other_release_is_answered_as_the_codex_client_script_answers_and_not_staged(self) -> None:
        releases = {
            "no native-tls": lambda: self.release(self.FULL),
            "native-tls on 2.11.1": lambda: self.native_tls_release(
                "3.7.0", dependency="security-framework 2.11.1"),
        }
        for label, make in releases.items():
            with self.subTest(label):
                commit = make()
                plain = self.stage_codex_client(commit, "--print-selection")
                self.assertEqual(plain.returncode, 0, plain.stderr)
                selection = self.stage_security_framework_3(commit, "--print-selection")
                self.assertEqual((selection.returncode, selection.stdout), (0, plain.stdout))
                refused = self.stage_security_framework_3(commit)
                self.assertEqual(refused.returncode, 1)
                self.assertIn("does not link security-framework 3 through native-tls", refused.stderr)

    def test_refuses_a_codex_client_source_its_patches_do_not_fit(self) -> None:
        sources = self.codex_client_sources()
        sources["codex-client/src/outbound_proxy/macos.rs"] = "// rewritten upstream\n"
        commit = self.release(self.FULL, extra=sources)
        for arguments in (("--print-selection",), ()):
            result = self.stage_codex_client(commit, *arguments)
            self.assertEqual(result.returncode, 1)
            self.assertIn(
                "codex-snow-leopard-api-proxy-only-codex-client.patch does not fit the sources of rust-v0.142.5",
                result.stderr,
            )
        self.assertFalse((self.checkout / "codex-rs/patches").exists())

    def test_refuses_a_proxy_source_its_patches_do_not_fit(self) -> None:
        sources = self.proxy_era_sources()
        sources["http-client/src/outbound_proxy/macos.rs"] = "// rewritten upstream\n"
        commit = self.release(self.FULL, extra=sources)
        for arguments in (("--print-selection",), ()):
            result = self.stage(commit, *arguments)
            self.assertEqual(result.returncode, 1)
            self.assertIn(
                "codex-snow-leopard-api-proxy-only-early.patch does not fit the sources of rust-v0.30.0",
                result.stderr,
            )
        self.assertFalse((self.checkout / "codex-rs/patches").exists())

    def test_refuses_locks_the_track_cannot_replace(self) -> None:
        cases = {
            "another ring": (self.EARLY | {"ring": "0.16.20"}, "does not lock ring 0.17.14"),
            "no security-framework 2.11.1": (
                self.EARLY | {"security-framework": "3.5.1"}, "does not lock security-framework 2.11.1"),
            "two mio": (self.EARLY | {"mio": ["0.8.11", "1.0.4"]}, "locks mio at several versions"),
        }
        for label, (crates, message) in cases.items():
            with self.subTest(label):
                result = self.stage(self.release(crates), "--print-selection")
                self.assertEqual(result.returncode, 1)
                self.assertIn(message, result.stderr)

    def test_a_crate_is_only_used_when_its_archive_is_the_locked_one(self) -> None:
        commit = self.release(self.EARLY)
        archive = self.cargo_home / "registry/cache/index/tokio-1.46.1.crate"
        archive.write_bytes(b"something else\n")
        result = self.stage(commit)
        self.assertEqual(result.returncode, 1)
        self.assertIn("tokio-1.46.1 archive is", result.stderr)
        self.assertIn("locks", result.stderr)

        archive.unlink()
        self.git("checkout", "-q", "--", ".")
        shutil.rmtree(self.checkout / "codex-rs/patches", ignore_errors=True)
        result = self.stage(commit)
        self.assertEqual(result.returncode, 1)
        self.assertIn("missing downloaded crate tokio-1.46.1", result.stderr)

    def test_a_patch_that_does_not_fit_stops_the_staging(self) -> None:
        commit = self.release(self.EARLY)
        kqueue = self.cargo_home / "registry/src/index/mio-1.0.4/src/sys/unix/selector/kqueue.rs"
        kqueue.write_text("// a mio this patch was never written for\n", encoding="utf-8")
        result = self.stage(commit)
        self.assertEqual(result.returncode, 1)
        self.assertIn("mio-fdupfd-snow-leopard.patch does not apply to the mio this release locks",
                      result.stderr)
        # The manifest is only edited after every crate was staged.
        self.assertNotIn("patch", tomllib.loads((self.checkout / "codex-rs/Cargo.toml").read_text()))

    def test_refuses_another_commit_than_the_one_named(self) -> None:
        first = self.release(self.EARLY)
        self.release(self.FULL)
        result = self.stage(first)
        self.assertEqual(result.returncode, 1)
        self.assertIn("expected rust-v0.30.0 commit", result.stderr)
        missing = self.stage("0" * 40, "--print-selection")
        self.assertEqual(missing.returncode, 2)
        self.assertIn("not a repository that has", missing.stderr)


if __name__ == "__main__":
    unittest.main()
