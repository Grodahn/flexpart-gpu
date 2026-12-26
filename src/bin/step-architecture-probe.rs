//! Issue #487 step-architecture probe: what the per-step safety structure costs.
//!
//! This binary is **not** part of the production path and computes no science. It
//! isolates the data movement and audit structure of one canonical forward step and
//! measures four architectures over the same particle records with the same arithmetic:
//!
//! * `A_transaction` repeats the production structure before #511: a release snapshot copy,
//!   a transport staging copy, the audit over three particle states and the real
//!   [`forward_mass_commit.wgsl`] publication, which only this probe still uses. The audit is
//!   the shader that #487 measured, kept in
//!   `step-architecture-probe/forward_mass_ledger_487.wgsl`. Production replaced the reduction of the audit in #505,
//!   partly because of the defect that this probe demonstrates, and removed the copies and
//!   the publication in #511.
//! * `A_coalesced_publish` keeps that transaction but publishes one word per invocation.
//! * `B_terminal` removes the rollback: release and transport mutate the accepted buffer
//!   directly, and two parallel stock reductions observe the inventory before and after.
//! * `C_constructive` additionally fuses the exit credit into the transport kernel and
//!   writes only the words that transport owns, so one parallel reduction remains.
//!
//! The transport stand-in is byte-identical in every variant: it reads a record, moves
//! it by its own stored velocity and writes the moved words. It replaces the Petterssen
//! sampling, which is the same work in every architecture, so the comparison stays on
//! the copies, audits and publications that #487 asks about. Absolute step times belong
//! to the production campaign of `docs/benchmarks/integrated-transport-v1.md`.
//!
//! Besides the timings the probe proves, on the device, that
//!
//! * the accepted particle bytes of the architectures agree (`equivalence`),
//! * a fault at each boundary blocks the scientific output (`faults`),
//! * an out-of-range WGSL store neither faults nor changes data (`faults`),
//! * the f32 closure check of the audit before #505 has a mass-ratio resolution limit
//!   (`closure_resolution`).
//!
//! Run: `cargo run --release --bin step-architecture-probe -- <report.json> --particles 100000`.

#![warn(clippy::all, clippy::pedantic)]

use anyhow::{bail, ensure, Context, Result};
use serde_json::{json, Value};
use std::path::PathBuf;
use wgpu::util::DeviceExt;

/// Words of one 96-byte particle record, as every production kernel declares it.
const PARTICLE_WORDS: u32 = 24;
/// Word index of the liveness flags; bit 0 is "alive".
const FLAGS_WORD: u32 = 5;
/// First word of the four species masses.
const MASS_WORD: u32 = 6;
/// Workgroup size of every production particle kernel.
const WORKGROUP: u32 = 64;
/// Lanes of one reduction tile in the prototype hierarchical reduction.
const TILE: u32 = 64;
/// Slots one reduction tile covers; chosen so 1,000,000 slots need 245 workgroups.
const TILE_SLOTS: u32 = TILE * 64;
/// Exiting share of the population per measured step, see `closure_resolution`.
/// Share of the population that leaves the domain in the measured step, in per mille.
/// Ten per cent is the smallest decade share the current production audit still accepts
/// at 1,000,000 particles (see `closure_resolution`). The share decides which slots are
/// credited, not how much work the step does, so it does not bias the timings.
const EXIT_PERMILLE: u32 = 100;
/// Measured iterations per variant after one discarded warm-up.
const ITERATIONS: usize = 11;
/// Relative tolerance of the #38 ledger, repeated here only to drive the real shader.
const LEDGER_TOLERANCE: f32 = 1e-4;

// ---------------------------------------------------------------------------
// Prototype kernels. Variant A includes the audit of #487 and the production publication
// shader verbatim; everything below exists only in this probe.
// ---------------------------------------------------------------------------

/// Paired bindings: transport reads a snapshot and writes a second population.
const TRANSPORT_PAIRED_BINDINGS: &str = r"
@group(0) @binding(0) var<storage, read> source: array<u32>;
@group(0) @binding(1) var<storage, read_write> written: array<u32>;
@group(0) @binding(2) var<storage, read_write> stops: array<u32>;
@group(0) @binding(3) var<storage, read_write> credits: array<f32>;
@group(0) @binding(4) var<uniform> params: Params;
fn word(slot: u32, index: u32) -> u32 { return source[slot * 24u + index]; }
";

/// In-place bindings: one population, read and written through the same binding.
/// WebGPU forbids aliasing a buffer across a read-only and a writable binding in
/// one usage scope, so the in-place form is a second compilation, not a parameter.
const TRANSPORT_IN_PLACE_BINDINGS: &str = r"
@group(0) @binding(0) var<storage, read_write> written: array<u32>;
@group(0) @binding(1) var<storage, read_write> stops: array<u32>;
@group(0) @binding(2) var<storage, read_write> credits: array<f32>;
@group(0) @binding(3) var<uniform> params: Params;
fn word(slot: u32, index: u32) -> u32 { return written[slot * 24u + index]; }
";

/// Transport stand-in. `params.mode` selects the write mode:
/// 0 = write the complete record to `target`, 1 = write only the words transport owns,
/// 2 = like 1 plus a fused per-workgroup exit credit.
const TRANSPORT_BODY_WGSL: &str = r"
struct Params { capacity: u32, moving: u32, mode: u32, exit_stride: u32 };
";

const TRANSPORT_MAIN_WGSL: &str = r"
var<workgroup> tile_credit: array<f32, 64>;

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>,
        @builtin(local_invocation_index) lane: u32, @builtin(workgroup_id) wid: vec3<u32>) {
    let slot = gid.y * (nwg.x * 64u) + gid.x;
    tile_credit[lane] = 0.0;
    var exit_mass = 0.0;
    if (slot < params.moving) {
        var flags = word(slot, 5u);
        if ((flags & 1u) != 0u) {
            // The same arithmetic in every variant: one explicit Euler move of the
            // record's own stored velocity, as advection_corrector.wgsl writes it back.
            let x = bitcast<f32>(word(slot, 0u)) + bitcast<f32>(word(slot, 10u));
            let y = bitcast<f32>(word(slot, 1u)) + bitcast<f32>(word(slot, 11u));
            let z = max(bitcast<f32>(word(slot, 2u)) + bitcast<f32>(word(slot, 12u)), 0.0);
            // Stride zero retires no particle at all; slot zero is a multiple of
            // every other stride.
            let stopped = params.exit_stride != 0u && (slot % params.exit_stride) == 0u;
            if (stopped) {
                stops[slot] = 4u;
                flags = flags & ~1u;
                exit_mass = bitcast<f32>(word(slot, 6u));
            }
            if (params.mode == 0u) {
                for (var i = 0u; i < 24u; i++) { written[slot * 24u + i] = word(slot, i); }
            }
            written[slot * 24u + 0u] = bitcast<u32>(x);
            written[slot * 24u + 1u] = bitcast<u32>(y);
            written[slot * 24u + 2u] = bitcast<u32>(z);
            written[slot * 24u + 5u] = flags;
            written[slot * 24u + 10u] = word(slot, 10u);
            written[slot * 24u + 11u] = word(slot, 11u);
            written[slot * 24u + 12u] = word(slot, 12u);
        } else if (params.mode == 0u) {
            for (var i = 0u; i < 24u; i++) { written[slot * 24u + i] = word(slot, i); }
        }
    }
    if (params.mode != 2u) { return; }
    // Fused exit accounting: the producer of the event owns its credit.
    tile_credit[lane] = exit_mass;
    workgroupBarrier();
    for (var stride = 32u; stride > 0u; stride >>= 1u) {
        if (lane < stride) { tile_credit[lane] += tile_credit[lane + stride]; }
        workgroupBarrier();
    }
    if (lane == 0u) { credits[wid.y * nwg.x + wid.x] = tile_credit[0]; }
}
";

/// Assemble the transport kernel for one binding form.
fn transport_wgsl(in_place: bool) -> String {
    let bindings = if in_place {
        TRANSPORT_IN_PLACE_BINDINGS
    } else {
        TRANSPORT_PAIRED_BINDINGS
    };
    format!("{TRANSPORT_BODY_WGSL}{bindings}{TRANSPORT_MAIN_WGSL}")
}

/// Hierarchical stock reduction, first level: one workgroup per tile of slots.
/// Every lane validates its own slots exactly as the production audit does.
const STOCK_TILE_WGSL: &str = r"
struct Params { capacity: u32, scanned: u32, species: u32, outgoing: u32 };
@group(0) @binding(0) var<storage, read> particles: array<u32>;
@group(0) @binding(1) var<storage, read> stops: array<u32>;
@group(0) @binding(2) var<storage, read_write> partials: array<vec4<f32>>;
@group(0) @binding(3) var<storage, read_write> faults: array<u32>;
@group(0) @binding(4) var<uniform> params: Params;
var<workgroup> airborne: array<vec4<f32>, 64>;
var<workgroup> exits: array<vec4<f32>, 64>;
var<workgroup> first_fault: array<u32, 64>;
const NO_FAULT: u32 = 0xffffffffu;

fn valid(m: f32) -> bool { return m >= 0.0 && (bitcast<u32>(m) & 0x7f800000u) != 0x7f800000u; }
fn masses(slot: u32) -> vec4<f32> {
    return bitcast<vec4<f32>>(vec4<u32>(particles[slot * 24u + 6u], particles[slot * 24u + 7u],
        particles[slot * 24u + 8u], particles[slot * 24u + 9u]));
}

