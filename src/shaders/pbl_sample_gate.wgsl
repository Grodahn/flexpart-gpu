// Decide before the transport whether every particle has its boundary-layer values and its density
// pair (#113 P6, #625).
//
// No physical calculation and no counterpart in the original. If one active lane has no valid
// sample, the whole step is refused: the fatal word of the run stops the resident transport, and
// the cleared flags stop every pass that has no such check. Mass, position and memory stay.
//
// Two samplers write the reason "valid" into the same word, so the word alone does not show that both
// ran. The host clears the samples of each sampler before its dispatch. Every accepted sample has a
// positive mixing height (`pbl_particle_sample.wgsl`) and a positive density (the producer
// `shared_height_density.wgsl` accepts no other), so a zero here is a sampler without a result.
//
// Every workgroup adds one to the permit, so a consumer can see that the gate ran completely.
struct Particle {
    pos_x: f32, pos_y: f32, pos_z: f32, cell_x: i32, cell_y: i32, flags: u32,
    mass: array<f32, 4>, vel_u: f32, vel_v: f32, vel_w: f32,
    turb_u: f32, turb_v: f32, turb_w: f32, time: i32, timestep: i32,
    time_mem: i32, time_split: i32, release_point: i32, class_id: i32, cbt: i32, pad0: u32,
};
struct Params { capacity: u32, active_count: u32, fatal_word: u32, pad0: u32 };
@group(0) @binding(0) var<storage, read_write> particles: array<Particle>;
// #171 status of the sampled lanes: shared fatal word, then one reason per lane.
@group(0) @binding(1) var<storage, read> lane_status: array<u32>;
// Finished workgroups, then the refusal. The host clears both in the encoder of the step.
@group(0) @binding(2) var<storage, read_write> gate_permit: array<atomic<u32>, 2>;
@group(0) @binding(3) var<storage, read_write> run_status: array<atomic<u32>>;
// u*, w*, 1/L and mixing height, then density and gradient of each lane.
@group(0) @binding(4) var<storage, read> pbl_samples: array<vec4<f32>>;
@group(0) @binding(5) var<storage, read> density_samples: array<vec2<f32>>;
@group(0) @binding(6) var<uniform> params: Params;

const FLAG_ACTIVE: u32 = 1u;
const LANE_VALID: u32 = 2u;

fn gate(lane: u32) {
    // Slots behind the prefix are not part of the step, whatever their flags say.
    if (lane >= params.capacity || lane >= params.active_count) { return; }
    if ((particles[lane].flags & FLAG_ACTIVE) == 0u) { return; }
    if (lane_status[0] == 0u && lane_status[lane + 1u] == LANE_VALID
        && pbl_samples[lane].w > 0.0 && density_samples[lane].x > 0.0) { return; }
    atomicStore(&gate_permit[1], 1u);
    atomicStore(&run_status[params.fatal_word], 1u);
    particles[lane].flags &= ~FLAG_ACTIVE;
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>,
        @builtin(local_invocation_index) local: u32) {
    gate(gid.y * (nwg.x * 64u) + gid.x);
    if (local == 0u) { atomicAdd(&gate_permit[0], 1u); }
}
