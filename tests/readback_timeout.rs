//! A readback whose copy has not finished must fail, never return data.
//!
//! `wgpu-core` 24 ends a device wait after 60 s and reports the work as complete.
//! This test produces that case without any load: the native queue first waits for
//! a signal that never comes, so the readback copy cannot start.
//!
//! The stalled part runs in a child process that ends without cleanup. Releasing
//! the queue would run a copy whose resources `wgpu` has already freed.
//!
//! It takes about 60 s, so it is ignored by default:
//! `cargo test --test readback_timeout -- --ignored --nocapture --test-threads=1`
#![cfg(any(windows, target_os = "linux"))]

#[path = "support/gpu_context.rs"]
mod gpu_context;

use std::process::Command;
use std::time::Instant;

use flexpart_gpu::gpu::{download_buffer_bytes, GpuBufferError, GpuContext};
use wgpu::util::DeviceExt;

const CHILD_ENV: &str = "FLEXPART_TEST_READBACK_TIMEOUT_CHILD";
const SOURCE_WORDS: [u32; 4] = [0xDEAD_BEEF, 0x0123_4567, 0x89AB_CDEF, 0x5555_AAAA];
/// Read back before the stall; seeing it afterwards means reused staging memory.
const EARLIER_WORDS: [u32; 4] = [0x1111_1111, 0x2222_2222, 0x3333_3333, 0x4444_4444];
const TIMED_OUT_MARKER: &str = "readback-result: timed-out";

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

fn create_source(ctx: &GpuContext, words: &[u32]) -> wgpu::Buffer {
    ctx.device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("readback_timeout_source"),
            contents: bytemuck::cast_slice(words),
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        })
}

/// Read back from a stalled queue, print the outcome and end the process.
fn run_stalled_readback() -> ! {
    let ctx = gpu_context::open().expect("GPU context");
    println!("adapter: {:?}", ctx.adapter_info());
    let source = create_source(&ctx, &SOURCE_WORDS);
    let earlier = create_source(&ctx, &EARLIER_WORDS);
    let byte_len = std::mem::size_of_val(&SOURCE_WORDS);

    let before = pollster::block_on(download_buffer_bytes(&ctx, &earlier, byte_len))
        .expect("readback before the stall");
    assert_eq!(before, bytemuck::cast_slice::<u32, u8>(&EARLIER_WORDS));

    match ctx.adapter_info().backend {
        wgpu::Backend::Vulkan => stall_vulkan_queue(&ctx.device),
        #[cfg(windows)]
        wgpu::Backend::Dx12 => stall_dx12_queue(&ctx.device),
        other => panic!("no queue stall for backend {other:?}"),
    }

    let start = Instant::now();
    let outcome = pollster::block_on(download_buffer_bytes(&ctx, &source, byte_len));
    println!("waited: {:?}", start.elapsed());
    match outcome {
        Err(GpuBufferError::ReadbackTimedOut { .. }) => println!("{TIMED_OUT_MARKER}"),
        other => println!("readback-result: {other:?}"),
    }
    std::process::exit(0);
}

#[test]
#[ignore = "waits for the 60 s limit of wgpu; needs a Vulkan or DX12 adapter"]
fn test_readback_stalled_queue_returns_timeout_error() {
    if std::env::var_os(CHILD_ENV).is_some() {
        run_stalled_readback();
    }

    let output = Command::new(std::env::current_exe().expect("test executable"))
        .args([
            "--exact",
            "test_readback_stalled_queue_returns_timeout_error",
            "--ignored",
            "--nocapture",
        ])
        .env(CHILD_ENV, "1")
        .output()
        .expect("child process");
    let stdout = String::from_utf8_lossy(&output.stdout);
    println!("{stdout}");
    assert!(
        output.status.success() && stdout.contains(TIMED_OUT_MARKER),
        "stalled readback must report a timeout, status {:?}\n{stdout}\n{}",
        output.status,
        String::from_utf8_lossy(&output.stderr)
    );
}
