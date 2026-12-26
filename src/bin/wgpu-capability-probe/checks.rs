//! One small kernel per capability. The host knows every result word in advance.

use crate::device::{adapter, identity, instance, open, ProbeDevice};
use anyhow::{ensure, Result};
use bytemuck::cast_slice;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use wgpu::Features;

const INVOCATIONS: usize = 16_384;
const WORKGROUP: usize = 64;
const GROUPS: u32 = (INVOCATIONS / WORKGROUP) as u32;

/// Reproducible 64-bit words (`SplitMix64`).
fn words(count: usize, seed: u64) -> Vec<u64> {
    (1..=count as u64)
        .map(|index| {
            let mut word = seed.wrapping_add(index.wrapping_mul(0x9e37_79b9_7f4a_7c15));
            word = (word ^ (word >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
            word = (word ^ (word >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
            word ^ (word >> 31)
        })
        .collect()
}

/// Aligned words of a readback; the mapped bytes have no alignment of their own.
fn read<T: bytemuck::Pod>(bytes: &[u8]) -> Vec<T> {
    bytemuck::pod_collect_to_vec(bytes)
}

fn equal<T: PartialEq + std::fmt::Debug>(name: &str, device: &[T], host: &[T]) -> Result<()> {
    ensure!(device.len() == host.len(), "{name}: length differs");
    if let Some(at) = (0..host.len()).find(|&at| device[at] != host[at]) {
        anyhow::bail!("{name}[{at}]: device {:?}, host {:?}", device[at], host[at]);
    }
    Ok(())
}

/// Horizontal coordinates in cells, as #405 and the split X/Y state use them, and increments.
fn coordinates() -> (Vec<f64>, Vec<f64>) {
    let unit = |word: u64| (word >> 11) as f64 / (1u64 << 53) as f64;
    let positions = words(INVOCATIONS, 1).into_iter().map(|w| unit(w) * 1440.0);
    let increments = words(INVOCATIONS, 2)
        .into_iter()
        .zip(0..)
        .map(|(w, i)| (unit(w) - 0.5) * 10f64.powi(-(i % 10)));
    (positions.collect(), increments.collect())
}

fn f64_arithmetic(probe: &ProbeDevice) -> Result<Value> {
    const OPERATIONS: [&str; 8] = [
        "add", "subtract", "multiply", "divide", "sqrt", "floor", "to_f32", "fma",
    ];
    let (a, b) = coordinates();
    let results = vec![0f64; OPERATIONS.len() * INVOCATIONS];
    let source = "enable wgpu_f64;
@group(0) @binding(0) var<storage, read_write> a: array<f64>;
@group(0) @binding(1) var<storage, read_write> b: array<f64>;
@group(0) @binding(2) var<storage, read_write> r: array<f64>;
@compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id: vec3<u32>) {
    let x = a[id.x]; let y = b[id.x]; let o = 8u * id.x;
    r[o] = x + y; r[o + 1u] = x - y; r[o + 2u] = x * y; r[o + 3u] = x / y;
    r[o + 4u] = sqrt(x); r[o + 5u] = floor(x + y); r[o + 6u] = f64(f32(x)); r[o + 7u] = fma(x, y, x);
}";
    let buffers = probe.run(
        source,
        &[cast_slice(&a), cast_slice(&b), cast_slice(&results)],
        GROUPS,
    )?;
    let device: Vec<f64> = read(&buffers[2]);
    let mut largest = [0u64; OPERATIONS.len()];
    for (at, (&x, &y)) in a.iter().zip(&b).enumerate() {
        let host = [
            x + y,
            x - y,
            x * y,
            x / y,
            x.sqrt(),
            (x + y).floor(),
            f64::from(x as f32),
            x.mul_add(y, x),
        ];
        for (operation, expected) in host.into_iter().enumerate() {
            let actual = device[at * OPERATIONS.len() + operation];
            let distance = actual.to_bits().abs_diff(expected.to_bits());
            largest[operation] = largest[operation].max(distance);
        }
    }
    let ulps: BTreeMap<_, _> = OPERATIONS.into_iter().zip(largest).collect();
    ensure!(
        largest.iter().all(|&ulp| ulp <= 1),
        "f64 differs from the host: {ulps:?} ULP"
    );
    Ok(json!({"values_per_operation": INVOCATIONS, "largest_distance_ulp": ulps}))
}

/// Which built-in functions take `f64`. The compiler decides, so nothing is dispatched.
fn f64_builtins(probe: &ProbeDevice) -> Result<Value> {
    const ACCEPTED: [&str; 14] = [
        "abs(x)",
        "sign(x)",
        "min(x, x)",
        "max(x, x)",
        "clamp(x, x, x)",
        "floor(x)",
        "ceil(x)",
        "round(x)",
        "trunc(x)",
        "fract(x)",
        "sqrt(x)",
        "inverseSqrt(x)",
        "fma(x, x, x)",
        "mix(x, x, x)",
    ];
    const REJECTED: [&str; 18] = [
        "exp(x)",
        "exp2(x)",
        "log(x)",
        "log2(x)",
        "pow(x, x)",
        "sin(x)",
        "cos(x)",
        "tan(x)",
        "asin(x)",
        "acos(x)",
        "atan(x)",
        "atan2(x, x)",
        "sinh(x)",
        "cosh(x)",
        "tanh(x)",
        "asinh(x)",
        "radians(x)",
        "degrees(x)",
    ];
    let compiles = |call: &str| {
        let source = format!(
            "enable wgpu_f64;
@group(0) @binding(0) var<storage, read_write> r: array<f64>;
@compute @workgroup_size(1) fn main() {{ let x = r[0]; r[0] = {call}; }}"
        );
        probe.pipeline(&source).is_ok()
    };
    for call in ACCEPTED {
        ensure!(compiles(call), "{call} is rejected");
    }
    for call in REJECTED {
        ensure!(!compiles(call), "{call} is accepted");
    }
    Ok(json!({"accepted": ACCEPTED, "rejected": REJECTED}))
}

fn int64_arithmetic(probe: &ProbeDevice) -> Result<Value> {
    const OPERATIONS: usize = 8;
    let (a, b) = (words(INVOCATIONS, 3), words(INVOCATIONS, 4));
    let results = vec![0u64; OPERATIONS * INVOCATIONS];
    let source = "
@group(0) @binding(0) var<storage, read_write> a: array<u64>;
@group(0) @binding(1) var<storage, read_write> b: array<u64>;
@group(0) @binding(2) var<storage, read_write> r: array<u64>;
@compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id: vec3<u32>) {
    let x = a[id.x]; let y = b[id.x]; let o = 8u * id.x;
    r[o] = x + y; r[o + 1u] = x - y; r[o + 2u] = x * y; r[o + 3u] = x / y;
    r[o + 4u] = x >> 24u; r[o + 5u] = x & y; r[o + 6u] = select(0lu, 1lu, x < y);
    r[o + 7u] = u64(i64(x) + i64(y));
}";
    let buffers = probe.run(
        source,
        &[cast_slice(&a), cast_slice(&b), cast_slice(&results)],
        GROUPS,
    )?;
    let host: Vec<u64> = a
        .iter()
        .zip(&b)
        .flat_map(|(&x, &y)| {
            let sum = x.wrapping_add(y);
            [
                sum,
                x.wrapping_sub(y),
                x.wrapping_mul(y),
                x / y,
                x >> 24,
                x & y,
                u64::from(x < y),
                sum,
            ]
        })
        .collect();
    equal("u64", &read::<u64>(&buffers[2]), &host)?;
    Ok(json!({"values_per_operation": INVOCATIONS, "wraps_modulo_2_64": true}))
}

fn int64_atomic_min_max(probe: &ProbeDevice) -> Result<Value> {
    let values = words(INVOCATIONS, 5);
    let source = "
@group(0) @binding(0) var<storage, read_write> v: array<u64>;
@group(0) @binding(1) var<storage, read_write> r: array<atomic<u64>, 2>;
@compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id: vec3<u32>) {
    atomicMin(&r[0], v[id.x]); atomicMax(&r[1], v[id.x]);
}";
    let buffers = probe.run(
        source,
        &[cast_slice(&values), cast_slice(&[u64::MAX, 0])],
        GROUPS,
    )?;
    let host =
        [values.iter().copied().min(), values.iter().copied().max()].map(Option::unwrap_or_default);
    equal("minimum and maximum", &read::<u64>(&buffers[1]), &host)?;
    Ok(json!({"invocations": INVOCATIONS, "returns_a_value": false}))
}

/// Sums that pass 2^32 and 2^64, tickets, and a sum in workgroup memory.
fn int64_atomic_arithmetic(probe: &ProbeDevice) -> Result<Value> {
    let values = words(INVOCATIONS, 6);
    let initial = [0u64, u64::MAX - 1000, 0];
    let groups = vec![0u64; GROUPS as usize];
    let tickets = vec![0u32; INVOCATIONS];
    let source = "
@group(0) @binding(0) var<storage, read_write> v: array<u64>;
@group(0) @binding(1) var<storage, read_write> r: array<atomic<u64>, 3>;
@group(0) @binding(2) var<storage, read_write> group_sums: array<u64>;
@group(0) @binding(3) var<storage, read_write> tickets: array<u32>;
var<workgroup> group_sum: atomic<u64>;
@compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id: vec3<u32>,
        @builtin(local_invocation_index) lane: u32, @builtin(workgroup_id) group: vec3<u32>) {
    let small = v[id.x] >> 16u;
    atomicAdd(&r[0], small);
    atomicAdd(&r[1], 1lu);
    tickets[u32(atomicAdd(&r[2], 1lu))] += 1u;
    atomicAdd(&group_sum, small);
    workgroupBarrier();
    if (lane == 0u) { group_sums[group.x] = atomicLoad(&group_sum); }
}";
    let contents: [&[u8]; 4] = [
        cast_slice(&values),
        cast_slice(&initial),
        cast_slice(&groups),
        cast_slice(&tickets),
    ];
    let buffers = probe.run(source, &contents, GROUPS)?;
    let count = INVOCATIONS as u64;
    let host = [
        values.iter().map(|v| v >> 16).sum(),
        (u64::MAX - 1000).wrapping_add(count),
        count,
    ];
    equal("sums", &read::<u64>(&buffers[1]), &host)?;
    let host: Vec<u64> = values
        .chunks(WORKGROUP)
        .map(|part| part.iter().map(|v| v >> 16).sum())
        .collect();
    equal("workgroup sums", &read::<u64>(&buffers[2]), &host)?;
    equal("tickets", &read::<u32>(&buffers[3]), &vec![1; INVOCATIONS])?;
    Ok(json!({"invocations": INVOCATIONS, "overflow": "wraps silently", "workgroup_memory": true}))
}

