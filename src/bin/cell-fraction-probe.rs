//! Issue #538 probe: what the carry of a cell fraction that rounds to 1.0 costs on the device.
//!
//! This binary is **not** part of the production path and computes no science. It runs the split
//! coordinate update of the Petterssen kernels alone, for both horizontal axes, with three forms of
//! `split_local`:
//!
//! * `former` stores the rounded fraction, as the kernels did before #538;
//! * `conditional` makes the carry with an `if`;
//! * `select` is the function of the production kernels, taken from their source.
//!
//! The inputs differ in how many lanes cross an edge and need the carry. The probe also compares
//! the outputs: both carries must agree everywhere, and with `former` wherever it stores a valid
//! fraction. The cost in production is measured with `m1-scale-run`, not here.
//!
//! Run: `cargo run --release --bin cell-fraction-probe -- <report.json>`.

#![warn(clippy::all, clippy::pedantic)]

use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use wgpu::util::DeviceExt;

const LANES: u32 = 1_000_000;
const WORKGROUP: u32 = 64;
const WARM_UP_ROUNDS: usize = 20;
const MEASURED_ROUNDS: usize = 200;
/// A crossing of 2^-26 of a cell, which rounds to the edge.
const TINY_CROSSING: f32 = f32::EPSILON / 8.0;
const PRODUCTION_SOURCES: [&str; 2] = [
    include_str!("../shaders/advection_predictor_query.wgsl"),
    include_str!("../shaders/advection_corrector.wgsl"),
];
const FORMER: &str = "fn split_local(local: f32) -> vec2<f32> {
    let shift = floor(local);
    return vec2<f32>(shift, local - shift);
}";
const CONDITIONAL: &str = "fn split_local(local: f32) -> vec2<f32> {
    let shift = floor(local);
    let fraction = local - shift;
    if (fraction >= 1.0) { return vec2<f32>(shift + 1.0, 0.0); }
    return vec2<f32>(shift, fraction);
}";
const KERNEL: &str = "
struct Lane { cell_x: i32, cell_y: i32, fraction_x: f32, fraction_y: f32 };
@group(0) @binding(0) var<storage, read> lanes: array<Lane>;
@group(0) @binding(1) var<storage, read> steps: array<vec2<f32>>;
@group(0) @binding(2) var<storage, read_write> moved_lanes: array<Lane>;
fn moved(cell: i32, fraction: f32, delta: f32, n: u32) -> vec2<f32> {
    let local = fraction + delta;
    return split_local(clamp(local, -f32(cell), f32(i32(n - 1u) - cell)));
}
@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
    if (gid.x >= arrayLength(&lanes)) { return; }
    let p = lanes[gid.x];
    let d = steps[gid.x];
    let x = moved(p.cell_x, p.fraction_x, d.x, 121u);
    let y = moved(p.cell_y, p.fraction_y, d.y, 81u);
    moved_lanes[gid.x] = Lane(p.cell_x + i32(x.x), p.cell_y + i32(y.x), x.y, y.y);
}";

#[repr(C)]
#[derive(Clone, Copy, bytemuck::Pod, bytemuck::Zeroable)]
struct Lane {
    cell: [i32; 2],
    fraction: [f32; 2],
}

/// The production function, so that the probe cannot measure another one.
fn production_split() -> Result<String> {
    let functions = PRODUCTION_SOURCES.map(|source| {
        let start = source.find("fn split_local")?;
        let end = start + source[start..].find("\n}")? + 2;
        Some(source[start..end].replace('\r', ""))
    });
    let [Some(predictor), Some(corrector)] = functions else {
        anyhow::bail!("a production kernel has no split_local");
    };
    ensure!(predictor == corrector, "the production kernels differ");
    Ok(predictor)
}

/// Uniform numbers in `[0, 1)` from a fixed linear congruential sequence.
struct Uniform(u32);
impl Uniform {
    fn next(&mut self) -> f32 {
        self.0 = self.0.wrapping_mul(1_664_525).wrapping_add(1_013_904_223);
        #[allow(clippy::cast_precision_loss)]
        let numerator = (self.0 >> 8) as f32;
        numerator / 16_777_216.0
    }
}

/// `carry_share` of the lanes start on an edge and cross it by less than the resolution. The others
/// start within `margin` of their cell and move by at most a tenth of a cell.
fn input(margin: f32, carry_share: f32) -> (Vec<Lane>, Vec<[f32; 2]>) {
    let mut uniform = Uniform(538);
    (0..LANES)
        .map(|_| {
            let carries = uniform.next() < carry_share;
            let mut axis = || {
                if carries {
                    return (0.0, -TINY_CROSSING);
                }
                let fraction = margin + (1.0 - 2.0 * margin) * uniform.next();
                (fraction, 0.2 * uniform.next() - 0.1)
            };
            let ((x, dx), (y, dy)) = (axis(), axis());
            (
                Lane {
                    cell: [60, 40],
                    fraction: [x, y],
                },
                [dx, dy],
            )
        })
        .unzip()
}

