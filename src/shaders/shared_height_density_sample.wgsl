// Prepared air density and its vertical gradient at the particle lanes (#647).
//
// Follows FLEXPART 11.2 `interpol_mod.f90` (eta=no). `interpol_pbl` (782-783, 798-799),
// `interpol_pbl_misslev` (879-880) and `interpol_pbl_short` (909-924) interpolate `rho` and
// `drhodz` separately, with the same weights. The quotient belongs to the consumer: it divides
// at the particle (`turbulence_mod.f90:82`), and active CBL needs the density itself.
//
// Difference: the original interpolates in time before height, this kernel in height before time,
// as every sampler here does. On common heights both are the same form and differ in rounding only.
//
// `shared_height_wind_sample.wgsl` (#471) owns the order of the operations, the search of the two
// levels and the order of the lane checks. This kernel repeats them for two fields. A device test
// requires the bits of the scalar #171 route. Only the eight nodes of a lane are read for each
// field and analysis, and every intermediate value is a local of the invocation.
//
// The preparation (shared_height_density.wgsl) writes the complete status of a column only after
// all its values were finite. The same dispatch therefore reads this status for every column and
// not the values. A failed column rejects the batch, also outside every stencil and without a lane.
struct Query {
    cell_x: i32, cell_y: i32, fraction_x: f32, fraction_y: f32,
    height_agl_m: f32, is_active: u32, pad0: u32, pad1: u32,
};
struct Params {
    capacity: u32, active_count: u32, nx: u32, ny: u32,
    levels: u32, dt1: f32, dt2: f32, dtt: f32,
};
@group(0) @binding(0) var<storage, read> queries: array<Query>;
@group(0) @binding(1) var<storage, read> heights: array<f32>;
@group(0) @binding(2) var<storage, read> target_status: array<u32>;
// Prepared fields, x-fastest: values[level * nx * ny + y * nx + x].
@group(0) @binding(3) var<storage, read> lower_density: array<f32>;
@group(0) @binding(4) var<storage, read> lower_gradient: array<f32>;
@group(0) @binding(5) var<storage, read> lower_status: array<u32>;
@group(0) @binding(6) var<storage, read> upper_density: array<f32>;
@group(0) @binding(7) var<storage, read> upper_gradient: array<f32>;
@group(0) @binding(8) var<storage, read> upper_status: array<u32>;
// #171 status of the query batch: shared fatal word, then one reason per lane.
@group(0) @binding(9) var<storage, read_write> status: array<atomic<u32>>;
// Density [kg/m3] and gradient [kg/m4] of each lane.
@group(0) @binding(10) var<storage, read_write> samples: array<vec2<f32>>;
@group(0) @binding(11) var<uniform> params: Params;

// Completed state of #184 and #625.
const COMPLETE: u32 = 2u;

// #171 lane reasons.
const INACTIVE: u32 = 0u;
const VALID: u32 = 2u;
const SIGNED_CELL: u32 = 3u;
const FRACTION: u32 = 4u;
const NONFINITE_QUERY: u32 = 5u;
const DOMAIN: u32 = 6u;
const NONFINITE_CORNER: u32 = 8u;
const NONFINITE_RESULT: u32 = 9u;

const LOWER_DENSITY: u32 = 0u;
const LOWER_GRADIENT: u32 = 1u;
const UPPER_DENSITY: u32 = 2u;
const UPPER_GRADIENT: u32 = 3u;

const BELOW_LOWEST: u32 = 0u;
const ABOVE_HIGHEST: u32 = 1u;
const INTERIOR: u32 = 2u;

struct Stencil {
    p1: f32, p2: f32, p3: f32, p4: f32,
    column_00: u32, column_10: u32, column_01: u32, column_11: u32,
    lower_level: u32, position: u32, weight_lower: f32, weight_upper: f32,
};
struct Sample { value: f32, finite_corners: bool };

fn finite(v: f32) -> bool { return (bitcast<u32>(v) & 0x7f800000u) != 0x7f800000u; }

fn reject(lane: u32, reason: u32) {
    samples[lane] = vec2<f32>(0.0, 0.0);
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
    // Shared-height preparation admits regional grids only, so no seam exists.
    if (ix >= params.nx || jy >= params.ny
        || (ix == params.nx - 1u && q.fraction_x != 0.0)
        || (jy == params.ny - 1u && q.fraction_y != 0.0)) { return DOMAIN; }
    return VALID;
}

// First level strictly above h, for heights[0] < h < heights[levels - 1].
fn first_level_above(h: f32) -> u32 {
    var not_above = 0u;
    var above = params.levels - 1u;
    while (above - not_above > 1u) {
        let middle = (not_above + above) / 2u;
        if (heights[middle] <= h) { not_above = middle; } else { above = middle; }
    }
    return above;
}

