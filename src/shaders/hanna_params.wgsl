// WGSL Hanna turbulence parameter kernel (H-02).
//
// First stage of the separated turbulence path (validation mode and backward runs): stores the
// Hanna profile of each active particle for `langevin.wgsl`. A refused lane and a particle above the
// layer (#642) get zeros, and the mixing height zero tells the second stage to leave the particle
// alone. The state of the particle is checked here, too, so that an invalid one is not changed by the
// second stage (#668).
// The second stage reads the turbulent velocity from the particle, so it is put back here (#757).
// The quotient of the density pair goes to the second stage in the word `density_quotient` (#625).
// The profile, its FLEXPART origin and the differences are in `hanna_profiles.wgsl`.
//
// Inputs:
//   binding(0): particles storage buffer (Particle[particle_count]); only the kept pair is written
//   binding(1-6): `turbulence_lane_inputs.wgsl`
//   binding(7): output HannaParams storage buffer (HannaParams[particle_count])
//   binding(8): uniform params (particle_count, gate_workgroups, fatal_word, pair_stride)

const FLAG_ACTIVE: u32 = 1u;


struct Particle {
    pos_x: f32,
    pos_y: f32,
    pos_z: f32,
    cell_x: i32,
    cell_y: i32,
    flags: u32,
    mass: array<f32, 4>,
    vel_u: f32,
    vel_v: f32,
    vel_w: f32,
    turb_u: f32,
    turb_v: f32,
    turb_w: f32,
    time: i32,
    timestep: i32,
    time_mem: i32,
    time_split: i32,
    release_point: i32,
    class_id: i32,
    cbt: i32,
    pad0: u32,
};

struct HannaDispatchParams {
    particle_count: u32,
    gate_workgroups: u32,
    fatal_word: u32,
    pair_stride: u32,
};

@group(0) @binding(0)
var<storage, read_write> particles: array<Particle>;

// Bindings 1 to 6 are in `turbulence_lane_inputs.wgsl`.

@group(0) @binding(7)
var<storage, read_write> outputs: array<HannaParams>;

@group(0) @binding(8)
var<uniform> params: HannaDispatchParams;

fn zero_hanna_params() -> HannaParams {
    return HannaParams(
        0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0,
        0.0, 0.0, 0.0, 0.0
    );
}

@compute @workgroup_size(__WORKGROUP_SIZE_X__)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let particle_id = gid.y * (nwg.x * __WORKGROUP_SIZE_X__u) + gid.x;
    if (particle_id >= params.particle_count) {
        return;
    }

    restore_velocities(particle_id, params.pair_stride, params.gate_workgroups);
    let particle = particles[particle_id];
    if ((particle.flags & FLAG_ACTIVE) == 0u) {
        outputs[particle_id] = zero_hanna_params();
        return;
    }

    if (!admit_lane(particle_id, params.gate_workgroups, params.fatal_word)) {
        outputs[particle_id] = zero_hanna_params();
        return;
    }
    if (!are_finite(vec4<f32>(particle.pos_z, particle.turb_u, particle.turb_v, particle.turb_w))) {
        refuse_step(params.fatal_word);
        outputs[particle_id] = zero_hanna_params();
        return;
    }
    if (!is_in_layer(particle_id, particle.pos_z)) {
        outputs[particle_id] = zero_hanna_params();
        return;
    }
    // u*, w*, 1/L and mixing height at the start of the step; L is formed at the particle.
    let sampled = pbl_samples[particle_id];
    let ol = obukhov_length_from_inverse(sampled.z);

    var hanna = compute_hanna(sampled.x, sampled.y, ol, sampled.w, particle.pos_z);
    hanna.density_quotient = density_quotient(particle_id);
    if (!are_finite(vec4<f32>(hanna.sigu, hanna.sigv, hanna.sigw, hanna.dsigwdz))
        || !are_finite(vec4<f32>(hanna.tlu, hanna.tlv, hanna.tlw, hanna.zeta))
        || !are_finite(vec4<f32>(hanna.density_quotient))) {
        refuse_step(params.fatal_word);
        outputs[particle_id] = zero_hanna_params();
        return;
    }
    outputs[particle_id] = hanna;
}