struct Gpu {
    device: wgpu::Device,
    queue: wgpu::Queue,
    adapter: wgpu::AdapterInfo,
}

impl Gpu {
    async fn open() -> Result<Self> {
        let backends = wgpu::Backends::from_env().unwrap_or(wgpu::Backends::PRIMARY);
        let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
        descriptor.backends = backends;
        let instance = wgpu::Instance::new(descriptor);
        let adapter = instance
            .request_adapter(&wgpu::RequestAdapterOptions {
                power_preference: wgpu::PowerPreference::HighPerformance,
                ..Default::default()
            })
            .await
            .context("no adapter")?;
        let (device, queue) = adapter
            .request_device(&wgpu::DeviceDescriptor {
                required_features: wgpu::Features::TIMESTAMP_QUERY,
                ..Default::default()
            })
            .await?;
        Ok(Self {
            device,
            queue,
            adapter: adapter.get_info(),
        })
    }

    fn pipeline(&self, split: &str) -> wgpu::ComputePipeline {
        let module = self
            .device
            .create_shader_module(wgpu::ShaderModuleDescriptor {
                label: Some("cell fraction probe"),
                source: wgpu::ShaderSource::Wgsl(format!("{split}{KERNEL}").into()),
            });
        self.device
            .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                label: Some("cell fraction probe"),
                layout: None,
                module: &module,
                entry_point: Some("main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                cache: None,
            })
    }

    fn read(&self, source: &wgpu::Buffer) -> Result<Vec<u8>> {
        let staging = self.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("probe readback"),
            size: source.size(),
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });
        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        encoder.copy_buffer_to_buffer(source, 0, &staging, 0, source.size());
        let submission = self.queue.submit([encoder.finish()]);
        let (sender, receiver) = std::sync::mpsc::channel();
        staging
            .slice(..)
            .map_async(wgpu::MapMode::Read, move |result| {
                let _ = sender.send(result);
            });
        self.device.poll(wgpu::PollType::Wait {
            submission_index: Some(submission.context("refused submission")?),
            timeout: Some(std::time::Duration::from_secs(60)),
        })?;
        receiver.recv()??;
        let bytes = staging.slice(..).get_mapped_range()?.to_vec();
        Ok(bytes)
    }
}

/// Device times of the passes [ms] and the final output of one variant.
#[derive(Clone, Default)]
struct Measured {
    times_ms: Vec<f64>,
    output: Vec<Lane>,
}

/// Run every variant once per round, in rotated order.
fn measure(
    gpu: &Gpu,
    pipelines: &[wgpu::ComputePipeline],
    (lanes, steps): &(Vec<Lane>, Vec<[f32; 2]>),
) -> Result<Vec<Measured>> {
    let storage = |contents: &[u8]| {
        gpu.device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("probe input"),
                contents,
                usage: wgpu::BufferUsages::STORAGE,
            })
    };
    let (lanes, steps) = (
        storage(bytemuck::cast_slice(lanes)),
        storage(bytemuck::cast_slice(steps)),
    );
    let buffer = |size, usage| {
        gpu.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("probe output"),
            size,
            usage: usage | wgpu::BufferUsages::COPY_SRC,
            mapped_at_creation: false,
        })
    };
    // One output for all variants, so that they do not differ in the memory they write.
    let output = buffer(lanes.size(), wgpu::BufferUsages::STORAGE);
    let ticks = buffer(16, wgpu::BufferUsages::QUERY_RESOLVE);
    let queries = gpu.device.create_query_set(&wgpu::QuerySetDescriptor {
        label: Some("probe timestamps"),
        ty: wgpu::QueryType::Timestamp,
        count: 2,
    });
    let period = f64::from(gpu.queue.get_timestamp_period());
    let mut measured = vec![Measured::default(); pipelines.len()];
    for round in 0..WARM_UP_ROUNDS + MEASURED_ROUNDS {
        for position in 0..pipelines.len() {
            let variant = (position + round) % pipelines.len();
            let pipeline = &pipelines[variant];
            let group = gpu.device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: None,
                layout: &pipeline.get_bind_group_layout(0),
                entries: &[&lanes, &steps, &output]
                    .map(|buffer| buffer.as_entire_binding())
                    .into_iter()
                    .zip(0..)
                    .map(|(resource, binding)| wgpu::BindGroupEntry { binding, resource })
                    .collect::<Vec<_>>(),
            });
            let mut encoder = gpu
                .device
                .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
            {
                let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
                    label: None,
                    timestamp_writes: Some(wgpu::ComputePassTimestampWrites {
                        query_set: &queries,
                        beginning_of_pass_write_index: Some(0),
                        end_of_pass_write_index: Some(1),
                    }),
                });
                pass.set_pipeline(pipeline);
                pass.set_bind_group(0, &group, &[]);
                pass.dispatch_workgroups(LANES.div_ceil(WORKGROUP), 1, 1);
            }
            encoder.resolve_query_set(&queries, 0..2, &ticks, 0);
            gpu.queue
                .submit([encoder.finish()])
                .context("refused submission")?;
            let bytes = gpu.read(&ticks)?;
            let [start, end]: [u64; 2] = bytemuck::pod_read_unaligned(&bytes);
            if round >= WARM_UP_ROUNDS {
                #[allow(clippy::cast_precision_loss)]
                measured[variant]
                    .times_ms
                    .push((end - start) as f64 * period / 1.0e6);
            }
            if round + 1 == WARM_UP_ROUNDS + MEASURED_ROUNDS {
                let bytes = gpu.read(&output)?;
                let (lanes, _) = bytes.as_chunks::<{ size_of::<Lane>() }>();
                measured[variant].output = lanes
                    .iter()
                    .map(|b| bytemuck::pod_read_unaligned(b))
                    .collect();
            }
        }
    }
    Ok(measured)
}

