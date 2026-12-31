//! Required-adapter proof that the transport sampler repeats the scalar #171 route bit by bit.
//!
//! Real preparations own every identity and status. The tests then overwrite the prepared
//! heights and winds on the device by random values, so that the comparison covers irregular
//! columns and all rounding paths instead of one smooth synthetic profile.
#![allow(clippy::cast_possible_truncation, clippy::cast_precision_loss)]

use super::*;
use crate::gpu::{
    advection_resident::ResidentTransportStatus,
    download_buffer_typed,
    meteorology::{
        advection_production_tests::{analytic_snapshot, START_SECONDS},
        resident::{ResidentQueryBatch, ResidentQueryKernels, ResidentQueryLane},
        MeteorologyCompositionKernels,
    },
    shared_height::{SharedHeightInitialization, SharedHeightPreparer, SharedHeightSource},
    shared_height_w::{SharedHeightWPreparer, SharedHeightWSource},
};
use crate::meteorology::{
    temporal::RequestedSampleTime,
    vertical::{
        reconstruct_vertical_geometry_with_motion, NativeVerticalMotion, NativeVerticalMotionKind,
        NativeVerticalMotionProvenance, NativeVerticalMotionSign, NativeVerticalMotionUnit,
        VerticalTransformResult,
    },
    Calendar, Snapshot, VerticalStaggering,
};
use std::sync::Arc;
use wgpu::util::DeviceExt;

const NX: usize = 8;
const NY: usize = 4;
/// Pending marker of the scalar adapter; no completed lane may keep it.
const PENDING: u32 = 1;
const VALID: u32 = 2;
const NONFINITE_CORNER: u32 = 8;

/// xorshift64*, enough to spread test inputs and independent of the crate RNG under test.
struct Random(u64);
impl Random {
    fn bits(&mut self) -> u64 {
        self.0 ^= self.0 >> 12;
        self.0 ^= self.0 << 25;
        self.0 ^= self.0 >> 27;
        self.0.wrapping_mul(0x2545_f491_4f6c_dd1d)
    }
    /// Uniform in `[0, 1)` with all 24 mantissa bits.
    fn unit(&mut self) -> f32 {
        (self.bits() >> 40) as f32 / 16_777_216.0
    }
    fn below(&mut self, limit: usize) -> usize {
        (self.bits() >> 32) as usize % limit
    }
}

/// Refine the three-layer synthetic column to `native` layers without a new profile.
fn column_snapshot(seconds: i64, native: usize) -> Snapshot {
    let mut snapshot = analytic_snapshot(seconds, true);
    let vertical = &mut snapshot.vertical_coordinate;
    let refine = |coarse: &[f32]| -> Vec<f32> {
        (0..=native)
            .map(|k| {
                let position = 3.0 * k as f32 / native as f32;
                let index = (position as usize).min(2);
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
        if field.shape.len() == 3 {
            field.shape[2] = native;
            field.values = (0..native)
                .flat_map(|k| {
                    let plane = (k * 3 / native) * NX * NY;
                    field.values[plane..plane + NX * NY].to_vec()
                })
                .collect();
        }
    }
    snapshot
}

fn geometry(snapshot: &Snapshot, native: usize) -> VerticalTransformResult {
    let motion = NativeVerticalMotion {
        kind: NativeVerticalMotionKind::PressureVelocityOmega,
        unit: NativeVerticalMotionUnit::PascalPerSecond,
        sign: NativeVerticalMotionSign::PositivePressureIncreasing,
        vertical_staggering: VerticalStaggering::LevelInterface,
        values: vec![0.0; NX * NY * (native + 1)],
        provenance: NativeVerticalMotionProvenance {
            source_id: "#471 synthetic column".into(),
        },
    };
    reconstruct_vertical_geometry_with_motion(snapshot, &motion).unwrap()
}

fn overwrite(ctx: &GpuContext, target: &wgpu::Buffer, first: u32, values: &[f32]) {
    let source = ctx
        .device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("validation prepared values"),
            contents: bytemuck::cast_slice(values),
            usage: wgpu::BufferUsages::STORAGE,
        });
    let pass = QueryPass::new(
        ctx,
        "validation prepared overwrite",
        "@group(0) @binding(0) var<storage,read> source:array<u32>;
         @group(0) @binding(1) var<storage,read_write> words:array<u32>;
         @group(0) @binding(2) var<uniform> first:vec4<u32>;
         @compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id:vec3<u32>) {
             if (id.x < arrayLength(&source)) { words[first.x + id.x] = source[id.x]; }
         }",
        &[true, false],
    );
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    pass.encode(
        ctx,
        &[&source, target, &uniform(ctx, &[first, 0, 0, 0])],
        u32::try_from(values.len()).unwrap(),
        &mut encoder,
    );
    ctx.queue.submit(Some(encoder.finish()));
}