/// Exact 64-bit sums from 32-bit atomics. This needs no optional feature.
fn portable_carry_pair(probe: &ProbeDevice) -> Result<Value> {
    const CELLS: usize = 16;
    let values: Vec<u32> = words(INVOCATIONS, 7)
        .into_iter()
        .map(|w| w as u32)
        .collect();
    let source = "
@group(0) @binding(0) var<storage, read_write> v: array<u32>;
@group(0) @binding(1) var<storage, read_write> r: array<atomic<u32>, 32>;
@compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id: vec3<u32>) {
    let cell = 2u * (id.x % 16u);
    let before = atomicAdd(&r[cell], v[id.x]);
    if (before + v[id.x] < before) { atomicAdd(&r[cell + 1u], 1u); }
}";
    let buffers = probe.run(
        source,
        &[cast_slice(&values), cast_slice(&[0u64; CELLS])],
        GROUPS,
    )?;
    let mut host = [0u64; CELLS];
    for (at, &value) in values.iter().enumerate() {
        host[at % CELLS] += u64::from(value);
    }
    ensure!(
        host.iter().all(|&sum| sum > 1 << 32),
        "the case has no carry"
    );
    equal("sums", &read::<u64>(&buffers[1]), &host)?;
    Ok(json!({"invocations": INVOCATIONS, "cells": CELLS, "smallest_sum": host.iter().min()}))
}