@compute @workgroup_size(64)
fn main(@builtin(local_invocation_index) lane: u32, @builtin(workgroup_id) wid: vec3<u32>,
        @builtin(num_workgroups) nwg: vec3<u32>) {
    let tile = wid.y * nwg.x + wid.x;
    let begin = tile * 4096u;
    let end = min(begin + 4096u, params.capacity);
    let zero = vec4<f32>(0.0);
    var stock = zero;
    var credit = zero;
    var fault = NO_FAULT;
    var slot = begin + lane;
    while (slot < end) {
        let alive = (particles[slot * 24u + 5u] & 1u) != 0u;
        let m = masses(slot);
        var stop = 0u;
        if (params.outgoing != 0u) { stop = stops[slot]; }
        for (var s = 0u; s < 4u; s++) {
            if (!valid(m[s]) || (s >= params.species && m[s] != 0.0)) { fault = min(fault, slot * 4u + s); }
        }
        // A stop word may only accompany a retired slot, and only the admitted reason.
        if ((stop != 0u && stop != 4u) || (stop == 4u && alive)) { fault = min(fault, slot * 4u); }
        // A slot that holds mass and is not alive must carry the classification that
        // retired it. This detects a lost particle on one population, per slot and
        // without a tolerance, as long as the stop word covers the step that retired
        // the slot.
        if (!alive && stop == 0u && any(m != vec4<f32>(0.0))) { fault = min(fault, slot * 4u); }
        if (alive) { stock += m; }
        if (stop == 4u) { credit += m; }
        slot += 64u;
    }
    airborne[lane] = stock;
    exits[lane] = credit;
    first_fault[lane] = fault;
    workgroupBarrier();
    for (var stride = 32u; stride > 0u; stride >>= 1u) {
        if (lane < stride) {
            airborne[lane] += airborne[lane + stride];
            exits[lane] += exits[lane + stride];
            first_fault[lane] = min(first_fault[lane], first_fault[lane + stride]);
        }
        workgroupBarrier();
    }
    if (lane != 0u) { return; }
    partials[tile * 2u] = airborne[0];
    partials[tile * 2u + 1u] = exits[0];
    faults[tile] = first_fault[0];
}
";

/// Hierarchical stock reduction, second level and verdict. One workgroup.
/// `phase` 0 stores the pre-transport stock, 1 closes the step against it.
const STOCK_VERDICT_WGSL: &str = r"
struct Params { tiles: u32, species: u32, phase: u32, step: u32,
    capacity: u32, outgoing: u32, credit_groups: u32, fused_credit_present: u32 };
struct State {
    status: vec4<u32>,
    airborne: vec4<f32>, exits: vec4<f32>, before: vec4<f32>, credit: vec4<f32>,
};
@group(0) @binding(0) var<storage, read> partials: array<vec4<f32>>;
@group(0) @binding(1) var<storage, read> faults: array<u32>;
@group(0) @binding(2) var<storage, read> fused: array<f32>;
@group(0) @binding(3) var<storage, read> advection: array<u32>;
@group(0) @binding(4) var<storage, read_write> state: State;
@group(0) @binding(5) var<uniform> params: Params;
var<workgroup> airborne: array<vec4<f32>, 64>;
var<workgroup> exits: array<vec4<f32>, 64>;
var<workgroup> fused_sum: array<f32, 64>;
var<workgroup> first_fault: array<u32, 64>;
const NO_FAULT: u32 = 0xffffffffu;
const TOLERANCE: f32 = 1e-4;

fn valid(m: f32) -> bool { return m >= 0.0 && (bitcast<u32>(m) & 0x7f800000u) != 0x7f800000u; }
fn closes(expected: f32, observed: f32, scale: f32) -> bool {
    return valid(expected) && valid(observed) && abs(expected - observed) <= TOLERANCE * scale;
}
// Identical to forward_mass_ledger_487.wgsl:45-51: the sticky transport status words
// are strided by one capacity-sized region each.
fn transport_failed() -> bool {
    if (params.outgoing == 0u) { return false; }
    for (var i = 0u; i < 6u; i++) {
        if (advection[i * (params.capacity + 1u)] != 0u) { return true; }
    }
    return advection[6u * (params.capacity + 1u)] != 0u;
}

@compute @workgroup_size(64)
fn main(@builtin(local_invocation_index) lane: u32) {
    let zero = vec4<f32>(0.0);
    var stock = zero;
    var credit = zero;
    var fused_credit = 0.0;
    var fault = NO_FAULT;
    var tile = lane;
    while (tile < params.tiles) {
        stock += partials[tile * 2u];
        credit += partials[tile * 2u + 1u];
        fault = min(fault, faults[tile]);
        tile += 64u;
    }
    // The fused credit is produced per transport workgroup, not per reduction tile.
    var group = lane;
    while (group < params.credit_groups) {
        fused_credit += fused[group];
        group += 64u;
    }
    airborne[lane] = stock;
    exits[lane] = credit;
    fused_sum[lane] = fused_credit;
    first_fault[lane] = fault;
    workgroupBarrier();
    for (var stride = 32u; stride > 0u; stride >>= 1u) {
        if (lane < stride) {
            airborne[lane] += airborne[lane + stride];
            exits[lane] += exits[lane + stride];
            fused_sum[lane] += fused_sum[lane + stride];
            first_fault[lane] = min(first_fault[lane], first_fault[lane + stride]);
        }
        workgroupBarrier();
    }
    if (lane != 0u) { return; }
    if (state.status.x != 0u) { return; }
    if (params.phase == 0u) {
        state.before = airborne[0];
        state.status = vec4<u32>(0u, params.step, NO_FAULT, 0u);
        return;
    }
    // A failed transport invalidates the step regardless of the balance.
    if (transport_failed()) {
        state.status = vec4<u32>(1u, params.step, NO_FAULT, 0u);
        return;
    }
    if (first_fault[0] != NO_FAULT) {
        state.status = vec4<u32>(2u, params.step, first_fault[0], 0u);
        return;
    }
    // Same comparison semantics as forward_mass_ledger_487.wgsl: the independently
    // credited transfer is the expectation, the observed stock change the
    // observation, and the transfer itself the relative denominator.
    for (var s = 0u; s < 4u; s++) {
        let observed = state.before[s] - airborne[0][s];
        if (!closes(exits[0][s], observed, exits[0][s])) {
            state.status = vec4<u32>(3u, params.step, s, 0u);
            return;
        }
    }
    // The fused producer credit must equal the independently observed exit stock.
    if (params.fused_credit_present != 0u && !closes(fused_sum[0], exits[0][0], exits[0][0])) {
        state.status = vec4<u32>(5u, params.step, 0u, 0u);
        return;
    }
    state.airborne = airborne[0];
    state.exits = exits[0];
    state.credit = vec4<f32>(fused_sum[0], 0.0, 0.0, 0.0);
    state.status = vec4<u32>(0u, params.step, NO_FAULT, 1u);
}
";

/// Coalesced publication: one word per invocation instead of 24 per invocation.
const COALESCED_PUBLISH_WGSL: &str = r"
@group(0) @binding(0) var<storage, read> ledger: array<u32>;
@group(0) @binding(1) var<storage, read> staged: array<u32>;
@group(0) @binding(2) var<storage, read_write> committed: array<u32>;
@group(0) @binding(3) var<uniform> params: vec4<u32>;

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) groups: vec3<u32>) {
    let index = gid.y * groups.x * 64u + gid.x;
    if (index >= params.x * 24u || ledger[0] != 0u || ledger[3] != 1u) { return; }
    committed[index] = staged[index];
}
";

/// The closure test measured by #487 as one clause per rejection code, so a refused step can
/// be attributed. The substitution fails closed when that shader changes.
const PRODUCTION_CLAUSE: &str = "        if (ledger.wet[species] != 0.0 || ledger.dry[species] != 0.0 || ledger.decayed[species] != 0.0
            || ledger.age_exit[species] != 0.0 || ledger.min_mass_exit[species] != 0.0
            || ledger.age_and_mass_exit[species] != 0.0
            || !closes(ledger.airborne[species], step.before[species], ledger.airborne[species])
            || !closes(step.release[species], step.sample[species] - step.before[species], step.release[species])
            || step.exit[species] > step.sample[species]
            || (step.exit[species] == step.sample[species] && step.airborne[species] != 0.0)
            || !closes(step.exit[species], step.sample[species] - step.airborne[species], step.exit[species])
            || !closes(injected[species], accounted[species], injected[species])) {
            reject(3u, species); return;
        }";

const DIAGNOSTIC_CLAUSE: &str = "        if (ledger.wet[species] != 0.0 || ledger.dry[species] != 0.0 || ledger.decayed[species] != 0.0
            || ledger.age_exit[species] != 0.0 || ledger.min_mass_exit[species] != 0.0
            || ledger.age_and_mass_exit[species] != 0.0) { reject(30u, species); return; }
        if (!closes(ledger.airborne[species], step.before[species], ledger.airborne[species])) {
            reject(31u, species); return; }
        if (!closes(step.release[species], step.sample[species] - step.before[species], step.release[species])) {
            reject(32u, species); return; }
        if (step.exit[species] > step.sample[species]) { reject(33u, species); return; }
        if (step.exit[species] == step.sample[species] && step.airborne[species] != 0.0) {
            reject(34u, species); return; }
        if (!closes(step.exit[species], step.sample[species] - step.airborne[species], step.exit[species])) {
            reject(35u, species); return; }
        if (!closes(injected[species], accounted[species], injected[species])) {
            reject(36u, species); return; }";

