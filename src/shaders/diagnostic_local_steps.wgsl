// DIAGNOSTIC (#630): several local steps of FLEXPART 11.2 in one synchronization interval.
// `timestep_local_steps.rs` owns this file and builds it for tests and the Cargo feature
// `timestep-diagnostic-630` only. Owner of its removal is #685.
//
// It follows `advance`, `adv_in_pbl` and `adv_above_pbl` (advance_mod.f90:38-336, 338-447, 452-662)
// for a fixed local step: the sums of the displacement, the order of turbulence and mean vertical wind,
// the exit from the layer with the step above it for the time that is left, and the condition of the
// Petterssen correction (299). docs/research/timestep-local-steps-630.md has the rules and lines.
//
// Everything else belongs to production: samplers, gate, velocities above the layer, turbulence kernel
// and transport. The host puts three pieces of production text before this file, so direction, mirror and
// the check of a sampled wind exist once (`pbl_sample_gate.wgsl`, `above_layer_height.wgsl`).
//
// A pass takes a lane only in its turn: `progress` names the interval, the local step and the phase that
// the pass before has left. Anything else raises the fatal word of the run, which the corrector, the
// guard and the mass audit of production read.
struct Particle {
    pos_x: f32, pos_y: f32, pos_z: f32, cell_x: i32, cell_y: i32, flags: u32,
    mass: array<f32, 4>, vel_u: f32, vel_v: f32, vel_w: f32,
    turb_u: f32, turb_v: f32, turb_w: f32, time: i32, timestep: i32,
    time_mem: i32, time_split: i32, release_point: i32, class_id: i32, cbt: i32, logical_id: u32,
};
struct Params {
    capacity: u32, active_count: u32, fatal_word: u32, wind_workgroups: u32,
    stage: u32, local_step: u32, local_steps: u32, step_s: u32,
    interval_s: u32, substeps: u32, target_levels: u32, top_margin_m: f32,
    // Names the interval in `progress`.
    interval_tag: u32, pad0: u32, pad1: u32, pad2: u32,
};
@group(0) @binding(0) var<storage, read_write> particles: array<Particle>;
@group(0) @binding(1) var<storage, read_write> local_steps: array<LocalStep>;
// U, V and W [m/s] of this local step, as in `pbl_sample_gate.wgsl`, but never replaced.
@group(0) @binding(2) var<storage, read> winds: array<f32>;
@group(0) @binding(3) var<storage, read> wind_status: array<u32>;
@group(0) @binding(4) var<storage, read_write> pbl_samples: array<vec4<f32>>;
@group(0) @binding(5) var<storage, read_write> run_status: array<atomic<u32>>;
// The six sampled components of the transport: first wind, then second wind.
@group(0) @binding(6) var<storage, read_write> transport_winds: array<f32>;
@group(0) @binding(7) var<storage, read> target_heights: array<f32>;
@group(0) @binding(8) var<storage, read> target_status: array<u32>;
@group(0) @binding(9) var<uniform> params: Params;

const FLAG_ACTIVE: u32 = 1u;
const LANE_VALID: u32 = 2u;
const TARGET_COMPLETE: u32 = 2u;

// Flags of a lane record.
const TAKES_PART: u32 = 1u;
const IS_FINISHED: u32 = 2u;
const IS_CORRECTED: u32 = 4u;

const STAGE_BEGIN: u32 = 0u;
const STAGE_ADMIT: u32 = 1u;
const STAGE_ADVANCE: u32 = 2u;
const STAGE_FINISH: u32 = 3u;
const STAGE_PREDICT: u32 = 4u;
const STAGE_CORRECT: u32 = 5u;
const STAGE_CLOSE: u32 = 6u;

fn finite(value: f32) -> bool { return (bitcast<u32>(value) & 0x7f800000u) != 0x7f800000u; }

fn refuse() { atomicStore(&run_status[params.fatal_word], 1u); }

// Phase of a local step. The last ones belong to the transport, with the local step behind the interval.
fn progress_of(local_step: u32, phase: u32) -> u32 {
    return params.interval_tag + 4u * local_step + phase;
}

// Whether this pass may take the lane. A lane out of turn ends the run.
fn is_turn(lane: u32, progress: u32) -> bool {
    if (atomicLoad(&run_status[params.fatal_word]) != 0u) { return false; }
    if (local_steps[lane].progress == progress) { return true; }
    refuse();
    return false;
}

// advance_mod.f90:871-898 with the margin of the transport.
fn below_top(height_m: f32) -> f32 {
    let top = target_heights[params.target_levels - 1u];
    return select(height_m, top - params.top_margin_m, height_m >= top);
}

