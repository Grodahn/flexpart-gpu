// Boundary-layer values at the particle lanes (#113 P6, rule E-3).
//
// Follows FLEXPART 11.2 `interpol_mod.f90`: `init_interpol` (128-185, corners and weights),
// `interpol_pbl` (719-750, u*, w* and 1/L) and `interpol_htropo_hmix` (1124-1163, mixing height).
//
//   u*, w*, 1/L     bilinear at each analysis, then linear in time.
//   mixing height   the largest of the four corners of both analyses. No weight takes part, so a
//                   corner or an analysis with the weight zero counts, too.
//
// The consumer forms L = 1 / (1/L) at the particle (744-748). L is never interpolated: it diverges
// where 1/L changes its sign. An exact zero of 1/L is a valid neutral value; the original then uses
// L = 99999 m, and that choice belongs to the consumer as well.
//
// Differences to the original:
// - It clamps a position outside the grid to the edge (`find_grid_indices`). Here the lane is invalid.
// - It has no check of the values. Here every corner of both analyses must be usable: finite,
//   u* > 0, w* >= 0 and mixing height > 0. A grid that nobody wrote holds zeros and fails so.
// - At the time of an analysis its value is taken without the arithmetic of the blend, as every
//   sampler here does (#89). The difference is rounding only.
//
// `fixtures/turbulence/particle-pbl-113-v1` holds values of the original and the registered rule.
struct Query {
    cell_x: i32, cell_y: i32, fraction_x: f32, fraction_y: f32,
    height_agl_m: f32, is_active: u32, pad0: u32, pad1: u32,
};
struct Params {
    capacity: u32, active_count: u32, nx: u32, ny: u32,
    dt1: f32, dt2: f32, dtt: f32, pad0: u32,
};
@group(0) @binding(0) var<storage, read> queries: array<Query>;
// Grids of `PblBuffers`: values[x * ny + y]. Units: m/s, m/s, 1/m and m.
@group(0) @binding(1) var<storage, read> lower_ustar: array<f32>;
@group(0) @binding(2) var<storage, read> lower_wstar: array<f32>;
@group(0) @binding(3) var<storage, read> lower_oli: array<f32>;
@group(0) @binding(4) var<storage, read> lower_hmix: array<f32>;
@group(0) @binding(5) var<storage, read> upper_ustar: array<f32>;
@group(0) @binding(6) var<storage, read> upper_wstar: array<f32>;
@group(0) @binding(7) var<storage, read> upper_oli: array<f32>;
@group(0) @binding(8) var<storage, read> upper_hmix: array<f32>;
// #171 status of the query batch: shared fatal word, then one reason per lane.
@group(0) @binding(9) var<storage, read_write> status: array<atomic<u32>>;
// u*, w*, 1/L and mixing height of each lane.
@group(0) @binding(10) var<storage, read_write> samples: array<vec4<f32>>;
@group(0) @binding(11) var<uniform> params: Params;

// #171 lane reasons.
const INACTIVE: u32 = 0u;
const VALID: u32 = 2u;
const SIGNED_CELL: u32 = 3u;
const FRACTION: u32 = 4u;
const NONFINITE_QUERY: u32 = 5u;
const DOMAIN: u32 = 6u;
const UNUSABLE_CORNER: u32 = 8u;
const NONFINITE_RESULT: u32 = 9u;

fn finite(v: f32) -> bool { return (bitcast<u32>(v) & 0x7f800000u) != 0x7f800000u; }

fn finite4(v: vec4<f32>) -> bool { return finite(v.x) && finite(v.y) && finite(v.z) && finite(v.w); }

fn reject(lane: u32, reason: u32) {
    samples[lane] = vec4<f32>(0.0);
    // The first reason stays, also that of the producer of the lane.
    if (atomicLoad(&status[lane + 1u]) <= VALID) { atomicStore(&status[lane + 1u], reason); }
    atomicOr(&status[0], 1u);
}

