//! Required-adapter proof of the density sampler (#647) against the scalar #171 route.
//!
//! As for the winds, real preparations own every identity and status. The tests then overwrite
//! heights, densities and gradients on the device by random values.

use super::*;
use crate::gpu::{
    buffers::wait_for_submitted_work,
    meteorology::shared_density_sample::{SharedDensitySampler, SharedDensitySamples},
    shared_height::PreparedSharedHeightUv,
    shared_height_density::{
        PreparedSharedHeightDensity, SharedHeightDensityPreparer, SharedHeightDensitySource,
    },
};
use crate::meteorology::vertical::{reconstruct_vertical_geometry, VerticalRuntimeView};

type Pair<'a> = [CanonicalGpuField<'a>; 2];

/// Two analyses with prepared winds and density on one run target.
struct Weather {
    snapshots: [Snapshot; 2],
    geometry: [VerticalTransformResult; 2],
    uv: Vec<Arc<PreparedSharedHeightUv>>,
    density: Vec<Arc<PreparedSharedHeightDensity>>,
}

impl Weather {
    /// `levels` common heights on 8 columns and `4 * blocks` rows.
    fn new(ctx: &GpuContext, levels: usize, seconds: i64, blocks: usize) -> Self {
        let snapshots = [START_SECONDS, START_SECONDS + seconds].map(|time| {
            let mut snapshot = column_snapshot(time, levels - 1);
            snapshot.horizontal_grid.ny = NY * blocks;
            for field in &mut snapshot.fields {
                field.shape[1] = NY * blocks;
                field.values = field
                    .values
                    .chunks_exact(NX * NY)
                    .flat_map(|plane| plane.repeat(blocks))
                    .collect();
            }
            snapshot
        });
        let geometry = snapshots
            .each_ref()
            .map(|s| reconstruct_vertical_geometry(s).unwrap());
        let winds = pollster::block_on(SharedHeightPreparer::new(ctx)).unwrap();
        let densities = pollster::block_on(SharedHeightDensityPreparer::new(ctx)).unwrap();
        let view = |i: usize| geometry[i].runtime_view().unwrap();
        let sources =
            [0, 1].map(|i| SharedHeightSource::upload(ctx, &snapshots[i], view(i)).unwrap());
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let mode = SharedHeightInitialization::RegionalMother;
        let target = winds
            .initialize(ctx, &sources[0], mode, &mut encoder)
            .unwrap();
        let uv: Vec<_> = sources
            .iter()
            .map(|s| Arc::new(winds.prepare(ctx, s, &target, &mut encoder).unwrap()))
            .collect();
        let density = (0..2)
            .map(|i| {
                let uv = Arc::clone(&uv[i]);
                let source =
                    SharedHeightDensitySource::upload(ctx, &snapshots[i], view(i), uv).unwrap();
                Arc::new(densities.prepare(ctx, &source, &mut encoder).unwrap())
            })
            .collect::<Vec<_>>();
        ctx.submit(encoder.finish()).unwrap();
        assert_eq!(uv[0].source_identity().levels as usize, levels);
        for member in &density {
            let status = pollster::block_on(member.read_status(ctx)).unwrap();
            assert_eq!(status, vec![2; NX * NY * blocks]);
        }
        Self {
            snapshots,
            geometry,
            uv,
            density,
        }
    }

    fn views(&self) -> [VerticalRuntimeView<'_>; 2] {
        self.geometry.each_ref().map(|g| g.runtime_view().unwrap())
    }

    fn fields(&self, ctx: &GpuContext) -> Pair<'_> {
        let snapshots = self.snapshots.each_ref();
        CanonicalGpuField::from_shared_height_density(
            ctx,
            &snapshots,
            &self.views(),
            &self.uv,
            &self.density,
        )
        .unwrap()
    }

    fn wind(&self, ctx: &GpuContext, id: FieldId) -> CanonicalGpuField<'_> {
        let snapshots = self.snapshots.each_ref();
        CanonicalGpuField::from_shared_height(ctx, id, &snapshots, &self.views(), &self.uv).unwrap()
    }

    /// Density and gradient of the first, then of the second analysis.
    fn values(&self) -> [&wgpu::Buffer; 4] {
        let [first, second] = [0, 1].map(|i| self.density[i].resident());
        [first[0], first[1], second[0], second[1]].map(PreparedBuffer::read_only)
    }

    /// Replace the common heights and all values, and return the heights.
    fn randomize(&self, ctx: &GpuContext, random: &mut Random, levels: usize) -> Vec<f32> {
        let heights = random_heights(random, levels);
        overwrite(ctx, self.uv[0].target().heights(), 0, &heights);
        for (index, buffer) in self.values().into_iter().enumerate() {
            let count = usize::try_from(buffer.size() / 4).unwrap();
            let values = if index % 2 == 0 {
                (0..count).map(|_| 0.02 + 1.4 * random.unit()).collect()
            } else {
                random_winds(random, count)
            };
            overwrite(ctx, buffer, 0, &values);
        }
        heights
    }
}