/// Prepare a real vector with `levels` target levels and hand its three fields to `check`.
fn with_vector(
    ctx: &GpuContext,
    levels: usize,
    seconds: i64,
    check: impl FnOnce(&[CanonicalGpuField<'_>; 3], &Snapshot),
) {
    let native = levels - 1;
    let snapshots = [START_SECONDS, START_SECONDS + seconds].map(|t| column_snapshot(t, native));
    let geometries = [0, 1].map(|i| geometry(&snapshots[i], native));
    let views = [0, 1].map(|i| geometries[i].runtime_view().unwrap());
    let refs = [&snapshots[0], &snapshots[1]];
    let uv_preparer = pollster::block_on(SharedHeightPreparer::new(ctx)).unwrap();
    let w_preparer = pollster::block_on(SharedHeightWPreparer::new(ctx)).unwrap();
    let sources = [0, 1].map(|i| SharedHeightSource::upload(ctx, refs[i], views[i]).unwrap());
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let target = uv_preparer
        .initialize(
            ctx,
            &sources[0],
            SharedHeightInitialization::RegionalMother,
            &mut encoder,
        )
        .unwrap();
    let uv = sources.map(|source| {
        Arc::new(
            uv_preparer
                .prepare(ctx, &source, &target, &mut encoder)
                .unwrap(),
        )
    });
    let w = [0, 1].map(|i| {
        let source =
            SharedHeightWSource::upload(ctx, refs[i], views[i], Arc::clone(&uv[i])).unwrap();
        Arc::new(w_preparer.prepare(ctx, &source, &mut encoder).unwrap())
    });
    ctx.queue.submit(Some(encoder.finish()));
    let fields = CanonicalGpuField::from_shared_height_vector(ctx, &refs, &views, &uv, &w).unwrap();
    assert_eq!(uv[0].source_identity().levels as usize, levels);
    check(&fields, &snapshots[0]);
}

fn random_heights(random: &mut Random, levels: usize) -> Vec<f32> {
    let mut height = 0.0_f32;
    (0..levels)
        .map(|level| {
            if level > 0 {
                height += 3.0 + 400.0 * random.unit() * random.unit();
            }
            height
        })
        .collect()
}

/// Winds of mixed magnitude and sign, with exact zeros that keep their sign.
fn random_winds(random: &mut Random, count: usize) -> Vec<f32> {
    (0..count)
        .map(|_| match random.below(40) {
            0 => 0.0,
            1 => -0.0,
            _ => (random.unit() - 0.5) * [0.002, 1.0, 9.0, 140.0][random.below(4)],
        })
        .collect()
}

fn lane(cell: [i32; 2], fraction: [f32; 2], height: f32, active: u32) -> ResidentQueryLane {
    let words = [
        cell[0].cast_unsigned(),
        cell[1].cast_unsigned(),
        fraction[0].to_bits(),
        fraction[1].to_bits(),
        height.to_bits(),
        active,
        0,
        0,
    ];
    bytemuck::cast(words)
}

/// Every level with its two neighbours in binary32, both ends, the last row and column, all
/// rejected kinds of query, and random positions.
fn queries(random: &mut Random, heights: &[f32], count: usize) -> Vec<ResidentQueryLane> {
    let last = [NX as i32 - 1, NY as i32 - 1];
    let mut lanes = Vec::new();
    for height in heights {
        for z in [height.next_down(), *height, height.next_up()] {
            let cell = [random.below(NX - 1) as i32, random.below(NY - 1) as i32];
            lanes.push(lane(cell, [random.unit(), random.unit()], z, 1));
        }
    }
    let top = heights[heights.len() - 1];
    for z in [-0.0, -5.0, 1.0, 0.5 * top, top + 1.0, 1.0e6] {
        lanes.push(lane([0, 0], [0.0, 0.0], z, 1));
        lanes.push(lane(last, [0.0, 0.0], z, 1));
        lanes.push(lane([last[0], 1], [0.0, random.unit()], z, 1));
        lanes.push(lane([2, last[1]], [random.unit(), 0.0], z, 1));
    }
    let middle = 0.4 * top;
    for (cell, fraction, z, active) in [
        ([1, 1], [0.5, 0.5], middle, 0),
        ([-1, 1], [0.5, 0.5], middle, 1),
        ([1, -1], [0.5, 0.5], middle, 1),
        ([1, 1], [1.0, 0.5], middle, 1),
        ([1, 1], [0.5, -0.25], middle, 1),
        ([1, 1], [f32::NAN, 0.5], middle, 1),
        ([1, 1], [0.5, f32::INFINITY], middle, 1),
        ([-1, 1], [0.5, 0.5], f32::NAN, 1),
        ([last[0], 1], [0.5, 0.5], middle, 1),
        ([1, last[1]], [0.5, 0.5], middle, 1),
        ([last[0] + 1, 1], [0.0, 0.0], middle, 1),
        ([1, i32::MAX], [0.0, 0.0], middle, 1),
    ] {
        lanes.push(lane(cell, fraction, z, active));
    }
    while lanes.len() < count {
        let cell = [random.below(NX - 1) as i32, random.below(NY - 1) as i32];
        let z = top * random.unit() * random.unit();
        lanes.push(lane(cell, [random.unit(), random.unit()], z, 1));
    }
    lanes
}

/// Status and value words of one component: `[fatal, lanes..]` and `[values..]`.
type Component = (Vec<u32>, Vec<u32>);

fn read(ctx: &GpuContext, buffer: &wgpu::Buffer) -> Vec<u32> {
    let words = usize::try_from(buffer.size() / 4).unwrap();
    pollster::block_on(download_buffer_typed(ctx, buffer, words, "test result")).unwrap()
}

fn scalar_route(
    ctx: &GpuContext,
    fields: &[CanonicalGpuField<'_>],
    snapshot: &Snapshot,
    lanes: &[ResidentQueryLane],
    active: u32,
    time: MeteorologyTimeSelection,
) -> (Vec<Component>, Vec<ResidentSampleMetadata>) {
    let kernels = MeteorologyCompositionKernels::new(ctx).unwrap();
    let resident = ResidentQueryKernels::new(ctx).unwrap();
    let capacity = u32::try_from(lanes.len()).unwrap();
    fields
        .iter()
        .map(|field| {
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            let mut batch =
                ResidentQueryBatch::new(ctx, &snapshot.horizontal_grid, capacity, active).unwrap();
            let target = batch.encode_reset(ctx, &resident, &mut encoder).unwrap();
            ctx.queue
                .write_buffer(target.lanes, 0, bytemuck::cast_slice(lanes));
            let mut plan = field.prepare_resident(ctx, &mut batch, time).unwrap();
            let sample = plan.encode(ctx, &kernels, &resident, &mut encoder).unwrap();
            let (values, status) = (sample.values.clone(), sample.status.clone());
            let metadata = sample.metadata.clone();
            ctx.queue.submit(Some(encoder.finish()));
            ((read(ctx, &status), read(ctx, &values)), metadata)
        })
        .unzip()
}

fn vector_route(
    ctx: &GpuContext,
    fields: &[CanonicalGpuField<'_>; 3],
    lanes: &[ResidentQueryLane],
    active: u32,
    time: MeteorologyTimeSelection,
    stage: u32,
) -> (Vec<Component>, Vec<ResidentSampleMetadata>) {
    let kernels = SharedWindKernels::new(ctx);
    let qualification = SharedWindQualification::new(ctx, fields).unwrap();
    vector_step(
        ctx,
        &kernels,
        fields,
        &qualification,
        lanes,
        active,
        time,
        stage,
    )
}

/// One submitted step in the order of the drivers: scan if due, sample, submit, mark.
#[allow(clippy::too_many_arguments)]
fn vector_step(
    ctx: &GpuContext,
    kernels: &SharedWindKernels,
    fields: &[CanonicalGpuField<'_>; 3],
    qualification: &SharedWindQualification,
    lanes: &[ResidentQueryLane],
    active: u32,
    time: MeteorologyTimeSelection,
    stage: u32,
) -> (Vec<Component>, Vec<ResidentSampleMetadata>) {
    let capacity = u32::try_from(lanes.len()).unwrap();
    let status = storage(
        ctx,
        ResidentTransportStatus::words(u64::from(capacity)),
        "test status",
    )
    .unwrap();
    let winds = storage(ctx, 6 * u64::from(capacity), "test winds").unwrap();
    let queries = transport_query_lanes(ctx, capacity).unwrap();
    let step = SharedWindStep::new([capacity, active], &queries, &status, &winds);
    ctx.queue
        .write_buffer(&queries, 0, bytemuck::cast_slice(lanes));
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    kernels.encode_qualification(ctx, qualification, &mut encoder);
    let metadata = kernels
        .encode_sample(ctx, fields, qualification, time, stage, &step, &mut encoder)
        .unwrap();
    ctx.queue.submit(Some(encoder.finish()));
    qualification.mark_submitted();
    let (status, winds) = (read(ctx, &status), read(ctx, &winds));
    let first = stage as usize * 3;
    let regions = |words: &[u32], size: usize| -> Vec<Vec<u32>> {
        let all: Vec<_> = words.chunks_exact(size).map(<[u32]>::to_vec).collect();
        for (index, other) in all.iter().enumerate() {
            let sampled = (first..first + 3).contains(&index);
            assert!(sampled || other.iter().all(|w| *w == 0), "foreign region");
        }
        all[first..first + 3].to_vec()
    };
    // The completion counters follow the sampling regions.
    let components = regions(&status[..6 * (lanes.len() + 1)], lanes.len() + 1)
        .into_iter()
        .zip(regions(&winds, lanes.len()))
        .collect();
    (components, metadata.to_vec())
}

fn instant(offset: i64) -> MeteorologyTimeSelection {
    MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(
        Calendar::Gregorian,
        START_SECONDS + offset,
    ))
}

fn overwrite_vector(
    ctx: &GpuContext,
    fields: &[CanonicalGpuField<'_>; 3],
    random: &mut Random,
    heights: &[f32],
) {
    let prepared = fields[0].members[0].prepared_uv.as_ref().unwrap();
    overwrite(ctx, prepared.target().heights(), 0, heights);
    for field in fields {
        for member in &field.members {
            let winds = random_winds(random, NX * NY * heights.len());
            overwrite(ctx, member.prepared_values().unwrap(), 0, &winds);
        }
    }
}

#[test]
fn test_shared_wind_sample_repeats_scalar_route_bits() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#471 requires WGSL execution");
    let mut random = Random(0x4711);
    let mut compared = 0_usize;
    let mut distinct = std::collections::BTreeSet::new();
    for (levels, interval) in [(4, 1), (13, 3_600), (138, 10_800)] {
        with_vector(&ctx, levels, interval, |fields, snapshot| {
            let heights = random_heights(&mut random, levels);
            overwrite_vector(&ctx, fields, &mut random, &heights);
            let lanes = queries(&mut random, &heights, 1_500);
            let active = u32::try_from(lanes.len()).unwrap() - 7;
            // Both endpoints pass the analysis through; the others round the blend.
            for (index, offset) in [0, interval / 3, interval / 2, interval * 7 / 9, interval]
                .into_iter()
                .enumerate()
            {
                let time = instant(offset);
                let stage = u32::try_from(index % 2).unwrap();
                let (expected, expected_metadata) =
                    scalar_route(&ctx, fields, snapshot, &lanes, active, time);
                let (actual, metadata) = vector_route(&ctx, fields, &lanes, active, time, stage);
                assert_eq!(
                    serde_json::to_value(&metadata).unwrap(),
                    serde_json::to_value(&expected_metadata).unwrap()
                );
                for component in 0..3 {
                    let (status, winds) = &actual[component];
                    let (expected_status, expected_winds) = &expected[component];
                    assert_eq!(status, expected_status, "levels={levels} offset={offset}");
                    assert_eq!(status[0], 1, "rejected lanes are fatal");
                    for (lane, reason) in status[1..].iter().enumerate() {
                        assert_ne!(*reason, PENDING);
                        if *reason == VALID {
                            assert_eq!(
                                winds[lane], expected_winds[lane],
                                "levels={levels} offset={offset} component={component} {:?}: {} vs {}",
                                lanes[lane],
                                f32::from_bits(winds[lane]),
                                f32::from_bits(expected_winds[lane])
                            );
                            compared += 1;
                            distinct.insert(winds[lane]);
                        }
                    }
                }
            }
        });
    }
    assert!(compared > 60_000, "only {compared} winds compared");
    assert!(
        distinct.len() > compared / 2,
        "the random winds were not used"
    );
    eprintln!(
        "SHARED-WIND-471: {compared} winds have equal bits on {:?}",
        crate::gpu::GpuAdapterEvidence::from_context(&ctx)
    );
}

/// A level that no query needs is no longer sampled, but its failure still rejects the step.
#[test]
fn test_shared_wind_sample_rejects_nonfinite_source_outside_the_stencil() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#471 requires WGSL execution");
    let mut random = Random(0x0471);
    let levels = 13;
    with_vector(&ctx, levels, 3_600, |fields, snapshot| {
        let heights = random_heights(&mut random, levels);
        overwrite_vector(&ctx, fields, &mut random, &heights);
        let between = |level: usize| 0.5 * (heights[level] + heights[level + 1]);
        // Lanes: needed level, other level, other column.
        let lanes = [
            lane([2, 1], [0.25, 0.5], between(5), 1),
            lane([2, 1], [0.25, 0.5], between(9), 1),
            lane([5, 2], [0.25, 0.5], between(5), 1),
        ];
        let sample = |stage| vector_route(&ctx, fields, &lanes, 3, instant(1_200), stage).0;
        for (status, _) in sample(0) {
            assert_eq!(status, [0, VALID, VALID, VALID]);
        }
        let bad = u32::try_from(5 * NX * NY + NX + 3).unwrap();
        let v = fields[1].members[1].prepared_values().unwrap();
        overwrite(&ctx, v, bad, &[f32::NAN]);
        for stage in [0, 1] {
            let components = sample(stage);
            assert_eq!(components[0].0, [1, VALID, VALID, VALID]);
            assert_eq!(components[1].0, [1, NONFINITE_CORNER, VALID, VALID]);
            assert_eq!(components[2].0, [1, VALID, VALID, VALID]);
        }
        let (scalar, _) = scalar_route(&ctx, fields, snapshot, &lanes, 3, instant(1_200));
        for (status, _) in &scalar {
            assert_eq!(status[0], 1, "the scalar route rejects the same step");
        }
        // The batch also fails without any active lane.
        let (idle, _) = vector_route(&ctx, fields, &lanes, 0, instant(1_200), 1);
        for (status, _) in idle {
            assert_eq!(status, [1, 0, 0, 0]);
        }
    });
}

/// #471 acceptance: the sampling scratch per particle does not depend on the level count.
#[test]
fn test_shared_wind_scratch_is_independent_of_level_count() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#471 requires WGSL execution");
    let capacity = 1_000_u32;
    let mut scratch = Vec::new();
    for levels in [13, 138] {
        with_vector(&ctx, levels, 3_600, |fields, _| {
            let status = storage(
                &ctx,
                ResidentTransportStatus::words(u64::from(capacity)),
                "test status",
            )
            .unwrap();
            let winds = storage(&ctx, 6 * u64::from(capacity), "test winds").unwrap();
            let queries = transport_query_lanes(&ctx, capacity).unwrap();
            let step = SharedWindStep::new([capacity, capacity], &queries, &status, &winds);
            // The same resources must carry a complete stage at this level count.
            let kernels = SharedWindKernels::new(&ctx);
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            let qualification = SharedWindQualification::new(&ctx, fields).unwrap();
            kernels.encode_qualification(&ctx, &qualification, &mut encoder);
            kernels
                .encode_sample(
                    &ctx,
                    fields,
                    &qualification,
                    instant(600),
                    0,
                    &step,
                    &mut encoder,
                )
                .unwrap();
            ctx.queue.submit(Some(encoder.finish()));
            scratch.push(queries.size());
        });
    }
    let expected = u64::from(capacity) * std::mem::size_of::<ResidentQueryLane>() as u64;
    assert_eq!(scratch, [expected, expected]);
}

const PROBE: [f32; 2] = [0.25, 0.5];

/// Fatal word of every component after one step of two valid particles.
fn fatal(
    ctx: &GpuContext,
    kernels: &SharedWindKernels,
    fields: &[CanonicalGpuField<'_>; 3],
    qualification: &SharedWindQualification,
) -> [u32; 3] {
    let lanes = [lane([2, 1], PROBE, 50.0, 1), lane([4, 2], PROBE, 90.0, 1)];
    let (components, _) = vector_step(
        ctx,
        kernels,
        fields,
        qualification,
        &lanes,
        2,
        instant(1_200),
        0,
    );
    [0, 1, 2].map(|c| {
        // The verdict is not a property of a lane: both particles stay valid.
        assert_eq!(components[c].0[1..], [VALID, VALID]);
        components[c].0[0]
    })
}

fn scans(qualification: &SharedWindQualification) -> u32 {
    qualification.scans.load(Ordering::Relaxed)
}

/// Buffer and invalid word of each resource that a complete verdict needs, in the second analysis.
fn faults<'a>(
    fields: &'a [CanonicalGpuField<'_>; 3],
) -> Vec<(&'static str, &'a wgpu::Buffer, u32)> {
    let w = fields[2].members[1].prepared_w.as_ref().unwrap();
    let uv = w.source().uv();
    let [u, v, uv_status] = uv.resident().map(PreparedBuffer::read_only);
    let [w, w_status] = w.resident().map(PreparedBuffer::read_only);
    let target_status = uv.target().resident()[1].read_only();
    let nan = f32::NAN.to_bits();
    vec![
        ("nonfinite U", u, nan),
        ("nonfinite V", v, nan),
        ("infinite W", w, f32::INFINITY.to_bits()),
        ("U/V not prepared", uv_status, 0),
        ("U/V failed", uv_status, 3),
        ("W remapped only", w_status, 1),
        ("W failed", w_status, 4),
        ("target not prepared", target_status, 0),
        ("target failed", target_status, 3),
    ]
}

/// #476: one scan for each analysis and bracket, and every step reads the verdict.
#[test]
fn test_wind_qualification_scans_once_and_rejects_every_step_of_an_invalid_bracket() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#476 requires WGSL execution");
    let kernels = SharedWindKernels::new(&ctx);
    with_vector(&ctx, 4, 3_600, |fields, _| {
        let valid = SharedWindQualification::new(&ctx, fields).unwrap();
        for _ in 0..4 {
            assert_eq!(fatal(&ctx, &kernels, fields, &valid), [0; 3]);
        }
        assert_eq!(scans(&valid), 2, "one scan for each analysis");
        assert_eq!(
            read(&ctx, &valid.qualified_columns),
            [2 * u32::try_from(NX * NY).unwrap()]
        );

        for (name, buffer, word) in faults(fields) {
            // Column 27, and there the third level: the particles sample neither.
            let index = if name.contains("target") {
                0
            } else if name.contains("finite") {
                u32::try_from(2 * NX * NY + 27).unwrap()
            } else {
                27
            };
            let healthy = read(&ctx, buffer)[index as usize];
            overwrite(&ctx, buffer, index, &[f32::from_bits(word)]);
            let invalid = SharedWindQualification::new(&ctx, fields).unwrap();
            assert_eq!(fatal(&ctx, &kernels, fields, &invalid), [1; 3], "{name}");
            // Only the verdict can reject from here on, because the source is healthy again.
            overwrite(&ctx, buffer, index, &[f32::from_bits(healthy)]);
            for _ in 0..3 {
                assert_eq!(fatal(&ctx, &kernels, fields, &invalid), [1; 3], "{name}");
            }
            assert_eq!(scans(&invalid), 2, "{name}: no later step scans again");
            // The next bracket over the same buffers takes over no failure.
            let next = SharedWindQualification::new(&ctx, fields).unwrap();
            assert_eq!(fatal(&ctx, &kernels, fields, &next), [0; 3], "{name}");
            // Nor does it change the verdict of the earlier one.
            assert_eq!(fatal(&ctx, &kernels, fields, &invalid), [1; 3], "{name}");
        }
        assert_eq!(fatal(&ctx, &kernels, fields, &valid), [0; 3]);

        // Each step reads the verdict on the device, not a host copy of it.
        overwrite(&ctx, &valid.qualified_columns, 0, &[f32::from_bits(63)]);
        assert_eq!(fatal(&ctx, &kernels, fields, &valid), [1; 3]);
        assert_eq!(scans(&valid), 2);
    });
}

