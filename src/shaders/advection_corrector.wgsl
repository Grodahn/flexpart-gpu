// advance_mod.f90:664-779: correct the boundary-adjusted predictor by half the wind difference.
// The prepended file owns the height, as for `advection_predictor_query.wgsl`.
// The particle changes in place: only its position, cell and mean velocity are assigned, never a
// mass word (docs/mass-ledger.md, "Retired slots on one population"). A step cannot be undone. A
// failure leaves the population unusable, and the guard ends every trajectory of the run.
// advance_mod.f90:879,893: params.top_margin_m is the original f32 100*(nxmax/3.e5), evaluated
// once on the host because WGSL division is not correctly rounded and may be contracted.
// #286 stage-local X (params.x_mode == 1): advance_mod.f90:751,768 -> update_xy:792-793,
// x_final = x_placed_predictor + (((u1 - u0) * 0.5) * dt) * dxconst / cos(latitude), with the
// latitude of the same lane's placed predictor. Y, Z, exits and boundaries keep their contract.
struct Particle {
    pos_x: f32, pos_y: f32, pos_z: f32, cell_x: i32, cell_y: i32, flags: u32,
    mass: array<f32, 4>, vel_u: f32, vel_v: f32, vel_w: f32,
    turb_u: f32, turb_v: f32, turb_w: f32, time: i32, timestep: i32,
    time_mem: i32, time_split: i32, release_point: i32, class_id: i32, cbt: i32, pad0: u32,
};
struct Params { capacity: u32, active_count: u32, nx: u32, ny: u32,
    dt: f32, x_scale: f32, y_scale: f32, target_levels: u32,
    top_margin_m: f32, stop_route: u32, forward_exits: u32, periodic_x: u32,
    x_mode: u32, dxconst: f32, dy_deg: f32, ylat0_deg: f32,
    pi180: f32, record_tag: u32, pad1: u32, pad2: u32 };
