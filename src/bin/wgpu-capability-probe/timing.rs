//! The few costs that a recommendation of the #601 report depends on.
//!
//! Device times are timestamps around one compute pass. The variants of a group take turns, so
//! a drift of the device clock reaches all of them alike. Every group checks the results of
//! the variants that it compares, except the arithmetic chain and the plain `u32` sums.

use crate::device::{adapter, identity, instance, open, ProbeDevice};
use anyhow::{ensure, Context, Result};
use bytemuck::cast_slice;
use serde_json::{json, Value};
use std::time::{Duration, Instant};
use wgpu::Features;

/// Particles per dispatch, as in the V3 transport benchmark.
const PARTICLES: usize = 1_000_000;
const WORKGROUP: usize = 64;
const SAMPLES: usize = 15;
const DISPATCHES_PER_SAMPLE: u32 = 8;
const WARM_UP: Duration = Duration::from_secs(2);
/// Columns of the stage B domain (121 x 81), the smallest useful number of sort keys.
const COLUMNS: u32 = 9_801;
/// Elements of one scan block.
const BLOCK: usize = 256;

/// Writes a value to a slot. Both come from the immediate data of the dispatch.
pub const IMMEDIATE_KERNEL: &str = "
struct Data { slot: u32, value: u32, unused: vec2<u32> };
var<immediate> data: Data;
@group(0) @binding(0) var<storage, read_write> target_words: array<u32>;
@compute @workgroup_size(1) fn main() { target_words[data.slot] = data.value; }";

struct Variant {
    name: &'static str,
    pipeline: wgpu::ComputePipeline,
    bindings: wgpu::BindGroup,
    groups: u32,
    samples_ms: Vec<f64>,
}

fn median(values: &[f64]) -> f64 {
    let mut sorted = values.to_vec();
    sorted.sort_by(f64::total_cmp);
    sorted[sorted.len() / 2]
}

struct Clock {
    queries: wgpu::QuerySet,
    resolved: wgpu::Buffer,
    period_ns: f64,
}

impl Clock {
    fn new(probe: &ProbeDevice) -> Self {
        Self {
            queries: probe.device.create_query_set(&wgpu::QuerySetDescriptor {
                label: None,
                ty: wgpu::QueryType::Timestamp,
                count: 2,
            }),
            resolved: probe.device.create_buffer(&wgpu::BufferDescriptor {
                label: None,
                size: 16,
                usage: wgpu::BufferUsages::QUERY_RESOLVE | wgpu::BufferUsages::COPY_SRC,
                mapped_at_creation: false,
            }),
            period_ns: f64::from(probe.queue.get_timestamp_period()),
        }
    }

    /// Device time of one dispatch in milliseconds, averaged over `dispatches`.
    fn measure(&self, probe: &ProbeDevice, variant: &Variant, dispatches: u32) -> Result<f64> {
        let mut encoder = probe
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        {
            let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
                label: None,
                timestamp_writes: Some(wgpu::ComputePassTimestampWrites {
                    query_set: &self.queries,
                    beginning_of_pass_write_index: Some(0),
                    end_of_pass_write_index: Some(1),
                }),
            });
            pass.set_pipeline(&variant.pipeline);
            pass.set_bind_group(0, &variant.bindings, &[]);
            for _ in 0..dispatches {
                pass.dispatch_workgroups(variant.groups, 1, 1);
            }
        }
        encoder.resolve_query_set(&self.queries, 0..2, &self.resolved, 0);
        let submission = probe.submit(encoder.finish())?;
        probe.wait(submission)?;
        let ticks: Vec<u64> = bytemuck::pod_collect_to_vec(&probe.download(&self.resolved)?);
        let elapsed = ticks[1]
            .checked_sub(ticks[0])
            .context("timestamps run backwards")?;
        ensure!(elapsed > 0, "the timestamps did not advance");
        Ok(elapsed as f64 * self.period_ns / 1e6 / f64::from(dispatches))
    }

    fn compare(&self, probe: &ProbeDevice, variants: &mut [Variant]) -> Result<Vec<Value>> {
        let begin = Instant::now();
        while begin.elapsed() < WARM_UP {
            for variant in &*variants {
                self.measure(probe, variant, 1)?;
            }
        }
        for _ in 0..SAMPLES {
            for variant in &mut *variants {
                let elapsed = self.measure(probe, variant, DISPATCHES_PER_SAMPLE)?;
                variant.samples_ms.push(elapsed);
            }
        }
        let first = median(&variants[0].samples_ms);
        Ok(variants
            .iter()
            .map(|variant| {
                let middle = median(&variant.samples_ms);
                println!("{}: {middle:.3} ms ({:.2})", variant.name, middle / first);
                json!({
                    "variant": variant.name, "median_ms": middle, "relative": middle / first,
                    "min_ms": variant.samples_ms.iter().copied().fold(f64::INFINITY, f64::min),
                    "max_ms": variant.samples_ms.iter().copied().fold(0.0, f64::max),
                })
            })
            .collect())
    }
}

