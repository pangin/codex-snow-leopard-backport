//! A stand-in for the `v8` crate (rusty_v8) on 32-bit Intel macOS.
//!
//! V8 has no build for this target: upstream publishes no prebuilt library
//! for it and its source build does not support it. Codex releases 0.117 to
//! 0.146 link V8 into the CLI for code mode. On Mac OS X 10.6 the code that
//! drives an isolate is removed from those releases (see
//! `scripts/stub-v8-for-code-mode.py`) and starting a runtime reports an
//! error instead; this crate only keeps the few names the remaining code
//! still spells. Nothing here executes JavaScript, and nothing here can.

use std::marker::PhantomData;

/// The handle the service keeps to interrupt a running isolate. No isolate
/// is ever created, so no value of this type exists.
pub struct IsolateHandle(Never);

impl IsolateHandle {
    /// Would ask the isolate to stop; unreachable without one.
    pub fn terminate_execution(&self) -> bool {
        match self.0 {}
    }

    /// Would withdraw a pending termination request.
    pub fn cancel_terminate_execution(&self) -> bool {
        match self.0 {}
    }

    /// Would report whether termination was requested.
    pub fn is_execution_terminating(&self) -> bool {
        match self.0 {}
    }
}

impl Clone for IsolateHandle {
    fn clone(&self) -> Self {
        match self.0 {}
    }
}

enum Never {}

/// The process-wide platform object V8 is initialised with.
pub struct Platform(());

/// A unique reference, as returned by `new_default_platform`.
pub struct UniqueRef<T>(PhantomData<T>);

impl<T> UniqueRef<T> {
    pub fn make_shared(self) -> SharedRef<T> {
        SharedRef(PhantomData)
    }
}

/// A shared reference, as kept for the lifetime of the process.
pub struct SharedRef<T>(PhantomData<T>);

impl<T> Clone for SharedRef<T> {
    fn clone(&self) -> Self {
        SharedRef(PhantomData)
    }
}

/// Initialisation that Codex performs once per process. With no engine
/// behind it there is nothing to prepare, and it cannot fail.
pub fn new_default_platform(_thread_pool_size: u32, _idle_task_support: bool) -> UniqueRef<Platform> {
    UniqueRef(PhantomData)
}

/// The static entry points of the engine.
pub struct V8;

impl V8 {
    pub fn set_flags_from_string(_flags: &str) {}

    pub fn initialize_platform(_platform: SharedRef<Platform>) {}

    pub fn initialize() {}
}

pub mod icu {
    /// Would hand the ICU data table to V8.
    pub fn set_common_data_77(_data: &'static [u8]) -> Result<(), i32> {
        Ok(())
    }
}