/// Reductions, scans, broadcast, shuffle and ballot for one workgroup size.
fn subgroup_operations(probe: &ProbeDevice, workgroup: usize, barrier: bool) -> Result<Value> {
    const FIELDS: usize = 11;
    let count = workgroup * 32;
    let values: Vec<u32> = words(count, 8).into_iter().map(|w| w as u32 >> 8).collect();
    let results = vec![0u32; FIELDS * count];
    let source = format!(
        "
@group(0) @binding(0) var<storage, read_write> v: array<u32>;
@group(0) @binding(1) var<storage, read_write> r: array<array<u32, {FIELDS}>>;
@compute @workgroup_size({workgroup}) fn main(@builtin(global_invocation_id) id: vec3<u32>,
        @builtin(subgroup_size) size: u32, @builtin(subgroup_id) subgroup: u32,
        @builtin(subgroup_invocation_id) lane: u32) {{
    let x = v[id.x];
    let ballot = countOneBits(subgroupBallot(true));
    {}
    r[id.x] = array<u32, {FIELDS}>(size, subgroup, lane, subgroupAdd(x), subgroupExclusiveAdd(x),
        subgroupMin(x), subgroupMax(x), subgroupBroadcastFirst(x), ballot.x + ballot.y + ballot.z + ballot.w,
        subgroupShuffle(x, lane), u32(subgroupAll(x < 0x1000000u)));
}}",
        if barrier { "subgroupBarrier();" } else { "" }
    );
    let buffers = probe.run(&source, &[cast_slice(&values), cast_slice(&results)], 32)?;
    let rows: Vec<[u32; FIELDS]> = read(&buffers[1]);
    let mut subgroups: BTreeMap<(usize, u32), Vec<usize>> = BTreeMap::new();
    for (at, row) in rows.iter().enumerate() {
        subgroups
            .entry((at / workgroup, row[1]))
            .or_default()
            .push(at);
    }
    let (mut sizes, mut active, mut in_index_order) = (BTreeMap::new(), BTreeMap::new(), true);
    for members in subgroups.values_mut() {
        members.sort_by_key(|&at| rows[at][2]);
        let inputs: Vec<u32> = members.iter().map(|&at| values[at]).collect();
        let mut before = 0;
        for (&at, &input) in members.iter().zip(&inputs) {
            let row = rows[at];
            let host = [
                row[0],
                row[1],
                row[2],
                inputs.iter().sum(),
                before,
                inputs.iter().copied().min().unwrap_or(0),
                inputs.iter().copied().max().unwrap_or(0),
                inputs[0],
                members.len() as u32,
                input,
                1,
            ];
            equal(&format!("subgroup result of invocation {at}"), &row, &host)?;
            in_index_order &= at % workgroup == (row[1] * row[0] + row[2]) as usize;
            before += input;
        }
        *sizes.entry(rows[members[0]][0].to_string()).or_insert(0) += 1;
        *active.entry(members.len().to_string()).or_insert(0) += 1;
    }
    Ok(json!({
        "workgroup": workgroup, "subgroups_by_reported_size": sizes, "subgroups_by_active_lanes": active,
        "local_index_is_id_times_size_plus_lane": in_index_order,
    }))
}

