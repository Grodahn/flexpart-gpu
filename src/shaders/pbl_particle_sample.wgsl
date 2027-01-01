// #113 P6 particle lanes and statuses. Uses pbl_sample_profile.wgsl.
struct Params {
    capacity: u32, active_count: u32, nx: u32, ny: u32,
    dt1: f32, dt2: f32, dtt: f32, pad0: u32,
};
@group(0) @binding(0) var<storage, read> queries: array<Query>;
// #171 status of the query batch: shared fatal word, then one reason per lane.
@group(0) @binding(9) var<storage, read_write> status: array<atomic<u32>>;
// u*, w*, 1/L and mixing height of each lane.
@group(0) @binding(10) var<storage, read_write> samples: array<vec4<f32>>;
@group(0) @binding(11) var<uniform> params: Params;

// #171 lane reasons.
const INACTIVE: u32 = 0u;
fn reject(lane: u32, reason: u32) {
    samples[lane] = vec4<f32>(0.0);
    // The first reason stays, also that of the producer of the lane.
    if (atomicLoad(&status[lane + 1u]) <= VALID) { atomicStore(&status[lane + 1u], reason); }
    atomicOr(&status[0], 1u);
}

fn sample_lane(lane: u32) {
    if (lane >= params.capacity) { return; }
    let q = queries[lane];
    if (lane >= params.active_count || q.is_active == 0u) {
        samples[lane] = vec4<f32>(0.0);
        atomicStore(&status[lane + 1u], INACTIVE);
        return;
    }
    let reason = query_reason(q, params.nx, params.ny);
    if (reason != VALID) { reject(lane, reason); return; }

    let sampled = sample_profile(q, params.nx, params.ny, vec3<f32>(params.dt1, params.dt2, params.dtt));
    if (!sampled.usable) { reject(lane, UNUSABLE_CORNER); return; }
    if (!finite4(sampled.value)) { reject(lane, NONFINITE_RESULT); return; }
    samples[lane] = sampled.value;
    if (atomicLoad(&status[lane + 1u]) <= VALID) { atomicStore(&status[lane + 1u], VALID); }
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    sample_lane(gid.y * (nwg.x * 64u) + gid.x);
}
