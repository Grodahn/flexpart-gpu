//! Device cost of one vertical Petterssen update per particle on resident records.

use crate::cases;
use crate::device::{download, upload, Kernel};
use crate::heights::{Height, ALL};
use anyhow::{ensure, Result};
use flexpart_gpu::gpu::{dispatch_1d, GpuContext};
use flexpart_gpu::particles::Particle;
use serde_json::{json, Value};
use std::path::Path;
use std::time::{Duration, Instant};
use wgpu::{BufferBindingType as Binding, BufferUsages as Usage};

pub const KERNEL: &str = include_str!("benchmark.wgsl");
const PARTICLES: u32 = 1_000_000;
const WORKGROUP: u32 = 64;
/// Updates per submission; even, so that every sample ends near its first state.
const UPDATES: u32 = 32;
const SAMPLES: usize = 12;
const WARM_UP: Duration = Duration::from_secs(4);
const STEP_S: f32 = 900.0;
/// Endpoint wind of the update as a share of the start wind.
const SECOND_STAGE: f32 = 0.75;
/// Vertical wind amplitude [m/s]: up to 18 m per step.
const WIND_M_S: f32 = 0.02;
/// Amplitude [m/s] of the edge input: every step stays below 2 mm.
const EDGE_WIND_M_S: f32 = 2.0e-6;
const MARGIN_M: f32 = 0.03;
/// Lanes compared with the host emulation.
const CHECKED: usize = 4096;
const PARTICLE_WORDS: usize = Particle::GPU_SIZE / 4;
const HEIGHT_WORD: usize = 2;
/// `time_split`, which no production kernel reads or writes.
const SECOND_HEIGHT_WORD: usize = 19;
/// `cell_y`, next to the first height words; its content is not needed in this kernel.
const ADJACENT_HEIGHT_WORD: usize = 4;

#[derive(Clone, Copy, PartialEq)]
enum Input {
    /// Heights over 20 km and displacements of metres.
    Ordinary,
    /// Heights within 1 mm of a metre edge, so about half of the updates carry or borrow.
    Edge,
    /// The ordinary input with the second height word in the first 32 bytes of the record, as a
    /// reordered layout would place it.
    OrdinaryAdjacent,
}

impl Input {
    fn name(self) -> &'static str {
        match self {
            Self::Ordinary => "ordinary",
            Self::Edge => "edge",
            Self::OrdinaryAdjacent => "ordinary_adjacent_words",
        }
    }

    fn second_height_word(self) -> usize {
        match self {
            Self::OrdinaryAdjacent => ADJACENT_HEIGHT_WORD,
            _ => SECOND_HEIGHT_WORD,
        }
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Work {
    Update,
    SampleProjected,
    SampleNative,
}

struct Run {
    height: Height,
    input: Input,
    work: Work,
    kernel: Kernel,
    groups: [wgpu::BindGroup; 2],
    samples_ms: Vec<f64>,
}

/// Uniform value in [0, 1) of one lane (integer hash, no shared state).
fn hash(lane: u32, stream: u32) -> f32 {
    let mut x = lane.wrapping_mul(0x9E37_79B9) ^ stream.wrapping_mul(0x85EB_CA6B);
    for multiplier in [0x7FEB_352D, 0x846C_A68B] {
        x = (x ^ (x >> 15)).wrapping_mul(multiplier);
    }
    (x >> 8) as f32 / 16_777_216.0
}

fn start(lane: u32, input: Input) -> (f64, f32) {
    let (height, wind) = (hash(lane, 1), 2.0 * hash(lane, 2) - 1.0);
    match input {
        Input::Ordinary | Input::OrdinaryAdjacent => {
            (f64::from(50.0 + height * 19_900.0), wind * WIND_M_S)
        }
        Input::Edge => {
            let edge = f64::from((100.0 + height * 8000.0).floor());
            (
                edge + f64::from(hash(lane, 3) - 0.5) * 0.002,
                wind * EDGE_WIND_M_S,
            )
        }
    }
}

fn particles(height: Height, input: Input) -> Vec<Particle> {
    (0..PARTICLES)
        .map(|lane| {
            let (z, wind) = start(lane, input);
            let words = height.encode(z);
            let mut particle: Particle = bytemuck::Zeroable::zeroed();
            particle.flags = 1;
            particle.vel_w = wind;
            particle.pos_z = f32::from_bits(words[0]);
            if height.words() == 2 {
                if input == Input::OrdinaryAdjacent {
                    particle.cell_y = words[1].cast_signed();
                } else {
                    particle.time_split = words[1].cast_signed();
                }
            }
            particle
        })
        .collect()
}

/// Exchange the places of `cell_y` and the second height word in the WGSL record.
fn with_adjacent_words(kernel: &str) -> Result<String> {
    let (cell, second) = ("cell_y: i32", "height_second: u32");
    ensure!(
        kernel.matches(cell).count() == 1 && kernel.matches(second).count() == 1,
        "unexpected particle record"
    );
    Ok(kernel
        .replace(cell, "@SECOND@")
        .replace(second, cell)
        .replace("@SECOND@", second))
}

/// Uniform block of `benchmark.wgsl` for one signed step.
fn parameters(height: Height, levels: &[f32], dt: f32) -> Result<Vec<u32>> {
    let top = levels[levels.len() - 1];
    let mut words = Vec::new();
    for value in [top, top - MARGIN_M, 0.0] {
        words.extend(height.encode(f64::from(value)));
    }
    words.extend([dt.to_bits(), SECOND_STAGE.to_bits(), PARTICLES]);
    words.extend([u32::try_from(levels.len())?, 0, 0]);
    Ok(words)
}

fn submit(context: &GpuContext, run: &Run, updates: u32) -> f64 {
    let mut encoder = context
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    {
        let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor::default());
        pass.set_pipeline(&run.kernel.pipeline);
        for update in 0..updates {
            pass.set_bind_group(0, &run.groups[update as usize % 2], &[]);
            dispatch_1d(&mut pass, PARTICLES, WORKGROUP);
        }
    }
    let commands = encoder.finish();
    let begin = Instant::now();
    context.queue.submit(Some(commands));
    let _ = context.device.poll(wgpu::Maintain::Wait);
    begin.elapsed().as_secs_f64() * 1e3
}

