//! One caller at a time in ecCodes on Windows (#602).
//!
//! The supported Windows package has no ecCodes thread backend, so the library does not protect
//! its global context and definition tables. Every decoder of this crate therefore holds
//! [`serialize`] from its first to its last ecCodes call. The Linux packages of the CI have
//! their own locks and stay unchanged.
//!
//! The lock covers one process and only the decoders of this crate. Code that calls the crate
//! `eccodes` directly, as some tests do, must not run beside a decoder on Windows.

#[cfg(windows)]
use std::sync::{Mutex, MutexGuard, PoisonError};

#[cfg(windows)]
static ECCODES: Mutex<()> = Mutex::new(());

/// Exclusive use of ecCodes. Declare it before every message or file handle, so that the
/// handles are released first. It is not reentrant.
#[must_use]
pub(crate) struct EccodesAccess {
    #[cfg(windows)]
    _lock: MutexGuard<'static, ()>,
}

/// Wait until no other decoder of this process uses ecCodes.
pub(crate) fn serialize() -> EccodesAccess {
    EccodesAccess {
        // A panic elsewhere leaves no Rust state behind the lock, and its handles are released.
        #[cfg(windows)]
        _lock: ECCODES.lock().unwrap_or_else(PoisonError::into_inner),
    }
}
