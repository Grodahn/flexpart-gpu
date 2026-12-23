//! Stalls the native queue of a `wgpu` device, so that a device wait times out
//! without any host load.
//!
//! Use it in a child process that ends without cleanup. Releasing the queue would
//! run work whose resources `wgpu` has already freed.

/// Make every later submission on `device` wait for a signal that never comes.
pub fn stall(device: &wgpu::Device, backend: wgpu::Backend) {
    match backend {
        wgpu::Backend::Vulkan => stall_vulkan_queue(device),
        #[cfg(windows)]
        wgpu::Backend::Dx12 => stall_dx12_queue(device),
        other => panic!("no queue stall for backend {other:?}"),
    }
}

/// Make every later submission on the Vulkan queue wait for a timeline semaphore
/// that is never signalled.
fn stall_vulkan_queue(device: &wgpu::Device) {
    use ash::vk;

    // SAFETY: the raw handles stay valid inside the callback, this thread is the
    // only queue user, and the semaphore lives until the process ends.
    unsafe {
        device.as_hal::<wgpu::hal::api::Vulkan, _, _>(|hal_device| {
            let hal_device = hal_device.expect("Vulkan device");
            let raw_device = hal_device.raw_device();
            let mut timeline = vk::SemaphoreTypeCreateInfo::default()
                .semaphore_type(vk::SemaphoreType::TIMELINE)
                .initial_value(0);
            let semaphore = raw_device
                .create_semaphore(
                    &vk::SemaphoreCreateInfo::default().push_next(&mut timeline),
                    None,
                )
                .expect("timeline semaphore");
            let semaphores = [semaphore];
            let wait_values = [1_u64];
            let stages = [vk::PipelineStageFlags::ALL_COMMANDS];
            let mut values =
                vk::TimelineSemaphoreSubmitInfo::default().wait_semaphore_values(&wait_values);
            let submit = vk::SubmitInfo::default()
                .wait_semaphores(&semaphores)
                .wait_dst_stage_mask(&stages)
                .push_next(&mut values);
            raw_device
                .queue_submit(hal_device.raw_queue(), &[submit], vk::Fence::null())
                .expect("stalling submission");
        });
    }
}

/// Make every later submission on the D3D12 queue wait for a fence that is never
/// signalled.
#[cfg(windows)]
fn stall_dx12_queue(device: &wgpu::Device) {
    use windows::Win32::Graphics::Direct3D12::{ID3D12Fence, D3D12_FENCE_FLAG_NONE};

    // SAFETY: the raw handles stay valid inside the callback, and the fence is
    // leaked so that it outlives the queue wait.
    unsafe {
        device.as_hal::<wgpu::hal::api::Dx12, _, _>(|hal_device| {
            let hal_device = hal_device.expect("DX12 device");
            let fence: ID3D12Fence = hal_device
                .raw_device()
                .CreateFence(0, D3D12_FENCE_FLAG_NONE)
                .expect("fence");
            hal_device
                .raw_queue()
                .Wait(&fence, 1)
                .expect("stalling queue wait");
            std::mem::forget(fence);
        });
    }
}
