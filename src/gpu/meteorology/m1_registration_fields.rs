//! Observe complete prepared winds and independent same-point samples for #292.
//!
//! The harness uses the #270/#288 preparation and the resident sampler. It never
//! advances a position, so it produces no trajectory.

use super::*;
use std::io::Write;

/// One independent point: bracket, seconds after the first analysis and grid X/Y with AGL height.
struct Query {
    bracket: usize,
    seconds: i64,
    position: [f64; 3],
}

const QUERY_BYTES: usize = 32;
/// Lanes per submission. It bounds the lane-height buffer, not the science.
const BATCH_LANES: usize = 1024;

fn read_queries(bytes: &[u8]) -> Vec<Query> {
    let (count, rows) = bytes.split_at(4);
    let count = i32::from_le_bytes(count.try_into().unwrap());
    assert_eq!(rows.len(), usize::try_from(count).unwrap() * QUERY_BYTES);
    rows.chunks_exact(QUERY_BYTES)
        .map(|row| {
            let word = |at: usize| i32::from_le_bytes(row[at..at + 4].try_into().unwrap());
            Query {
                bracket: usize::try_from(word(0)).unwrap(),
                seconds: i64::from(word(4)),
                position: std::array::from_fn(|axis| {
                    let at = 8 + axis * 8;
                    f64::from_le_bytes(row[at..at + 8].try_into().unwrap())
                }),
            }
        })
        .collect()
}

/// Both implementations must receive the same point, so every coordinate is a binary32 value.
fn particle(query: &Query) -> Particle {
    for value in query.position {
        assert_eq!(f64::from(value as f32).to_bits(), value.to_bits());
    }
    let (cell_x, pos_x) = split_grid_coordinate(query.position[0]);
    let (cell_y, pos_y) = split_grid_coordinate(query.position[1]);
    Particle::new(&ParticleInit {
        cell_x,
        cell_y,
        pos_x,
        pos_y,
        pos_z: query.position[2] as f32,
        mass: [1., 0., 0., 0.],
        release_point: 0,
        class: 0,
        time: 0,
    })
}

async fn sample(
    ctx: &GpuContext,
    fields: &[CanonicalGpuField<'_>],
    grid: &crate::meteorology::HorizontalGrid,
    time: MeteorologyTimeSelection,
    lanes: &[Query],
) -> Vec<[f32; 3]> {
    let kernels = MeteorologyCompositionKernels::new(ctx).unwrap();
    let resident = ResidentQueryKernels::new(ctx).unwrap();
    let particles =
        ParticleBuffers::from_particles(ctx, &lanes.iter().map(particle).collect::<Vec<_>>());
    let mut winds = vec![[0.; 3]; lanes.len()];
    for (component, field) in fields.iter().enumerate() {
        let count = lanes.len();
        let mut batch = ResidentQueryBatch::new(
            ctx,
            grid,
            u32::try_from(count).unwrap(),
            u32::try_from(count).unwrap(),
        )
        .unwrap();
        let mut plan = field.prepare_resident(ctx, &mut batch, time).unwrap();
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        let output = plan
            .encode_from_particles(ctx, &particles, &kernels, &resident, &mut encoder)
            .unwrap();
        ctx.queue.submit(Some(encoder.finish()));
        assert_eq!(output.metadata.field_id, FIELDS[component]);
        let status = readback::<u32>(ctx, output.status, count + 1).await;
        assert_eq!(status[0], 0);
        assert!(status[1..].iter().all(|word| *word == 2));
        for (wind, value) in winds
            .iter_mut()
            .zip(readback::<f32>(ctx, output.values, count).await)
        {
            assert!(value.is_finite());
            wind[component] = value;
        }
    }
    winds
}

async fn observe(report: &mut Value, out: &Path, queries: Option<&[Query]>) {
    let (members, reference_heights) = admit_sources(report, &FROZEN);
    let ctx = &GpuContext::new().await.unwrap();
    let adapter = GpuAdapterEvidence::from_context(ctx);
    assert_eq!(adapter.adapter_class, GpuAdapterClass::HardwareGpu);
    assert_eq!(adapter.backend, "vulkan");
    let snapshots = members.each_ref().map(|(snapshot, _)| snapshot);
    let views = members
        .each_ref()
        .map(|(_, geometry)| geometry.runtime_view().unwrap());
    let (_, uv, w) =
        prepare_shared_height(ctx, &snapshots, &views, &reference_heights, report).await;
    report["adapter"] = json!(adapter);
    let create = |name: String| {
        fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(out.join(name))
            .unwrap()
    };
    let Some(queries) = queries else {
        for (index, member) in CASES[..3].iter().enumerate() {
            let mut bytes = Vec::new();
            for buffer in [uv[index].u(), uv[index].v(), w[index].w()] {
                let values = readback::<f32>(ctx, buffer, CELLS * LEVELS).await;
                assert!(values.iter().all(|value| value.is_finite()));
                bytes.extend_from_slice(bytemuck::cast_slice(&values));
            }
            create(format!("{member}.prepared.f32"))
                .write_all(&bytes)
                .unwrap();
            report["members"][member] = json!({"source":uv[index].source_identity(),
                "w":w[index].source().identity(),"prepared_sha256":sha256_hex(&bytes)});
        }
        return;
    };
    let mut bytes = Vec::new();
    for group in queries.chunk_by(|a, b| (a.bracket, a.seconds) == (b.bracket, b.seconds)) {
        let indices = [group[0].bracket - 1, group[0].bracket];
        let sources = indices.map(|i| snapshots[i]);
        let fields = CanonicalGpuField::from_shared_height_vector(
            ctx,
            &sources,
            &indices.map(|i| views[i]),
            &indices.map(|i| Arc::clone(&uv[i])),
            &indices.map(|i| Arc::clone(&w[i])),
        )
        .unwrap();
        let time = MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(
            uv[indices[0]].source_identity().time.calendar,
            EPOCHS[0] + group[0].seconds,
        ));
        for lanes in group.chunks(BATCH_LANES) {
            for wind in sample(ctx, &fields, &sources[0].horizontal_grid, time, lanes).await {
                bytes.extend_from_slice(bytemuck::cast_slice(&wind));
            }
        }
    }
    create("samples.f32".into()).write_all(&bytes).unwrap();
    report["samples_sha256"] = json!(sha256_hex(&bytes));
}

#[test]
#[ignore = "requires the archived ERA5 inputs and Vulkan hardware"]
fn test_m1_registration_field_observation() {
    let out = replay_dir("FLEXPART_292_CANDIDATE");
    let query_bytes = std::env::var_os("FLEXPART_292_QUERIES").map(|path| fs::read(path).unwrap());
    let queries = query_bytes.as_deref().map(read_queries);
    let mut report = json!({
        "schema": "flexpart-gpu.m1-registration-observation.v1",
        "calculation_path": "wgsl_device",
        "queries_sha256": query_bytes.as_deref().map(sha256_hex),
        "executable_sha256": sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
        "shader_sha256": shaders(),
    });
    pollster::block_on(observe(&mut report, &out, queries.as_deref()));
    let file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(out.join("observation.json"))
        .unwrap();
    serde_json::to_writer_pretty(file, &report).unwrap();
}
