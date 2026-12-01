"""Single sources that ask macOS a question 10.6 cannot answer take their fallback."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "scripts" / "exclude-x86-from-macos-files.py"
STAGE = ROOT / "scripts" / "stage-latest-cross.sh"
NARROWED = 'all(target_os = "macos", not(target_arch = "x86"))'

# The shape of codex-rs/tui/src/system_motion.rs.
MOTION = """#[cfg(target_os = "macos")]
async fn detect() -> Option<MotionMode> {
    let workspace = objc2_app_kit::NSWorkspace::sharedWorkspace();
    Some(if workspace.accessibilityDisplayShouldReduceMotion() { Reduced } else { Animated })
}

#[cfg(target_os = "linux")]
async fn detect() -> Option<MotionMode> {
    None
}

#[cfg(not(any(target_os = "macos", target_os = "linux", windows)))]
async fn detect() -> Option<MotionMode> {
    None
}
"""
# The shape of clock_format.rs: the fallback's condition spans several lines.
CLOCK = """#[cfg(target_os = "macos")]
fn detect() -> Option<ClockFormat> {
    native()
}

#[cfg(any(target_os = "macos", windows, test))]
fn parse_native_pattern() {}

#[cfg(not(any(
    target_os = "linux",
    target_os = "macos",
    windows
)))]
fn detect() -> Option<ClockFormat> {
    None
}
"""
# Like clipboard_paste/macos.rs: macOS code with nothing to fall back to.
PASTE = """pub(super) fn clipboard_image() -> Option<DynamicImage> {
    objc2::rc::autoreleasepool(|_| None)
}
"""
OTHER = """#[cfg(target_os = "macos")]
mod macos;
"""


class ExcludeX86FromMacosFiles(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.crate = Path(directory.name) / "tui"
        self.write("Cargo.toml", '[package]\nname = "codex-tui"\n\n'
                   "[target.'cfg(target_os = \"macos\")'.dependencies]\nobjc2 = \"0.6.3\"\n")
        self.write("src/system_motion.rs", MOTION)
        self.write("src/clock_format.rs", CLOCK)
        self.write("src/clipboard_paste/macos.rs", PASTE)
        self.write("src/clipboard_paste.rs", OTHER)

    def write(self, name: str, text: str) -> None:
        path = self.crate / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def read(self, name: str) -> str:
        return (self.crate / name).read_bytes().decode("utf-8")

    def snapshot(self) -> dict[str, bytes]:
        return {path.relative_to(self.crate).as_posix(): path.read_bytes()
                for path in self.crate.rglob("*") if path.is_file()}

    def run_tool(self, *files: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, str(TOOL), str(self.crate), *files],
                              capture_output=True, text=True, check=False)

    def test_narrows_the_named_files_and_nothing_else(self) -> None:
        before = self.snapshot()
        result = self.run_tool("src/system_motion.rs", "src/clock_format.rs")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("narrowed 5 macOS predicates in 2 files of tui", result.stdout)
        motion = self.read("src/system_motion.rs")
        # The question is compiled for every Mac but the 32-bit one ...
        self.assertIn(f"#[cfg({NARROWED})]\nasync fn detect()", motion)
        # ... which now takes the file's own fallback.
        self.assertIn(f'#[cfg(not(any({NARROWED}, target_os = "linux", windows)))]', motion)
        self.assertEqual(motion.replace(NARROWED, 'target_os = "macos"'), MOTION)
        clock = self.read("src/clock_format.rs")
        self.assertEqual(clock.count(NARROWED), 3)
        self.assertEqual(clock.replace(NARROWED, 'target_os = "macos"'), CLOCK)
        # The manifest and every other source keep their macOS code.
        after = self.snapshot()
        for name in ("Cargo.toml", "src/clipboard_paste.rs", "src/clipboard_paste/macos.rs"):
            self.assertEqual(after[name], before[name], name)

    def test_refuses_and_writes_nothing(self) -> None:
        cases = {
            "no #[cfg(not(any(...)))] fallback names macOS": ("src/system_motion.rs", "src/clipboard_paste.rs"),
            "no such source file": ("src/system_motion.rs", "src/missing.rs"),
            "name a Rust source below the crate's src/": ("src/system_motion.rs", "Cargo.toml"),
            "name a Rust source below": ("../tui/src/system_motion.rs",),
            "a file is named twice": ("src/system_motion.rs", "src/system_motion.rs"),
        }
        for message, files in cases.items():
            with self.subTest(message=message):
                before = self.snapshot()
                result = self.run_tool(*files)
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn(message, result.stderr)
                self.assertEqual(self.snapshot(), before)

    def test_a_file_is_not_narrowed_twice(self) -> None:
        self.assertEqual(self.run_tool("src/system_motion.rs").returncode, 0)
        before = self.snapshot()
        again = self.run_tool("src/system_motion.rs")
        self.assertEqual(again.returncode, 1)
        self.assertIn("already distinguishes architectures", again.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_a_fallback_without_native_code_is_refused(self) -> None:
        self.write("src/only_fallback.rs",
                   '#[cfg(not(any(target_os = "macos", windows)))]\nfn detect() {}\n')
        result = self.run_tool("src/only_fallback.rs")
        self.assertEqual(result.returncode, 1)
        self.assertIn('no code is selected with target_os = "macos"', result.stderr)

    def test_the_stage_step_applies_it_to_the_files_it_selected(self) -> None:
        stage = STAGE.read_text(encoding="utf-8")
        self.assertIn('exclude-x86-from-macos-files.py" \\\n            "$codex_rs/tui" "${native_probe_files[@]}"', stage)
        for probe in ("system_motion.rs:accessibilityDisplayShouldReduceMotion",
                      "screen_reader.rs:isVoiceOverEnabled",
                      "clock_format.rs:NSDateFormatter"):
            self.assertIn(probe, stage)


if __name__ == "__main__":
    unittest.main()
