// Petterssen (1940): x_predict = x_current + dt * (canonical mean wind + horizontal turbulence).
// The prepended file owns the height: `mean_wind_height.wgsl`, or `above_layer_height.wgsl` in a run
// with turbulence. The host gives PARAMS_BINDING, the first binding behind the storage buffers.
// Sampling belongs exclusively to #87/#88/#89. Particle scientific state is read-only.
// advance_mod.f90:879,893: params.top_margin_m is the original f32 100*(nxmax/3.e5), evaluated
// once on the host because WGSL division is not correctly rounded and may be contracted.
// #286 stage-local X (params.x_mode == 1): advance_mod.f90:279 -> update_xy:792-793,
// dx = (u * dt) * dxconst / cos((y * dy + ylat0) * pi180) at the current particle Y.
struct Particle {
    pos_x: f32, pos_y: f32, pos_z: f32, cell_x: i32, cell_y: i32, flags: u32,
    mass: array<f32, 4>, vel_u: f32, vel_v: f32, vel_w: f32,
    turb_u: f32, turb_v: f32, turb_w: f32, time: i32, timestep: i32,
    time_mem: i32, time_split: i32, release_point: i32, class_id: i32, cbt: i32, pad0: u32,
};
struct Query {
    cell_x: i32, cell_y: i32, fraction_x: f32, fraction_y: f32,
    height_agl_m: f32, is_active: u32, pad0: u32, pad1: u32,
};
struct Params { capacity: u32, active_count: u32, nx: u32, ny: u32,
    dt: f32, x_scale: f32, y_scale: f32, target_levels: u32,
    top_margin_m: f32, stop_route: u32, forward_exits: u32, periodic_x: u32,
    x_mode: u32, dxconst: f32, dy_deg: f32, ylat0_deg: f32,
    // (step + 1) << 4: the step part of a retirement record (retirement_records.rs).
    pi180: f32, record_tag: u32, pad1: u32, pad2: u32 };
