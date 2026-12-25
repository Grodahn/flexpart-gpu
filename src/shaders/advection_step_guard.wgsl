// End the trajectories that this step stopped. After a fatal error of this or an earlier step, end
// all of them: no later pass of the run can then move, deplete or sample a particle.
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
@group(0) @binding(1) var<storage, read_write> status: array<atomic<u32>>;
@group(0) @binding(2) var<storage, read> stops: array<u32>;
@group(0) @binding(3) var<uniform> params: Params;
fn failed() -> bool {
    for (var stage = 0u; stage < 6u; stage++) {
        if (atomicLoad(&status[stage * (params.capacity + 1u)]) != 0u) { return true; }
    }
    return atomicLoad(&status[6u * (params.capacity + 1u)]) != 0u;
}
fn guard(lane: u32) {
    if (lane >= params.capacity) { return; }
    if (failed()) { particles[lane].flags = 0u; return; }
    // timemanager_mod.f90:534-541: scientific termination preserves mass and corrected state.
    if (lane < params.active_count && (stops[lane] & ~15u) == params.record_tag) { particles[lane].flags &= ~1u; }
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>,
        @builtin(local_invocation_index) local: u32) {
    guard(gid.y * (nwg.x * 64u) + gid.x);
    if (local == 0u) { atomicAdd(&status[completion_word(params.capacity, GUARD)], 1u); }
}
