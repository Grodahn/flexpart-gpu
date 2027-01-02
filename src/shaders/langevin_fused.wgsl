// Fused Hanna + Langevin turbulence kernel.
//
// Computes Hanna PBL turbulence parameters inline from the PBL values of each lane, then
// applies the Langevin turbulent velocity update — all in a single dispatch.
// This eliminates the intermediate HannaParams buffer (~64 MB for 1M particles)
// and one dispatch barrier compared to the separated Hanna → Langevin path.
//
// Production turbulence kernel. The profile and the update, with their FLEXPART origin and
// differences, are in `hanna_profiles.wgsl` and `langevin_update.wgsl`. The input of a lane and the
// condition for its use are in `turbulence_lane_inputs.wgsl`. The separated path compiles the same
// files; only the substep loop below is written twice.
//
// Bindings:
//   @binding(0): particles (read_write)
//   @binding(1-6): `turbulence_lane_inputs.wgsl`
//   @binding(7): uniform FusedLangevinParams

const FLAG_ACTIVE: u32 = 1u;

// Philox-4x32 RNG constants
const PHILOX_M0: u32 = 0xD2511F53u;
const PHILOX_M1: u32 = 0xCD9E8D57u;
const PHILOX_W0: u32 = 0x9E3779B9u;
const PHILOX_W1: u32 = 0xBB67AE85u;
const PHILOX_ROUNDS: u32 = 10u;
const U32_TO_UNIT_SCALE_24BIT: f32 = 1.0 / 16777216.0;
const MAX_SUBSTEPS: u32 = 4u;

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
    logical_id: u32,
};

struct FusedLangevinParams {
    key0: u32,
    key1: u32,
    counter0: u32,
    counter1: u32,
    counter2: u32,
    counter3: u32,
    particle_count: u32,
    n_substeps: u32,
    dt_seconds: f32,
    rho_grad_over_rho: f32,
    gate_workgroups: u32,
    fatal_word: u32,
    pair_stride: u32,
    logical_population: u32,
    _pad1: u32,
    _pad2: u32,
};

@group(0) @binding(0)
var<storage, read_write> particles: array<Particle>;

// Bindings 1 to 6 are in `turbulence_lane_inputs.wgsl`.

@group(0) @binding(7)
var<uniform> params: FusedLangevinParams;

// ---------------------------------------------------------------------------
// Philox RNG
// ---------------------------------------------------------------------------

fn raise_key(key: vec2<u32>) -> vec2<u32> {
    return vec2<u32>(key.x + PHILOX_W0, key.y + PHILOX_W1);
}

fn mul_hi_lo_u32(a: u32, b: u32) -> vec2<u32> {
    let a0 = a & 0xFFFFu;
    let a1 = a >> 16u;
    let b0 = b & 0xFFFFu;
    let b1 = b >> 16u;
    let p0 = a0 * b0;
    let p1 = a0 * b1;
    let p2 = a1 * b0;
    let p3 = a1 * b1;
    let p0_hi = p0 >> 16u;
    let tmp = p1 + p0_hi;
    let carry1 = select(0u, 1u, tmp < p1);
    let mid = tmp + p2;
    let carry2 = select(0u, 1u, mid < tmp);
    let carry = carry1 + carry2;
    let lo = ((mid & 0xFFFFu) << 16u) | (p0 & 0xFFFFu);
    let hi = p3 + (mid >> 16u) + (carry << 16u);
    return vec2<u32>(hi, lo);
}

fn philox_round(counter: vec4<u32>, key: vec2<u32>) -> vec4<u32> {
    let product0 = mul_hi_lo_u32(PHILOX_M0, counter.x);
    let product1 = mul_hi_lo_u32(PHILOX_M1, counter.z);
    return vec4<u32>(
        product1.x ^ counter.y ^ key.x,
        product1.y,
        product0.x ^ counter.w ^ key.y,
        product0.y
    );
}

fn philox4x32_10(counter: vec4<u32>, key: vec2<u32>) -> vec4<u32> {
    var c = counter;
    var k = key;
    for (var round = 0u; round < PHILOX_ROUNDS; round = round + 1u) {
        c = philox_round(c, k);
        k = raise_key(k);
    }
    return c;
}

fn counter_add(base: vec4<u32>, offset: u32) -> vec4<u32> {
    let c0 = base.x + offset;
    let carry0 = select(0u, 1u, c0 < base.x);
    let c1 = base.y + carry0;
    let carry1 = select(0u, 1u, (carry0 == 1u) && (c1 < base.y));
    let c2 = base.z + carry1;
    let carry2 = select(0u, 1u, (carry1 == 1u) && (c2 < base.z));
    let c3 = base.w + carry2;
    return vec4<u32>(c0, c1, c2, c3);
}