/// #476: a verdict that was never written or is incomplete rejects, also if the host claims a scan.
#[test]
fn test_wind_qualification_without_complete_verdict_is_rejected() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#476 requires WGSL execution");
    let kernels = SharedWindKernels::new(&ctx);
    with_vector(&ctx, 4, 3_600, |fields, _| {
        let unwritten = SharedWindQualification::new(&ctx, fields).unwrap();
        unwritten.mark_submitted();
        for _ in 0..2 {
            assert_eq!(fatal(&ctx, &kernels, fields, &unwritten), [1; 3]);
        }
        assert_eq!(scans(&unwritten), 0);

        for analysis in [0, 1] {
            let partial = SharedWindQualification::new(&ctx, fields).unwrap();
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            partial.encode_analysis_scan(
                &ctx,
                &kernels.qualification,
                &partial.sources[analysis],
                &mut encoder,
            );
            ctx.queue.submit(Some(encoder.finish()));
            partial.mark_submitted();
            assert_eq!(fatal(&ctx, &kernels, fields, &partial), [1; 3]);
        }

        // An encoder that is dropped after an error has scanned nothing; the next step does.
        let dropped = SharedWindQualification::new(&ctx, fields).unwrap();
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        kernels.encode_qualification(&ctx, &dropped, &mut encoder);
        drop(encoder);
        assert_eq!(fatal(&ctx, &kernels, fields, &dropped), [0; 3]);
        assert_eq!(scans(&dropped), 4);

        // The verdict of one vector cannot be used with another one.
        with_vector(&ctx, 4, 3_600, |other, _| {
            let status = storage(&ctx, ResidentTransportStatus::words(2), "test status").unwrap();
            let winds = storage(&ctx, 6 * 2, "test winds").unwrap();
            let queries = transport_query_lanes(&ctx, 2).unwrap();
            let step = SharedWindStep::new([2, 2], &queries, &status, &winds);
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            assert!(kernels
                .encode_sample(
                    &ctx,
                    other,
                    &dropped,
                    instant(1_200),
                    0,
                    &step,
                    &mut encoder
                )
                .is_err());
        });
    });
}