fn summary(times: &mut [f64]) -> Value {
    times.sort_by(f64::total_cmp);
    let at = |share: usize| times[(times.len() - 1) * share / 100];
    json!({"median_ms": at(50), "p5_ms": at(5), "p95_ms": at(95), "min_ms": at(0), "samples": times.len()})
}

/// Number of lanes that need the carry, after a check of all outputs.
fn check(variants: &[Measured]) -> Result<usize> {
    let bits = |lane: &Lane| (lane.cell, lane.fraction.map(f32::to_bits));
    let [former, conditional, select] = variants else {
        anyhow::bail!("three variants expected");
    };
    let mut carried = 0;
    for ((old, new), branchless) in former
        .output
        .iter()
        .zip(&conditional.output)
        .zip(&select.output)
    {
        ensure!(bits(new) == bits(branchless), "the two carries differ");
        ensure!(
            new.fraction.iter().all(|f| (0.0..1.0).contains(f)),
            "a stored fraction is not below one"
        );
        if old.fraction.iter().all(|f| *f < 1.0) {
            ensure!(bits(old) == bits(new), "a valid position changed");
        } else {
            carried += 1;
        }
    }
    Ok(carried)
}

fn main() -> Result<()> {
    let path = std::env::args().nth(1).context("usage: <report.json>")?;
    let gpu = pollster::block_on(Gpu::open())?;
    let production = production_split()?;
    let variants = [
        ("former", FORMER),
        ("conditional", CONDITIONAL),
        ("select", production.as_str()),
    ];
    let pipelines = variants.map(|(_, split)| gpu.pipeline(split));
    let inputs = [
        ("no_crossing", 0.2, 0.0),
        ("ordinary", 0.0, 0.0),
        ("half_of_the_lanes_carry", 0.0, 0.5),
        ("all_lanes_carry", 0.0, 1.0),
    ];
    let mut results = serde_json::Map::new();
    for (name, margin, share) in inputs {
        let mut measured = measure(&gpu, &pipelines, &input(margin, share))?;
        let carried = check(&measured)?;
        let mut row = json!({"lanes_with_a_carry": carried});
        for ((variant, _), measured) in variants.iter().zip(&mut measured) {
            row[*variant] = summary(&mut measured.times_ms);
        }
        println!("{name}: {row}");
        results.insert(name.into(), row);
    }
    let report = json!({
        "schema": "flexpart-gpu.cell-fraction-probe.v1", "issue": 538, "lanes": LANES,
        "adapter": {"name": gpu.adapter.name, "backend": format!("{:?}", gpu.adapter.backend), "driver": gpu.adapter.driver_info},
        "warm_up_rounds": WARM_UP_ROUNDS, "order": "rotated in every round",
        "outputs": "both carries are bit-identical, and equal to the former output of every lane without a carry",
        "inputs": results});
    std::fs::write(path, serde_json::to_string_pretty(&report)? + "\n")?;
    Ok(())
}