/// Writes density, gradient and quotient of each usable lane, and nothing for a failed batch.
const CONSUMER: &str = "
@group(0) @binding(0) var<storage,read> samples:array<vec2<f32>>;
@group(0) @binding(1) var<storage,read> status:array<u32>;
@group(0) @binding(2) var<storage,read_write> output:array<f32>;
@group(0) @binding(3) var<uniform> unused:vec4<u32>;
@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) id:vec3<u32>) {
 if(id.x>=arrayLength(&output)||status[0]!=0u||status[id.x+1u]!=2u){return;}
 output[id.x]=samples[id.x].y/samples[id.x].x;
}";

/// Status words, `[density, gradient]` bits of each lane and the output of the test consumer.
struct Sampled {
    status: Vec<u32>,
    values: Vec<[u32; 2]>,
    consumed: Vec<u32>,
    metadata: [ResidentSampleMetadata; 2],
}

struct Direct<'a> {
    ctx: &'a GpuContext,
    sampler: SharedDensitySampler,
    resident: ResidentQueryKernels<'a>,
    consumer: QueryPass,
}

impl<'a> Direct<'a> {
    fn new(ctx: &'a GpuContext) -> Self {
        Self {
            ctx,
            sampler: SharedDensitySampler::new(ctx).unwrap(),
            resident: ResidentQueryKernels::new(ctx).unwrap(),
            consumer: QueryPass::new(ctx, "#647 test consumer", CONSUMER, &[true, true, false]),
        }
    }

