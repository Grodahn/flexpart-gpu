//! Keeps two WARP devices of this process from working at the same time (#307).
//!
//! `d3d10warp.dll` ends the process with `STATUS_ACCESS_VIOLATION` when they do.
//! A hardware run is affected too: `software_advection` and
//! `horizontal_dispersion` always ask for the software adapter.
//!
//! Tests on a hardware adapter are not serialized: they do not need it, and the
//! NVIDIA driver crash of #347 was only seen where contexts were created one
//! after another. See `docs/integration-crash-307.md`.

use std::sync::{Mutex, MutexGuard, PoisonError};

use flexpart_gpu::gpu::GpuAdapterOptions;

static SOFTWARE_DEVICE: Mutex<()> = Mutex::new(());

/// For a test that always requests the software adapter.
///
/// Take the guard before creating the context, so that it is dropped last.
pub fn lock_software_device() -> MutexGuard<'static, ()> {
    // A failed test poisons the lock; the other tests must still run and report.
    SOFTWARE_DEVICE
        .lock()
        .unwrap_or_else(PoisonError::into_inner)
}

/// For a test whose adapter follows the environment: locks only when the
/// environment requests the software adapter.
pub fn lock_requested_software_device() -> Option<MutexGuard<'static, ()>> {
    GpuAdapterOptions::from_env()
        .force_software_fallback
        .then(lock_software_device)
}