// Start of the interval, before the gate replaces the velocities.
fn begin(lane: u32) {
    let p = particles[lane];
    var record = LocalStep();
    if (lane < params.active_count && (p.flags & FLAG_ACTIVE) != 0u) {
        record.turb_u = p.turb_u;
        record.turb_v = p.turb_v;
        record.turb_w = p.turb_w;
        record.start_height_m = p.pos_z;
        record.flags = TAKES_PART;
        record.progress = progress_of(0u, 0u);
    }
    local_steps[lane] = record;
}

// After the gate: keep the wind of this local step. A particle above the layer makes its one step for
// all the time that is left (advance_mod.f90:338-447) with the velocities of the gate [m/s].
fn admit(lane: u32) {
    if ((local_steps[lane].flags & IS_FINISHED) != 0u || !is_turn(lane, progress_of(params.local_step, 0u))) { return; }
    let p = particles[lane];
    let region = params.capacity + 1u;
    let wind = vec3<f32>(winds[lane], winds[params.capacity + lane], winds[2u * params.capacity + lane]);
    let h = abs(pbl_samples[lane].w);
    if (params.local_step == 0u) { local_steps[lane].mixing_height_m = h; }
    // The layer belongs to the interval, so its height has the same bits in each local step.
    if ((p.flags & FLAG_ACTIVE) == 0u || !has_wind(lane, wind.xy)
        || wind_status[2u * region] != 0u || wind_status[2u * region + lane + 1u] != LANE_VALID
        || bitcast<u32>(local_steps[lane].mixing_height_m) != bitcast<u32>(h)
        || target_status[0] != TARGET_COMPLETE) {
        refuse();
        return;
    }
    local_steps[lane].u = wind.x;
    local_steps[lane].v = wind.y;
    local_steps[lane].w = wind.z;
    if (pbl_samples[lane].w >= 0.0) {
        local_steps[lane].progress = progress_of(params.local_step, 1u);
        return;
    }
    let rest_s = params.interval_s - params.local_step * params.step_s;
    let dt = f32(rest_s);
    local_steps[lane].dx += (wind.x + p.turb_u) * dt;
    local_steps[lane].dy += (wind.y + p.turb_v) * dt;
    particles[lane].pos_z = below_top(mirrored_at_ground(p.pos_z + (wind.z + p.turb_w) * dt, h));
    local_steps[lane].above_layer_s += rest_s;
    local_steps[lane].last_step_s = rest_s;
    local_steps[lane].elapsed_s += rest_s;
    local_steps[lane].flags |= IS_FINISHED;
    local_steps[lane].progress = progress_of(params.local_steps, 0u);
    // No later local step of this interval may take the particle. `finish` gives the flag back.
    particles[lane].flags &= ~FLAG_ACTIVE;
}

// After the turbulence of a local step in the layer (advance_mod.f90:609-645). The turbulent velocities
// of the particle are its state again, along and across the wind.
fn advance(lane: u32) {
    if ((local_steps[lane].flags & IS_FINISHED) != 0u || !is_turn(lane, progress_of(params.local_step, 2u))) { return; }
    let p = particles[lane];
    let dt = f32(params.step_s);
    local_steps[lane].dx += local_steps[lane].u * dt;
    local_steps[lane].dy += local_steps[lane].v * dt;
    local_steps[lane].along += p.turb_u * dt;
    local_steps[lane].across += p.turb_v * dt;
    var height_m = below_top(p.pos_z + local_steps[lane].w * dt);
    // Above the layer the next gate sees the particle and gives it the step for the rest (630-637).
    if (height_m <= local_steps[lane].mixing_height_m) { height_m = mirrored_at_ground(height_m, local_steps[lane].mixing_height_m); }
    particles[lane].pos_z = height_m;
    local_steps[lane].turb_u = p.turb_u;
    local_steps[lane].turb_v = p.turb_v;
    local_steps[lane].turb_w = p.turb_w;
    local_steps[lane].layer_steps += 1u;
    local_steps[lane].substeps += params.substeps;
    local_steps[lane].last_step_s = params.step_s;
    local_steps[lane].elapsed_s += params.step_s;
    local_steps[lane].progress = progress_of(params.local_step + 1u, 0u);
}

// Whether the particle holds the state of its last local step in the layer. The gate lends the velocity
// fields of a particle to the step above the layer, and the kernel gives them back.
fn has_kept_state(p: Particle, r: LocalStep) -> bool {
    let of_particle = vec3<f32>(p.turb_u, p.turb_v, p.turb_w);
    return all(bitcast<vec3<u32>>(of_particle) == bitcast<vec3<u32>>(vec3<f32>(r.turb_u, r.turb_v, r.turb_w)));
}

