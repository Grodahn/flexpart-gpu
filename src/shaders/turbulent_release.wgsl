// Turbulent start velocity of a release, FLEXPART 11.2 initialise_mod::init_particle, initialise_mod.f90.
// In the layer (705, 734-781) the numbers are scaled with the profiles of Hanna. The horizontal pair is
// along and across the wind [m/s], and the vertical state is w/sigma_w.
// Above the largest mixing height of the eight surrounding grid values (751, 826-851) the original takes
// two numbers times 0.3 m/s, and w = 0. The pair does not move the particle there. It waits for the first
// step in the layer, which reads it along and across the wind (turbulence_mod::windalign).
// Difference: the proposal of the first step (idt) is not stored, because the steps are fixed (#630).
struct Particle {
    pos_x: f32, pos_y: f32, pos_z: f32, cell_x: i32, cell_y: i32, flags: u32,
    mass: array<f32, 4>, vel_u: f32, vel_v: f32, vel_w: f32,
    turb_u: f32, turb_v: f32, turb_w: f32, time: i32, timestep: i32,
    time_mem: i32, time_split: i32, release_point: i32, class_id: i32, cbt: i32, logical_id: u32,
};
struct ReleaseParams {
    capacity: u32, first_slot: u32, count: u32, population: u32,
    nx: u32, ny: u32, epoch: i32, pad: u32,
    time: vec4<f32>,
    process_base: vec4<u32>,
    key: vec2<u32>, pad1: vec2<u32>,
};
@group(0) @binding(0) var<storage, read_write> particles: array<Particle>;
// Bindings 1 through 8 are the canonical grids in pbl_sample_profile.wgsl.
@group(0) @binding(9) var<storage, read_write> run_status: array<atomic<u32>>;
@group(0) @binding(10) var<storage, read_write> payload: array<Particle>;
@group(0) @binding(11) var<storage, read> records: array<u32>;
@group(0) @binding(12) var<uniform> release: ReleaseParams;

// Scale of the horizontal start velocity above the layer, `rannumb(nrand)*0.3`.
const ABOVE_LAYER_VELOCITY_M_S: f32 = 0.3;

fn refuse() {
    atomicStore(&run_status[6u * (release.capacity + 1u)], 1u);
}

fn release_normals(logical_id: u32) -> vec3<f32> {
    let block = philox4x32_10(counter_add(release.process_base, logical_id), release.key);
    let uv = limited_normals(u32_to_uniform01(block.x), u32_to_uniform01(block.y));
    let w = limited_normals(u32_to_uniform01(block.z), u32_to_uniform01(block.w)).x;
    return vec3<f32>(uv, w);
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let member = gid.y * (nwg.x * 64u) + gid.x;
    if (member >= release.count) { return; }
    for (var region = 0u; region < 7u; region++) {
        if (atomicLoad(&run_status[region * (release.capacity + 1u)]) != 0u) { return; }
    }
    let slot = release.first_slot + member;
    var particle = particles[slot];
    // The placement kernel leaves a record when it refuses an occupied slot.
    if (records[slot] != 0u || (particle.flags & 1u) == 0u || particle.time_mem != release.epoch
        || particle.logical_id == 0u || particle.logical_id > release.population
        || particle.logical_id != payload[member].logical_id) {
        refuse();
        return;
    }
    let query = Query(particle.cell_x, particle.cell_y, particle.pos_x, particle.pos_y,
        particle.pos_z, 1u, 0u, 0u);
    if (query_reason(query, release.nx, release.ny) != VALID || particle.pos_z < 0.0) {
        refuse();
        return;
    }
    let sampled = sample_profile(query, release.nx, release.ny, release.time.xyz);
    let profile = sampled.value;
    if (!sampled.usable || !finite4(profile)) {
        refuse();
        return;
    }
    let normal = release_normals(particle.logical_id - 1u);
    var velocity = vec3<f32>(normal.xy * ABOVE_LAYER_VELOCITY_M_S, 0.0);
    // `zeta.le.1.` with zeta = zt/h. In binary32 this is z <= h.
    if (particle.pos_z <= profile.w) {
        // interpol_pbl (744-748) uses the reciprocal except for exactly neutral inverse length.
        var ol = NEUTRAL_OBUKHOV_LENGTH_M;
        if (profile.z != 0.0) { ol = 1.0 / profile.z; }
        if (!finite(ol)) { refuse(); return; }
        let hanna = compute_hanna(profile.x, profile.y, ol, profile.w, particle.pos_z);
        velocity = vec3<f32>(normal.x * hanna.sigu, normal.y * hanna.sigv, normal.z);
        if (!are_finite(vec4<f32>(velocity, hanna.sigw))) {
            refuse();
            return;
        }
    }
    particle.turb_u = velocity.x;
    particle.turb_v = velocity.y;
    particle.turb_w = velocity.z;
    particle.cbt = 1;
    particles[slot] = particle;
    // Keep the accepted, pre-transport on-device record for the existing explicit release output.
    payload[member] = particle;
}