/// The totals of the reduction are kept before the clauses decide, so a refused step
/// can be read as well as an accepted one.
const PRODUCTION_TOTALS_ANCHOR: &str =
    "        + ledger.age_exit + ledger.min_mass_exit + ledger.age_and_mass_exit;\n    for (var species";
const DIAGNOSTIC_TOTALS: &str =
    "        + ledger.age_exit + ledger.min_mass_exit + ledger.age_and_mass_exit;\n    ledger.last = step;\n    for (var species";

/// Build the diagnostic audit from the shader that #487 measured.
fn diagnostic_audit_wgsl() -> Result<String> {
    // The shaders are stored with CRLF line endings; the clause is matched on text.
    let source =
        include_str!("step-architecture-probe/forward_mass_ledger_487.wgsl").replace("\r\n", "\n");
    ensure!(
        source.matches(PRODUCTION_CLAUSE).count() == 1,
        "forward_mass_ledger_487.wgsl no longer contains the closure clause this probe attributes"
    );
    ensure!(
        source.matches(PRODUCTION_TOTALS_ANCHOR).count() == 1,
        "forward_mass_ledger_487.wgsl no longer contains the verdict anchor this probe patches"
    );
    Ok(source
        .replace(PRODUCTION_CLAUSE, DIAGNOSTIC_CLAUSE)
        .replace(PRODUCTION_TOTALS_ANCHOR, DIAGNOSTIC_TOTALS))
}

/// An out-of-range store, to show what WGSL robust access does with it.
const OUT_OF_RANGE_WGSL: &str = r"
@group(0) @binding(0) var<storage, read_write> written: array<u32>;
@group(0) @binding(1) var<uniform> params: vec4<u32>;
@compute @workgroup_size(1)
fn main() { written[params.x] = 0xdeadbeefu; }
";

// ---------------------------------------------------------------------------
// Device helpers
// ---------------------------------------------------------------------------

/// One compute kernel with its storage/uniform layout, in the production pattern.
struct Kernel {
    layout: wgpu::BindGroupLayout,
    pipeline: wgpu::ComputePipeline,
}

impl Kernel {
    fn new(device: &wgpu::Device, label: &str, source: &str, read_only: &[bool]) -> Self {
        let mut entries: Vec<_> = read_only
            .iter()
            .enumerate()
            .map(|(index, read_only)| wgpu::BindGroupLayoutEntry {
                binding: u32::try_from(index).expect("binding fits u32"),
                visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer {
                    ty: wgpu::BufferBindingType::Storage {
                        read_only: *read_only,
                    },
                    has_dynamic_offset: false,
                    min_binding_size: None,
                },
                count: None,
            })
            .collect();
        entries.push(wgpu::BindGroupLayoutEntry {
            binding: u32::try_from(read_only.len()).expect("binding fits u32"),
            visibility: wgpu::ShaderStages::COMPUTE,
            ty: wgpu::BindingType::Buffer {
                ty: wgpu::BufferBindingType::Uniform,
                has_dynamic_offset: false,
                min_binding_size: None,
            },
            count: None,
        });
        let layout = device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some(label),
            entries: &entries,
        });
        let module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some(label),
            source: wgpu::ShaderSource::Wgsl(source.into()),
        });
        let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
            label: Some(label),
            bind_group_layouts: &[Some(&layout)],
            immediate_size: 0,
        });
        let pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
            label: Some(label),
            layout: Some(&pipeline_layout),
            module: &module,
            entry_point: Some("main"),
            compilation_options: wgpu::PipelineCompilationOptions {
                // The audit writes all workgroup memory before it reads it (#348).
                zero_initialize_workgroup_memory: false,
                ..Default::default()
            },
            cache: None,
        });
        Self { layout, pipeline }
    }
}

/// Command encoder with a timestamp mark before every named segment.
struct Timeline<'a> {
    encoder: wgpu::CommandEncoder,
    queries: &'a wgpu::QuerySet,
    labels: Vec<String>,
    marks: u32,
}

impl<'a> Timeline<'a> {
    fn new(device: &wgpu::Device, queries: &'a wgpu::QuerySet, label: &str) -> Self {
        Self {
            encoder: device
                .create_command_encoder(&wgpu::CommandEncoderDescriptor { label: Some(label) }),
            queries,
            labels: Vec::new(),
            marks: 0,
        }
    }

    /// Start the segment named `label`; its duration ends at the next mark.
    fn mark(&mut self, label: &str) {
        self.encoder.write_timestamp(self.queries, self.marks);
        self.labels.push(label.to_string());
        self.marks += 1;
    }

    fn dispatch(
        &mut self,
        device: &wgpu::Device,
        kernel: &Kernel,
        bindings: &[&wgpu::Buffer],
        count: u32,
    ) {
        let entries: Vec<_> = bindings
            .iter()
            .enumerate()
            .map(|(index, buffer)| wgpu::BindGroupEntry {
                binding: u32::try_from(index).expect("binding fits u32"),
                resource: buffer.as_entire_binding(),
            })
            .collect();
        let group = device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: None,
            layout: &kernel.layout,
            entries: &entries,
        });
        let mut pass = self
            .encoder
            .begin_compute_pass(&wgpu::ComputePassDescriptor {
                label: None,
                timestamp_writes: None,
            });
        pass.set_pipeline(&kernel.pipeline);
        pass.set_bind_group(0, &group, &[]);
        let groups = count.div_ceil(WORKGROUP).max(1);
        let x = groups.min(65535);
        pass.dispatch_workgroups(x, groups.div_ceil(x), 1);
    }

    /// Resolve the marks and hand the command buffer plus its labels to the caller.
    fn finish(
        mut self,
        resolve: &wgpu::Buffer,
        staging: &wgpu::Buffer,
    ) -> (wgpu::CommandBuffer, Vec<String>) {
        self.mark("end");
        self.encoder
            .resolve_query_set(self.queries, 0..self.marks, resolve, 0);
        self.encoder
            .copy_buffer_to_buffer(resolve, 0, staging, 0, u64::from(self.marks) * 8);
        let labels = self.labels;
        (self.encoder.finish(), labels)
    }
}

/// Device, queue and the kernels of every variant.
///
/// Fields drop in declaration order: every device resource first, then the queue, the
/// device, the adapter and the instance last. The instance is kept alive for that
/// reason alone; the graphics driver here can fault while tearing down an instance
/// whose resources still exist.
struct Probe {
    period_ns: f32,
    adapter: Value,
    transport_paired: Kernel,
    transport_in_place: Kernel,
    stock_tile: Kernel,
    stock_verdict: Kernel,
    audit: Kernel,
    diagnostic_audit: Kernel,
    publish: Kernel,
    coalesced_publish: Kernel,
    out_of_range: Kernel,
    queries: wgpu::QuerySet,
    resolve: wgpu::Buffer,
    staging: wgpu::Buffer,
    queue: wgpu::Queue,
    device: wgpu::Device,
    _adapter: wgpu::Adapter,
    _instance: wgpu::Instance,
}

const MARK_CAPACITY: u32 = 32;
/// Longest wait for one submission of the probe.
const WAIT_LIMIT: std::time::Duration = std::time::Duration::from_secs(60);

