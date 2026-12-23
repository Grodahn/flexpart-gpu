//! Opens every GPU context of a test target, so that one NVIDIA device stays alive (#307).
//!
//! The NVIDIA Vulkan driver starts a low-priority thread for a device that is
//! created while no other one is alive. If the thread first runs after its device
//! is gone, it reads released memory and ends the process. The first NVIDIA device
//! of the process is therefore never released, as in the library tests (#347).
//! See `docs/nvidia-context-lifecycle.md`.
//!
//! Each caller still gets its own context, and no extra device is created. Tests
//! that force the software adapter do not need this module.
#![allow(dead_code)] // No target needs both functions.

use std::future::Future;
use std::sync::{Mutex, OnceLock, PoisonError};

use flexpart_gpu::gpu::{GpuContext, GpuError};

/// Set by the first context of the process; `None` if its adapter is not affected.
///
/// One answer is enough: the environment selects the same adapter for every caller.
static KEPT_DEVICE: OnceLock<Option<wgpu::Device>> = OnceLock::new();

/// Opens the context that the environment selects.
pub fn open() -> Result<GpuContext, GpuError> {
    open_owner(GpuContext::new(), |context| context)
}

/// Runs `create` for a value that opens its own context, such as a time-loop driver.
pub fn open_owner<T, E>(
    create: impl Future<Output = Result<T, E>>,
    context_of: impl FnOnce(&T) -> &GpuContext,
) -> Result<T, E> {
    static FIRST_CREATION: Mutex<()> = Mutex::new(());

    // Only the first creation is exclusive: a parallel test could otherwise open
    // and release a device before one is kept.
    let first = KEPT_DEVICE.get().is_none().then(|| {
        FIRST_CREATION
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
    });
    let owner = pollster::block_on(create)?;
    KEPT_DEVICE.get_or_init(|| {
        let context = context_of(&owner);
        is_affected(context.adapter_info()).then(|| context.device.clone())
    });
    drop(first);
    Ok(owner)
}

fn is_affected(adapter: &wgpu::AdapterInfo) -> bool {
    const NVIDIA_PCI_VENDOR: u32 = 0x10DE;
    cfg!(windows) && adapter.vendor == NVIDIA_PCI_VENDOR && adapter.backend == wgpu::Backend::Vulkan
}