// Same order of checks as resident_query_adapter.wgsl; signed cells before any conversion.
fn query_reason(q: Query) -> u32 {
    if (!finite(q.fraction_x) || !finite(q.fraction_y) || !finite(q.height_agl_m)) { return NONFINITE_QUERY; }
    if (q.cell_x < 0 || q.cell_y < 0) { return SIGNED_CELL; }
    if (q.fraction_x < 0.0 || q.fraction_x >= 1.0 || q.fraction_y < 0.0 || q.fraction_y >= 1.0) { return FRACTION; }
    let ix = u32(q.cell_x);
    let jy = u32(q.cell_y);
    // The host admits regional grids only, so no seam exists.
    if (ix >= params.nx || jy >= params.ny
        || (ix == params.nx - 1u && q.fraction_x != 0.0)
        || (jy == params.ny - 1u && q.fraction_y != 0.0)) { return DOMAIN; }
    return VALID;
}

fn lower_node(index: u32) -> vec4<f32> {
    return vec4<f32>(lower_ustar[index], lower_wstar[index], lower_oli[index], lower_hmix[index]);
}

fn upper_node(index: u32) -> vec4<f32> {
    return vec4<f32>(upper_ustar[index], upper_wstar[index], upper_oli[index], upper_hmix[index]);
}

fn usable(node: vec4<f32>) -> bool {
    return finite4(node) && node.x > 0.0 && node.y >= 0.0 && node.w > 0.0;
}

// One analysis: bilinear u*, w* and 1/L, and the largest mixing height of the corners.
struct Analysis { value: vec4<f32>, usable: bool };

fn analysis(n00: vec4<f32>, n10: vec4<f32>, n01: vec4<f32>, n11: vec4<f32>, p: vec4<f32>) -> Analysis {
    let mean = p.x * n00.xyz + p.y * n10.xyz + p.z * n01.xyz + p.w * n11.xyz;
    let height = max(max(n00.w, n10.w), max(n01.w, n11.w));
    return Analysis(vec4<f32>(mean, height), usable(n00) && usable(n10) && usable(n01) && usable(n11));
}

fn temporal(lower: vec3<f32>, upper: vec3<f32>) -> vec3<f32> {
    // An endpoint keeps the analysis itself, without rounding through the blend.
    if (params.dt1 == 0.0) { return lower; }
    if (params.dt2 == 0.0) { return upper; }
    return (lower * params.dt2 + upper * params.dt1) * params.dtt;
}

fn sample_lane(lane: u32) {
    if (lane >= params.capacity) { return; }
    let q = queries[lane];
    if (lane >= params.active_count || q.is_active == 0u) {
        samples[lane] = vec4<f32>(0.0);
        atomicStore(&status[lane + 1u], INACTIVE);
        return;
    }
    let reason = query_reason(q);
    if (reason != VALID) { reject(lane, reason); return; }

    let ix = u32(q.cell_x);
    let jy = u32(q.cell_y);
    let ixp = min(ix + 1u, params.nx - 1u);
    let jyp = min(jy + 1u, params.ny - 1u);
    let c00 = ix * params.ny + jy;
    let c10 = ixp * params.ny + jy;
    let c01 = ix * params.ny + jyp;
    let c11 = ixp * params.ny + jyp;
    let ddx = q.fraction_x;
    let ddy = q.fraction_y;
    let rddx = 1.0 - ddx;
    let rddy = 1.0 - ddy;
    let weights = vec4<f32>(rddx * rddy, ddx * rddy, rddx * ddy, ddx * ddy);

    let lower = analysis(lower_node(c00), lower_node(c10), lower_node(c01), lower_node(c11), weights);
    let upper = analysis(upper_node(c00), upper_node(c10), upper_node(c01), upper_node(c11), weights);
    // One reason serves all four values, because no consumer may use one without the others.
    if (!lower.usable || !upper.usable) { reject(lane, UNUSABLE_CORNER); return; }
    let result = vec4<f32>(
        temporal(lower.value.xyz, upper.value.xyz), max(lower.value.w, upper.value.w));
    if (!finite4(result)) { reject(lane, NONFINITE_RESULT); return; }
    samples[lane] = result;
    if (atomicLoad(&status[lane + 1u]) <= VALID) { atomicStore(&status[lane + 1u], VALID); }
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    sample_lane(gid.y * (nwg.x * 64u) + gid.x);
}