@group(0) @binding(0) var<storage, read> particles: array<Particle>;
@group(0) @binding(1) var<storage, read> velocities: array<f32>;
@group(0) @binding(2) var<storage, read_write> status: array<atomic<u32>>;
@group(0) @binding(3) var<storage, read_write> queries: array<Query>;
@group(0) @binding(4) var<storage, read> target_heights: array<f32>;
@group(0) @binding(5) var<storage, read> target_status: array<u32>;
// Private predictor state (PREDICTOR_STATE_REGIONS lane-major regions). Region 0 is the raw
// predictor height: the corrector consumes this exact value and boundary decision. Regions
// 1-5 carry the placed split X/Y and the owner (lane ^ record_tag); 6-8 retain this stage's X-scale operands.
@group(0) @binding(6) var<storage, read_write> predictor_state: array<u32>;
@group(0) @binding(7) var<storage, read_write> stops: array<u32>;
@group(0) @binding(PARAMS_BINDING) var<uniform> params: Params;
fn finite(v: f32) -> bool { return (bitcast<u32>(v) & 0x7f800000u) != 0x7f800000u; }
const NAN_BITS: u32 = 0x7fc00000u;
const MAX_LATITUDE_OPERAND_RAD: f32 = 1.5707963;
fn store(region: u32, lane: u32, word: u32) { predictor_state[region * params.capacity + lane] = word; }
// Cephes binary32 cosf kernels, restricted to |x| < pi/2. The WGSL builtin only guarantees an
// absolute error of 2^-11, which cannot meet the #286 budget; this keeps ~1 ulp on every backend.
// The pi/2 split is exact in its first subtraction (Sterbenz) for pi/4 < |x| < pi/2.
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
// advance_mod.f90:792: binary32 (real(ylat) * dy + ylat0) * pi180 from the split particle Y.
fn latitude_operand(grid_y: f32) -> f32 { return (grid_y * params.dy_deg + params.ylat0_deg) * params.pi180; }
// Returns (grid Y, latitude operand, X scale); a non-positive scale marks an invalid operand.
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
fn predict(lane: u32) {
    if (lane >= params.capacity) { return; }
    queries[lane] = Query(0, 0, 0.0, 0.0, 0.0, 0u, 0u, 0u);
    // An unwritten lane can never be mistaken for a placed predictor of this step.
    for (var region = 0u; region < 12u; region++) { store(region, lane, NAN_BITS); }
    store(5u, lane, 0xffffffffu);
    if (lane >= params.active_count) { return; }
    let p = particles[lane];
    if ((p.flags & 1u) == 0u) { return; }
    // A live particle has an empty record. Keep the contradiction for the mass audit.
    if (stops[lane] != 0u) { return; }
    // Preserve an initial failure in its own status owner; later resets cannot erase it.
    for (var stage = 0u; stage < 3u; stage++) {
        if (atomicLoad(&status[stage * (params.capacity + 1u)]) != 0u) { return; }
    }
    let u = velocities[lane] + p.turb_u;
    let v = velocities[params.capacity + lane] + p.turb_v;
    let w = velocities[2u * params.capacity + lane];
    var dx = u * params.x_scale * params.dt;
    var x_scale = vec3<f32>(0.0, 0.0, params.x_scale);
    if (params.x_mode == 1u) {
        x_scale = regional_x_scale(p.cell_y, p.pos_y);
        store(6u, lane, bitcast<u32>(x_scale.x));
        store(7u, lane, bitcast<u32>(x_scale.y));
        store(8u, lane, bitcast<u32>(x_scale.z));
        // advance_mod.f90:609 dxsave = u * dt, then update_xy:793 xchange * cosfact.
        dx = (u * params.dt) * x_scale.z;
    }
    let dy = v * params.y_scale * params.dt;
    let top = target_heights[params.target_levels - 1u];
    let predicted_z = predicted_height(lane, p.pos_z, w);
    // advance_mod.f90:889-893: one correctly rounded f32 subtraction from the device endpoint.
    let placed_z = top - params.top_margin_m;
    if (!finite(dx) || !finite(dy) || !finite(predicted_z) || target_status[0] != 2u
        || (params.x_mode == 1u && (!finite(x_scale.z) || x_scale.z <= 0.0))
        || !finite(top) || !finite(placed_z) || placed_z <= 0.0 || placed_z >= top) {
        queries[lane] = Query(p.cell_x, p.cell_y, bitcast<f32>(0x7fc00000u), p.pos_y, p.pos_z, 1u, 0u, 0u);
        return;
    }
    let horizontal = horizontal_stop(p, dx, dy);
    if (horizontal != 0u) { stops[lane] = params.record_tag | horizontal; return; }
    let x = moved_x(p, dx);
    let y = moved(p.cell_y, p.pos_y, dy, params.ny);
    store(0u, lane, bitcast<u32>(predicted_z));
    store(1u, lane, bitcast<u32>(p.cell_x + i32(x.x)));
    store(2u, lane, bitcast<u32>(x.y));
    store(3u, lane, bitcast<u32>(p.cell_y + i32(y.x)));
    store(4u, lane, bitcast<u32>(y.y));
    // The buffer is reused, so the owner also names the step.
    store(5u, lane, lane ^ params.record_tag);
    // advance_mod.f90:889-895: stop retains z and does not suppress correction.
    let stopped = params.stop_route != 0u && predicted_z >= top;
    if (stopped) { stops[lane] = params.record_tag | 1u; }
    queries[lane] = Query(p.cell_x + i32(x.x), p.cell_y + i32(y.x), x.y, y.y,
        max(select(predicted_z, placed_z, predicted_z >= top && !stopped), 0.0), 1u, 0u, 0u);
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>,
        @builtin(local_invocation_index) local: u32) {
    predict(gid.y * (nwg.x * 64u) + gid.x);
    if (local == 0u) { atomicAdd(&status[completion_word(params.capacity, PREDICTOR)], 1u); }
}