fn int16_storage(probe: &ProbeDevice) -> Result<Value> {
    let values: Vec<u16> = words(INVOCATIONS, 9)
        .into_iter()
        .map(|w| w as u16)
        .collect();
    let packed = vec![[0u32; 2]; INVOCATIONS];
    let source = "enable wgpu_int16;
struct Packed { cell: u16, flags: u16, offset: f32 };
@group(0) @binding(0) var<storage, read_write> v: array<u16>;
@group(0) @binding(1) var<storage, read_write> r: array<Packed>;
@compute @workgroup_size(64) fn main(@builtin(global_invocation_id) id: vec3<u32>) {
    let x = v[id.x];
    r[id.x] = Packed(x, x * u16(3u) + u16(7u), f32(u32(x)));
}";
    let buffers = probe.run(source, &[cast_slice(&values), cast_slice(&packed)], GROUPS)?;
    let host: Vec<[u32; 2]> = values
        .iter()
        .map(|&x| {
            let flags = x.wrapping_mul(3).wrapping_add(7);
            [
                u32::from(x) | u32::from(flags) << 16,
                f32::from(x).to_bits(),
            ]
        })
        .collect();
    equal("packed record", &read::<[u32; 2]>(&buffers[1]), &host)?;
    Ok(json!({"array_stride": 2, "record_of_two_u16_and_one_f32": 8}))
}