impl Probe {
    fn new() -> Result<Self> {
        let instance = wgpu::Instance::default();
        let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::HighPerformance,
            ..wgpu::RequestAdapterOptions::default()
        }))
        .context("no wgpu adapter")?;
        let info = adapter.get_info();
        let required =
            wgpu::Features::TIMESTAMP_QUERY | wgpu::Features::TIMESTAMP_QUERY_INSIDE_ENCODERS;
        ensure!(
            adapter.features().contains(required),
            "the adapter has no timestamp queries inside encoders; this probe needs device time"
        );
        let (device, queue) =
            pollster::block_on(adapter.request_device(&wgpu::DeviceDescriptor {
                label: Some("step architecture probe"),
                required_features: required,
                required_limits: adapter.limits(),
                memory_hints: wgpu::MemoryHints::Performance,
                ..wgpu::DeviceDescriptor::default()
            }))?;
        let queries = device.create_query_set(&wgpu::QuerySetDescriptor {
            label: Some("segment marks"),
            ty: wgpu::QueryType::Timestamp,
            count: MARK_CAPACITY,
        });
        let resolve = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("resolved marks"),
            size: u64::from(MARK_CAPACITY) * 8,
            usage: wgpu::BufferUsages::QUERY_RESOLVE | wgpu::BufferUsages::COPY_SRC,
            mapped_at_creation: false,
        });
        let staging = device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("mark readback"),
            size: u64::from(MARK_CAPACITY) * 8,
            usage: wgpu::BufferUsages::MAP_READ | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let kernel = |label, source: &str, read_only: &[bool]| {
            Kernel::new(&device, label, source, read_only)
        };
        let probe = Self {
            period_ns: queue.get_timestamp_period(),
            adapter: json!({
                "name": info.name, "backend": format!("{:?}", info.backend),
                "device_type": format!("{:?}", info.device_type), "driver": info.driver,
                "driver_info": info.driver_info, "vendor": info.vendor, "device": info.device,
            }),
            transport_paired: kernel(
                "prototype transport (paired)",
                &transport_wgsl(false),
                &[true, false, false, false],
            ),
            transport_in_place: kernel(
                "prototype transport (in place)",
                &transport_wgsl(true),
                &[false, false, false],
            ),
            stock_tile: kernel(
                "prototype stock tile",
                STOCK_TILE_WGSL,
                &[true, true, false, false],
            ),
            stock_verdict: kernel(
                "prototype stock verdict",
                STOCK_VERDICT_WGSL,
                &[true, true, true, true, false],
            ),
            audit: kernel(
                "forward mass audit",
                include_str!("step-architecture-probe/forward_mass_ledger_487.wgsl"),
                &[true, true, true, true, true, true, false],
            ),
            diagnostic_audit: kernel(
                "forward mass audit (attributed)",
                &diagnostic_audit_wgsl()?,
                &[true, true, true, true, true, true, false],
            ),
            publish: kernel(
                "forward particle publication",
                include_str!("../shaders/forward_mass_commit.wgsl"),
                &[true, true, false],
            ),
            coalesced_publish: kernel(
                "coalesced publication",
                COALESCED_PUBLISH_WGSL,
                &[true, true, false],
            ),
            out_of_range: kernel("out of range store", OUT_OF_RANGE_WGSL, &[false]),
            queries,
            resolve,
            staging,
            device,
            queue,
            _adapter: adapter,
            _instance: instance,
        };
        Ok(probe)
    }

    fn storage(&self, label: &str, words: u64) -> wgpu::Buffer {
        self.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some(label),
            size: words * 4,
            usage: wgpu::BufferUsages::STORAGE
                | wgpu::BufferUsages::COPY_SRC
                | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        })
    }

    fn uniform(&self, words: &[u32]) -> wgpu::Buffer {
        self.device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("parameters"),
                contents: bytemuck::cast_slice(words),
                usage: wgpu::BufferUsages::UNIFORM,
            })
    }

    fn upload(&self, buffer: &wgpu::Buffer, words: &[u32]) {
        self.queue
            .write_buffer(buffer, 0, bytemuck::cast_slice(words));
    }

    /// Wait until exactly this submission is complete.
    fn wait_for(&self, submission: wgpu::SubmissionIndex) -> Result<()> {
        self.device.poll(wgpu::PollType::Wait {
            submission_index: Some(submission),
            timeout: Some(WAIT_LIMIT),
        })?;
        Ok(())
    }

    /// Submit one command buffer and return the device time of every named segment [ms].
    fn run(&self, commands: wgpu::CommandBuffer, labels: &[String]) -> Result<Vec<(String, f64)>> {
        let submission = self.queue.submit(Some(commands));
        let slice = self.staging.slice(..u64::from(MARK_CAPACITY) * 8);
        let (sender, receiver) = std::sync::mpsc::channel();
        slice.map_async(wgpu::MapMode::Read, move |result| {
            let _ = sender.send(result);
        });
        self.wait_for(submission.context("refused submission")?)?;
        receiver.recv()??;
        let ticks: Vec<u64> = slice
            .get_mapped_range()?
            .as_chunks::<8>()
            .0
            .iter()
            .map(|chunk| u64::from_le_bytes(*chunk))
            .collect();
        self.staging.unmap();
        ensure!(
            ticks
                .windows(2)
                .take(labels.len() - 1)
                .all(|t| t[0] <= t[1]),
            "timestamps go backwards"
        );
        Ok(labels[..labels.len() - 1]
            .iter()
            .enumerate()
            .map(|(index, label)| {
                let delta = ticks[index + 1] - ticks[index];
                #[allow(clippy::cast_precision_loss)]
                (
                    label.clone(),
                    delta as f64 * f64::from(self.period_ns) / 1e6,
                )
            })
            .collect())
    }

    fn download(&self, buffer: &wgpu::Buffer, words: usize) -> Result<Vec<u32>> {
        let bytes = (words * 4) as u64;
        let staging = self.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("download"),
            size: bytes,
            usage: wgpu::BufferUsages::MAP_READ | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor { label: None });
        encoder.copy_buffer_to_buffer(buffer, 0, &staging, 0, bytes);
        let submission = self.queue.submit(Some(encoder.finish()));
        let slice = staging.slice(..);
        let (sender, receiver) = std::sync::mpsc::channel();
        slice.map_async(wgpu::MapMode::Read, move |result| {
            let _ = sender.send(result);
        });
        self.wait_for(submission.context("refused submission")?)?;
        receiver.recv()??;
        let values: Vec<u32> = slice
            .get_mapped_range()?
            .as_chunks::<4>()
            .0
            .iter()
            .map(|chunk| u32::from_le_bytes(*chunk))
            .collect();
        staging.unmap();
        Ok(values)
    }
}

// ---------------------------------------------------------------------------
// Population and step resources
// ---------------------------------------------------------------------------

/// Device resources of one measured population size.
struct Step {
    capacity: u32,
    species: u32,
    /// Stride of the steps that retire particles. Chosen per population as a share the
    /// current production audit accepts for a correct step, so that its fault rows
    /// state what the audit detects and not only that it refuses the configuration.
    exit_stride: std::cell::Cell<u32>,
    /// Airborne stock as the production reduction reports it for `initial`. The #38
    /// reservoir is carried from the audit's own previous reduction, so seeding it
    /// with an exact host value would compare a device sum against a different
    /// summation order and refuse correct steps for that reason alone.
    carried_stock: std::cell::Cell<f32>,
    initial: Vec<u32>,
    accepted: wgpu::Buffer,
    released: wgpu::Buffer,
    staged: wgpu::Buffer,
    batch: wgpu::Buffer,
    stops: wgpu::Buffer,
    status: wgpu::Buffer,
    ledger: wgpu::Buffer,
    partials: wgpu::Buffer,
    tile_faults: wgpu::Buffer,
    fused_credits: wgpu::Buffer,
    state: wgpu::Buffer,
    tiles: u32,
    bytes: u64,
}

/// Mass of one particle [kg]. Not a power of two: the f32 reductions must round
/// the way a real inventory rounds, otherwise the closure resolution of the audit
/// would look better than it is.
const PARTICLE_MASS_KG: f32 = 0.1;

/// Words of the #38 device inventory: status, eleven reservoir vectors, last totals.
const LEDGER_WORDS: usize = 4 + 4 * 11 + 4 * 5;

impl Step {
    /// `snapshots` allocates the two transaction populations. Without them the process
    /// holds one population, so the peak device memory of a terminal architecture can
    /// be observed instead of only computed.
    fn new(probe: &Probe, capacity: u32, species: u32, snapshots: bool) -> Self {
        let mut initial = vec![0_u32; (capacity * PARTICLE_WORDS) as usize];
        for slot in 0..capacity {
            let base = (slot * PARTICLE_WORDS) as usize;
            #[allow(clippy::cast_precision_loss)]
            let position = (slot % 97) as f32 * 0.01;
            initial[base] = position.to_bits();
            initial[base + 1] = (position * 0.5).to_bits();
            initial[base + 2] = (100.0 + position).to_bits();
            initial[base + FLAGS_WORD as usize] = 1;
            for lane in 0..species {
                initial[base + MASS_WORD as usize + lane as usize] = PARTICLE_MASS_KG.to_bits();
            }
            initial[base + 10] = 0.015_625_f32.to_bits();
            initial[base + 11] = 0.007_812_5_f32.to_bits();
            initial[base + 12] = 0.0_f32.to_bits();
        }
        let tiles = capacity.div_ceil(TILE_SLOTS);
        let particle_words = u64::from(capacity) * u64::from(PARTICLE_WORDS);
        let snapshot_words = if snapshots {
            particle_words
        } else {
            u64::from(PARTICLE_WORDS)
        };
        let status_words = 6 * (u64::from(capacity) + 1) + 1;
        let step = Self {
            accepted: probe.storage("accepted particles", particle_words),
            released: probe.storage("release snapshot", snapshot_words),
            staged: probe.storage("transport snapshot", snapshot_words),
            batch: probe.storage("release payload", u64::from(PARTICLE_WORDS)),
            stops: probe.storage("scientific stops", u64::from(capacity)),
            status: probe.storage("six stage status", status_words),
            ledger: probe.storage("production ledger state", LEDGER_WORDS as u64),
            partials: probe.storage("reduction partials", u64::from(tiles) * 8),
            tile_faults: probe.storage("reduction faults", u64::from(tiles)),
            fused_credits: probe.storage(
                "fused exit credits",
                u64::from(capacity.div_ceil(WORKGROUP)),
            ),
            state: probe.storage("prototype ledger state", 4 + 4 * 4),
            bytes: (particle_words
                + 2 * snapshot_words
                + status_words
                + u64::from(capacity)
                + u64::from(tiles) * 9
                + u64::from(capacity.div_ceil(WORKGROUP)))
                * 4,
            capacity,
            species,
            exit_stride: std::cell::Cell::new(1000 / EXIT_PERMILLE),
            carried_stock: std::cell::Cell::new(f32::NAN),
            tiles,
            initial,
        };
        probe.upload(&step.accepted, &step.initial);
        step
    }

    /// Airborne stock of the initial population per species [kg].
    fn initial_stock(&self) -> f32 {
        #[allow(clippy::cast_precision_loss)]
        let count = self.capacity as f32;
        count * PARTICLE_MASS_KG
    }