fn stencil(q: Query) -> Stencil {
    var s: Stencil;
    let ix = u32(q.cell_x);
    let jy = u32(q.cell_y);
    let ixp = min(ix + 1u, params.nx - 1u);
    let jyp = min(jy + 1u, params.ny - 1u);
    s.column_00 = ix + params.nx * jy;
    s.column_10 = ixp + params.nx * jy;
    s.column_01 = ix + params.nx * jyp;
    s.column_11 = ixp + params.nx * jyp;
    let ddx = q.fraction_x;
    let ddy = q.fraction_y;
    let rddx = 1.0 - ddx;
    let rddy = 1.0 - ddy;
    s.p1 = rddx * rddy;
    s.p2 = ddx * rddy;
    s.p3 = rddx * ddy;
    s.p4 = ddx * ddy;

    let h = q.height_agl_m;
    let last = params.levels - 1u;
    if (h <= heights[0]) {
        s.position = BELOW_LOWEST;
        s.lower_level = 0u;
        return s;
    }
    if (h >= heights[last]) {
        s.position = ABOVE_HIGHEST;
        s.lower_level = last - 1u;
        return s;
    }
    let upper = first_level_above(h);
    s.position = INTERIOR;
    s.lower_level = upper - 1u;
    let lower_height = heights[upper - 1u];
    let upper_height = heights[upper];
    let denominator = upper_height - lower_height;
    s.weight_upper = (h - lower_height) / denominator;
    s.weight_lower = (upper_height - h) / denominator;
    return s;
}

// WGSL cannot select a storage binding by value; `source` is a constant at every call.
fn load(source: u32, index: u32) -> f32 {
    switch source {
        case LOWER_DENSITY: { return lower_density[index]; }
        case LOWER_GRADIENT: { return lower_gradient[index]; }
        case UPPER_DENSITY: { return upper_density[index]; }
        default: { return upper_gradient[index]; }
    }
}

fn horizontal(source: u32, level: u32, s: Stencil) -> Sample {
    let base = level * params.nx * params.ny;
    let value_00 = load(source, base + s.column_00);
    let value_10 = load(source, base + s.column_10);
    let value_01 = load(source, base + s.column_01);
    let value_11 = load(source, base + s.column_11);
    return Sample(
        s.p1 * value_00 + s.p2 * value_10 + s.p3 * value_01 + s.p4 * value_11,
        finite(value_00) && finite(value_10) && finite(value_01) && finite(value_11));
}

fn spatial(source: u32, s: Stencil) -> Sample {
    let lower = horizontal(source, s.lower_level, s);
    let upper = horizontal(source, s.lower_level + 1u, s);
    let finite_corners = lower.finite_corners && upper.finite_corners;
    if (s.position == BELOW_LOWEST) { return Sample(lower.value, finite_corners); }
    if (s.position == ABOVE_HIGHEST) { return Sample(upper.value, finite_corners); }
    return Sample(lower.value * s.weight_lower + upper.value * s.weight_upper, finite_corners);
}

fn temporal(lower: f32, upper: f32) -> f32 {
    // An endpoint keeps the analysis itself, without rounding through the blend.
    if (params.dt1 == 0.0) { return lower; }
    if (params.dt2 == 0.0) { return upper; }
    return (lower * params.dt2 + upper * params.dt1) * params.dtt;
}

fn check_column(column: u32) {
    if (column >= params.nx * params.ny) { return; }
    if (target_status[0] != COMPLETE || lower_status[column] != COMPLETE || upper_status[column] != COMPLETE) {
        atomicOr(&status[0], 1u);
    }
}

fn sample_lane(lane: u32) {
    if (lane >= params.capacity) { return; }
    let q = queries[lane];
    if (lane >= params.active_count || q.is_active == 0u) {
        samples[lane] = vec2<f32>(0.0, 0.0);
        atomicStore(&status[lane + 1u], INACTIVE);
        return;
    }
    let reason = query_reason(q);
    if (reason != VALID) { reject(lane, reason); return; }
    let s = stencil(q);
    let density_0 = spatial(LOWER_DENSITY, s);
    let density_1 = spatial(UPPER_DENSITY, s);
    let gradient_0 = spatial(LOWER_GRADIENT, s);
    let gradient_1 = spatial(UPPER_GRADIENT, s);
    // One reason serves both fields, because no consumer may use one without the other.
    if (!density_0.finite_corners || !density_1.finite_corners
        || !gradient_0.finite_corners || !gradient_1.finite_corners) { reject(lane, NONFINITE_CORNER); return; }
    let density = temporal(density_0.value, density_1.value);
    let gradient = temporal(gradient_0.value, gradient_1.value);
    if (!finite(density) || !finite(gradient)) { reject(lane, NONFINITE_RESULT); return; }
    samples[lane] = vec2<f32>(density, gradient);
    if (atomicLoad(&status[lane + 1u]) <= VALID) { atomicStore(&status[lane + 1u], VALID); }
}

// One invocation for each lane and each column, whichever are more.
@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let index = gid.y * (nwg.x * 64u) + gid.x;
    check_column(index);
    sample_lane(index);
}