fn variant(
    probe: &ProbeDevice,
    name: &'static str,
    source: &str,
    buffers: &[wgpu::Buffer],
    workgroup: usize,
) -> Result<Variant> {
    let pipeline = probe.pipeline(source).with_context(|| name)?;
    let bindings = probe.bind(&pipeline, buffers);
    let groups = u32::try_from(PARTICLES.div_ceil(workgroup))?;
    Ok(Variant {
        name,
        pipeline,
        bindings,
        groups,
        samples_ms: Vec::new(),
    })
}

/// One position update per particle, and a pure arithmetic chain.
fn floating_point(probe: &ProbeDevice, clock: &Clock) -> Result<Value> {
    const CHAIN_LENGTH: usize = 64;
    let kernel = |types: &str, body: &str| {
        format!(
            "enable wgpu_f64;
@group(0) @binding(0) var<storage, read_write> state: array<{types}>;
@group(0) @binding(1) var<storage, read_write> delta: array<f32>;
@compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id: vec3<u32>) {{
    let i = id.x; if (i >= {PARTICLES}u) {{ return; }}
    {body}
}}"
        )
    };
    let split = "struct Split { cell: i32, fraction: f32 };\n";
    let deltas: Vec<f32> = (0..PARTICLES).map(|i| (i % 1000) as f32 * 1e-4).collect();
    let deltas = probe.upload(cast_slice(&deltas));
    let mut updates = Vec::new();
    let mut chains = Vec::new();
    let mut states = Vec::new();
    for (name, types, bytes, body) in [
        ("update f32", "f32", 4, "state[i] += delta[i];"),
        (
            "update split i32 + f32",
            "Split",
            8,
            "let sum = state[i].fraction + delta[i]; let carry = floor(sum);
             state[i] = Split(state[i].cell + i32(carry), sum - carry);",
        ),
        (
            "update split state, f64 arithmetic",
            "Split",
            8,
            "let sum = f64(state[i].fraction) + f64(delta[i]); let carry = floor(sum);
             state[i] = Split(state[i].cell + i32(carry), f32(sum - carry));",
        ),
        ("update f64", "f64", 8, "state[i] += f64(delta[i]);"),
    ] {
        let source = kernel(types, body);
        let source = if types == "Split" {
            source.replacen(
                "enable wgpu_f64;\n",
                &format!("enable wgpu_f64;\n{split}"),
                1,
            )
        } else {
            source
        };
        let state = probe.upload(&vec![0; bytes * PARTICLES]);
        states.push((name, types, state.clone()));
        updates.push(variant(
            probe,
            name,
            &source,
            &[state, deltas.clone()],
            WORKGROUP,
        )?);
    }
    for (name, types, bytes) in [("chain f32", "f32", 4), ("chain f64", "f64", 8)] {
        // Without a loop: its counter and the bound that wgpu adds cost more than an f32 step.
        let steps = "x = x * a + b; ".repeat(CHAIN_LENGTH);
        let body = format!(
            "let a = {types}(0.99); let b = {types}(delta[i]); var x = state[i];
             {steps} state[i] = x;"
        );
        let state = probe.upload(&vec![0; bytes * PARTICLES]);
        chains.push(variant(
            probe,
            name,
            &kernel(types, &body),
            &[state, deltas.clone()],
            WORKGROUP,
        )?);
    }
    let update_rows = clock.compare(probe, &mut updates)?;
    Ok(json!({
        "particles": PARTICLES, "chain_length": CHAIN_LENGTH,
        "position_update": update_rows,
        "largest_distance_from_f64_cells": distances_from_f64(probe, &states)?,
        "arithmetic_chain": clock.compare(probe, &mut chains)?,
    }))
}

