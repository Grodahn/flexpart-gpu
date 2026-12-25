//! Accumulation, decision and level-weight errors against binary64 sums of the same operands.

use crate::cases::{self, Case, HORIZON_48_H};
use crate::device::{download, upload, Kernel};
use crate::heights::{Height, Words, ALL};
use crate::sha256;
use anyhow::{ensure, Result};
use flexpart_gpu::gpu::GpuContext;
use serde_json::{json, Value};
use std::path::Path;
use wgpu::{BufferBindingType as Binding, BufferUsages as Usage};

pub const KERNEL: &str = include_str!("accumulate.wgsl");
/// Explicit shear of the horizontal wind [1/s] that turns a height error into a displacement.
const SHEAR_PER_S: f64 = 0.01;
const STEP_S: f64 = 900.0;

/// Hash of a text file with LF line ends, equal on every checkout.
fn text_hash(path: &Path) -> Result<String> {
    let text = std::fs::read_to_string(path)?.replace("\r\n", "\n");
    Ok(sha256(text.as_bytes()))
}

/// Stored words, binary32 projection bits and decisions after one step.
type Row = [u32; 4];

fn emulate(height: Height, case: &Case) -> Vec<Row> {
    let threshold = height.encode(f64::from(case.threshold_m));
    let mut state = height.encode(case.start_m);
    case.displacements_m
        .iter()
        .map(|&dz| {
            state = height.add(state, dz);
            let projected = height.project(state);
            let decisions = u32::from(height.at_least(state, threshold))
                | u32::from(projected >= case.threshold_m) << 1;
            [state[0], state[1], projected.to_bits(), decisions]
        })
        .collect()
}

fn run_device(context: &GpuContext, height: Height, cases: &[Case]) -> Result<Vec<Vec<Row>>> {
    let mut parameters: Vec<u32> = Vec::new();
    let mut displacements: Vec<f32> = Vec::new();
    for case in cases {
        parameters.extend(height.encode(case.start_m));
        parameters.extend(height.encode(f64::from(case.threshold_m)));
        parameters.extend([
            case.threshold_m.to_bits(),
            u32::try_from(displacements.len())?,
            u32::try_from(case.displacements_m.len())?,
            0,
        ]);
        displacements.extend(&case.displacements_m);
    }
    let read = Binding::Storage { read_only: true };
    let kernel = Kernel::new(
        context,
        height.name(),
        &[height.wgsl(), KERNEL].concat(),
        &[read, read, Binding::Storage { read_only: false }],
    );
    let bytes = displacements.len() as u64 * 16;
    let states = context.device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("states"),
        size: bytes,
        usage: Usage::STORAGE | Usage::COPY_SRC,
        mapped_at_creation: false,
    });
    let group = kernel.bind(
        context,
        &[
            &upload(context, bytemuck::cast_slice(&parameters), Usage::STORAGE),
            &upload(
                context,
                bytemuck::cast_slice(&displacements),
                Usage::STORAGE,
            ),
            &states,
        ],
    );
    let mut encoder = context
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    {
        let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor::default());
        pass.set_pipeline(&kernel.pipeline);
        pass.set_bind_group(0, &group, &[]);
        pass.dispatch_workgroups(u32::try_from(cases.len())?, 1, 1);
    }
    context.queue.submit(Some(encoder.finish()));
    let words = download(context, &states, bytes)?;
    let (rows, _) = words.as_chunks::<4>();
    let mut first = 0;
    Ok(cases
        .iter()
        .map(|case| {
            let end = first + case.displacements_m.len();
            let own = rows[first..end].to_vec();
            first = end;
            own
        })
        .collect())
}

/// Binary64 sums of the binary32 displacements, the arithmetic of the original.
fn reference(case: &Case) -> Vec<f64> {
    let mut height = case.start_m;
    case.displacements_m
        .iter()
        .map(|&dz| {
            height += f64::from(dz);
            height
        })
        .collect()
}

