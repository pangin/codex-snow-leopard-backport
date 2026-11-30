"""V8 is taken out of the releases whose CLI links it, and only out of those."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "stub-v8-for-code-mode.py"
STUB = ROOT / "patches" / "older" / "v8-stub" / "lib.rs"

spec = importlib.util.spec_from_file_location("stub_v8_for_code_mode", SCRIPT)
assert spec is not None and spec.loader is not None
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)

# The shape every release from 0.117 to 0.146 has: message types first, then
# the function that starts the isolate, then the code that drives it.
RUNTIME = '''mod callbacks;
mod globals;
mod value;

use std::sync::mpsc as std_mpsc;

use tokio::sync::mpsc;

use crate::v8_init::ensure_v8_initialized;
use self::value::json_to_v8;

pub const DEFAULT_EXEC_YIELD_TIME_MS: u64 = 10_000;

#[derive(Clone, Debug)]
pub struct ExecuteRequest {
    pub source: String,
}

#[derive(Debug)]
pub(crate) enum RuntimeCommand {
    Terminate,
}

pub(crate) fn spawn_runtime(
    request: ExecuteRequest,
    event_tx: mpsc::UnboundedSender<RuntimeEvent>,
) -> Result<
    (
        std_mpsc::Sender<RuntimeCommand>,
        v8::IsolateHandle,
    ),
    String,
> {
    let (command_tx, command_rx) = std_mpsc::channel();
    std::thread::spawn(move || run_runtime(request, command_rx));
    Ok((command_tx, todo!()))
}

pub(super) struct RuntimeState {
    pending: Vec<v8::Global<v8::PromiseResolver>>,
}

fn run_runtime(request: ExecuteRequest, command_rx: std_mpsc::Receiver<RuntimeCommand>) {
    let isolate = &mut v8::Isolate::new(v8::CreateParams::default());
}
'''
SERVICE = '''use crate::runtime::spawn_runtime;

struct Cell {
    runtime_terminate_handle: v8::IsolateHandle,
}
'''


class RewriteRuntime(unittest.TestCase):
    def test_keeps_the_types_and_the_signature_and_drops_what_drove_v8(self) -> None:
        stubbed, dropped = tool.rewrite_runtime(RUNTIME)
        self.assertEqual(dropped, ["callbacks", "globals", "value"])
        # Everything up to the function is kept, except what named the
        # submodules that are gone.
        self.assertNotIn("mod callbacks;", stubbed)
        self.assertNotIn("json_to_v8", stubbed)
        for kept in ("use crate::v8_init::ensure_v8_initialized;", "pub struct ExecuteRequest {",
                     "pub(crate) enum RuntimeCommand {", "pub const DEFAULT_EXEC_YIELD_TIME_MS"):
            self.assertIn(kept, stubbed)
        # The signature is the release's own, to the character.
        signature = RUNTIME[RUNTIME.index("pub(crate) fn spawn_runtime("):RUNTIME.index("    let (command_tx")]
        self.assertIn("#[allow(unused_variables)]\n" + signature + "    // Snow Leopard backport", stubbed)
        self.assertTrue(stubbed.endswith(
            'Err("code mode is unavailable in this build: V8 has no 32-bit Intel macOS build".to_string())\n}\n'
        ))
        # Nothing that needs an isolate is left.
        self.assertEqual(set(tool.V8_PATH_RE.findall(stubbed)), {"v8::IsolateHandle"})
        self.assertNotIn("run_runtime", stubbed)
        self.assertEqual(stubbed.count("{"), stubbed.count("}"))

    def test_refuses_a_module_of_another_shape(self) -> None:
        cases = {
            "no spawn_runtime": (RUNTIME.replace("pub(crate) fn spawn_runtime(", "pub(crate) fn start("),
                                 "declares spawn_runtime 0 times"),
            "two of them": (RUNTIME + "pub(crate) fn spawn_runtime(\n) -> Result<(), String> {\n}\n",
                            "declares spawn_runtime 2 times"),
            "another error type": (RUNTIME.replace("    String,\n> {", "    RuntimeError,\n> {"),
                                   "does not return Result<_, String>"),
            "a V8 type among the kept types": (
                RUNTIME.replace("pub(crate) enum RuntimeCommand {",
                                "pub(crate) enum RuntimeCommand {\n    Resolve(v8::Global<v8::Value>),"),
                "still needs v8::Global, v8::Value from V8 before spawn_runtime"),
            "an import that spans lines": (
                RUNTIME.replace("use self::value::json_to_v8;", "use self::value::{\n    json_to_v8,\n};"),
                "an import from value spans several lines"),
        }
        for label, (text, message) in cases.items():
            with self.subTest(label):
                with self.assertRaises(tool.StubError) as raised:
                    tool.rewrite_runtime(text)
                self.assertIn(message, str(raised.exception))


class StandIn(unittest.TestCase):
    def test_provides_every_name_the_tool_accepts(self) -> None:
        source = STUB.read_text(encoding="utf-8")
        for name in sorted(tool.STUB_NAMES):
            item = name.rsplit("::", 1)[1]
            with self.subTest(name):
                self.assertRegex(source, rf"pub (?:fn|struct) {re.escape(item)}\b")
        # It can never hand out a handle to an isolate that does not exist.
        self.assertIn("pub struct IsolateHandle(Never);", source)
        self.assertIn("enum Never {}", source)
        self.assertNotIn("unsafe", source)
        self.assertNotIn("extern", source)

    @unittest.skipUnless(shutil.which("rustc"), "no Rust compiler on this machine")
    def test_compiles_and_serves_the_code_that_stays(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            user = Path(directory) / "user.rs"
            # What v8_init.rs and the service do with the crate.
            user.write_text(
                "pub struct Cell { pub handle: v8::IsolateHandle }\n"
                "pub fn stop(cell: &Cell) -> bool { cell.handle.terminate_execution() }\n"
                "pub fn init() -> Result<v8::SharedRef<v8::Platform>, String> {\n"
                "    v8::icu::set_common_data_77(&[]).map_err(|code| format!(\"{code}\"))?;\n"
                "    v8::V8::set_flags_from_string(\"--jitless\");\n"
                "    let platform = v8::new_default_platform(0, false).make_shared();\n"
                "    v8::V8::initialize_platform(platform.clone());\n"
                "    v8::V8::initialize();\n"
                "    Ok(platform)\n"
                "}\n"
                "fn assert_shared<T: Send + Sync>() {}\n"
                "pub fn shared() { assert_shared::<v8::SharedRef<v8::Platform>>(); assert_shared::<Cell>(); }\n",
                encoding="utf-8",
            )
            for arguments in (
                ["--crate-name", "v8", "--crate-type", "rlib", str(STUB)],
                ["--crate-type", "rlib", "--extern", "v8=libv8.rlib", str(user)],
            ):
                result = subprocess.run(
                    ["rustc", "--edition", "2021", "-D", "warnings", "--out-dir", directory, *arguments],
                    cwd=directory, capture_output=True, text=True, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)


class Releases(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.checkout = self.root / "codex"
        self.checkout.mkdir()
        self.git("init", "-q")

    def git(self, *arguments: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "commit.gpgSign=false", "-c", "core.autocrlf=false", *arguments],
            cwd=self.checkout, check=True, capture_output=True, text=True,
        ).stdout.strip()

    def release(self, files: dict[str, str]) -> str:
        defaults = {
            "code-mode/src/runtime/mod.rs": RUNTIME,
            "code-mode/src/runtime/callbacks.rs": "fn call(scope: &mut v8::PinScope) {}\n",
            "code-mode/src/runtime/globals.rs": "fn install(scope: &mut v8::PinScope) {}\n",
            "code-mode/src/runtime/value.rs": "fn json_to_v8(scope: &mut v8::PinScope) {}\n",
            "code-mode/src/service.rs": SERVICE,
            "code-mode/src/service_tests.rs": "fn drive() { let _ = v8::Isolate::new(todo!()); }\n",
            "v8-poc/src/lib.rs": "pub fn poc() { v8::V8::get_version(); }\n",
            "core/src/lib.rs": "pub fn core() {}\n",
        }
        for relative, text in (defaults | files).items():
            path = self.checkout / "codex-rs" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode())
        self.git("add", "-A")
        self.git("commit", "-qm", "release")
        return self.git("rev-parse", "HEAD")

    def run_tool(self, command: str, commit: str, *extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), command, "--repository", str(self.checkout),
             "--commit", commit, *extra],
            capture_output=True, text=True, check=False,
        )

    def real_crate(self) -> Path:
        crate = self.root / "registry" / "v8-146.4.0"
        (crate / "src").mkdir(parents=True)
        # A manifest as Cargo normalises it for the registry.
        (crate / "Cargo.toml").write_text(
            '[package]\nedition = "2024"\nname = "v8"\nversion = "146.4.0"\nbuild = "build.rs"\n'
            'links = "rusty_v8"\nautoexamples = false\n\n'
            '[lib]\nname = "v8"\npath = "src/lib.rs"\n\n'
            '[[example]]\nname = "hello_world"\npath = "examples/hello_world.rs"\n\n'
            '[features]\ndefault = ["use_custom_libcxx"]\nuse_custom_libcxx = []\nv8_enable_sandbox = []\n\n'
            '[dependencies.bitflags]\nversion = "2.5"\n\n'
            '[dependencies.temporal_capi]\nversion = "0.1"\nfeatures = ["compiled_data"]\noptional = true\n\n'
            '[dev-dependencies.trybuild]\nversion = "1"\n\n'
            '[build-dependencies.bindgen]\nversion = "0.72"\nfeatures = ["logging", "prettyplease"]\n'
            'default-features = false\n\n'
            '[target."cfg(unix)".build-dependencies.which]\nversion = "6"\n',
            encoding="utf-8",
        )
        (crate / "build.rs").write_text("fn main() { download_the_engine(); }\n", encoding="utf-8")
        (crate / "src" / "binding.cc").write_text("// C++\n", encoding="utf-8")
        return crate

    def test_check_reads_the_commit_and_changes_nothing(self) -> None:
        commit = self.release({})
        result = self.run_tool("check", commit)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("runtime submodules that go: callbacks, globals, value", result.stdout)
        self.assertEqual(self.git("status", "--porcelain"), "")
        # The answer is about the commit, whatever the working copy holds.
        (self.checkout / "codex-rs/code-mode/src/runtime/mod.rs").write_text("// edited\n")
        self.assertEqual(self.run_tool("check", commit).returncode, 0)

    def test_apply_stubs_the_runtime_and_replaces_the_crate(self) -> None:
        commit = self.release({})
        real = self.real_crate()
        crate = self.root / "patches" / "v8"
        result = self.run_tool("apply", commit, "--v8-manifest", str(real / "Cargo.toml"),
                               "--stand-in", str(crate))
        self.assertEqual(result.returncode, 0, result.stderr)
        # The registry's copy of the real crate is only read.
        self.assertTrue((real / "build.rs").is_file() and (real / "src/binding.cc").is_file())
        self.assertIn("replaced V8 146.4.0 by the stand-in", result.stdout)
        runtime = (self.checkout / "codex-rs/code-mode/src/runtime/mod.rs").read_text(encoding="utf-8")
        self.assertEqual(runtime, tool.rewrite_runtime(RUNTIME)[0])
        # Only that one file changed in the release's sources.
        self.assertEqual(self.git("status", "--porcelain"),
                         "M codex-rs/code-mode/src/runtime/mod.rs")
        # The crate keeps its name, version and feature names, and nothing else.
        self.assertEqual(sorted(path.relative_to(crate).as_posix() for path in crate.rglob("*")),
                         ["Cargo.toml", "src", "src/lib.rs"])
        manifest = tomllib.loads((crate / "Cargo.toml").read_text(encoding="utf-8"))
        package = manifest["package"]
        self.assertEqual((package["name"], package["version"], package["edition"]),
                         ("v8", "146.4.0", "2024"))
        # No build script runs and no other target of the real crate remains.
        self.assertIs(package["build"], False)
        self.assertNotIn("links", package)
        self.assertNotIn("example", manifest)
        self.assertEqual(manifest["lib"], {"path": "src/lib.rs"})
        # What the lock records about the crate stays true: its features and
        # what it asks of its dependencies, so nothing else resolves differently.
        self.assertEqual(manifest["features"],
                         {"default": ["use_custom_libcxx"], "use_custom_libcxx": [], "v8_enable_sandbox": []})
        self.assertEqual(manifest["dependencies"], {
            "bitflags": {"version": "2.5"},
            "temporal_capi": {"version": "0.1", "features": ["compiled_data"], "optional": True},
        })
        self.assertEqual(manifest["build-dependencies"], {
            "bindgen": {"version": "0.72", "features": ["logging", "prettyplease"], "default-features": False},
        })
        self.assertEqual(manifest["target"], {"cfg(unix)": {"build-dependencies": {"which": {"version": "6"}}}})
        self.assertNotIn("dev-dependencies", manifest)
        self.assertEqual((crate / "src/lib.rs").read_bytes(), STUB.read_bytes())

    def test_refuses_what_the_rule_was_not_written_for(self) -> None:
        cases = {
            "V8 used by another crate of the CLI": (
                {"core/src/lib.rs": "pub fn core() { v8::V8::get_version(); }\n"},
                "the stand-in does not provide v8::V8::get_version"),
            "a V8 name the stand-in lacks": (
                {"code-mode/src/service.rs": SERVICE + "fn f(_: v8::OwnedIsolate) {}\n"},
                "the stand-in does not provide v8::OwnedIsolate"),
            "a submodule that is not V8 code": (
                {"code-mode/src/runtime/value.rs": "pub struct StoredValue;\n"},
                "runtime/value is not V8 code, so it cannot simply be dropped"),
            "no runtime module": (
                {"code-mode/src/runtime/mod.rs": RUNTIME.replace("spawn_runtime", "start_runtime")},
                "declares spawn_runtime 0 times"),
        }
        for label, (files, message) in cases.items():
            with self.subTest(label):
                commit = self.release(files)
                for command, extra in (("check", ()), ("apply", (
                        "--v8-manifest", str(self.root / "none"), "--stand-in", str(self.root / "out")))):
                    result = self.run_tool(command, commit, *extra)
                    self.assertEqual(result.returncode, 1, label)
                    self.assertIn(message, result.stderr)
                self.assertEqual(self.git("status", "--porcelain"), "")

    def test_apply_only_edits_the_release_it_checked(self) -> None:
        first = self.release({})
        self.release({"core/src/lib.rs": "pub fn core2() {}\n"})
        real = self.real_crate()
        crate = self.root / "patches" / "v8"
        apply = ("--v8-manifest", str(real / "Cargo.toml"), "--stand-in", str(crate))
        other = self.run_tool("apply", first, *apply)
        self.assertEqual(other.returncode, 1)
        self.assertIn("the checkout is at", other.stderr)
        self.assertFalse(crate.exists())

        head = self.git("rev-parse", "HEAD")
        runtime = self.checkout / "codex-rs/code-mode/src/runtime/mod.rs"
        runtime.write_bytes(runtime.read_bytes() + b"// touched\n")
        edited = self.run_tool("apply", head, *apply)
        self.assertEqual(edited.returncode, 1)
        self.assertIn("runtime/mod.rs is not as released", edited.stderr)
        self.assertFalse(crate.exists())
        # A stand-in is never written over something that is already there.
        self.git("checkout", "-q", "--", ".")
        crate.mkdir(parents=True)
        occupied = self.run_tool("apply", head, *apply)
        self.assertEqual(occupied.returncode, 1)
        self.assertIn("exists already", occupied.stderr)


if __name__ == "__main__":
    unittest.main()
