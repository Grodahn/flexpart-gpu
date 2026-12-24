// WGSL Hanna turbulence parameter kernel (H-02).
//
// First stage of the separated turbulence path (validation mode and backward runs): looks up
// the PBL cell of each active particle and stores its Hanna profile for `langevin.wgsl`.
// The profile, its FLEXPART origin and the differences are in `hanna_profiles.wgsl`.
//
// Inputs:
//   binding(0): particles storage buffer (Particle[particle_count])
//   binding(1): pbl_ustar flattened (nx * ny)
//   binding(2): pbl_wstar flattened (nx * ny)
//   binding(3): pbl_hmix flattened (nx * ny)
//   binding(4): pbl_oli flattened (nx * ny), where oli = 1/L
//   binding(5): output HannaParams storage buffer (HannaParams[particle_count])
//   binding(6): uniform params (pbl_nx, pbl_ny, particle_count, pad)
//
// Flattening contract for PBL fields (ndarray row-major):
//   flat_index = i * ny + j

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
    pbl_nx: u32,
    pbl_ny: u32,
    particle_count: u32,
    _pad0: u32,
};

@group(0) @binding(0)
var<storage, read> particles: array<Particle>;

@group(0) @binding(1)
var<storage, read> pbl_ustar: array<f32>;

@group(0) @binding(2)
var<storage, read> pbl_wstar: array<f32>;

@group(0) @binding(3)
var<storage, read> pbl_hmix: array<f32>;

@group(0) @binding(4)
var<storage, read> pbl_oli: array<f32>;

@group(0) @binding(5)
var<storage, read_write> outputs: array<HannaParams>;

@group(0) @binding(6)
var<uniform> params: HannaDispatchParams;

fn pbl_flat_index(i: u32, j: u32) -> u32 {
    return i * params.pbl_ny + j;
}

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

    let particle = particles[particle_id];
    if ((particle.flags & FLAG_ACTIVE) == 0u) {
        outputs[particle_id] = zero_hanna_params();
        return;
    }

    let x = f32(particle.cell_x) + particle.pos_x;
    let y = f32(particle.cell_y) + particle.pos_y;
    let z = particle.pos_z;

    let i = u32(floor(clamp(x, 0.0, f32(params.pbl_nx - 1u))));
    let j = u32(floor(clamp(y, 0.0, f32(params.pbl_ny - 1u))));
    let pbl_idx = pbl_flat_index(i, j);

    let ust = pbl_ustar[pbl_idx];
    let wst = pbl_wstar[pbl_idx];
    let h = pbl_hmix[pbl_idx];
    let ol = obukhov_length_from_inverse(pbl_oli[pbl_idx]);

    outputs[particle_id] = compute_hanna(ust, wst, ol, h, z);
}