    /// Reset every mutable resource to the state at the start of a measured step.
    /// Only the accepted population is uploaded: every variant writes the snapshot
    /// populations it uses inside the step itself.
    fn reset(&self, probe: &Probe) {
        probe.upload(&self.accepted, &self.initial);
        let mut encoder = probe
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor { label: None });
        encoder.clear_buffer(&self.stops, 0, None);
        encoder.clear_buffer(&self.status, 0, None);
        encoder.clear_buffer(&self.ledger, 0, None);
        encoder.clear_buffer(&self.state, 0, None);
        encoder.clear_buffer(&self.partials, 0, None);
        encoder.clear_buffer(&self.tile_faults, 0, None);
        encoder.clear_buffer(&self.fused_credits, 0, None);
        let submission = probe.queue.submit(Some(encoder.finish()));
        // The production ledger needs the accepted inventory of the previous boundary.
        // The injected reservoir is seeded from the same device-independent stock,
        // because the probe starts at a boundary, not at a release.
        let stock = if self.carried_stock.get().is_nan() {
            self.initial_stock()
        } else {
            self.carried_stock.get()
        };
        let mut state = vec![0_u32; LEDGER_WORDS];
        state[2] = u32::MAX;
        for lane in 0..self.species as usize {
            state[4 + lane] = stock.to_bits(); // injected
            state[8 + lane] = stock.to_bits(); // airborne
        }
        probe.upload(&self.ledger, &state);
        probe
            .wait_for(submission.expect("refused submission"))
            .expect("completed device work");
    }

    /// Stride of the timed step. The timed step retires no particle: at 1,000,000
    /// particles the current production audit refuses every step that retires one
    /// (see `closure_resolution`), and a timed step must be an accepted step, or the
    /// publication it is supposed to measure is skipped. Every pass still runs, and
    /// the credited exit stock of a step does not change the work it performs.
    const TIMED_STRIDE: u32 = 0;

    /// Exit stock of one step for a given stride [kg]; stride zero retires nothing.
    fn exit_stock(&self, exit_stride: u32) -> f32 {
        if exit_stride == 0 {
            return 0.0;
        }
        #[allow(clippy::cast_precision_loss)]
        let exits = self.capacity.div_ceil(exit_stride) as f32;
        exits * PARTICLE_MASS_KG
    }
}

// ---------------------------------------------------------------------------
// Variants
// ---------------------------------------------------------------------------

#[derive(Clone, Copy, PartialEq, Eq)]
enum Variant {
    /// Current production structure: two snapshots, three-population audit in one
    /// workgroup, word-loop publication.
    Transaction,
    /// The same transaction with a coalesced publication.
    CoalescedPublish,
    /// The same transaction with a hierarchical parallel stock reduction.
    ParallelAudit,
    /// No rollback: the same transport writes in place, with two parallel observations.
    Terminal,
    /// No rollback, fused exit credit, selective writes, sticky transport status.
    Constructive,
}

impl Variant {
    fn name(self) -> &'static str {
        match self {
            Self::Transaction => "A_transaction",
            Self::CoalescedPublish => "A_coalesced_publish",
            Self::ParallelAudit => "D_parallel_audit",
            Self::Terminal => "B_terminal",
            Self::Constructive => "C_constructive",
        }
    }

    /// Every variant of the ladder, in measurement order.
    const ALL: [Self; 5] = [
        Self::Transaction,
        Self::CoalescedPublish,
        Self::ParallelAudit,
        Self::Terminal,
        Self::Constructive,
    ];

    /// Resident particle populations the variant needs.
    fn populations(self) -> u32 {
        match self {
            Self::Transaction | Self::CoalescedPublish | Self::ParallelAudit => 3,
            Self::Terminal | Self::Constructive => 1,
        }
    }

    /// Complete particle-record writes per accepted particle and step: two device
    /// copies, the transport write and the publication in a transaction; one
    /// in-place transport write in a terminal step, and in the constructive step
    /// only the seven words transport owns, which is less than one record.
    const fn record_writes_per_particle(self) -> f32 {
        match self {
            Self::Transaction | Self::CoalescedPublish | Self::ParallelAudit => 4.0,
            Self::Terminal => 1.0,
            Self::Constructive => 7.0 / 24.0,
        }
    }

    /// Whether the step is a transaction, i.e. keeps snapshots and publishes.
    const fn transactional(self) -> bool {
        matches!(
            self,
            Self::Transaction | Self::CoalescedPublish | Self::ParallelAudit
        )
    }

    /// Whether the verdict lives in the prototype state instead of the #38 ledger.
    const fn reduced_verdict(self) -> bool {
        matches!(
            self,
            Self::ParallelAudit | Self::Terminal | Self::Constructive
        )
    }
}

/// Encode one complete step of `variant` and return its segment times [ms].
///
/// The function is one straight sequence of encoded passes; splitting it would hide
/// the step structure this probe exists to compare.
///
/// The five variants form a ladder in which every neighbouring pair differs by one
/// mechanism: A to A' the publication kernel, A to D the audit reduction, D to B the
/// snapshots and the publication, B to C the fused accounting, the selective write
/// and the sticky transport status.
#[allow(clippy::too_many_lines)]
fn encode_step(
    probe: &Probe,
    step: &Step,
    variant: Variant,
    exit_stride: u32,
    faults: Faults,
) -> Result<Vec<(String, f64)>> {
    let capacity = step.capacity;
    let credit_groups = capacity.div_ceil(WORKGROUP);
    let mut timeline = Timeline::new(&probe.device, &probe.queries, variant.name());
    let ledger_params = probe.uniform(&[capacity, 0, 0, step.species, 0, 1, 0, 0]);
    let commit_params = probe.uniform(&[capacity, 0, 0, 0]);
    // Mode 0 writes the whole record, as advection_corrector.wgsl does; mode 2 writes
    // only the words transport owns and credits its own exits.
    let transport_params = probe.uniform(&[
        capacity,
        capacity,
        u32::from(variant == Variant::Constructive) * 2,
        exit_stride,
    ]);
    let tile_params_pre = probe.uniform(&[capacity, capacity, step.species, 0]);
    let tile_params_post = probe.uniform(&[capacity, capacity, step.species, 1]);
    let verdict_pre = probe.uniform(&[
        step.tiles,
        step.species,
        0,
        0,
        capacity,
        0,
        credit_groups,
        0,
    ]);
    let verdict_post = probe.uniform(&[
        step.tiles,
        step.species,
        1,
        0,
        capacity,
        1,
        credit_groups,
        u32::from(variant == Variant::Constructive),
    ]);

    // The stop words are per-step scientific events and are cleared by every variant.
    // The six-stage transport status is cleared per step only where the step is a
    // transaction: a terminal architecture keeps it sticky for the whole run, because
    // a fatal transport failure is never recovered from.
    if variant == Variant::Constructive {
        timeline.mark("clear_stops");
        timeline.encoder.clear_buffer(&step.stops, 0, None);
    } else {
        timeline.mark("clear_status_and_stops");
        timeline.encoder.clear_buffer(&step.status, 0, None);
        timeline.encoder.clear_buffer(&step.stops, 0, None);
    }

    if variant.transactional() {
        timeline.mark("copy_release_snapshot");
        timeline.encoder.copy_buffer_to_buffer(
            &step.accepted,
            0,
            &step.released,
            0,
            step.accepted.size(),
        );
        timeline.mark("copy_transport_snapshot");
        timeline.encoder.copy_buffer_to_buffer(
            &step.released,
            0,
            &step.staged,
            0,
            step.released.size(),
        );
    }

    // Variant D observes the stock of record before the transport, exactly as B does.
    if variant == Variant::ParallelAudit {
        timeline.mark("stock_before_tiles");
        timeline.dispatch(
            &probe.device,
            &probe.stock_tile,
            &[
                &step.accepted,
                &step.stops,
                &step.partials,
                &step.tile_faults,
                &tile_params_pre,
            ],
            step.tiles * TILE,
        );
        timeline.mark("stock_before_verdict");
        timeline.dispatch(
            &probe.device,
            &probe.stock_verdict,
            &[
                &step.partials,
                &step.tile_faults,
                &step.fused_credits,
                &step.status,
                &step.state,
                &verdict_pre,
            ],
            WORKGROUP,
        );
    }
    if variant == Variant::Terminal {
        timeline.mark("stock_before_tiles");
        timeline.dispatch(
            &probe.device,
            &probe.stock_tile,
            &[
                &step.accepted,
                &step.stops,
                &step.partials,
                &step.tile_faults,
                &tile_params_pre,
            ],
            step.tiles * TILE,
        );
        timeline.mark("stock_before_verdict");
        timeline.dispatch(
            &probe.device,
            &probe.stock_verdict,
            &[
                &step.partials,
                &step.tile_faults,
                &step.fused_credits,
                &step.status,
                &step.state,
                &verdict_pre,
            ],
            WORKGROUP,
        );
    }

    if variant == Variant::Constructive {
        timeline.mark("transport_with_fused_credit");
    } else {
        timeline.mark("transport");
    }
    // The skipped transport shows what no balance can see: a step that computes
    // nothing conserves mass exactly.
    if faults == Faults::SkippedTransport {
        // nothing is dispatched
    } else if variant.transactional() {
        timeline.dispatch(
            &probe.device,
            &probe.transport_paired,
            &[
                &step.released,
                &step.staged,
                &step.stops,
                &step.fused_credits,
                &transport_params,
            ],
            capacity,
        );
    } else {
        timeline.dispatch(
            &probe.device,
            &probe.transport_in_place,
            &[
                &step.accepted,
                &step.stops,
                &step.fused_credits,
                &transport_params,
            ],
            capacity,
        );
    }

    faults.inject(probe, step, variant, &mut timeline);

    if variant == Variant::Transaction || variant == Variant::CoalescedPublish {
        timeline.mark("mass_audit");
        timeline.dispatch(
            &probe.device,
            &probe.audit,
            &[
                &step.accepted,
                &step.released,
                &step.batch,
                &step.staged,
                &step.stops,
                &step.status,
                &step.ledger,
                &ledger_params,
            ],
            WORKGROUP,
        );
    } else {
        // The population that carries the result of the step: the transport snapshot
        // in a transaction, the accepted population itself in a terminal step.
        let observed = if variant.transactional() {
            &step.staged
        } else {
            &step.accepted
        };
        timeline.mark("stock_after_tiles");
        timeline.dispatch(
            &probe.device,
            &probe.stock_tile,
            &[
                observed,
                &step.stops,
                &step.partials,
                &step.tile_faults,
                &tile_params_post,
            ],
            step.tiles * TILE,
        );
        timeline.mark("stock_after_verdict");
        timeline.dispatch(
            &probe.device,
            &probe.stock_verdict,
            &[
                &step.partials,
                &step.tile_faults,
                &step.fused_credits,
                &step.status,
                &step.state,
                &verdict_post,
            ],
            WORKGROUP,
        );
    }

    if variant.transactional() {
        timeline.mark("publish");
        // Both publication kernels read the verdict from the first four words of the
        // state they are given, so D can publish from the prototype verdict.
        let verdict_state = if variant.reduced_verdict() {
            &step.state
        } else {
            &step.ledger
        };
        let (kernel, count) = if variant == Variant::CoalescedPublish {
            (&probe.coalesced_publish, capacity * PARTICLE_WORDS)
        } else {
            (&probe.publish, capacity)
        };
        timeline.dispatch(
            &probe.device,
            kernel,
            &[verdict_state, &step.staged, &step.accepted, &commit_params],
            count,
        );
    }

    let (commands, labels) = timeline.finish(&probe.resolve, &probe.staging);
    probe.run(commands, &labels)
}

