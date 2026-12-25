//! Memory that the adoption of a prepared U/V/W bracket needs, on two grid sizes (#541).
//!
//! Required adapter. The allocator below counts the host bytes of this test only, so the target
//! holds no other test. The device buffers come from the counters of wgpu.
#[allow(dead_code)]
#[path = "support/interior_w.rs"]
mod fixture;
#[path = "support/gpu_context.rs"]
mod gpu_context;

use flexpart_gpu::{
    gpu::{meteorology::CanonicalGpuField, shared_height::*, shared_height_w::*, GpuContext},
    meteorology::{vertical::*, *},
};
use std::{
    alloc::{GlobalAlloc, Layout, System},
    cell::Cell,
    sync::Arc,
};

/// Forwards to the system allocator and counts the live bytes of each thread.
struct Counting;

thread_local! {
    static LIVE: Cell<isize> = const { Cell::new(0) };
    static PEAK: Cell<isize> = const { Cell::new(0) };
}

fn count(bytes: isize) {
    // A thread that ends can still release memory after its counters are gone.
    let _ = LIVE.try_with(|live| {
        live.set(live.get() + bytes);
        let _ = PEAK.try_with(|peak| peak.set(peak.get().max(live.get())));
    });
}

// SAFETY: every request goes unchanged to the system allocator.
unsafe impl GlobalAlloc for Counting {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        count(layout.size() as isize);
        System.alloc(layout)
    }
    unsafe fn dealloc(&self, pointer: *mut u8, layout: Layout) {
        count(-(layout.size() as isize));
        System.dealloc(pointer, layout);
    }
}

#[global_allocator]
static ALLOCATOR: Counting = Counting;

/// The analysis of the #186 fixture on `nx` x `ny` columns with `levels` model levels.
fn analysis(memory: usize, [nx, ny, levels]: [usize; 3]) -> Snapshot {
    let mut snapshot = fixture::snapshot(memory);
    let source = snapshot.horizontal_grid.clone();
    snapshot.horizontal_grid.nx = nx;
    snapshot.horizontal_grid.ny = ny;
    let vertical = &mut snapshot.vertical_coordinate;
    let coarse_levels = vertical.level_values.len();
    let refine = |coarse: &[f32]| -> Vec<f32> {
        (0..=levels)
            .map(|k| {
                let position = (coarse_levels * k) as f32 / levels as f32;
                let index = (position as usize).min(coarse_levels - 1);
                let fraction = position - index as f32;
                coarse[index] * (1.0 - fraction) + coarse[index + 1] * fraction
            })
            .collect()
    };
    let a = refine(vertical.hybrid_a_interface_pa.as_ref().unwrap());
    let b = refine(vertical.hybrid_b_interface.as_ref().unwrap());
    let interfaces: Vec<f32> = a.iter().zip(&b).map(|(a, b)| a + b * 100_000.0).collect();
    vertical.level_values = interfaces.windows(2).map(|p| 0.5 * (p[0] + p[1])).collect();
    vertical.interface_values = Some(interfaces);
    vertical.hybrid_a_interface_pa = Some(a);
    vertical.hybrid_b_interface = Some(b);
    for field in &mut snapshot.fields {
        let planes = if field.shape.len() == 3 { levels } else { 1 };
        let coarse = std::mem::take(&mut field.values);
        for k in 0..planes {
            let plane = k * coarse_levels / levels.max(planes);
            for y in 0..ny {
                for x in 0..nx {
                    let column = (y % source.ny) * source.nx + x % source.nx;
                    field
                        .values
                        .push(coarse[plane * source.nx * source.ny + column]);
                }
            }
        }
        field.shape = [nx, ny, levels][..field.shape.len()].to_vec();
    }
    snapshot
}

fn geometry(snapshot: &Snapshot) -> VerticalTransformResult {
    let grid = &snapshot.horizontal_grid;
    let interfaces = snapshot.vertical_coordinate.level_values.len() + 1;
    let motion = NativeVerticalMotion {
        values: vec![0.0; grid.nx * grid.ny * interfaces],
        ..fixture::native(1)
    };
    reconstruct_vertical_geometry_with_motion(snapshot, &motion).unwrap()
}

#[derive(Debug, PartialEq)]
struct AdoptionCost {
    retained_host_bytes: isize,
    peak_host_bytes: isize,
    device_buffers: isize,
}

fn adoption_cost(ctx: &GpuContext, size: [usize; 3]) -> AdoptionCost {
    let snapshots = [1, 2].map(|memory| {
        IdentifiedSnapshot::new(analysis(memory, size)).expect("identity of the analysis")
    });
    let geometries = snapshots.each_ref().map(|snapshot| geometry(snapshot));
    let views = geometries.each_ref().map(|g| g.runtime_view().unwrap());
    let uv_preparer = pollster::block_on(SharedHeightPreparer::new(ctx)).unwrap();
    let w_preparer = pollster::block_on(SharedHeightWPreparer::new(ctx)).unwrap();
    let sources = [0, 1].map(|i| SharedHeightSource::upload(ctx, &snapshots[i], views[i]).unwrap());
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let mode = SharedHeightInitialization::RegionalMother;
    let target = uv_preparer
        .initialize(ctx, &sources[0], mode, &mut encoder)
        .unwrap();
    let uv = sources.each_ref().map(|source| {
        let prepared = uv_preparer.prepare(ctx, source, &target, &mut encoder);
        Arc::new(prepared.unwrap())
    });
    let w = [0, 1].map(|i| {
        let source =
            SharedHeightWSource::upload(ctx, &snapshots[i], views[i], Arc::clone(&uv[i])).unwrap();
        Arc::new(w_preparer.prepare(ctx, &source, &mut encoder).unwrap())
    });
    ctx.queue.submit(Some(encoder.finish()));
    ctx.device.poll(wgpu::Maintain::Wait);

    let buffers = || ctx.device.get_internal_counters().hal.buffers.read();
    let buffers_before = buffers();
    let live_before = LIVE.get();
    PEAK.set(live_before);
    let fields =
        CanonicalGpuField::from_shared_height_vector(ctx, &snapshots.each_ref(), &views, &uv, &w)
            .expect("adoption");
    let cost = AdoptionCost {
        retained_host_bytes: LIVE.get() - live_before,
        peak_host_bytes: PEAK.get() - live_before,
        device_buffers: buffers() - buffers_before,
    };
    drop(fields);
    cost
}

#[test]
fn test_adoption_memory_does_not_depend_on_columns_or_levels() {
    let ctx = gpu_context::open().expect("#541 requires a WGSL adapter");
    // Equal digit counts, because the geometry identity names the dimensions as text.
    let small = adoption_cost(&ctx, [10, 10, 12]);
    let large = adoption_cost(&ctx, [24, 18, 48]);
    println!("adoption of a bracket: {small:?} and {large:?}");
    assert!(
        small.retained_host_bytes > 0,
        "the allocator counts nothing"
    );
    assert_eq!(small, large);
    assert_eq!(large.device_buffers, 0, "adoption creates device buffers");
}