@group(0) @binding(0) var<storage, read_write> particles: array<Particle>;
@group(0) @binding(1) var<storage, read> velocities: array<f32>;
@group(0) @binding(2) var<storage, read_write> status: array<atomic<u32>>;
@group(0) @binding(3) var<storage, read> target_heights: array<f32>;
@group(0) @binding(4) var<storage, read> target_status: array<u32>;
// Resident predictor state written by advection_predictor_query.wgsl. Later steps reuse the buffer.
@group(0) @binding(5) var<storage, read_write> predictor_state: array<u32>;
@group(0) @binding(6) var<storage, read_write> stops: array<u32>;
@group(0) @binding(PARAMS_BINDING) var<uniform> params: Params;
fn failed() -> bool {
    for (var stage = 0u; stage < 6u; stage++) {
        if (atomicLoad(&status[stage * (params.capacity + 1u)]) != 0u) { return true; }
    }
    return atomicLoad(&status[6u * (params.capacity + 1u)]) != 0u;
}
fn finite(v: f32) -> bool { return (bitcast<u32>(v) & 0x7f800000u) != 0x7f800000u; }
const MAX_LATITUDE_OPERAND_RAD: f32 = 1.5707963;
fn state(region: u32, lane: u32) -> u32 { return predictor_state[region * params.capacity + lane]; }
// Identical to advection_predictor_query.wgsl: Cephes binary32 kernels for |x| < pi/2.
fn cos_f32(x: f32) -> f32 {
    let a = abs(x);
    if (a <= 0.78539816) {
        let z = a * a;
        let tail = ((2.443315711809948e-5 * z - 1.388731625493765e-3) * z + 4.166664568298827e-2) * z * z;
        return (tail - 0.5 * z) + 1.0;
    }
    let r = ((1.5703125 - a) + 4.837512969970703125e-4) + 7.54978995489188216e-8;
    let z = r * r;
    return ((-1.9515295891e-4 * z + 8.3321608736e-3) * z - 1.6666654611e-1) * z * r + r;
}
fn latitude_operand(grid_y: f32) -> f32 { return (grid_y * params.dy_deg + params.ylat0_deg) * params.pi180; }
fn regional_x_scale(cell_y: i32, fraction_y: f32) -> vec3<f32> {
    let grid_y = f32(cell_y) + fraction_y;
    let operand = latitude_operand(grid_y);
    if (!finite(operand) || abs(operand) >= MAX_LATITUDE_OPERAND_RAD) {
        return vec3<f32>(grid_y, operand, 0.0);
    }
    let cosine = cos_f32(operand);
    if (!finite(cosine) || cosine <= 0.0) { return vec3<f32>(grid_y, operand, 0.0); }
    return vec3<f32>(grid_y, operand, params.dxconst / cosine);
}
// A split coordinate placed by the predictor: in-grid cell and a fraction in [0, 1].
fn placed(cell: i32, fraction: f32, n: u32) -> bool {
    return cell >= 0 && cell <= i32(n - 1u) && finite(fraction) && fraction >= 0.0 && fraction <= 1.0;
}
// Cell shift and remaining fraction of a local position. A step back over a west or south cell edge
// by at most 2^-25 of a cell leaves 1 - 2^-25, which binary32 rounds to 1.0. The nearest place is
// the edge itself: fraction 0 of the cell that starts there (#538).
fn split_local(local: f32) -> vec2<f32> {
    let shift = floor(local);
    let fraction = local - shift;
    let carry = select(0.0, 1.0, fraction >= 1.0);
    return vec2<f32>(shift + carry, fraction - carry);
}
// Split-cell arithmetic never reconstructs a signed cell as a floating-point position.
fn moved(cell: i32, fraction: f32, delta: f32, n: u32) -> vec2<f32> {
    let local = fraction + delta;
    return split_local(clamp(local, -f32(cell), f32(i32(n - 1u) - cell)));
}
// advance_mod.f90:857-867 uses an exclusive east and inclusive north edge.
fn horizontal_stop(p: Particle, dx: f32, dy: f32) -> u32 {
    if (params.forward_exits == 0u) { return 0u; }
    let x = p.pos_x + dx;
    let y = p.pos_y + dy;
    if (y < -f32(p.cell_y) || y > f32(i32(params.ny - 1u) - p.cell_y)) {
        // A longitudinally periodic grid needs a separate polar transport proof.
        return select(4u, 8u, params.periodic_x != 0u);
    }
    if (params.periodic_x == 0u &&
        (x < -f32(p.cell_x) || x >= f32(i32(params.nx - 1u) - p.cell_x))) { return 4u; }
    return 0u;
}
fn moved_x(p: Particle, dx: f32) -> vec2<f32> {
    if (params.forward_exits != 0u && params.periodic_x != 0u) {
        let period = f32(params.nx);
        let split = split_local((p.pos_x + dx) % period);
        let cell = ((p.cell_x + i32(split.x)) % i32(params.nx) + i32(params.nx)) % i32(params.nx);
        return vec2<f32>(f32(cell - p.cell_x), split.y);
    }
    return moved(p.cell_x, p.pos_x, dx, params.nx);
}
fn correct(lane: u32) {
    if (lane >= params.active_count || failed()) { return; }
    let p = particles[lane];
    if ((p.flags & 1u) == 0u) { return; }
    // Only a predictor stop of this step goes on: an exit ends here, an older record is a fault.
    let record = stops[lane];
    if (record != 0u && ((record & ~15u) != params.record_tag || (record & 12u) != 0u)) { return; }
    let u0 = velocities[lane] + p.turb_u;
    let v0 = velocities[params.capacity + lane] + p.turb_v;
    let w0 = velocities[2u * params.capacity + lane];
    let u1 = velocities[3u * params.capacity + lane] + p.turb_u;
    let v1 = velocities[4u * params.capacity + lane] + p.turb_v;
    let w1 = velocities[5u * params.capacity + lane];
    let u = 0.5 * (u0 + u1);
    let v = 0.5 * (v0 + v1);
    let w = 0.5 * (w0 + w1);
    let dx = u * params.x_scale * params.dt;
    let dy = v * params.y_scale * params.dt;
    let top = target_heights[params.target_levels - 1u];
    let placed_z = top - params.top_margin_m;
    // Consume the predictor's own height so both stages share one boundary decision.
    let raw_predictor_z = bitcast<f32>(state(0u, lane));
    // Retain the existing lower boundary; only the upper action changes the correction base.
    var base_z = raw_predictor_z;
    // A stopped predictor retains its raw state. Only the ordinary route can place it.
    // On the stop route, consume bit 0 without repeating the predictor predicate.
    let predictor_stopped = (stops[lane] & 1u) != 0u;
    if (!predictor_stopped && params.stop_route == 0u) {
        base_z = select(raw_predictor_z, placed_z, raw_predictor_z >= top);
    }
    let correction_m = ((w1 - w0) * 0.5) * params.dt;
    let corrected_z = corrected_height(lane, base_z, correction_m);
    // Fixed scale: mean wind from the starting X. Stage-local: half wind difference from the
    // same lane's placed predictor X at that predictor's latitude (petterssen_corr).
    var x_base = p;
    var x_change = dx;
    var regional_valid = true;
    if (params.x_mode == 1u) {
        x_base.cell_x = bitcast<i32>(state(1u, lane));
        x_base.pos_x = bitcast<f32>(state(2u, lane));
        let predictor_cell_y = bitcast<i32>(state(3u, lane));
        let predictor_fraction_y = bitcast<f32>(state(4u, lane));
        let scale = regional_x_scale(predictor_cell_y, predictor_fraction_y);
        predictor_state[9u * params.capacity + lane] = bitcast<u32>(scale.x);
        predictor_state[10u * params.capacity + lane] = bitcast<u32>(scale.y);
        predictor_state[11u * params.capacity + lane] = bitcast<u32>(scale.z);
        // advance_mod.f90:751 grid-scale u only; turbulence never enters the correction.
        let raw_u0 = velocities[lane];
        let raw_u1 = velocities[3u * params.capacity + lane];
        x_change = (((raw_u1 - raw_u0) * 0.5) * params.dt) * scale.z;
        regional_valid = state(5u, lane) == (lane ^ params.record_tag)
            && placed(x_base.cell_x, x_base.pos_x, params.nx)
            && placed(predictor_cell_y, predictor_fraction_y, params.ny)
            && finite(scale.z) && scale.z > 0.0 && finite(x_change);
    }
    if (!regional_valid || !finite(u) || !finite(v) || !finite(w) || !finite(dx) || !finite(dy) || !finite(corrected_z)
        || target_status[0] != 2u || !finite(raw_predictor_z)
        || !finite(top) || !finite(placed_z) || placed_z <= 0.0 || placed_z >= top) {
        atomicStore(&status[6u * (params.capacity + 1u)], 1u);
        return;
    }
    // update_xy:853-867 checks the position after this stage's own X and Y update.
    let horizontal = horizontal_stop(x_base, x_change, dy);
    if (horizontal != 0u) { stops[lane] |= params.record_tag | horizontal; return; }
    let x = moved_x(x_base, x_change);
    let y = moved(p.cell_y, p.pos_y, dy, params.ny);
    let stopped = params.stop_route != 0u && corrected_z >= top;
    if (stopped) { stops[lane] |= params.record_tag | 2u; }
    particles[lane].cell_x = x_base.cell_x + i32(x.x);
    particles[lane].pos_x = x.y;
    particles[lane].cell_y = p.cell_y + i32(y.x);
    particles[lane].pos_y = y.y;
    particles[lane].pos_z = max(select(corrected_z, placed_z, corrected_z >= top && !stopped), 0.0);
    particles[lane].vel_u = u;
    particles[lane].vel_v = v;
    particles[lane].vel_w = w;
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>,
        @builtin(local_invocation_index) local: u32) {
    correct(gid.y * (nwg.x * 64u) + gid.x);
    if (local == 0u) { atomicAdd(&status[completion_word(params.capacity, CORRECTOR)], 1u); }
}