/// Variant C observes no stock before its step, so the run observes it once, here.
/// This is the one-time cost of the terminal architecture and is deliberately not
/// part of the measured command buffer.
fn seed_constructive_state(probe: &Probe, step: &Step) -> Result<()> {
    let capacity = step.capacity;
    let tile_params_pre = probe.uniform(&[capacity, capacity, step.species, 0]);
    let verdict_pre = probe.uniform(&[
        step.tiles,
        step.species,
        0,
        0,
        capacity,
        0,
        capacity.div_ceil(WORKGROUP),
        0,
    ]);
    let mut timeline = Timeline::new(&probe.device, &probe.queries, "stock seed");
    timeline.mark("stock_seed");
    timeline.dispatch(
        &probe.device,
        &probe.stock_tile,
        &[
            &step.accepted,
            &step.stops,
            &step.partials,
            &step.tile_faults,
            &tile_params_pre,
        ],
        step.tiles * TILE,
    );
    timeline.dispatch(
        &probe.device,
        &probe.stock_verdict,
        &[
            &step.partials,
            &step.tile_faults,
            &step.fused_credits,
            &step.status,
            &step.state,
            &verdict_pre,
        ],
        WORKGROUP,
    );
    let (commands, labels) = timeline.finish(&probe.resolve, &probe.staging);
    probe.run(commands, &labels)?;
    Ok(())
}

// ---------------------------------------------------------------------------
// Fault injection
// ---------------------------------------------------------------------------

/// One corruption applied between the transport pass and the observation.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Faults {
    None,
    /// A fatal word of the transport status, as a failed sample leaves it.
    TransportStatus,
    /// A negative mass in a live slot.
    NegativeMass,
    /// The classification of a retired slot is cleared, so its credit disappears.
    MissingExitCredit,
    /// A live slot is marked as retired, so its stock would be credited twice.
    DoubleCredit,
    /// A store far outside the particle buffer.
    OutOfRangeStore,
    /// A mass that is not a number.
    NonFiniteMass,
    /// A live particle that disappears without a classification.
    LostParticle,
    /// The transport pass is never dispatched, so the step computes nothing.
    SkippedTransport,
}

impl Faults {
    fn name(self) -> &'static str {
        match self {
            Self::None => "none",
            Self::TransportStatus => "transport_status",
            Self::NegativeMass => "negative_mass",
            Self::MissingExitCredit => "missing_exit_credit",
            Self::DoubleCredit => "double_credit",
            Self::OutOfRangeStore => "out_of_range_store",
            Self::NonFiniteMass => "non_finite_mass",
            Self::LostParticle => "lost_particle",
            Self::SkippedTransport => "skipped_transport",
        }
    }

    fn inject(self, probe: &Probe, step: &Step, variant: Variant, timeline: &mut Timeline) {
        if self == Self::None {
            return;
        }
        timeline.mark("injected_fault");
        let value = |bits: u32| {
            probe
                .device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("injected value"),
                    contents: bytemuck::bytes_of(&bits),
                    usage: wgpu::BufferUsages::COPY_SRC,
                })
        };
        match self {
            Self::None => unreachable!("handled above"),
            Self::TransportStatus => {
                let fault = value(1);
                timeline
                    .encoder
                    .copy_buffer_to_buffer(&fault, 0, &step.status, 0, 4);
            }
            Self::NegativeMass => {
                let fault = value((-1.0_f32).to_bits());
                // Slot 1 is alive in every variant; its first mass word is at byte 24.
                // The fault lands in the population the step computes into, so that a
                // transaction can still show its accepted population untouched.
                let offset = u64::from(PARTICLE_WORDS + MASS_WORD) * 4;
                let computed = if variant.transactional() {
                    &step.staged
                } else {
                    &step.accepted
                };
                timeline
                    .encoder
                    .copy_buffer_to_buffer(&fault, 0, computed, offset, 4);
            }
            Self::MissingExitCredit => {
                timeline.encoder.clear_buffer(&step.stops, 0, None);
            }
            Self::DoubleCredit => {
                let fault = value(4);
                timeline
                    .encoder
                    .copy_buffer_to_buffer(&fault, 0, &step.stops, 4, 4);
            }
            Self::SkippedTransport => {}
            Self::NonFiniteMass | Self::LostParticle => {
                let (bits, word) = if self == Self::NonFiniteMass {
                    (f32::NAN.to_bits(), MASS_WORD)
                } else {
                    (0, FLAGS_WORD)
                };
                let fault = value(bits);
                let offset = u64::from(2 * PARTICLE_WORDS + word) * 4;
                let computed = if variant.transactional() {
                    &step.staged
                } else {
                    &step.accepted
                };
                timeline
                    .encoder
                    .copy_buffer_to_buffer(&fault, 0, computed, offset, 4);
            }
            Self::OutOfRangeStore => {
                let params = probe.uniform(&[step.capacity * PARTICLE_WORDS + 4096, 0, 0, 0]);
                let computed = if variant.transactional() {
                    &step.staged
                } else {
                    &step.accepted
                };
                timeline.dispatch(&probe.device, &probe.out_of_range, &[computed, &params], 1);
            }
        }
    }
}

// ---------------------------------------------------------------------------
// Measurement
// ---------------------------------------------------------------------------

fn median(values: &mut [f64]) -> f64 {
    values.sort_by(f64::total_cmp);
    values[values.len() / 2]
}

/// Measure one variant: median of `ITERATIONS` warm steps after one discarded step.
fn measure(probe: &Probe, step: &Step, variant: Variant) -> Result<Value> {
    let mut segments: Vec<Vec<(String, f64)>> = Vec::new();
    for iteration in 0..=ITERATIONS {
        step.reset(probe);
        if variant == Variant::Constructive {
            seed_constructive_state(probe, step)?;
        }
        let times = encode_step(probe, step, variant, Step::TIMED_STRIDE, Faults::None)?;
        if iteration > 0 {
            segments.push(times);
        }
    }
    let committed = accepted_verdict(probe, step, variant)?;
    ensure!(
        committed,
        "{}: the measured step was not accepted ({}); the probe would time a skipped publication",
        variant.name(),
        verdict_status(probe, step, variant)?
    );
    let names: Vec<String> = segments[0].iter().map(|(name, _)| name.clone()).collect();
    let mut passes = serde_json::Map::new();
    let mut total = 0.0;
    for (index, name) in names.iter().enumerate() {
        let mut values: Vec<f64> = segments.iter().map(|row| row[index].1).collect();
        let value = median(&mut values);
        total += value;
        passes.insert(name.clone(), json!(value));
    }
    Ok(json!({
        "variant": variant.name(),
        "resident_populations": variant.populations(),
        "device_bytes": resident_bytes(step, variant),
        "full_population_copies_per_step": u32::from(variant.transactional()) * 2,
        "record_writes_per_particle": variant.record_writes_per_particle(),
        "words_cleared_per_step": if variant == Variant::Constructive {
            u64::from(step.capacity)
        } else {
            6 * (u64::from(step.capacity) + 1) + 1 + u64::from(step.capacity)
        },
        "pass_ms": passes,
        "command_buffer_ms": total,
        "iterations": segments.len(),
    }))
}