/// Errors of one candidate over the first `steps` steps of one case.
fn errors(height: Height, case: &Case, rows: &[Row], exact: &[f64], steps: usize) -> Value {
    let mut before: Words = height.encode(case.start_m);
    let initial = height.decode(before) - case.start_m;
    let (mut max, mut max_projected, mut projected_sum) = (initial.abs(), 0.0_f64, 0.0);
    let (mut signed, mut lost, mut moved) = (initial, 0_u32, 0_u32);
    let (mut wrong_native, mut wrong_projected) = (0_u32, 0_u32);
    let mut bound = Some(initial.abs());
    for step in 0..steps {
        let row = rows[step];
        let state = [row[0], row[1]];
        let dz = case.displacements_m[step];
        signed = height.decode(state) - exact[step];
        max = max.max(signed.abs());
        let projected = f64::from(f32::from_bits(row[2])) - exact[step];
        max_projected = max_projected.max(projected.abs());
        projected_sum += projected;
        if dz != 0.0 {
            moved += 1;
            lost += u32::from(state == before);
        }
        let expected = exact[step] >= f64::from(case.threshold_m);
        wrong_native += u32::from((row[3] & 1 != 0) != expected);
        wrong_projected += u32::from((row[3] & 2 != 0) != expected);
        bound = bound
            .zip(height.step_bound(before, state, dz))
            .map(|(sum, step)| sum + step);
        before = state;
    }
    json!({
        "steps": steps,
        "max_abs_m": max,
        "final_signed_m": signed,
        "bound_m": bound,
        "max_abs_projected_m": max_projected,
        "shear_displacement_m": projected_sum * SHEAR_PER_S * STEP_S,
        "lost_increments": lost,
        "nonzero_increments": moved,
        "wrong_decisions": {"native": wrong_native, "projected": wrong_projected},
    })
}

/// Largest error of the upper level weight, for the projected height and for local differences.
/// The exact weight belongs to the binary64 height, so storage error is included.
fn weight_errors(height: Height, rows: &[Row], exact: &[f64], levels: &[f32]) -> Value {
    let (mut projected, mut native) = (0.0_f64, 0.0_f64);
    for (row, &z) in rows.iter().zip(exact) {
        let upper = levels.partition_point(|&level| f64::from(level) <= z);
        if upper == 0 || upper == levels.len() {
            continue;
        }
        let (low, high) = (levels[upper - 1], levels[upper]);
        let weight = (z - f64::from(low)) / (f64::from(high) - f64::from(low));
        let direct = (f32::from_bits(row[2]) - low) / (high - low);
        projected = projected.max((f64::from(direct) - weight).abs());
        let [low, high] = [low, high].map(|level| height.encode(f64::from(level)));
        let local = height.above([row[0], row[1]], low) / height.above(high, low);
        native = native.max((f64::from(local) - weight).abs());
    }
    json!({"projected": projected, "native": native})
}

fn candidate(
    context: &GpuContext,
    height: Height,
    cases: &[Case],
    levels: &[f32],
) -> Result<Value> {
    let device = run_device(context, height, cases)?;
    let mut different_words = 0;
    let mut results = serde_json::Map::new();
    for (case, rows) in cases.iter().zip(&device) {
        different_words += emulate(height, case)
            .iter()
            .flatten()
            .zip(rows.iter().flatten())
            .filter(|(host, device)| host != device)
            .count();
        let exact = reference(case);
        let mut horizons = Vec::new();
        if rows.len() > HORIZON_48_H {
            horizons.push(errors(height, case, rows, &exact, HORIZON_48_H));
        }
        horizons.push(errors(height, case, rows, &exact, rows.len()));
        results.insert(
            case.id.clone(),
            json!({
                "horizons": horizons,
                "weight_error": weight_errors(height, rows, &exact, levels),
            }),
        );
    }
    Ok(json!({
        "words": height.words(),
        "device_words_different_from_host_emulation": different_words,
        "cases": results,
    }))
}

pub fn run(context: &GpuContext) -> Result<Value> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let levels = cases::m1_levels(root)?;
    let cases = cases::all(root, &levels)?;
    for case in &cases {
        ensure!(
            case.original_m.is_empty() || case.original_m == reference(case),
            "{}: the binary64 reference does not reproduce the original heights",
            case.id
        );
    }
    let mut candidates = serde_json::Map::new();
    for height in ALL {
        let value = candidate(context, height, &cases, &levels)?;
        candidates.insert(height.name().into(), value);
    }
    let manifest: Vec<_> = cases
        .iter()
        .map(|case| {
            json!({
                "id": case.id, "family": case.family, "start_m": case.start_m,
                "threshold_m": case.threshold_m, "steps": case.displacements_m.len(),
                "displacements_sha256": sha256(bytemuck::cast_slice(&case.displacements_m)),
                "original_heights_reproduced": case.original_m.len(),
            })
        })
        .collect();
    let mut inputs = serde_json::Map::new();
    for path in [cases::M1_HEIGHTS, cases::M1_TRACE, cases::SCENARIO_8] {
        inputs.insert(path.into(), text_hash(&root.join(path))?.into());
    }
    Ok(json!({
        "shear_per_s": SHEAR_PER_S, "step_s": STEP_S,
        "inputs_sha256": inputs, "cases": manifest, "candidates": candidates,
    }))
}