/// Every update variant ran equally often, so the `f64` state is the reference of the others.
fn distances_from_f64(
    probe: &ProbeDevice,
    states: &[(&'static str, &'static str, wgpu::Buffer)],
) -> Result<Value> {
    /// Far above the rounding of a few hundred `f32` additions, far below one lost addition.
    const LIMIT_CELLS: f64 = 0.02;
    let positions = states
        .iter()
        .map(|(name, types, state)| {
            let bytes = probe.download(state)?;
            let cells: Vec<f64> = match *types {
                "f64" => bytemuck::pod_collect_to_vec(&bytes),
                "f32" => bytemuck::pod_collect_to_vec::<u8, f32>(&bytes)
                    .into_iter()
                    .map(f64::from)
                    .collect(),
                _ => bytemuck::pod_collect_to_vec::<u8, [u32; 2]>(&bytes)
                    .into_iter()
                    .map(|[cell, part]| {
                        f64::from(cell.cast_signed()) + f64::from(f32::from_bits(part))
                    })
                    .collect(),
            };
            Ok((*name, cells))
        })
        .collect::<Result<Vec<_>>>()?;
    let (_, reference) = positions.last().context("no update variant")?;
    ensure!(
        reference.last().is_some_and(|&cells| cells > 1.0),
        "the particles did not move"
    );
    let mut report = serde_json::Map::new();
    for (name, cells) in &positions[..positions.len() - 1] {
        let largest = cells
            .iter()
            .zip(reference)
            .map(|(a, b)| (a - b).abs())
            .fold(0.0, f64::max);
        ensure!(largest < LIMIT_CELLS, "{name}: {largest} cells from f64");
        report.insert((*name).into(), json!(largest));
    }
    Ok(Value::Object(report))
}

/// Mass per cell with 32-bit atomics, a 64-bit pair of them, and 64-bit atomics.
fn accumulation(probe: &ProbeDevice, clock: &Clock) -> Result<Value> {
    // A value that differs between particles, so that a driver cannot merge equal additions.
    let mass = |particle: usize| 0x0123_4567 + (particle & 0xffff) as u64;
    let dispatch: u64 = (0..PARTICLES).map(mass).sum();
    let mut report = Vec::new();
    // Hashed cells have no order in memory. The point release puts every particle in one cell.
    for (distribution, cell) in [
        ("scattered", "((i * 2654435761u) >> 8u) % CELLS"),
        ("one cell", "0u"),
    ] {
        let kernel = |element: &str, body: &str| {
            format!(
                "const CELLS: u32 = {COLUMNS}u;
@group(0) @binding(0) var<storage, read_write> sums: array<{element}>;
@compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id: vec3<u32>) {{
    let i = id.x; if (i >= {PARTICLES}u) {{ return; }}
    let cell = {cell};
    let mass = 0x01234567u + (i & 0xffffu);
    {body}
}}"
            )
        };
        let mut variants = Vec::new();
        let mut sums = Vec::new();
        for (name, element, body) in [
            (
                "atomic u32, can overflow",
                "atomic<u32>",
                "atomicAdd(&sums[cell], mass);",
            ),
            (
                "u32 pair with carry",
                "array<atomic<u32>, 2>",
                "let before = atomicAdd(&sums[cell][0], mass);
                 if (before + mass < before) { atomicAdd(&sums[cell][1], 1u); }",
            ),
            (
                "atomic u64",
                "atomic<u64>",
                "atomicAdd(&sums[cell], u64(mass));",
            ),
        ] {
            let buffer = probe.upload(&vec![0; 8 * COLUMNS as usize]);
            sums.push(buffer.clone());
            variants.push(variant(
                probe,
                name,
                &kernel(element, body),
                &[buffer],
                WORKGROUP,
            )?);
        }
        let rows = clock.compare(probe, &mut variants)?;
        // Every dispatch adds the same total, so both 64-bit sums must be multiples of it.
        for buffer in &sums[1..] {
            let cells: Vec<u64> = bytemuck::pod_collect_to_vec(&probe.download(buffer)?);
            let total: u64 = cells.iter().sum();
            ensure!(
                total > 0 && total.is_multiple_of(dispatch),
                "{distribution}: mass is missing"
            );
        }
        report.push(json!({"distribution": distribution, "variants": rows}));
    }
    Ok(json!({"particles": PARTICLES, "cells": COLUMNS, "distributions": report}))
}