/// Device bytes the variant keeps resident for the particle transaction.
fn resident_bytes(step: &Step, variant: Variant) -> u64 {
    let particles = u64::from(step.capacity) * u64::from(PARTICLE_WORDS) * 4;
    let status = (6 * (u64::from(step.capacity) + 1) + 1) * 4;
    let stops = u64::from(step.capacity) * 4;
    let reduction = u64::from(step.tiles) * 10 * 4;
    u64::from(variant.populations()) * particles + status + stops + reduction
}

/// The verdict words of the variant's state machine, for a diagnosable failure.
fn verdict_status(probe: &Probe, step: &Step, variant: Variant) -> Result<String> {
    let words = if variant.reduced_verdict() {
        probe.download(&step.state, 4)?
    } else {
        probe.download(&step.ledger, 4)?
    };
    Ok(format!(
        "code {}, step {}, lane {}, committed {}",
        words[0],
        words[1],
        i64::from(words[2]),
        words[3]
    ))
}

/// Whether the variant's own state machine accepted the last step.
fn accepted_verdict(probe: &Probe, step: &Step, variant: Variant) -> Result<bool> {
    let words = if variant.reduced_verdict() {
        probe.download(&step.state, 4)?
    } else {
        probe.download(&step.ledger, 4)?
    };
    Ok(words[0] == 0 && words[3] == 1)
}

/// Particle bytes the step computed, and whether its own state machine published them.
/// The comparison does not require an accepted step: whether a correct step is accepted
/// is a property of the audit, and is reported on its own.
fn step_result(probe: &Probe, step: &Step, variant: Variant) -> Result<(Vec<u32>, bool)> {
    step.reset(probe);
    if variant == Variant::Constructive {
        seed_constructive_state(probe, step)?;
    }
    encode_step(probe, step, variant, step.exit_stride.get(), Faults::None)?;
    let accepted = accepted_verdict(probe, step, variant)?;
    let computed = if variant.transactional() {
        &step.staged
    } else {
        &step.accepted
    };
    let words = probe.download(computed, (step.capacity * PARTICLE_WORDS) as usize)?;
    Ok((words, accepted))
}

/// Compare the accepted population of every variant with the current architecture.
fn equivalence(probe: &Probe, step: &Step) -> Result<Value> {
    let (reference, reference_accepted) = step_result(probe, step, Variant::Transaction)?;
    let mut rows = vec![json!({
        "variant": Variant::Transaction.name(),
        "identical_to_A_transaction": true,
        "differing_words": 0,
        "step_accepted": reference_accepted,
    })];
    for variant in [
        Variant::CoalescedPublish,
        Variant::ParallelAudit,
        Variant::Terminal,
        Variant::Constructive,
    ] {
        let (candidate, accepted) = step_result(probe, step, variant)?;
        let differing = reference
            .iter()
            .zip(&candidate)
            .filter(|(a, b)| a != b)
            .count();
        rows.push(json!({
            "variant": variant.name(),
            "identical_to_A_transaction": differing == 0,
            "differing_words": differing,
            "step_accepted": accepted,
        }));
    }
    // The inventories of both state machines must agree on the same step. Each is
    // read directly after the run that produced it.
    step_result(probe, step, Variant::Transaction)?;
    let production = probe.download(&step.ledger, LEDGER_WORDS)?;
    step_result(probe, step, Variant::Constructive)?;
    let prototype = probe.download(&step.state, 4 + 4 * 4)?;
    // The airborne reservoir of #38, and the stock the prototype observed.
    let production_airborne = f32::from_bits(production[8]);
    let prototype_airborne = f32::from_bits(prototype[4]);
    Ok(json!({
        "particles": rows,
        "airborne_kg": {"A_transaction": production_airborne, "C_constructive": prototype_airborne,
            "identical_bits": production_airborne.to_bits() == prototype_airborne.to_bits()},
        "expected_airborne_kg": step.initial_stock() - step.exit_stock(step.exit_stride.get()),
    }))
}

/// Inject one fault per boundary and record whether the step stays unpublished. The
/// verdict of the same configuration without a fault is recorded next to it, so a
/// refusal is only evidence of detection where the clean step is accepted.
fn faults(probe: &Probe, step: &Step) -> Result<Value> {
    let mut baseline = std::collections::BTreeMap::new();
    for variant in Variant::ALL {
        let (_, accepted) = step_result(probe, step, variant)?;
        baseline.insert(variant.name(), accepted);
    }
    let mut rows = Vec::new();
    for fault in [
        Faults::TransportStatus,
        Faults::NegativeMass,
        Faults::MissingExitCredit,
        Faults::DoubleCredit,
        Faults::NonFiniteMass,
        Faults::LostParticle,
        Faults::OutOfRangeStore,
        Faults::SkippedTransport,
    ] {
        for variant in [
            Variant::Transaction,
            Variant::CoalescedPublish,
            Variant::ParallelAudit,
            Variant::Terminal,
            Variant::Constructive,
        ] {
            step.reset(probe);
            if variant == Variant::Constructive {
                seed_constructive_state(probe, step)?;
            }
            let scopes = [wgpu::ErrorFilter::Validation, wgpu::ErrorFilter::Internal]
                .map(|filter| probe.device.push_error_scope(filter));
            encode_step(probe, step, variant, step.exit_stride.get(), fault)?;
            let device_errors: Vec<String> = scopes
                .into_iter()
                .rev()
                .filter_map(|scope| pollster::block_on(scope.pop()))
                .map(|error| error.to_string())
                .collect();
            let accepted = accepted_verdict(probe, step, variant)?;
            let published = accepted_particles_changed(probe, step, variant)?;
            rows.push(json!({
                "fault": fault.name(), "variant": variant.name(),
                "baseline_accepted": baseline[variant.name()],
                "step_accepted": accepted,
                "accepted_particles_changed": published,
                "device_errors": device_errors,
            }));
        }
    }
    Ok(json!(rows))
}

/// Whether the accepted population differs from the state before the step.
fn accepted_particles_changed(probe: &Probe, step: &Step, _variant: Variant) -> Result<bool> {
    // The accepted population is the inventory of record; a transaction leaves it
    // untouched until it publishes, a terminal step mutates it as it computes.
    let now = probe.download(&step.accepted, (step.capacity * PARTICLE_WORDS) as usize)?;
    Ok(now != step.initial)
}

/// The measured balance residual of one correct step, against the tolerance that the
/// #38 closure test allows for it. Read from the prototype reduction, which reports its
/// own sums; the production audit keeps its sums only on success.
fn closure_residual(probe: &Probe, step: &Step) -> Result<Value> {
    step.reset(probe);
    seed_constructive_state(probe, step)?;
    encode_step(
        probe,
        step,
        Variant::Constructive,
        step.exit_stride.get(),
        Faults::None,
    )?;
    let words = probe.download(&step.state, 4 + 4 * 4)?;
    let airborne = f32::from_bits(words[4]);
    let exits = f32::from_bits(words[8]);
    let before = f32::from_bits(words[12]);
    let residual = f64::from(before) - f64::from(airborne) - f64::from(exits);
    Ok(json!({
        "accepted": words[0] == 0 && words[3] == 1,
        "exit_share": f64::from(step.exit_stock(step.exit_stride.get())) / f64::from(step.initial_stock()),
        "stock_before_kg": before,
        "stock_after_kg": airborne,
        "credited_exit_kg": exits,
        "residual_kg": residual,
        "allowed_kg": f64::from(LEDGER_TOLERANCE) * f64::from(exits),
        "residual_over_allowed": residual.abs() / (f64::from(LEDGER_TOLERANCE) * f64::from(exits)),
    }))
}

/// Observe the airborne stock with the production reduction itself and carry it as the
/// #38 reservoir, which is the state a running simulation is in.
fn adopt_carried_stock(probe: &Probe, step: &Step) -> Result<Value> {
    step.carried_stock.set(f32::NAN);
    // A step without exits, so that only the reduction of the stock is observed.
    let balance = production_balance(probe, step, 0)?;
    let observed = balance["stock_before_kg"].as_f64().context("no stock")?;
    #[allow(clippy::cast_possible_truncation)]
    step.carried_stock.set(observed as f32);
    // With the reservoir adopted, the same step must be accepted; otherwise the timed
    // step would measure a skipped publication.
    let adopted = production_balance(probe, step, 0)?;
    Ok(json!({
        "exact_kg": f64::from(step.initial_stock()),
        "production_reduction_kg": observed,
        "error_kg": observed - f64::from(step.initial_stock()),
        "relative_error": (observed - f64::from(step.initial_stock())) / f64::from(step.initial_stock()),
        "seeded_from_host": balance,
        "seeded_from_reduction": adopted,
    }))
}

/// Candidate exit shares, from one in ten particles to one in a hundred thousand.
const EXIT_STRIDES: [u32; 5] = [10, 100, 1000, 10_000, 100_000];