    fn run(
        &self,
        (fields, snapshot): (&Pair<'_>, &Snapshot),
        lanes: &[ResidentQueryLane],
        active: u32,
        time: MeteorologyTimeSelection,
    ) -> Sampled {
        let ctx = self.ctx;
        let capacity = u32::try_from(lanes.len()).unwrap();
        let batch =
            ResidentQueryBatch::new(ctx, &snapshot.horizontal_grid, capacity, active).unwrap();
        let samples = SharedDensitySamples::new(ctx, capacity).unwrap();
        let consumed = storage(ctx, u64::from(capacity), "#647 consumed").unwrap();
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let target = batch
            .encode_reset(ctx, &self.resident, &mut encoder)
            .unwrap();
        ctx.queue
            .write_buffer(target.lanes, 0, bytemuck::cast_slice(lanes));
        let encoded = self
            .sampler
            .encode(ctx, fields, time, &batch, &samples, &mut encoder)
            .unwrap();
        let params = uniform(ctx, &[0; 4]);
        self.consumer.encode(
            ctx,
            &[encoded.values, encoded.status, &consumed, &params],
            capacity,
            &mut encoder,
        );
        ctx.submit(encoder.finish()).unwrap();
        let pairs = read(ctx, encoded.values);
        Sampled {
            status: read(ctx, encoded.status),
            values: pairs.chunks_exact(2).map(|p| [p[0], p[1]]).collect(),
            consumed: read(ctx, &consumed),
            metadata: encoded.metadata,
        }
    }
}

fn wgsl_context() -> GpuContext {
    pollster::block_on(GpuContext::new()).expect("#647 requires WGSL execution")
}

#[test]
fn test_density_sample_repeats_scalar_route_bits() {
    let ctx = wgsl_context();
    let direct = Direct::new(&ctx);
    let mut random = Random(0x0647);
    let mut compared = 0_usize;
    let mut distinct = std::collections::BTreeSet::new();
    for (levels, interval) in [(4, 3), (13, 3_600), (138, 10_800)] {
        let weather = Weather::new(&ctx, levels, interval, 1);
        let fields = weather.fields(&ctx);
        let snapshot = &weather.snapshots[0];
        let heights = weather.randomize(&ctx, &mut random, levels);
        let lanes = queries(&mut random, &heights, 1_500);
        let active = u32::try_from(lanes.len()).unwrap() - 7;
        // Without the rejected lanes the consumer may run.
        let usable: Vec<_> = lanes[..3 * levels].to_vec();
        for offset in [0, interval / 3, interval * 7 / 9, interval] {
            let time = instant(offset);
            let (expected, metadata) = scalar_route(&ctx, &fields, snapshot, &lanes, active, time);
            let actual = direct.run((&fields, snapshot), &lanes, active, time);
            assert_eq!(
                serde_json::to_value(&actual.metadata).unwrap(),
                serde_json::to_value(&metadata).unwrap()
            );
            for (status, _) in &expected {
                assert_eq!(&actual.status, status, "levels={levels} offset={offset}");
            }
            assert_eq!(actual.status[0], 1, "rejected lanes are fatal");
            assert_eq!(actual.consumed, vec![0; lanes.len()]);
            for (lane, reason) in actual.status[1..].iter().enumerate() {
                assert_ne!(*reason, PENDING);
                if *reason == VALID {
                    let scalar = [expected[0].1[lane], expected[1].1[lane]];
                    let place = format!("levels={levels} offset={offset} {:?}", lanes[lane]);
                    assert_eq!(actual.values[lane], scalar, "{place}");
                    compared += 2;
                    distinct.extend(scalar);
                } else {
                    assert_eq!(actual.values[lane], [0; 2]);
                }
            }
            let all = u32::try_from(usable.len()).unwrap();
            let accepted = direct.run((&fields, snapshot), &usable, all, time);
            assert!(accepted.status[0] == 0 && accepted.status[1..].iter().all(|s| *s == VALID));
            assert_eq!(accepted.values, actual.values[..usable.len()]);
            assert!(accepted.consumed.iter().any(|word| *word != 0));
        }
    }
    assert!(compared > 30_000, "only {compared} values compared");
    assert!(
        distinct.len() > compared / 2,
        "the random fields were not used"
    );
    eprintln!(
        "SHARED-DENSITY-647: {compared} values have equal bits on {:?}",
        crate::gpu::GpuAdapterEvidence::from_context(&ctx)
    );
}

/// Exactly the eight nodes of a lane count, for each field and analysis.
#[test]
fn test_density_sample_reads_only_the_nodes_of_a_lane() {
    let ctx = wgsl_context();
    let direct = Direct::new(&ctx);
    let mut random = Random(0x6470);
    let levels = 13;
    let weather = Weather::new(&ctx, levels, 3_600, 1);
    let fields = weather.fields(&ctx);
    let heights = weather.randomize(&ctx, &mut random, levels);
    let between = |level: usize| 0.5 * (heights[level] + heights[level + 1]);
    // The first lane needs columns 10, 11, 18 and 19 on levels 5 and 6. The others need none of them.
    let lanes = [
        lane([2, 1], PROBE, between(5), 1),
        lane([2, 1], PROBE, between(9), 1),
        lane([5, 2], PROBE, between(5), 1),
    ];
    let time = instant(1_200);
    let snapshot = &weather.snapshots[0];
    let sample = || direct.run((&fields, snapshot), &lanes, 3, time);
    let healthy = sample();
    assert_eq!(healthy.status, [0, VALID, VALID, VALID]);
    assert!(healthy.consumed.iter().all(|word| *word != 0));

    let needed = [10, 11, 18, 19].map(|column| [5, 6].map(|level| level * NX * NY + column));
    let needed = needed.concat();
    let faults = [f32::NAN, f32::INFINITY, f32::NEG_INFINITY];
    for (field, buffer) in weather.values().into_iter().enumerate() {
        let original = read(&ctx, buffer);
        for (index, node) in needed.iter().enumerate() {
            let offset = u32::try_from(*node).unwrap();
            overwrite(&ctx, buffer, offset, &[faults[index % 3]]);
            let failed = sample();
            let place = format!("buffer {field} node {node}");
            assert_eq!(
                failed.status,
                [1, NONFINITE_CORNER, VALID, VALID],
                "{place}"
            );
            assert_eq!(failed.values[0], [0; 2], "{place}");
            assert_eq!(failed.values[1..], healthy.values[1..], "{place}");
            assert_eq!(failed.consumed, [0; 3], "{place}: nothing is consumed");
            if index == 0 {
                let (scalar, _) = scalar_route(&ctx, &fields, snapshot, &lanes, 3, time);
                assert_eq!(scalar[field % 2].0[..2], [1, NONFINITE_CORNER], "{place}");
            }
            overwrite(&ctx, buffer, offset, &[f32::from_bits(original[*node])]);
        }
        // Every value that the first lane does not need, all at once.
        let damaged: Vec<_> = original
            .iter()
            .enumerate()
            .map(|(node, bits)| {
                if needed.contains(&node) {
                    f32::from_bits(*bits)
                } else {
                    f32::NAN
                }
            })
            .collect();
        overwrite(&ctx, buffer, 0, &damaged);
        let first = direct.run((&fields, snapshot), &lanes[..1], 1, time);
        assert_eq!(first.status, [0, VALID], "buffer {field}");
        assert_eq!(first.values[0], healthy.values[0], "buffer {field}");
        assert_eq!(first.consumed[0], healthy.consumed[0], "buffer {field}");
        let restored: Vec<_> = original.into_iter().map(f32::from_bits).collect();
        overwrite(&ctx, buffer, 0, &restored);
    }
    assert_eq!(sample().values, healthy.values);
}

/// An incomplete column stops the batch, far from every lane, beyond the first workgroup and
/// without an active lane.
#[test]
fn test_density_sample_requires_every_column_of_both_analyses() {
    let ctx = wgsl_context();
    let direct = Direct::new(&ctx);
    let weather = Weather::new(&ctx, 4, 3_600, 6);
    let fields = weather.fields(&ctx);
    let columns = u32::try_from(NX * NY * 6).unwrap();
    assert!(columns > 2 * 64);
    let lanes = [lane([2, 1], PROBE, 50.0, 1)];
    let sample = |active, offset| {
        let sampled = direct.run(
            (&fields, &weather.snapshots[0]),
            &lanes,
            active,
            instant(offset),
        );
        (sampled.status, sampled.consumed[0] != 0)
    };
    assert_eq!(sample(1, 1_200), (vec![0, VALID], true));
    assert_eq!(sample(0, 1_200), (vec![0, 0], false));
    let target_status = weather.uv[0].target().resident()[1].read_only();
    let [first, second] = [0, 1].map(|i| weather.density[i].resident()[2].read_only());
    for (name, buffer, column) in [
        ("first analysis", first, columns - 1),
        ("second analysis", second, columns - 1),
        ("second analysis", second, 70),
        ("run target", target_status, 0),
    ] {
        // Not executed, started, invalid input and unusable result.
        for word in [0, 1, 3, 4] {
            overwrite(&ctx, buffer, column, &[f32::from_bits(word)]);
            // Both ends too: the analysis without weight belongs to the bracket.
            for offset in [0, 1_200, 3_600] {
                assert_eq!(sample(1, offset), (vec![1, VALID], false), "{name} {word}");
            }
            assert_eq!(sample(0, 1_200), (vec![1, 0], false), "{name} {word}");
        }
        overwrite(&ctx, buffer, column, &[f32::from_bits(2)]);
        assert_eq!(sample(1, 1_200), (vec![0, VALID], true), "{name}");
    }
}

/// The host refuses everything that is not one adopted pair on this device, grid and capacity.
#[test]
fn test_density_sample_refuses_foreign_resources_before_encoding() {
    let ctx = wgsl_context();
    let direct = Direct::new(&ctx);
    let weather = Weather::new(&ctx, 4, 3_600, 1);
    let repeated = Weather::new(&ctx, 4, 3_600, 1);
    let grid = &weather.snapshots[0].horizontal_grid;
    let batch = ResidentQueryBatch::new(&ctx, grid, 2, 2).unwrap();
    let samples = SharedDensitySamples::new(&ctx, 2).unwrap();
    let encode = |fields: &Pair<'_>, time, batch: &ResidentQueryBatch<'_>, samples: &_| {
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let encoded = direct
            .sampler
            .encode(&ctx, fields, time, batch, samples, &mut encoder);
        encoded.map(|_| ()).map_err(|error| error.to_string())
    };
    let own = weather.fields(&ctx);
    let time = instant(1_200);
    encode(&own, time, &batch, &samples).unwrap();

    let [density, gradient] = weather.fields(&ctx);
    let [_, other_gradient] = repeated.fields(&ctx);
    let winds = [FieldId::WindU, FieldId::WindV].map(|id| weather.wind(&ctx, id));
    for (name, fields) in [
        ("exchanged fields", [gradient, density]),
        (
            "two preparations",
            [
                weather.fields(&ctx).into_iter().next().unwrap(),
                other_gradient,
            ],
        ),
        ("winds", winds),
    ] {
        let error = encode(&fields, time, &batch, &samples).expect_err(name);
        assert!(error.contains("one density pair"), "{name}: {error}");
    }

    let mut shifted = grid.clone();
    shifted.xlon0_deg += 0.25;
    let shifted = ResidentQueryBatch::new(&ctx, &shifted, 2, 2).unwrap();
    let larger = SharedDensitySamples::new(&ctx, 3).unwrap();
    for (name, batch, samples) in [("grid", &shifted, &samples), ("capacity", &batch, &larger)] {
        let error = encode(&own, time, batch, samples).expect_err(name);
        assert!(error.contains("grid or capacity"), "{name}: {error}");
    }

    let elsewhere = wgsl_context();
    let foreign_weather = Weather::new(&elsewhere, 4, 3_600, 1);
    let foreign_fields = foreign_weather.fields(&elsewhere);
    let foreign_batch = ResidentQueryBatch::new(&elsewhere, grid, 2, 2).unwrap();
    let foreign_samples = SharedDensitySamples::new(&elsewhere, 2).unwrap();
    for (name, fields, batch, samples) in [
        ("fields", &foreign_fields, &batch, &samples),
        ("batch", &own, &foreign_batch, &samples),
        ("samples", &own, &batch, &foreign_samples),
    ] {
        let error = encode(fields, time, batch, samples).expect_err(name);
        assert!(error.contains("ownership"), "{name}: {error}");
    }
    let mut encoder = elsewhere.device.create_command_encoder(&Default::default());
    let sampler = direct.sampler.encode(
        &elsewhere,
        &foreign_fields,
        time,
        &foreign_batch,
        &foreign_samples,
        &mut encoder,
    );
    assert!(sampler.is_err(), "sampler of another device");

    for outside in [
        instant(-1),
        instant(3_601),
        MeteorologyTimeSelection::Static,
    ] {
        assert!(encode(&own, outside, &batch, &samples).is_err());
    }
    assert!(SharedDensitySamples::new(&ctx, 0).is_err());
}

/// Device resources of one sample: buffers and their bytes, and bind groups. Every dispatch of
/// the query passes has its own bind group.
#[test]
fn test_density_sample_cost_is_independent_of_the_level_count() {
    let ctx = wgsl_context();
    let direct = Direct::new(&ctx);
    let kernels = MeteorologyCompositionKernels::new(&ctx).unwrap();
    let capacity = 1_000_u32;
    let counters = || {
        ctx.queue.submit(None);
        wait_for_submitted_work(&ctx).expect("completed device work");
        let hal = ctx.device.get_internal_counters().hal;
        [&hal.buffers, &hal.buffer_memory, &hal.bind_groups].map(|c| c.read())
    };
    let since = |before: [isize; 3]| {
        let now = counters();
        [0, 1, 2].map(|i| now[i] - before[i])
    };
    let mut direct_cost = Vec::new();
    let mut scalar_cost = Vec::new();
    for levels in [4, 138] {
        let weather = Weather::new(&ctx, levels, 3_600, 1);
        let fields = weather.fields(&ctx);
        let grid = &weather.snapshots[0].horizontal_grid;
        let mut batch = ResidentQueryBatch::new(&ctx, grid, capacity, capacity).unwrap();

        let before = counters();
        let samples = SharedDensitySamples::new(&ctx, capacity).unwrap();
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let encoded = direct
            .sampler
            .encode(&ctx, &fields, instant(600), &batch, &samples, &mut encoder)
            .unwrap();
        assert_eq!(encoded.values.size(), 8 * u64::from(capacity));
        assert_eq!(encoded.status.size(), 4 * (u64::from(capacity) + 1));
        direct_cost.push(since(before));
        drop(encoder);

        // Control: the same counters see the growth of the scalar route.
        let before = counters();
        let mut plan = fields[0]
            .prepare_resident(&ctx, &mut batch, instant(600))
            .unwrap();
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        plan.encode(&ctx, &kernels, &direct.resident, &mut encoder)
            .unwrap();
        scalar_cost.push(since(before));
    }
    eprintln!(
        "SHARED-DENSITY-647 [buffers, bytes, bind groups] of {capacity} lanes at 4 and 138 heights: \
         pair {direct_cost:?}, scalar route of one field {scalar_cost:?}"
    );
    assert_eq!(direct_cost[0], direct_cost[1]);
    let [buffers, _, dispatches] = direct_cost[0];
    assert_eq!(
        [buffers, dispatches],
        [2, 1],
        "samples, parameters; one dispatch"
    );
    assert!(scalar_cost[1][2] > 200 + scalar_cost[0][2]);
}