/// Exclusive prefix sums of blocks of 256 words: the core of a radix or counting sort.
fn block_scan(probe: &ProbeDevice, clock: &Clock) -> Result<Value> {
    let head = format!(
        "@group(0) @binding(0) var<storage, read_write> v: array<u32>;
@group(0) @binding(1) var<storage, read_write> r: array<u32>;
var<workgroup> w: array<u32, {BLOCK}>;\n"
    );
    // Sklansky scan. Each of the eight rounds needs one workgroup barrier.
    let portable = format!(
        "{head}@compute @workgroup_size({BLOCK}) fn main(@builtin(local_invocation_index) lane: u32,
        @builtin(workgroup_id) group: vec3<u32>) {{
    let i = group.x * {BLOCK}u + lane;
    w[lane] = v[i];
    workgroupBarrier();
    for (var half = 1u; half < {BLOCK}u; half *= 2u) {{
        if ((lane & half) != 0u) {{ w[lane] += w[(lane & ~(2u * half - 1u)) + half - 1u]; }}
        workgroupBarrier();
    }}
    if (lane == 0u) {{ r[i] = 0u; }} else {{ r[i] = w[lane - 1u]; }}
}}"
    );
    // Works for every subgroup size as long as the subgroups are full. The element follows from
    // the subgroup, not from the local index, because WGSL does not relate the two.
    let subgroup = format!(
        "{head}@compute @workgroup_size({BLOCK}) fn main(@builtin(workgroup_id) group: vec3<u32>,
        @builtin(subgroup_size) size: u32, @builtin(subgroup_id) subgroup: u32,
        @builtin(subgroup_invocation_id) lane: u32) {{
    let i = group.x * {BLOCK}u + subgroup * size + lane;
    let x = v[i];
    let before = subgroupExclusiveAdd(x);
    let total = subgroupAdd(x);
    if (lane == 0u) {{ w[subgroup] = total; }}
    workgroupBarrier();
    var base = 0u;
    for (var other = 0u; other < subgroup; other++) {{ base += w[other]; }}
    r[i] = base + before;
}}"
    );
    let count = PARTICLES.div_ceil(BLOCK) * BLOCK;
    let input: Vec<u32> = (0..count as u32)
        .map(|i| i.wrapping_mul(2_654_435_761) >> 20)
        .collect();
    let host: Vec<u32> = input
        .chunks(BLOCK)
        .flat_map(|block| {
            block.iter().scan(0u32, |sum, &value| {
                let before = *sum;
                *sum += value;
                Some(before)
            })
        })
        .collect();
    let source = probe.upload(cast_slice(&input));
    let mut variants = Vec::new();
    let mut results = Vec::new();
    for (name, kernel) in [
        ("scan with workgroup barriers", portable),
        ("scan with subgroups", subgroup),
    ] {
        let result = probe.upload(&vec![0xff; 4 * count]);
        results.push(result.clone());
        variants.push(variant(
            probe,
            name,
            &kernel,
            &[source.clone(), result],
            BLOCK,
        )?);
    }
    let rows = clock.compare(probe, &mut variants)?;
    for (result, variant) in results.iter().zip(&variants) {
        let device: Vec<u32> = bytemuck::pod_collect_to_vec(&probe.download(result)?);
        ensure!(device == host, "{}: wrong prefix sums", variant.name);
    }
    Ok(json!({"words": count, "block": BLOCK, "variants": rows}))
}

