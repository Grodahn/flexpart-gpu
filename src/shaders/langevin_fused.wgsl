// Fused Hanna + Langevin turbulence kernel.
//
// Computes Hanna PBL turbulence parameters inline from PBL grid fields, then
// applies the Langevin turbulent velocity update — all in a single dispatch.
// This eliminates the intermediate HannaParams buffer (~64 MB for 1M particles)
// and one dispatch barrier compared to the separated Hanna → Langevin path.
//
// Production turbulence kernel. The profile and the update, with their FLEXPART origin and
// differences, are in `hanna_profiles.wgsl` and `langevin_update.wgsl`. The separated path
// compiles the same two files; only the substep loop below is written twice.
//
// Bindings:
//   @binding(0): particles (read_write)
//   @binding(1): pbl_ustar (read)
//   @binding(2): pbl_wstar (read)
//   @binding(3): pbl_hmix  (read)
//   @binding(4): pbl_oli   (read)
//   @binding(5): uniform FusedLangevinParams

const FLAG_ACTIVE: u32 = 1u;

// Philox-4x32 RNG constants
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
    min_height_m: f32,
    pbl_nx: u32,
    pbl_ny: u32,
    logical_population: u32,
    _pad1: u32,
    _pad2: u32,
};

@group(0) @binding(0)
var<storage, read_write> particles: array<Particle>;

@group(0) @binding(1)
var<storage, read> pbl_ustar: array<f32>;

@group(0) @binding(2)
var<storage, read> pbl_wstar: array<f32>;

@group(0) @binding(3)
var<storage, read> pbl_hmix: array<f32>;

@group(0) @binding(4)
var<storage, read> pbl_oli: array<f32>;

@group(0) @binding(5)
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

fn box_muller_normals(u0: f32, u1: f32) -> vec2<f32> {
    let radius_uniform = clamp(u0, BOX_MULLER_U_MIN, BOX_MULLER_U_MAX);
    let angle_uniform = clamp(u1, 0.0, BOX_MULLER_U_MAX);
    let radius = sqrt(-2.0 * log(radius_uniform));
    let theta = TWO_PI * angle_uniform;
    return vec2<f32>(radius * cos(theta), radius * sin(theta));
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

fn pbl_flat_index(i: u32, j: u32) -> u32 {
    return i * params.pbl_ny + j;
}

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

    var particle = particles[particle_id];
    if ((particle.flags & FLAG_ACTIVE) == 0u) {
        return;
    }

    // --- PBL lookup: nearest-cell from particle horizontal position ---
    let x = f32(particle.cell_x) + particle.pos_x;
    let y = f32(particle.cell_y) + particle.pos_y;
    let i = u32(floor(clamp(x, 0.0, f32(params.pbl_nx - 1u))));
    let j = u32(floor(clamp(y, 0.0, f32(params.pbl_ny - 1u))));
    let pbl_idx = pbl_flat_index(i, j);

    let ust = pbl_ustar[pbl_idx];
    let wst = pbl_wstar[pbl_idx];
    let h_pbl = pbl_hmix[pbl_idx];
    let ol = obukhov_length_from_inverse(pbl_oli[pbl_idx]);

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

    let eta_uv = box_muller_normals(
        u32_to_uniform01(block0.x), u32_to_uniform01(block0.y));
    let eta_w01 = box_muller_normals(
        u32_to_uniform01(block0.z), u32_to_uniform01(block0.w));
    let eta_w23 = box_muller_normals(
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
            params.dt_seconds / hanna.tlw, params.rho_grad_over_rho, eta_w01.x);
    } else {
        let dt_sub = params.dt_seconds / f32(params.n_substeps);
        let dt_over_tlw = dt_sub / hanna.tlw;
        let h = hanna.h;
        let z_min = params.min_height_m;

        for (var sub = 0u; sub < params.n_substeps; sub = sub + 1u) {
            let eta = select_eta_w(sub,
                eta_w01.x, eta_w01.y, eta_w23.x, eta_w23.y);

            particle.turb_w = update_vertical_component(
                particle.turb_w, hanna, dt_sub,
                dt_over_tlw, params.rho_grad_over_rho, eta);

            let z_before = particle.pos_z;
            particle.pos_z = z_before + particle.turb_w * hanna.sigw * dt_sub;

            if (h > z_min) {
                var z = particle.pos_z;
                var cbt = particle.cbt;
                for (var bounce = 0; bounce < 10; bounce = bounce + 1) {
                    if (z < z_min) {
                        z = 2.0 * z_min - z;
                        cbt = -cbt;
                        particle.turb_w = -particle.turb_w;
                    } else if (z > h) {
                        z = 2.0 * h - z;
                        cbt = -cbt;
                        particle.turb_w = -particle.turb_w;
                    } else {
                        break;
                    }
                }
                z = clamp(z, z_min, h);
                particle.pos_z = z;
                particle.cbt = cbt;
            }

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

    // Only the changed fields. A mass word is never assigned here (docs/mass-ledger.md).
    particles[particle_id].pos_z = particle.pos_z;
    particles[particle_id].turb_u = particle.turb_u;
    particles[particle_id].turb_v = particle.turb_v;
    particles[particle_id].turb_w = particle.turb_w;
    particles[particle_id].cbt = particle.cbt;
}