// The interval is complete, or the run ends.
fn finish(lane: u32) {
    if (!is_turn(lane, progress_of(params.local_steps, 0u))) { return; }
    let p = particles[lane];
    let r = local_steps[lane];
    if (r.elapsed_s != params.interval_s || r.layer_steps * params.step_s + r.above_layer_s != params.interval_s
        || r.substeps != r.layer_steps * params.substeps || !has_kept_state(p, r)
        || !finite(r.dx) || !finite(r.dy) || !finite(r.along) || !finite(r.across) || !finite(p.pos_z)
        || !finite(p.turb_u) || !finite(p.turb_v) || !finite(p.turb_w)) {
        refuse();
        return;
    }
    local_steps[lane].progress = progress_of(params.local_steps, 1u);
    particles[lane].flags |= FLAG_ACTIVE;
}

// Between the first wind sample of the transport and its predictor: the sums as velocities over the
// interval. `windalign` turns the turbulent one into the direction of the summed mean displacement
// (advance_mod.f90:273). The height is already the one of the end.
fn predict(lane: u32) {
    if (!is_turn(lane, progress_of(params.local_steps, 1u))) { return; }
    let r = local_steps[lane];
    let mean = vec2<f32>(r.dx, r.dy);
    let size = max(abs(mean.x), abs(mean.y));
    if (!(is_zero(mean.x) && is_zero(mean.y)) && size < MIN_WIND_M_S) {
        refuse();
        return;
    }
    let interval_s = f32(params.interval_s);
    let pair = turned(mean, vec2<f32>(r.along, r.across));
    transport_winds[lane] = mean.x / interval_s;
    transport_winds[params.capacity + lane] = mean.y / interval_s;
    transport_winds[2u * params.capacity + lane] = 0.0;
    particles[lane].turb_u = pair.x / interval_s;
    particles[lane].turb_v = pair.y / interval_s;
    particles[lane].turb_w = 0.0;
    // The mark of a particle that the correction mirrors at the ground. 11.2 does it for all (761-765).
    pbl_samples[lane].w = -r.mixing_height_m;
    local_steps[lane].progress = progress_of(params.local_steps, 2u);
}

// Between the second wind sample and the corrector. The correction uses the wind of the last local step,
// and happens only if this step has the length of the interval (advance_mod.f90:299, 664-774).
fn correct(lane: u32) {
    if (!is_turn(lane, progress_of(params.local_steps, 2u))) { return; }
    let n = params.capacity;
    if (local_steps[lane].last_step_s == params.interval_s) {
        let last = vec3<f32>(local_steps[lane].u, local_steps[lane].v, local_steps[lane].w);
        // The corrector adds the first wind and this velocity. Their sum stays the displacement.
        particles[lane].turb_u = (transport_winds[lane] + particles[lane].turb_u) - last.x;
        particles[lane].turb_v = (transport_winds[n + lane] + particles[lane].turb_v) - last.y;
        transport_winds[lane] = last.x;
        transport_winds[n + lane] = last.y;
        transport_winds[2u * n + lane] = last.z;
        local_steps[lane].flags |= IS_CORRECTED;
    } else {
        for (var k = 0u; k < 3u; k++) {
            transport_winds[(3u + k) * n + lane] = transport_winds[k * n + lane];
        }
    }
    local_steps[lane].progress = progress_of(params.local_steps, 3u);
}

// After the transport: the particle holds the state of the layer again.
fn close(lane: u32) {
    if (!is_turn(lane, progress_of(params.local_steps, 3u))) { return; }
    particles[lane].turb_u = local_steps[lane].turb_u;
    particles[lane].turb_v = local_steps[lane].turb_v;
    particles[lane].turb_w = local_steps[lane].turb_w;
    local_steps[lane].progress = progress_of(params.local_steps + 1u, 0u);
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let lane = gid.y * (nwg.x * 64u) + gid.x;
    if (lane >= params.capacity) { return; }
    if (params.stage == STAGE_BEGIN) {
        begin(lane);
        return;
    }
    if ((local_steps[lane].flags & TAKES_PART) == 0u) { return; }
    switch (params.stage) {
        case STAGE_ADMIT: { admit(lane); }
        case STAGE_ADVANCE: { advance(lane); }
        case STAGE_FINISH: { finish(lane); }
        case STAGE_PREDICT: { predict(lane); }
        case STAGE_CORRECT: { correct(lane); }
        case STAGE_CLOSE: { close(lane); }
        default: { refuse(); }
    }
}