/// The immediate kernel with its data in a uniform buffer instead.
fn uniform_pipeline(probe: &ProbeDevice, has_dynamic_offset: bool) -> wgpu::ComputePipeline {
    let source = IMMEDIATE_KERNEL.replace(
        "var<immediate> data",
        "@group(0) @binding(1) var<uniform> data",
    );
    let entry = |binding, ty, has_dynamic_offset| wgpu::BindGroupLayoutEntry {
        binding,
        visibility: wgpu::ShaderStages::COMPUTE,
        ty: wgpu::BindingType::Buffer {
            ty,
            has_dynamic_offset,
            min_binding_size: None,
        },
        count: None,
    };
    let storage = wgpu::BufferBindingType::Storage { read_only: false };
    let uniform = wgpu::BufferBindingType::Uniform;
    let device = &probe.device;
    let bindings = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
        label: None,
        entries: &[
            entry(0, storage, false),
            entry(1, uniform, has_dynamic_offset),
        ],
    });
    let layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
        label: None,
        bind_group_layouts: &[Some(&bindings)],
        immediate_size: 0,
    });
    device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
        label: None,
        layout: Some(&layout),
        module: &device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: None,
            source: wgpu::ShaderSource::Wgsl(source.into()),
        }),
        entry_point: Some("main"),
        compilation_options: wgpu::PipelineCompilationOptions::default(),
        cache: None,
    })
}

fn bind_uniform(
    probe: &ProbeDevice,
    pipeline: &wgpu::ComputePipeline,
    target: &wgpu::Buffer,
    data: wgpu::BindingResource<'_>,
) -> wgpu::BindGroup {
    probe.device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: None,
        layout: &pipeline.get_bind_group_layout(0),
        entries: &[
            wgpu::BindGroupEntry {
                binding: 0,
                resource: target.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 1,
                resource: data,
            },
        ],
    })
}

/// Host time per dispatch to give it 16 bytes of parameters.
fn parameters(probe: &ProbeDevice) -> Result<Value> {
    const DISPATCHES: u32 = 2_000;
    const PATHS: [&str; 3] = [
        "new buffer and bind group",
        "one buffer, dynamic offsets",
        "immediates",
    ];
    let target = probe.upload(&vec![0; 4 * DISPATCHES as usize]);
    let pipelines = [
        uniform_pipeline(probe, false),
        uniform_pipeline(probe, true),
        probe.pipeline(IMMEDIATE_KERNEL)?,
    ];
    let stride = probe.device.limits().min_uniform_buffer_offset_alignment;
    let ring = probe.device.create_buffer(&wgpu::BufferDescriptor {
        label: None,
        size: u64::from(stride * DISPATCHES),
        usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
        mapped_at_creation: false,
    });
    let part = wgpu::BufferBinding {
        buffer: &ring,
        offset: 0,
        size: std::num::NonZeroU64::new(16),
    };
    let ring_group = bind_uniform(
        probe,
        &pipelines[1],
        &target,
        wgpu::BindingResource::Buffer(part),
    );
    let immediate_group = probe.bind(&pipelines[2], std::slice::from_ref(&target));

    let mut samples = [const { Vec::new() }; 3];
    for round in 0..=SAMPLES as u32 {
        for path in 0..PATHS.len() {
            let data = |slot: u32| [slot, slot ^ (round * 3 + path as u32), 0, 0];
            let begin = Instant::now();
            let mut encoder = probe
                .device
                .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
            if path == 1 {
                let mut words = vec![0u32; (stride * DISPATCHES / 4) as usize];
                for slot in 0..DISPATCHES {
                    let at = (slot * stride / 4) as usize;
                    words[at..at + 4].copy_from_slice(&data(slot));
                }
                probe.queue.write_buffer(&ring, 0, cast_slice(&words));
            }
            for slot in 0..DISPATCHES {
                // Production opens a pass for each operator, so this loop does the same.
                let fresh = (path == 0).then(|| {
                    let buffer = wgpu::util::DeviceExt::create_buffer_init(
                        &probe.device,
                        &wgpu::util::BufferInitDescriptor {
                            label: None,
                            contents: cast_slice(&data(slot)),
                            usage: wgpu::BufferUsages::UNIFORM,
                        },
                    );
                    bind_uniform(probe, &pipelines[0], &target, buffer.as_entire_binding())
                });
                let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor::default());
                pass.set_pipeline(&pipelines[path]);
                match &fresh {
                    Some(group) => pass.set_bind_group(0, group, &[]),
                    None if path == 1 => pass.set_bind_group(0, &ring_group, &[slot * stride]),
                    None => {
                        pass.set_bind_group(0, &immediate_group, &[]);
                        pass.set_immediates(0, cast_slice(&data(slot)));
                    }
                }
                pass.dispatch_workgroups(1, 1, 1);
            }
            let submission = probe.submit(encoder.finish())?;
            let host_us = begin.elapsed().as_secs_f64() * 1e6 / f64::from(DISPATCHES);
            probe.wait(submission)?;
            let words: Vec<u32> = bytemuck::pod_collect_to_vec(&probe.download(&target)?);
            ensure!(
                words
                    .iter()
                    .zip(0..)
                    .all(|(&word, slot)| word == data(slot)[1]),
                "{}: wrong parameters",
                PATHS[path]
            );
            // The first round fills caches and pools.
            if round > 0 {
                samples[path].push(host_us);
            }
        }
    }
    let rows: Vec<_> = PATHS
        .iter()
        .zip(&samples)
        .map(|(name, samples)| {
            println!("{name}: {:.2} us", median(samples));
            json!({"path": name, "median_host_us_per_dispatch": median(samples)})
        })
        .collect();
    Ok(json!({"dispatches": DISPATCHES, "bytes": 16, "paths": rows}))
}