/// Choose the exit share of the steps that retire particles: the first candidate the
/// production audit accepts for a correct step. Reported, not assumed.
fn choose_exit_stride(probe: &Probe, step: &Step) -> Result<Value> {
    let mut rows = Vec::new();
    let mut chosen = None;
    for stride in EXIT_STRIDES {
        if stride > step.capacity {
            continue;
        }
        let balance = production_balance(probe, step, stride)?;
        let accepted = balance["accepted"].as_bool().unwrap_or(false);
        rows.push(balance);
        if accepted && chosen.is_none() {
            chosen = Some(stride);
        }
    }
    if let Some(stride) = chosen {
        step.exit_stride.set(stride);
    }
    Ok(json!({
        "chosen_exit_stride": chosen,
        "production_audit_accepts_any_share": chosen.is_some(),
        "exit_share": f64::from(step.exit_stock(step.exit_stride.get()))
            / f64::from(step.initial_stock()),
        "candidates": rows,
    }))
}

/// Run the attributed copy of the production audit on one correct step and report
/// which clause decides, plus the totals its own reduction produced.
fn production_balance(probe: &Probe, step: &Step, exit_stride: u32) -> Result<Value> {
    step.reset(probe);
    let capacity = step.capacity;
    let ledger_params = probe.uniform(&[capacity, 0, 0, step.species, 0, 1, 0, 0]);
    let transport_params = probe.uniform(&[capacity, capacity, 0, exit_stride]);
    let mut timeline = Timeline::new(&probe.device, &probe.queries, "attributed audit");
    timeline.mark("step");
    timeline.encoder.copy_buffer_to_buffer(
        &step.accepted,
        0,
        &step.released,
        0,
        step.accepted.size(),
    );
    timeline.encoder.copy_buffer_to_buffer(
        &step.released,
        0,
        &step.staged,
        0,
        step.released.size(),
    );
    timeline.dispatch(
        &probe.device,
        &probe.transport_paired,
        &[
            &step.released,
            &step.staged,
            &step.stops,
            &step.fused_credits,
            &transport_params,
        ],
        capacity,
    );
    timeline.dispatch(
        &probe.device,
        &probe.diagnostic_audit,
        &[
            &step.accepted,
            &step.released,
            &step.batch,
            &step.staged,
            &step.stops,
            &step.status,
            &step.ledger,
            &ledger_params,
        ],
        WORKGROUP,
    );
    let (commands, labels) = timeline.finish(&probe.resolve, &probe.staging);
    probe.run(commands, &labels)?;
    let words = probe.download(&step.ledger, LEDGER_WORDS)?;
    let total = |offset: usize| f64::from(f32::from_bits(words[offset]));
    // State layout: status (4 words), eleven reservoir vectors, then the Totals of
    // the last step: before, release, sample, exit, airborne.
    let before = total(48);
    let release = total(52);
    let sample = total(56);
    let exit = total(60);
    let airborne = total(64);
    Ok(json!({
        "exit_share": f64::from(step.exit_stock(exit_stride)) / f64::from(step.initial_stock()),
        "clause": words[0],
        "accepted": words[0] == 0 && words[3] == 1,
        "stock_before_kg": before,
        "release_kg": release,
        "sample_kg": sample,
        "credited_exit_kg": exit,
        "stock_after_kg": airborne,
        "release_residual_kg": sample - before - release,
        "exit_residual_kg": sample - airborne - exit,
        "exit_allowed_kg": f64::from(LEDGER_TOLERANCE) * exit,
    }))
}

/// Smallest exiting mass share at which each audit still accepts a correct step.
fn closure_resolution(probe: &Probe, step: &Step) -> Result<Value> {
    let mut rows = Vec::new();
    for exponent in 1..=5_u32 {
        let stride = 10_u32.pow(exponent);
        if stride > step.capacity {
            break;
        }
        let mut row = serde_json::Map::new();
        #[allow(clippy::cast_precision_loss)]
        let share = f64::from(step.exit_stock(stride)) / f64::from(step.initial_stock());
        row.insert("exit_share".into(), json!(share));
        row.insert("exit_stride".into(), json!(stride));
        for variant in [Variant::Transaction, Variant::Constructive] {
            step.reset(probe);
            if variant == Variant::Constructive {
                seed_constructive_state(probe, step)?;
            }
            encode_step(probe, step, variant, stride, Faults::None)?;
            row.insert(
                variant.name().into(),
                json!(accepted_verdict(probe, step, variant)?),
            );
        }
        rows.push(Value::Object(row));
    }
    Ok(json!(rows))
}

// ---------------------------------------------------------------------------
// Entry point
// ---------------------------------------------------------------------------

fn revision() -> String {
    std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .ok()
        .and_then(|output| String::from_utf8(output.stdout).ok())
        .map(|text| text.trim().to_string())
        .unwrap_or_default()
}

#[allow(clippy::too_many_lines)]
fn main() -> Result<()> {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let output: PathBuf = arguments
        .first()
        .context("usage: <report.json> [--particles N ...] [--variants NAME ...] [--species N]")?
        .into();
    let mut particles: Vec<u32> = Vec::new();
    let mut species = 1_u32;
    let mut selected: Vec<String> = Variant::ALL
        .iter()
        .map(|variant| variant.name().to_string())
        .collect();
    let mut index = 1;
    while index < arguments.len() {
        let flag = arguments[index].as_str();
        let values: Vec<&String> = arguments[index + 1..]
            .iter()
            .take_while(|value| !value.starts_with("--"))
            .collect();
        match flag {
            "--particles" => {
                ensure!(!values.is_empty(), "--particles needs at least one count");
                particles = values
                    .iter()
                    .map(|value| value.parse())
                    .collect::<Result<_, _>>()?;
            }
            "--variants" => {
                ensure!(!values.is_empty(), "--variants needs at least one name");
                for value in &values {
                    ensure!(
                        Variant::ALL
                            .iter()
                            .any(|variant| variant.name() == value.as_str()),
                        "unknown variant `{value}`"
                    );
                }
                selected = values.iter().map(|value| (*value).clone()).collect();
            }
            "--species" => {
                ensure!(values.len() == 1, "--species needs exactly one value");
                species = values[0].parse()?;
            }
            other => bail!("unknown argument `{other}`"),
        }
        index += 1 + values.len();
    }
    if particles.is_empty() {
        particles = vec![100_000, 1_000_000];
    }
    ensure!((1..=4).contains(&species), "species must be 1 to 4");
    let probe = Probe::new()?;
    let mut sizes = serde_json::Map::new();
    for count in particles {
        // Without a transactional variant the process holds one population, so its
        // peak device memory can be observed. Every check below compares against the
        // current production structure and therefore needs the snapshots.
        let snapshots = Variant::ALL.iter().any(|variant| {
            variant.transactional() && selected.iter().any(|name| name == variant.name())
        });
        let step = Step::new(&probe, count, species, snapshots);
        let mut variants = Vec::new();
        let mut record = serde_json::Map::new();
        if snapshots {
            // The balance of one correct step is reported before anything is timed, so
            // a rejected measurement can be read instead of only being refused.
            let carried = adopt_carried_stock(&probe, &step)?;
            println!(
                "{count}: carried stock {}",
                serde_json::to_string(&carried)?
            );
            let chosen = choose_exit_stride(&probe, &step)?;
            println!(
                "{count}: exit stride {}",
                serde_json::to_string(&chosen["chosen_exit_stride"])?
            );
            let residual = closure_residual(&probe, &step)?;
            let production = production_balance(&probe, &step, step.exit_stride.get())?;
            println!(
                "{count}: prototype balance {}",
                serde_json::to_string(&residual)?
            );
            println!(
                "{count}: production balance {}",
                serde_json::to_string(&production)?
            );
            for variant in Variant::ALL {
                if selected.iter().any(|name| name == variant.name()) {
                    variants.push(measure(&probe, &step, variant)?);
                }
            }
            record.insert("equivalence".into(), equivalence(&probe, &step)?);
            record.insert("faults".into(), faults(&probe, &step)?);
            record.insert(
                "closure_resolution".into(),
                closure_resolution(&probe, &step)?,
            );
            record.insert("closure_residual".into(), residual);
            record.insert("production_balance".into(), production);
            record.insert("carried_stock".into(), carried);
            record.insert("exit_share_choice".into(), chosen);
        } else {
            for variant in Variant::ALL {
                if selected.iter().any(|name| name == variant.name()) {
                    variants.push(measure(&probe, &step, variant)?);
                }
            }
            record.insert(
                "checks".into(),
                json!("skipped: this process holds no snapshot populations"),
            );
        }
        record.insert("variants".into(), json!(variants));
        record.insert("reduction_tiles".into(), json!(step.tiles));
        record.insert("probe_device_bytes".into(), json!(step.bytes));
        record.insert("snapshot_populations_allocated".into(), json!(snapshots));
        let record = Value::Object(record);
        println!("{count}: {}", serde_json::to_string(&record["variants"])?);
        sizes.insert(count.to_string(), record);
    }
    let report = json!({
        "schema": "flexpart-gpu.step-architecture-487.v1",
        "issue": 487,
        "revision": revision(),
        "adapter": probe.adapter,
        "timestamp_period_ns": probe.period_ns,
        "species": species,
        "measured_variants": selected,
        "timed_step_retires_particles": false,
        "exit_permille": EXIT_PERMILLE,
        "particle_mass_kg": PARTICLE_MASS_KG,
        "ledger_relative_tolerance": LEDGER_TOLERANCE,
        "statistic": "median over the warm steps of one process",
        "particles": sizes,
    });
    if let Some(parent) = output.parent() {
        if !parent.as_os_str().is_empty() {
            std::fs::create_dir_all(parent)?;
        }
    }
    std::fs::write(&output, serde_json::to_vec_pretty(&report)?)?;
    println!("wrote {}", output.display());
    Ok(())
}
