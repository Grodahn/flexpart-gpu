// Model top after the vertical turbulence of one step.
//
// REFERENCE: FLEXPART 11.2 `advance_mod.f90`, `pushpartdown` (871-898), called by `adv_in_pbl` (625)
// in every iteration of the loop inside the boundary layer.
//
// Original semantics: one iteration displaces the particle by all turbulent substeps and by the mean
// wind. Then z >= height(nz) becomes height(nz) - 100*eps with eps = nxmax/3e5. A backward run with
// settling stops the trajectory instead and leaves the height beyond the top. The top is the limit
// of the interpolation, not a physical boundary: no reflection, and w and `icbt` do not change.
//
// The rule itself is frozen by #180/#198. This pass only applies it at a further place, on the
// buffers of the advection step: the same heights, the same `params.top_margin_m` (evaluated once
// on the host, see advection_corrector.wgsl), the same stop route and the same stop records.
//
// Candidate difference: the advection already applies the rule to the mean wind before the
// turbulence, so one step checks each displacement and not their sum. Owner of the step: #630.
//
// A stop is the end of one trajectory, not an error (#203): it keeps the mass, and the cleared flag
// excludes the particle from the later passes of this step. A height that is not finite is an error.
// It raises the fatal word of the corrector, which the ledger and the backward commit read.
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
@group(0) @binding(2) var<storage, read_write> stops: array<u32>;
@group(0) @binding(3) var<storage, read> target_heights: array<f32>;
@group(0) @binding(4) var<storage, read> target_status: array<u32>;
@group(0) @binding(5) var<uniform> params: Params;

// Stop bit of the top boundary at the end of a displacement, as in advection_corrector.wgsl.
const TOP_STOP: u32 = 2u;

fn finite(v: f32) -> bool { return (bitcast<u32>(v) & 0x7f800000u) != 0x7f800000u; }

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let lane = gid.y * (nwg.x * 64u) + gid.x;
    // After a fatal error of the transport no particle has the flag.
    if (lane >= params.active_count || (particles[lane].flags & 1u) == 0u) { return; }
    let z = particles[lane].pos_z;
    let top = target_heights[params.target_levels - 1u];
    let placed_z = top - params.top_margin_m;
    if (!finite(z) || target_status[0] != 2u
        || !finite(top) || !finite(placed_z) || placed_z <= 0.0 || placed_z >= top) {
        atomicStore(&status[6u * (params.capacity + 1u)], 1u);
        return;
    }
    if (z < top) { return; }
    if (params.stop_route != 0u) {
        stops[lane] |= params.record_tag | TOP_STOP;
        particles[lane].flags &= ~1u;
        return;
    }
    particles[lane].pos_z = placed_z;
}
