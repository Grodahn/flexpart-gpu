// WGSL Langevin turbulence update kernel (H-04).
//
// Second stage of the separated turbulence path (validation mode and backward runs).
// The update, its FLEXPART origin and the differences are in `langevin_update.wgsl`.
//
// For each particle slot:
// 1) Generate deterministic Philox4x32-10 uniforms from (key, base_counter+id)
// 2) Convert uniforms to Gaussian forcing (Box-Muller)
// 3) Update turbulent velocity memory `turb_u/turb_v/turb_w`
//
// When n_substeps >= 1, vertical turbulence is sub-stepped (original `ifine`):
//   for each sub-step: update turb_w with dt_sub, apply vertical displacement
//   (turb_w * sigw * dt_sub) with the reflection at the ground or at h.
// When n_substeps == 0, turb_w is updated without displacement (legacy mode).
//
// The mapping uses ceil((2 + max(n_substeps,1)) / 4) Philox blocks per slot.
// For n_substeps <= 2 this is 1 block (same as legacy).

const FLAG_ACTIVE: u32 = 1u;

const PHILOX_M0: u32 = 0xD2511F53u;
const PHILOX_M1: u32 = 0xCD9E8D57u;
const PHILOX_W0: u32 = 0x9E3779B9u;
const PHILOX_W1: u32 = 0xBB67AE85u;
const PHILOX_ROUNDS: u32 = 10u;
const U32_TO_UNIT_SCALE_24BIT: f32 = 1.0 / 16777216.0;
const BOX_MULLER_U_MIN: f32 = 1.1754944e-38;
const BOX_MULLER_U_MAX: f32 = 0.99999994;
const TWO_PI: f32 = 6.2831855;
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

struct LangevinDispatchParams {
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
    fatal_word: u32,
    logical_population: u32,
};

@group(0) @binding(0)
var<storage, read_write> particles: array<Particle>;

@group(0) @binding(1)
var<storage, read> hanna_params: array<HannaParams>;

@group(0) @binding(2)
var<uniform> params: LangevinDispatchParams;

// Status words of the run, the same buffer as in the first stage. Only `fatal_word` is raised.
@group(0) @binding(3)
var<storage, read_write> run_status: array<atomic<u32>>;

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

fn box_muller_normals(u0: f32, u1: f32) -> vec2<f32> {
    let radius_uniform = clamp(u0, BOX_MULLER_U_MIN, BOX_MULLER_U_MAX);
    let angle_uniform = clamp(u1, 0.0, BOX_MULLER_U_MAX);
    let radius = sqrt(-2.0 * log(radius_uniform));
    let theta = TWO_PI * angle_uniform;
    return vec2<f32>(radius * cos(theta), radius * sin(theta));
}

// Select the vertical Gaussian forcing for a given sub-step index.
fn select_eta_w(sub: u32, g0: f32, g1: f32, g2: f32, g3: f32) -> f32 {
    if (sub == 0u) { return g0; }
    if (sub == 1u) { return g1; }
    if (sub == 2u) { return g2; }
    return g3;
}

@compute @workgroup_size(__WORKGROUP_SIZE_X__)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let particle_id = gid.y * (nwg.x * __WORKGROUP_SIZE_X__u) + gid.x;
    if (particle_id >= params.particle_count) {
        return;
    }

    let key = vec2<u32>(params.key0, params.key1);
    let base_counter = vec4<u32>(
        params.counter0,
        params.counter1,
        params.counter2,
        params.counter3
    );

    var particle = particles[particle_id];
    if ((particle.flags & FLAG_ACTIVE) == 0u) {
        return;
    }

    // The first stage wrote no profile for this lane and has already failed the run (#113).
    if (!(hanna_params[particle_id].h > 0.0)) {
        return;
    }

    // Determine Philox blocks needed per particle:
    // 2 Gaussians (horizontal) + max(n_substeps, 1) Gaussians (vertical)
    // Each Philox block → 4 u32 → 2 Box-Muller pairs → 4 Gaussians.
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

    // Gaussian forcing from block 0: horizontal pair + first vertical pair
    let eta_uv = box_muller_normals(
        u32_to_uniform01(block0.x), u32_to_uniform01(block0.y));
    let eta_w01 = box_muller_normals(
        u32_to_uniform01(block0.z), u32_to_uniform01(block0.w));
    // Additional vertical Gaussians from block 1 (for n_substeps > 2)
    let eta_w23 = box_muller_normals(
        u32_to_uniform01(block1.x), u32_to_uniform01(block1.y));

    var hanna = hanna_params[particle_id];
    // One of the two is zero: the host refuses a prescribed value beside sampled lanes (#625).
    let rho_grad_over_rho = params.rho_grad_over_rho + hanna.density_quotient;

    // --- Horizontal turbulence: one full-dt update ---
    particle.turb_u = update_horizontal_component(
        particle.turb_u, hanna.sigu, hanna.tlu,
        params.dt_seconds, eta_uv.x);
    particle.turb_v = update_horizontal_component(
        particle.turb_v, hanna.sigv, hanna.tlv,
        params.dt_seconds, eta_uv.y);

    // --- Vertical turbulence ---
    if (params.n_substeps == 0u) {
        // Legacy mode: update turb_w without displacement or PBL reflection.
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

            // Langevin vertical update with dt_sub
            // The sign that the previous substep left, also if it belongs to an earlier step.
            particle.turb_w = f32(particle.cbt) * update_vertical_component(
                particle.turb_w, hanna, dt_sub,
                dt_over_tlw, rho_grad_over_rho, eta);

            let z_before = particle.pos_z;
            let position = displace_in_layer(z_before, particle.turb_w * hanna.sigw * dt_sub, h);
            particle.pos_z = position.height_m;
            particle.cbt = position.sign;

            // At the height before the displacement. Skipped after the last sub-step, as in the original.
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

    // The first stage checked the inputs, so only an overflow of finite values arrives here (#668).
    // The result is stored as it is, because a caller with its own buffers reads no run status.
    if (!are_finite(vec4<f32>(particle.pos_z, particle.turb_u, particle.turb_v, particle.turb_w))) {
        atomicStore(&run_status[params.fatal_word], 1u);
    }

    // Only the changed fields. A mass word is never assigned here (docs/mass-ledger.md).
    particles[particle_id].pos_z = particle.pos_z;
    particles[particle_id].turb_u = particle.turb_u;
    particles[particle_id].turb_v = particle.turb_v;
    particles[particle_id].turb_w = particle.turb_w;
    particles[particle_id].cbt = particle.cbt;
}