/// Whether a second thread can submit while the first one waits for the device.
/// The wgpu 24 counterpart runs the same kernel (raw evidence of the report).
fn submit_while_waiting(probe: &ProbeDevice) -> Result<Value> {
    const LONG_WORK_S: f64 = 0.4;
    let kernel = "@group(0) @binding(0) var<storage, read_write> v: array<u32>;
@compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id: vec3<u32>) {
  var x = v[id.x]; for (var i = 0u; i < 20000u; i++) { x = x * 1664525u + 1013904223u; } v[id.x] = x; }";
    let pipeline = probe.pipeline(kernel)?;
    let bindings = probe.bind(&pipeline, &[probe.upload(&vec![0; 4 * 64 * 4096])]);
    let work = |passes: u32| {
        let mut encoder = probe
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        for _ in 0..passes {
            let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor::default());
            pass.set_pipeline(&pipeline);
            pass.set_bind_group(0, &bindings, &[]);
            pass.dispatch_workgroups(4096, 1, 1);
        }
        encoder.finish()
    };
    let begin = Instant::now();
    probe.wait(probe.submit(work(4))?)?;
    let passes = (LONG_WORK_S / (begin.elapsed().as_secs_f64() / 4.0)).ceil() as u32;
    let mut rows = Vec::new();
    for _ in 0..5 {
        let small = probe
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default())
            .finish();
        let begin = Instant::now();
        let long = probe.submit(work(passes.clamp(1, 4000)))?;
        let (submit, done) = std::thread::scope(|scope| -> Result<_> {
            let waiter = scope.spawn(|| probe.wait(long).map(|()| begin.elapsed()));
            std::thread::sleep(Duration::from_millis(100));
            let start = Instant::now();
            probe.submit(small)?;
            let submit = start.elapsed();
            Ok((submit, waiter.join().expect("waiting thread")?))
        })?;
        rows.push(json!({"submit_ms": submit.as_secs_f64() * 1e3, "device_work_ms": done.as_secs_f64() * 1e3}));
    }
    println!("submit while waiting: {rows:?}");
    Ok(json!(rows))
}

pub fn run() -> Result<Value> {
    let instance = instance(wgpu::MemoryBudgetThresholds::default())?;
    let adapter = adapter(&instance)?;
    let timed = |features: Features,
                 group: &dyn Fn(&ProbeDevice, &Clock) -> Result<Value>|
     -> Result<Value> {
        let Some(probe) = open(&adapter, features | Features::TIMESTAMP_QUERY)? else {
            return Ok(json!("unsupported"));
        };
        group(&probe, &Clock::new(&probe))
    };
    let int64 = Features::SHADER_INT64 | Features::SHADER_INT64_ATOMIC_ALL_OPS;
    Ok(json!({
        "adapter": identity(&adapter), "samples": SAMPLES, "dispatches_per_sample": DISPATCHES_PER_SAMPLE,
        "floating_point": timed(Features::SHADER_F64, &floating_point)?,
        "accumulation": timed(int64, &accumulation)?,
        "block_scan": timed(Features::SUBGROUP, &block_scan)?,
        "parameters": timed(Features::IMMEDIATES, &|probe, _| parameters(probe))?,
        "submit_while_waiting": timed(Features::empty(), &|probe, _| submit_while_waiting(probe))?,
    }))
}
