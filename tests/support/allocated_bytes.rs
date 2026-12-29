//! Bytes that a device counts for a buffer, for tests that compare live memory with a list of buffers.
//!
//! `wgpu` counts what the driver asks for, not what the program requested. The difference depends on
//! the size **and** on the use: a driver can align a uniform buffer to 256 bytes and a storage buffer
//! to 16. So no single granularity describes a device. This module creates one buffer of exactly the
//! same size and use, reads the counter and frees the buffer again. It knows no adapter and has no
//! tolerance: a byte that no listed buffer explains stays visible.
#![allow(dead_code)] // each test program needs a part of it

use std::cell::RefCell;
use std::collections::HashMap;
use wgpu::BufferUsages;

/// What decides the counted size of a buffer beside its requested size.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum BufferUse {
    /// Created by the program with these usage flags.
    Created(BufferUsages),
    /// Internal buffer of `wgpu` behind `create_buffer_init` and `write_buffer`.
    Upload,
}

pub const STORAGE: BufferUse = BufferUse::Created(BufferUsages::STORAGE);
pub const STORAGE_WRITTEN: BufferUse =
    BufferUse::Created(BufferUsages::STORAGE.union(BufferUsages::COPY_DST));
pub const STORAGE_READ: BufferUse =
    BufferUse::Created(BufferUsages::STORAGE.union(BufferUsages::COPY_SRC));
pub const STORAGE_COPIED: BufferUse = BufferUse::Created(
    BufferUsages::STORAGE
        .union(BufferUsages::COPY_SRC)
        .union(BufferUsages::COPY_DST),
);
pub const UNIFORM: BufferUse = BufferUse::Created(BufferUsages::UNIFORM);
pub const READBACK: BufferUse =
    BufferUse::Created(BufferUsages::COPY_DST.union(BufferUsages::MAP_READ));

/// Counted size of single buffers. Every pair of use and size is measured once.
pub struct AllocatedBytes<'a> {
    measure: Box<dyn Fn(BufferUse, u64) -> u64 + 'a>,
    known: RefCell<HashMap<(BufferUse, u64), u64>>,
}

impl<'a> AllocatedBytes<'a> {
    /// The rule of this device. A new size submits and waits, so read the counter that you want to
    /// check before you ask, and do not ask while another thread watches it.
    pub fn of_device(device: &'a wgpu::Device, queue: &'a wgpu::Queue) -> Self {
        Self::of_rule(move |usage, size| measure(device, queue, usage, size))
    }

    /// A given rule, to check expectations for a device that is not here.
    pub fn of_rule(rule: impl Fn(BufferUse, u64) -> u64 + 'a) -> Self {
        Self {
            measure: Box::new(rule),
            known: RefCell::default(),
        }
    }

    /// Counted bytes of one buffer of `size` requested bytes.
    pub fn of(&self, usage: BufferUse, size: u64) -> u64 {
        let mut known = self.known.borrow_mut();
        *known
            .entry((usage, size))
            .or_insert_with(|| (self.measure)(usage, size))
    }

    /// Counted bytes of separately allocated buffers.
    pub fn sum(&self, buffers: &[(BufferUse, &[u64])]) -> u64 {
        let each = |(usage, sizes): &(BufferUse, &[u64])| -> u64 {
            sizes.iter().map(|size| self.of(*usage, *size)).sum()
        };
        buffers.iter().map(each).sum()
    }
}

fn live_bytes(device: &wgpu::Device) -> isize {
    device.get_internal_counters().hal.buffer_memory.read()
}

/// Bytes that stay when all recorded and submitted work is complete.
///
/// Where a buffer becomes larger than requested, `wgpu` clears the added end with the next submission
/// and keeps the buffer until then, also when the program has dropped it (uniform buffers on DX12).
fn settled_bytes(device: &wgpu::Device, queue: &wgpu::Queue) -> isize {
    queue.submit([]);
    device
        .poll(wgpu::PollType::wait_indefinitely())
        .expect("completed probe");
    live_bytes(device)
}

fn measure(device: &wgpu::Device, queue: &wgpu::Queue, usage: BufferUse, size: u64) -> u64 {
    let counted = |usage, mapped_at_creation| {
        let before = settled_bytes(device, queue);
        let buffer = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("allocated bytes probe"),
            size,
            usage,
            mapped_at_creation,
        });
        let bytes = live_bytes(device) - before;
        drop(buffer);
        assert_eq!(
            settled_bytes(device, queue),
            before,
            "a probe leaves no memory"
        );
        u64::try_from(bytes).expect("byte count")
    };
    match usage {
        BufferUse::Created(usage) => counted(usage, false),
        // A buffer that is mapped at its creation exists together with its upload.
        BufferUse::Upload => {
            let target = BufferUsages::STORAGE | BufferUsages::COPY_DST;
            counted(target, true) - counted(target, false)
        }
    }
}