/// Three dispatches of one pass with different values and one unchanged bind group.
fn immediates(probe: &ProbeDevice) -> Result<Value> {
    let pipeline = probe.pipeline(crate::timing::IMMEDIATE_KERNEL)?;
    let target = probe.upload(cast_slice(&[0u32; 4]));
    let bindings = probe.bind(&pipeline, std::slice::from_ref(&target));
    let mut encoder = probe
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    {
        let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor::default());
        pass.set_pipeline(&pipeline);
        pass.set_bind_group(0, &bindings, &[]);
        for slot in 0..3u32 {
            pass.set_immediates(0, cast_slice(&[slot, 10 + slot, 0, 0]));
            pass.dispatch_workgroups(1, 1, 1);
        }
    }
    let submission = probe.submit(encoder.finish())?;
    probe.wait(submission)?;
    equal(
        "slots",
        &read::<u32>(&probe.download(&target)?),
        &[10, 11, 12, 0],
    )?;
    Ok(
        json!({"dispatches_in_one_pass": 3, "device_limit_bytes": probe.device.limits().max_immediate_size}),
    )
}

/// A mapping that belongs to commands which are never submitted must not report success.
/// The success case is the readback of every other check.
fn map_on_submit(probe: &ProbeDevice) -> Result<Value> {
    let staging = probe.device.create_buffer(&wgpu::BufferDescriptor {
        label: None,
        size: 4,
        usage: wgpu::BufferUsages::MAP_READ | wgpu::BufferUsages::COPY_DST,
        mapped_at_creation: false,
    });
    let encoder = probe
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    let (sender, receiver) = std::sync::mpsc::channel();
    encoder.map_buffer_on_submit(&staging, wgpu::MapMode::Read, .., move |result| {
        let _ = sender.send(result);
    });
    drop(encoder.finish());
    ensure!(
        receiver.recv().is_err(),
        "a mapping without a submission reported a result"
    );
    Ok(json!({"dropped_commands": "callback is dropped, the channel closes"}))
}

/// Buffers of the size of 1,000,000 particles, against the blocks that the allocator takes.
fn allocator_report(probe: &ProbeDevice) -> Result<Option<Value>> {
    const PARTICLE_BUFFER: u64 = 96_000_000;
    let state = || {
        probe.device.generate_allocator_report().map(|report| {
            json!({
                "allocated": report.total_allocated_bytes, "reserved": report.total_reserved_bytes,
                "blocks": report.blocks.iter().map(|block| block.size).collect::<Vec<_>>(),
            })
        })
    };
    let Some(empty) = state() else {
        return Ok(None);
    };
    let mut buffers = Vec::new();
    let mut steps = vec![empty];
    for _ in 0..3 {
        let (buffer, error) = probe.caught(|| {
            probe.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("one million particles"),
                size: PARTICLE_BUFFER,
                usage: wgpu::BufferUsages::STORAGE,
                mapped_at_creation: false,
            })
        });
        ensure!(error.is_none(), "{error:?}");
        buffers.push(buffer);
        steps.extend(state());
    }
    drop(buffers);
    probe.device.poll(wgpu::PollType::Poll)?;
    let released = state();
    Ok(Some(
        json!({"buffer_bytes": PARTICLE_BUFFER, "after_0_to_3_buffers": steps, "after_release": released}),
    ))
}