/// Largest height difference [m] between one device update and the host emulation. The device may
/// contract `h + w * dt`, so equal bits are not required.
fn check_first_update(before: &[u32], after: &[u32], height: Height, input: Input) -> Result<f64> {
    let words = |record: &[u32]| [record[HEIGHT_WORD], record[input.second_height_word()]];
    let mut largest = 0.0_f64;
    let mut moved = 0;
    for (old, new) in before
        .chunks(PARTICLE_WORDS)
        .zip(after.chunks(PARTICLE_WORDS))
    {
        let w0 = f32::from_bits(old[12]);
        let mut state = words(old);
        if height.words() == 1 {
            state[1] = 0;
        }
        state = height.add(state, w0 * STEP_S);
        state = height.add(state, ((w0 * SECOND_STAGE - w0) * 0.5) * STEP_S);
        largest = largest.max((height.decode(words(new)) - height.decode(state)).abs());
        moved += usize::from(words(new) != words(old));
    }
    ensure!(
        moved > CHECKED / 2,
        "{}: the update did not run",
        height.name()
    );
    ensure!(
        largest < 0.005,
        "{}: update differs by {largest} m",
        height.name()
    );
    Ok(largest)
}

fn median(values: &[f64]) -> f64 {
    let mut sorted = values.to_vec();
    sorted.sort_by(f64::total_cmp);
    f64::midpoint(sorted[(sorted.len() - 1) / 2], sorted[sorted.len() / 2])
}