/// Any public accessor of a prepared resource.
type Lend = fn(&PreparedSharedHeightW) -> wgpu::Buffer;

/// #476 stop rule: a prepared buffer that other code can write has no lasting verdict.
#[test]
fn test_wind_qualification_scans_every_step_once_a_raw_buffer_was_lent() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#476 requires WGSL execution");
    let kernels = SharedWindKernels::new(&ctx);
    let lends: [(&str, Lend, u32); 7] = [
        ("U", |w| w.source().uv().u().clone(), f32::NAN.to_bits()),
        ("V", |w| w.source().uv().v().clone(), f32::NAN.to_bits()),
        ("U/V status", |w| w.source().uv().status().clone(), 3),
        ("W", |w| w.w().clone(), f32::NAN.to_bits()),
        ("W status", |w| w.status().clone(), 3),
        (
            "target status",
            |w| w.source().uv().target().status().clone(),
            3,
        ),
        (
            "target heights",
            |w| w.source().uv().target().heights().clone(),
            0,
        ),
    ];
    for (name, lend, word) in lends {
        with_vector(&ctx, 4, 3_600, |fields, _| {
            let qualification = SharedWindQualification::new(&ctx, fields).unwrap();
            for _ in 0..2 {
                assert_eq!(fatal(&ctx, &kernels, fields, &qualification), [0; 3]);
            }
            assert_eq!(scans(&qualification), 2);
            let w = fields[2].members[0].prepared_w.as_ref().unwrap();
            // Queue writes fail validation, with or without the raw handle.
            let buffer = lend(w);
            let scope = ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
            ctx.queue.write_buffer(&buffer, 0, &[0; 4]);
            assert!(pollster::block_on(scope.pop()).is_some(), "{name}");
            assert_eq!(fatal(&ctx, &kernels, fields, &qualification), [0; 3]);
            assert_eq!(scans(&qualification), 4, "{name}");
            if name != "target heights" {
                // A kernel can write through the handle, and the very next step finds it.
                overwrite(&ctx, &buffer, 0, &[f32::from_bits(word)]);
                let rejected = fatal(&ctx, &kernels, fields, &qualification);
                assert_eq!(rejected, [1; 3], "{name}");
                assert_eq!(scans(&qualification), 6, "{name}");
            }
        });
    }
}

#[path = "shared_density_sample_tests.rs"]
mod shared_density_sample_tests;

#[path = "cell_index_order_tests.rs"]
mod cell_index_order_tests;
