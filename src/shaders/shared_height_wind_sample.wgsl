// Prepared shared-height U/V/W sample of one Petterssen stage (#471).
//
// Ported from FLEXPART 11.2 `interpol_mod.f90` (eta=no), in the order of `interpol_wind_meter`
// (1656-1708): find one vertical neighbourhood, then for both analyses interpolate each
// component horizontally on its two levels, then vertically, then in time.
//   find_z_level_meters :220-247  first height strictly above z; clamp at both ends
//   find_grid_distances :165-185  p1..p4 once per particle
//   find_vert_vars_lin  :411-434  vertical weights once per particle
//   hor_interpol_4d     :486-497  p1*f00 + p2*f10 + p3*f01 + p4*f11
//   vert_interpol       :544-552  lower*weight_lower + upper*weight_upper
//   temporal_interpolation :536-542  (lower*dt2 + upper*dt1)*dtt
//
// The expressions repeat #87 (horizontal_interpolation.wgsl), #88 (vertical_sample.wgsl) and
// #89 (temporal_interpolation.wgsl) term by term; a device test requires equal bits. Only the
// two needed levels are read, and every intermediate value is a local of the invocation.
//
// Heights are strictly increasing: target status 2 proves it, and any other status leaves the
// #476 verdict incomplete. The bisection therefore returns the level of the linear search.
struct Query {
    cell_x: i32, cell_y: i32, fraction_x: f32, fraction_y: f32,
    height_agl_m: f32, is_active: u32, pad0: u32, pad1: u32,
};
struct Params {
    capacity: u32, active_count: u32, nx: u32, ny: u32,
    levels: u32, stage: u32, dt1: f32, dt2: f32,
    dtt: f32, expected_columns: u32, pad0: u32, pad1: u32,
};
@group(0) @binding(0) var<storage, read> queries: array<Query>;
@group(0) @binding(1) var<storage, read> heights: array<f32>;
// Prepared fields, x-fastest: values[level * nx * ny + y * nx + x].
@group(0) @binding(2) var<storage, read> lower_u: array<f32>;
@group(0) @binding(3) var<storage, read> lower_v: array<f32>;
@group(0) @binding(4) var<storage, read> lower_w: array<f32>;
@group(0) @binding(5) var<storage, read> upper_u: array<f32>;
@group(0) @binding(6) var<storage, read> upper_v: array<f32>;
@group(0) @binding(7) var<storage, read> upper_w: array<f32>;
@group(0) @binding(8) var<storage, read> qualified_columns: array<u32>;
// Six regions of capacity + 1 words: shared fatal word, then one #171 reason per lane. The
// completion counters of pass_completion.wgsl, which is prepended, follow after one more word.
@group(0) @binding(9) var<storage, read_write> status: array<atomic<u32>>;
// Six regions of capacity words, stage * 3 + component.
@group(0) @binding(10) var<storage, read_write> winds: array<f32>;
@group(0) @binding(11) var<uniform> params: Params;

// #171 lane reasons.
const INACTIVE: u32 = 0u;
const VALID: u32 = 2u;
const SIGNED_CELL: u32 = 3u;
const FRACTION: u32 = 4u;
const NONFINITE_QUERY: u32 = 5u;
const DOMAIN: u32 = 6u;
const NONFINITE_CORNER: u32 = 8u;
const NONFINITE_RESULT: u32 = 9u;

const COMPONENTS: u32 = 3u;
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

fn publish(lane: u32, component: u32, reason: u32, wind: f32) {
    let region = params.stage * COMPONENTS + component;
    let base = region * (params.capacity + 1u);
    winds[region * params.capacity + lane] = wind;
    atomicStore(&status[base + 1u + lane], reason);
    if (reason > VALID) { atomicOr(&status[base], 1u); }
}
fn publish_all(lane: u32, reason: u32) {
    for (var component = 0u; component < COMPONENTS; component += 1u) {
        publish(lane, component, reason, 0.0);
    }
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
        case 0u: { return lower_u[index]; }
        case 1u: { return lower_v[index]; }
        case 2u: { return lower_w[index]; }
        case 3u: { return upper_u[index]; }
        case 4u: { return upper_v[index]; }
        default: { return upper_w[index]; }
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

fn sample_component(lane: u32, component: u32, lower: Sample, upper: Sample) {
    if (!lower.finite_corners || !upper.finite_corners) {
        publish(lane, component, NONFINITE_CORNER, 0.0);
        return;
    }
    var wind: f32;
    // An endpoint keeps the analysis itself, without rounding through the blend.
    if (params.dt1 == 0.0) {
        wind = lower.value;
    } else if (params.dt2 == 0.0) {
        wind = upper.value;
    } else {
        wind = (lower.value * params.dt2 + upper.value * params.dt1) * params.dtt;
    }
    publish(lane, component, select(NONFINITE_RESULT, VALID, finite(wind)), wind);
}

fn sample_vector(lane: u32) {
    if (lane >= params.capacity) { return; }
    if (lane == 0u && qualified_columns[0] != params.expected_columns) {
        // #190: a source without a complete verdict rejects every component, also without an active lane.
        for (var component = 0u; component < COMPONENTS; component += 1u) {
            atomicOr(&status[(params.stage * COMPONENTS + component) * (params.capacity + 1u)], 1u);
        }
    }
    let q = queries[lane];
    if (lane >= params.active_count || q.is_active == 0u) { publish_all(lane, INACTIVE); return; }
    let reason = query_reason(q);
    if (reason != VALID) { publish_all(lane, reason); return; }
    let s = stencil(q);
    sample_component(lane, 0u, spatial(0u, s), spatial(3u, s));
    sample_component(lane, 1u, spatial(1u, s), spatial(4u, s));
    sample_component(lane, 2u, spatial(2u, s), spatial(5u, s));
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>,
        @builtin(local_invocation_index) local: u32) {
    sample_vector(gid.y * (nwg.x * 64u) + gid.x);
    if (local == 0u) { atomicAdd(&status[completion_word(params.capacity, select(FIRST_SAMPLE, SECOND_SAMPLE, params.stage != 0u))], 1u); }
}
