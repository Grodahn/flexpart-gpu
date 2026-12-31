// Thermal tropopause height of each native column (#651).
//
// REFERENCE: FLEXPART 11.2 `getfields_mod.f90` (`calcpar`, ECMWF branch), for each analysis:
//   1. minimum height (958-970): 5000 m up to 20 degrees latitude, 2500 m from 40 degrees, linear
//      in between, above ground
//   2. first candidate k (1111-1124): the lowest model level at or above it; the ground is no candidate
//   3. criterion (1130-1141): the first level l with z(l) - z(k) > 2000 m decides alone. If
//      (T(k) - T(l)) / (z(l) - z(k)) < 0.002 K/m, the result is z(k), else the next level is the candidate
//
// Differences from the original:
//   - No height integration here. `z` are the canonical level heights (`model_levels.rs`), which
//     follow the same formula (1081-1103). The result is a copy of one of them.
//   - If no level fits, the original assigns nothing and keeps the finite value of an older analysis
//     or undefined memory. Here the column has the status MISSING and no number. This is a deliberate
//     difference (#737).
//   - The quotient is decided with integers, because WGSL division is not correctly rounded.
//   - The search for l continues from the l of the level below: heights rise, so it cannot be lower.
//
// Units: m above ground, K, degrees north.
struct Parameters {
    columns: u32,
    levels: u32,
    nx: u32,
    padding: u32,
    south_latitude: f32,
    latitude_step: f32,
    padding1: u32,
    padding2: u32,
}

const REQUIRED_SPAN_M: f32 = 2000.0;
// Twice the significand of binary32 0.002 (0x83126F * 2^-32) minus one: the midpoint to the number
// below, in units of 2^-33.
const LAPSE_MIDPOINT: u32 = 17179869u;
const LAPSE_MIDPOINT_EXPONENT: i32 = -33;

const STATUS_RUNNING: u32 = 1u;
const STATUS_COMPLETE: u32 = 2u;
const STATUS_INVALID: u32 = 3u;
const STATUS_MISSING: u32 = 4u;
const NOT_A_NUMBER: u32 = 0x7fc00000u;

// [height AGL, U, V, surface pressure] of #184, with the artificial ground first.
@group(1) @binding(0) var<storage, read> native: array<vec4<f32>>;
// [T, q] with the ground plane [T2m, Td2m] first.
@group(1) @binding(1) var<storage, read> thermodynamics: array<vec2<f32>>;
// Bits of the height. They are usable only with STATUS_COMPLETE.
@group(1) @binding(2) var<storage, read_write> tropopause: array<u32>;
@group(1) @binding(3) var<storage, read_write> status: array<u32>;
@group(2) @binding(0) var<uniform> params: Parameters;

// By the exponent bits, because a compiler may assume that no float is NaN or infinite.
fn finite(value: f32) -> bool { return (bitcast<u32>(value) & 0x7f800000u) != 0x7f800000u; }

fn height(column: u32, level: u32) -> f32 { return native[level * params.columns + column].x; }
fn temperature(column: u32, level: u32) -> f32 {
    return thermodynamics[level * params.columns + column].x;
}

fn minimum_height(column: u32) -> f32 {
    let latitude = params.south_latitude + f32(column / params.nx) * params.latitude_step;
    return 2500.0 + (40.0 - clamp(abs(latitude), 20.0, 40.0)) * 125.0;
}

/// Whether the binary32 quotient `cooling / span` is below binary32 0.002, for a normal `span` > 0.
///
/// The rounded quotient is smaller exactly if the true one is at most the midpoint; the tie rounds
/// to the even number below. Both sides are compared as integers of up to 49 bits.
fn lapse_is_below_limit(cooling: f32, span: f32) -> bool {
    if (cooling <= 0.0) { return true; }
    let a = bitcast<u32>(cooling);
    let b = bitcast<u32>(span);
    let shift = i32(a >> 23u) - i32(b >> 23u) - LAPSE_MIDPOINT_EXPONENT;
    // The product has 48 or 49 bits, the significand of `cooling` 24.
    if (shift < 23) { return true; }
    if (shift > 25) { return false; }
    let cooling_bits = (a & 0x7fffffu) | 0x800000u;
    let span_bits = (b & 0x7fffffu) | 0x800000u;
    let left = vec2<u32>(cooling_bits >> u32(32 - shift), cooling_bits << u32(shift));
    let low = (LAPSE_MIDPOINT & 0xffffu) * (span_bits & 0xffffu);
    let middle = (LAPSE_MIDPOINT >> 16u) * (span_bits & 0xffffu)
        + (LAPSE_MIDPOINT & 0xffffu) * (span_bits >> 16u);
    let right_low = low + (middle << 16u);
    let carry = select(0u, 1u, right_low < low);
    let right_high = (LAPSE_MIDPOINT >> 16u) * (span_bits >> 16u) + (middle >> 16u) + carry;
    return left.x < right_high || (left.x == right_high && left.y <= right_low);
}

/// Tests every value that the search reads. The ground temperature is none of them.
///
/// Later differences of valid heights and temperatures are finite, because all of these are positive.
fn inputs_are_valid(column: u32) -> bool {
    if (!finite(params.south_latitude) || !finite(params.latitude_step)) { return false; }
    let ground = height(column, 0u);
    if (!finite(ground) || ground != 0.0) { return false; }
    for (var level = 1u; level < params.levels; level++) {
        let z = height(column, level);
        let t = temperature(column, level);
        if (!finite(z) || !(z > height(column, level - 1u)) || !finite(t) || !(t > 0.0)) { return false; }
    }
    return true;
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) id: vec3<u32>) {
    let column = id.x;
    if (column >= params.columns) { return; }
    status[column] = STATUS_RUNNING;
    tropopause[column] = NOT_A_NUMBER;
    if (!inputs_are_valid(column)) {
        status[column] = STATUS_INVALID;
        return;
    }
    let lowest = minimum_height(column);
    var above = 2u;
    for (var level = 1u; level < params.levels; level++) {
        let z = height(column, level);
        if (z < lowest) { continue; }
        while (above < params.levels && !(height(column, above) - z > REQUIRED_SPAN_M)) { above++; }
        if (above == params.levels) { break; }
        let cooling = temperature(column, level) - temperature(column, above);
        if (lapse_is_below_limit(cooling, height(column, above) - z)) {
            tropopause[column] = bitcast<u32>(z);
            status[column] = STATUS_COMPLETE;
            return;
        }
    }
    status[column] = STATUS_MISSING;
}