fn build(context: &GpuContext, levels: &[f32]) -> Result<(Vec<Run>, Vec<Value>)> {
    let mut runs = Vec::new();
    let mut checks = Vec::new();
    for input in [Input::Ordinary, Input::Edge, Input::OrdinaryAdjacent] {
        for height in ALL {
            let measured = match input {
                Input::Ordinary => true,
                Input::Edge => {
                    matches!(height, Height::MetreSplit | Height::MetreSplitBranched)
                }
                Input::OrdinaryAdjacent => height == Height::MetreSplit,
            };
            if !measured {
                continue;
            }
            let records = particles(height, input);
            let buffer = upload(context, bytemuck::cast_slice(&records), Usage::STORAGE);
            let mut level_words = Vec::new();
            for (index, &level) in levels.iter().enumerate() {
                level_words.extend(height.encode(f64::from(level)));
                level_words.extend([level.to_bits(), (index as f32 * 0.1).to_bits()]);
            }
            let level_buffer = upload(context, bytemuck::cast_slice(&level_words), Usage::STORAGE);
            let uniforms = [STEP_S, -STEP_S].map(|dt| parameters(height, levels, dt));
            let mut kinds = vec![Work::Update];
            if input != Input::Edge && height != Height::MetreSplitBranched {
                kinds.push(Work::SampleProjected);
                if matches!(height, Height::MetreSplit | Height::FixedPoint) {
                    kinds.push(Work::SampleNative);
                }
            }
            for work in kinds {
                let sample = match work {
                    Work::Update => "",
                    Work::SampleProjected => "particles[lane].turb_w = sample_projected(h);",
                    Work::SampleNative => "particles[lane].turb_w = sample_native(h);",
                };
                let mut kernel = KERNEL.replace("//SAMPLE", sample);
                if input == Input::OrdinaryAdjacent {
                    kernel = with_adjacent_words(&kernel)?;
                }
                let source = [height.wgsl(), &kernel].concat();
                let bindings = [
                    Binding::Storage { read_only: false },
                    Binding::Storage { read_only: true },
                    Binding::Uniform,
                ];
                let kernel = Kernel::new(context, height.name(), &source, &bindings);
                let mut groups = Vec::new();
                for uniform in &uniforms {
                    let Ok(words) = uniform else {
                        anyhow::bail!("invalid parameters");
                    };
                    let uniform = upload(context, bytemuck::cast_slice(words), Usage::UNIFORM);
                    groups.push(kernel.bind(context, &[&buffer, &level_buffer, &uniform]));
                }
                let [forward, backward] = <[_; 2]>::try_from(groups)
                    .map_err(|_| anyhow::anyhow!("two bind groups expected"))?;
                runs.push(Run {
                    height,
                    input,
                    work,
                    kernel,
                    groups: [forward, backward],
                    samples_ms: Vec::new(),
                });
            }
            let bytes = (CHECKED * Particle::GPU_SIZE) as u64;
            let before = download(context, &buffer, bytes)?;
            let first = runs
                .iter()
                .rev()
                .find(|run| run.height == height && run.input == input && run.work == Work::Update);
            submit(context, first.expect("the update run was just added"), 1);
            let after = download(context, &buffer, bytes)?;
            checks.push(json!({
                "candidate": height.name(), "input": input.name(), "lanes": CHECKED,
                "largest_difference_from_host_m": check_first_update(&before, &after, height, input)?,
            }));
        }
    }
    Ok((runs, checks))
}

pub fn run(context: &GpuContext) -> Result<Value> {
    let levels = cases::m1_levels(Path::new(env!("CARGO_MANIFEST_DIR")))?;
    let (mut runs, checks) = build(context, &levels)?;
    let begin = Instant::now();
    while begin.elapsed() < WARM_UP {
        for run in &runs {
            submit(context, run, 2);
        }
    }
    let empty: Vec<f64> = (0..SAMPLES).map(|_| submit(context, &runs[0], 0)).collect();
    // One sample per run and round: a drift of the device clock reaches all candidates alike.
    let count = runs.len();
    for round in 0..SAMPLES {
        for offset in 0..count {
            let run = &mut runs[(round * 5 + offset) % count];
            let elapsed = submit(context, run, UPDATES);
            run.samples_ms.push(elapsed / f64::from(UPDATES));
        }
    }
    let rows: Vec<_> = runs
        .iter()
        .map(|run| {
            let median_ms = median(&run.samples_ms);
            json!({
                "candidate": run.height.name(),
                "input": run.input.name(),
                "work": match run.work {
                    Work::Update => "update",
                    Work::SampleProjected => "update_and_projected_sample",
                    Work::SampleNative => "update_and_native_sample",
                },
                "ms_per_update": {
                    "median": median_ms,
                    "min": run.samples_ms.iter().copied().fold(f64::INFINITY, f64::min),
                    "max": run.samples_ms.iter().copied().fold(0.0, f64::max),
                    "samples": run.samples_ms,
                },
                "particle_updates_per_s": f64::from(PARTICLES) / median_ms * 1e3,
            })
        })
        .collect();
    Ok(json!({
        "particles": PARTICLES, "record_bytes": Particle::GPU_SIZE, "workgroup": WORKGROUP,
        "updates_per_sample": UPDATES, "samples": SAMPLES, "warm_up_s": WARM_UP.as_secs(),
        "empty_submission_ms": median(&empty), "function_checks": checks, "runs": rows,
    }))
}