fn u32_to_uniform01(value: u32) -> f32 {
    return f32(value >> 8u) * U32_TO_UNIT_SCALE_24BIT;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

fn select_eta_w(sub: u32, g0: f32, g1: f32, g2: f32, g3: f32) -> f32 {
    if (sub == 0u) { return g0; }
    if (sub == 1u) { return g1; }
    if (sub == 2u) { return g2; }
    return g3;
}

// ---------------------------------------------------------------------------
// Entry point
// ---------------------------------------------------------------------------

@compute @workgroup_size(__WORKGROUP_SIZE_X__)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let particle_id = gid.y * (nwg.x * __WORKGROUP_SIZE_X__u) + gid.x;
    if (particle_id >= params.particle_count) {
        return;
    }

    restore_velocities(particle_id, params.pair_stride, params.gate_workgroups);
    var particle = particles[particle_id];
    if ((particle.flags & FLAG_ACTIVE) == 0u) {
        return;
    }

    // --- Boundary layer at the start of the step; L is formed at the particle ---
    if (!admit_lane(particle_id, params.gate_workgroups, params.fatal_word)) { return; }
    // Also of a particle above the layer, whose state would otherwise stay invalid unseen (#668).
    if (!are_finite(vec4<f32>(particle.pos_z, particle.turb_u, particle.turb_v, particle.turb_w))) {
        refuse_step(params.fatal_word);
        return;
    }
    // The state of the layer does not change above it (#642, #643). Random numbers have fixed addresses, so no other
    // particle gets different ones.
    if (!is_in_layer(particle_id, particle.pos_z)) { return; }
    let sampled = pbl_samples[particle_id];
    let ust = sampled.x;
    let wst = sampled.y;
    let h_pbl = sampled.w;
    let ol = obukhov_length_from_inverse(sampled.z);
    // One of the two is zero: the host refuses a prescribed value beside sampled lanes (#625).
    let rho_grad_over_rho = params.rho_grad_over_rho + density_quotient(particle_id);

    // --- Compute full Hanna params inline (replaces separate Hanna dispatch) ---
    var hanna = compute_hanna(ust, wst, ol, h_pbl, particle.pos_z);

    // --- Philox RNG ---
    let key = vec2<u32>(params.key0, params.key1);
    let base_counter = vec4<u32>(
        params.counter0, params.counter1,
        params.counter2, params.counter3
    );
    let n_vert = max(params.n_substeps, 1u);
    let blocks_needed = (2u + n_vert + 3u) / 4u;

    let stream_index = select(particle_id, particle.logical_id - 1u, params.logical_population != 0u);
    let block0 = philox4x32_10(
        counter_add(base_counter, stream_index * blocks_needed), key);
    var block1 = vec4<u32>(0u, 0u, 0u, 0u);
    if (blocks_needed > 1u) {
        block1 = philox4x32_10(
            counter_add(base_counter, stream_index * blocks_needed + 1u), key);
    }

    let eta_uv = limited_normals(
        u32_to_uniform01(block0.x), u32_to_uniform01(block0.y));
    let eta_w01 = limited_normals(
        u32_to_uniform01(block0.z), u32_to_uniform01(block0.w));
    let eta_w23 = limited_normals(
        u32_to_uniform01(block1.x), u32_to_uniform01(block1.y));

    // --- Horizontal turbulence: one full-dt update ---
    particle.turb_u = update_horizontal_component(
        particle.turb_u, hanna.sigu, hanna.tlu,
        params.dt_seconds, eta_uv.x);
    particle.turb_v = update_horizontal_component(
        particle.turb_v, hanna.sigv, hanna.tlv,
        params.dt_seconds, eta_uv.y);

    // --- Vertical turbulence ---
    if (params.n_substeps == 0u) {
        particle.turb_w = update_vertical_component(
            particle.turb_w, hanna, params.dt_seconds,
            params.dt_seconds / hanna.tlw, rho_grad_over_rho, eta_w01.x);
    } else {
        let dt_sub = params.dt_seconds / f32(params.n_substeps);
        let dt_over_tlw = dt_sub / hanna.tlw;
        let h = hanna.h;

        for (var sub = 0u; sub < params.n_substeps; sub = sub + 1u) {
            let eta = select_eta_w(sub,
                eta_w01.x, eta_w01.y, eta_w23.x, eta_w23.y);

            // The sign that the previous substep left, also if it belongs to an earlier step.
            particle.turb_w = f32(particle.cbt) * update_vertical_component(
                particle.turb_w, hanna, dt_sub,
                dt_over_tlw, rho_grad_over_rho, eta);

            let z_before = particle.pos_z;
            let position = displace_in_layer(z_before, particle.turb_w * hanna.sigw * dt_sub, h);
            particle.pos_z = position.height_m;
            particle.cbt = position.sign;

            // At the height before the displacement, as in the original.
            if (sub < params.n_substeps - 1u) {
                var new_sigw: f32;
                var new_dsigwdz: f32;
                var new_tlw: f32;
                hanna_short_w(hanna.ust, hanna.wst, hanna.ol, hanna.h, z_before,
                              &new_sigw, &new_dsigwdz, &new_tlw);
                hanna.sigw = new_sigw;
                hanna.dsigwdz = new_dsigwdz;
                hanna.dsigw2dz = 2.0 * new_sigw * new_dsigwdz;
                hanna.tlw = new_tlw;
                hanna.zeta = clamp(z_before / hanna.h, 0.0, 1.0);
            }
        }
    }

    // An invalid velocity, height or density gradient ends the run. It is never replaced (#668).
    if (!are_finite(vec4<f32>(particle.pos_z, particle.turb_u, particle.turb_v, particle.turb_w))) {
        refuse_step(params.fatal_word);
        return;
    }

    // Only the changed fields. A mass word is never assigned here (docs/mass-ledger.md).
    particles[particle_id].pos_z = particle.pos_z;
    particles[particle_id].turb_u = particle.turb_u;
    particles[particle_id].turb_v = particle.turb_v;
    particles[particle_id].turb_w = particle.turb_w;
    particles[particle_id].cbt = particle.cbt;
}