/// The threshold turns pressure on the driver's budget into an ordinary out-of-memory error.
/// It also applies to the memory that a device needs to open, so the check looks for the smallest
/// percentage that still opens one.
fn budget_threshold() -> Result<Option<Value>> {
    const REQUEST: u64 = 256 << 20;
    const PERCENTAGES: [u8; 8] = [1, 2, 4, 6, 8, 12, 16, 20];
    let attempt = |percent: Option<u8>| -> Result<Option<String>> {
        let instance = instance(wgpu::MemoryBudgetThresholds {
            for_resource_creation: percent,
            for_device_loss: None,
        })?;
        let probe =
            open(&adapter(&instance)?, Features::empty())?.expect("a device without features");
        let (_buffer, error) = probe.caught(|| {
            probe.device.create_buffer(&wgpu::BufferDescriptor {
                label: None,
                size: REQUEST,
                usage: wgpu::BufferUsages::STORAGE,
                mapped_at_creation: false,
            })
        });
        Ok(error)
    };
    ensure!(attempt(None)?.is_none(), "the control allocation failed");
    let mut refused_devices = BTreeMap::new();
    for percent in PERCENTAGES {
        match attempt(Some(percent)) {
            Ok(None) => return Ok(None),
            Ok(Some(error)) => {
                ensure!(error.contains("OutOfMemory"), "{error}");
                return Ok(Some(json!({
                    "request_bytes": REQUEST, "threshold_percent": percent, "error": "OutOfMemory",
                    "smaller_percentages_refuse_the_device": refused_devices,
                })));
            }
            Err(error) => {
                refused_devices.insert(percent.to_string(), format!("{error:#}"));
            }
        }
    }
    anyhow::bail!("no percentage opens a device: {refused_devices:?}")
}

fn row(name: &str, features: Features, outcome: Result<Option<Value>>) -> Value {
    let features: Vec<_> = features.iter_names().map(|(name, _)| name).collect();
    let (status, detail) = match outcome {
        Ok(Some(detail)) => ("passed", detail),
        Ok(None) => ("unsupported", Value::Null),
        Err(error) => ("failed", json!(format!("{error:#}"))),
    };
    println!("{name}: {status}");
    json!({"check": name, "features": features, "status": status, "detail": detail})
}

pub fn run() -> Result<Value> {
    let instance = instance(wgpu::MemoryBudgetThresholds::default())?;
    let adapter = adapter(&instance)?;
    let mut rows = Vec::new();
    let mut check =
        |name: &str, features: Features, body: &dyn Fn(&ProbeDevice) -> Result<Value>| {
            let outcome =
                open(&adapter, features).and_then(|probe| probe.as_ref().map(body).transpose());
            rows.push(row(name, features, outcome));
        };
    check("f64_arithmetic", Features::SHADER_F64, &f64_arithmetic);
    check("f64_builtins", Features::SHADER_F64, &f64_builtins);
    check(
        "int64_arithmetic",
        Features::SHADER_INT64,
        &int64_arithmetic,
    );
    let min_max = Features::SHADER_INT64 | Features::SHADER_INT64_ATOMIC_MIN_MAX;
    check("int64_atomic_min_max", min_max, &int64_atomic_min_max);
    let all = Features::SHADER_INT64 | Features::SHADER_INT64_ATOMIC_ALL_OPS;
    check("int64_atomic_arithmetic", all, &int64_atomic_arithmetic);
    check(
        "portable_carry_pair",
        Features::empty(),
        &portable_carry_pair,
    );
    for workgroup in [64, 256, 96, 20] {
        check(
            &format!("subgroup_operations_{workgroup}"),
            Features::SUBGROUP,
            &|probe| subgroup_operations(probe, workgroup, false),
        );
    }
    let barrier = Features::SUBGROUP | Features::SUBGROUP_BARRIER;
    check("subgroup_barrier", barrier, &|probe| {
        subgroup_operations(probe, 64, true)
    });
    check("int16_storage", Features::SHADER_I16, &int16_storage);
    check("immediates", Features::IMMEDIATES, &immediates);
    check("map_buffer_on_submit", Features::empty(), &map_on_submit);
    let report = open(&adapter, Features::empty())
        .and_then(|probe| probe.map_or(Ok(None), |probe| allocator_report(&probe)));
    rows.push(row("allocator_report", Features::empty(), report));
    rows.push(row(
        "budget_threshold",
        Features::empty(),
        budget_threshold(),
    ));
    let count = |status: &str| rows.iter().filter(|row| row["status"] == status).count();
    Ok(json!({
        "adapter": identity(&adapter), "passed": count("passed"), "unsupported": count("unsupported"),
        "failed": count("failed"), "checks": rows,
    }))
}
