// Last pass of the #38 stable forward audit: test the closure of the summed step and commit
// the reservoirs. exact_mass_sum.wgsl is prepended.
//
// Every sum, difference and comparison of masses is exact (#505). Only a finished residual
// and its allowance are rounded to binary32, so the accepted tolerance is the same.
struct State {
    // Sticky error code, first bad step, first bad particle/species lane, commit decision.
    status: vec4<u32>,
    // Exact cumulative reservoirs, DIGITS words per species.
    injected: array<u32, 52>, airborne: array<u32, 52>, horizontal: array<u32, 52>,
    // Reservoirs without a producer. Any mass in them is an error until one owns it.
    wet: vec4<f32>, dry: vec4<f32>, decayed: vec4<f32>, age_exit: vec4<f32>,
    min_mass_exit: vec4<f32>, age_and_mass_exit: vec4<f32>,
    last: array<u32, 260>,
}
struct Params { capacity: u32, first_release: u32, release_count: u32, species: u32,
    step: u32, outgoing: u32, root: u32, pad: u32 };
@group(0) @binding(0) var<storage, read> partials: array<PartialSums>;
@group(0) @binding(1) var<storage, read> advection: array<u32>;
@group(0) @binding(2) var<storage, read_write> ledger: State;
@group(0) @binding(3) var<uniform> params: Params;
const RELATIVE_TOLERANCE: f32 = 1e-4;
const INFINITY_BITS: u32 = 0x7f800000u;

// Working sums, DIGITS words each. One flat array, because the HLSL compiler of the DX12
// backend cannot index an array that a function takes or returns.
// Registers 0 to 4 hold the observed quantities of the current species.
const CARRIED_AIRBORNE: u32 = 5u;
const ACCOUNTED: u32 = 6u;
const CHANGE: u32 = 7u;
const RESIDUAL: u32 = 8u;
const TOTAL_INJECTED: u32 = 9u;
const TOTAL_ACCOUNTED: u32 = 10u;
const INJECTED: u32 = 11u; // One register per species from here,
const EXITS: u32 = 15u;    // and from here.
var<private> masses: array<u32, 247>;

fn transport_failed() -> bool {
    if (params.outgoing == 0u) { return false; }
    for (var i = 0u; i < 6u; i++) {
        if (advection[i * (params.capacity + 1u)] != 0u) { return true; }
    }
    return advection[6u * (params.capacity + 1u)] != 0u;
}
fn reject(code: u32, lane: u32) {
    ledger.status = vec4<u32>(code, params.step, lane, 0u);
}
// result = a + b
fn add(result: u32, a: u32, b: u32) {
    var carry = 0u;
    for (var i = 0u; i < DIGITS; i++) {
        let value = masses[a * DIGITS + i] + masses[b * DIGITS + i] + carry;
        masses[result * DIGITS + i] = value & DIGIT_MASK;
        carry = value >> DIGIT_BITS;
    }
}
// result = a - b for a >= b
fn subtract(result: u32, a: u32, b: u32) {
    var borrow = 0u;
    for (var i = 0u; i < DIGITS; i++) {
        let value = masses[a * DIGITS + i] + DIGIT_MASK + 1u - masses[b * DIGITS + i] - borrow;
        masses[result * DIGITS + i] = value & DIGIT_MASK;
        borrow = 1u - (value >> DIGIT_BITS);
    }
}
fn exceeds(a: u32, b: u32) -> bool {
    var greater = false;
    // The highest digit that differs is visited last and decides.
    for (var i = 0u; i < DIGITS; i++) {
        let x = masses[a * DIGITS + i];
        let y = masses[b * DIGITS + i];
        if (x != y) { greater = x > y; }
    }
    return greater;
}
// Bits of the nearest binary32 value, ties to even; infinity above the binary32 range.
fn rounded_bits(a: u32) -> u32 {
    // The two leading digits and whether a lower one is set.
    var top = 0u;
    var leading = 0u;
    var lower = 0u;
    var sticky = false;
    for (var i = 0u; i < DIGITS; i++) {
        let digit = masses[a * DIGITS + i];
        if (digit != 0u) { top = i; }
    }
    for (var i = 0u; i < DIGITS; i++) {
        let digit = masses[a * DIGITS + i];
        if (i == top) { leading = digit; }
        else if (i + 1u == top) { lower = digit; }
        else if (digit != 0u) { sticky = true; }
    }
    // Below 2^24 units the integer is the binary32 pattern itself.
    if (top == 0u) { return leading; }
    let high = firstLeadingBit(leading);
    let significand = (leading << (23u - high)) | (lower >> (high + 1u));
    sticky = sticky || (lower & ((1u << high) - 1u)) != 0u;
    let half = ((lower >> high) & 1u) != 0u;
    let up = half && (sticky || (significand & 1u) != 0u);
    // The implicit leading one of the significand raises the exponent field by one.
    let bits = ((top * DIGIT_BITS + high - 23u) << 23u) + significand + select(0u, 1u, up);
    return min(bits, INFINITY_BITS);
}
fn is_zero(a: u32) -> bool { return rounded_bits(a) == 0u; }
fn closes(expected: u32, observation: u32, scale: u32) -> bool {
    if (rounded_bits(expected) == INFINITY_BITS || rounded_bits(observation) == INFINITY_BITS) {
        return false;
    }
    if (exceeds(expected, observation)) { subtract(RESIDUAL, expected, observation); }
    else { subtract(RESIDUAL, observation, expected); }
    if (is_zero(RESIDUAL)) { return true; }
    let allowed = RELATIVE_TOLERANCE * bitcast<f32>(rounded_bits(scale));
    // A zero reference admits no residual, also none that the device flushes to zero.
    return allowed > 0.0 && bitcast<f32>(rounded_bits(RESIDUAL)) <= allowed;
}
fn load(species: u32) {
    for (var i = 0u; i < 5u * DIGITS; i++) {
        let quantity = i / DIGITS;
        masses[i] = partials[params.root].digits[first_digit(quantity, species) + i % DIGITS];
    }
    for (var i = 0u; i < DIGITS; i++) {
        masses[CARRIED_AIRBORNE * DIGITS + i] = ledger.airborne[species * DIGITS + i];
        masses[(INJECTED + species) * DIGITS + i] = ledger.injected[species * DIGITS + i];
        masses[(EXITS + species) * DIGITS + i] = ledger.horizontal[species * DIGITS + i];
    }
}
// The closure clauses of one species.
fn species_closes(species: u32) -> bool {
    if (ledger.wet[species] != 0.0 || ledger.dry[species] != 0.0 || ledger.decayed[species] != 0.0
        || ledger.age_exit[species] != 0.0 || ledger.min_mass_exit[species] != 0.0
        || ledger.age_and_mass_exit[species] != 0.0) { return false; }
    if (!closes(CARRIED_AIRBORNE, BEFORE, CARRIED_AIRBORNE)) { return false; }
    // Release: the stock grows by the credit.
    if (exceeds(BEFORE, SAMPLE)) { return false; }
    subtract(CHANGE, SAMPLE, BEFORE);
    if (!closes(RELEASED, CHANGE, RELEASED)) { return false; }
    // Exit: the stock falls by the credit, and to exactly zero after a complete debit.
    if (exceeds(HORIZONTAL_EXIT, SAMPLE) || exceeds(AIRBORNE, SAMPLE)) { return false; }
    subtract(CHANGE, SAMPLE, HORIZONTAL_EXIT);
    if (is_zero(CHANGE) && !is_zero(AIRBORNE)) { return false; }
    subtract(CHANGE, SAMPLE, AIRBORNE);
    if (!closes(HORIZONTAL_EXIT, CHANGE, HORIZONTAL_EXIT)) { return false; }
    // Run: injected mass is airborne or has left. The other reservoirs are zero here.
    return closes(INJECTED + species, ACCOUNTED, INJECTED + species);
}

// One invocation: no barrier, so an early return is safe on every backend.
@compute @workgroup_size(1)
fn main() {
    if (ledger.status.x != 0u) { return; }
    if (transport_failed()) { reject(1u, NO_FAULT); return; }
    let fault = partials[params.root].fault;
    if (fault != NO_FAULT) { reject(2u, fault); return; }
    var refused = NO_FAULT;
    for (var species = 0u; species < SPECIES; species++) {
        load(species);
        add(INJECTED + species, INJECTED + species, RELEASED);
        add(EXITS + species, EXITS + species, HORIZONTAL_EXIT);
        add(ACCOUNTED, AIRBORNE, EXITS + species);
        add(TOTAL_INJECTED, TOTAL_INJECTED, INJECTED + species);
        add(TOTAL_ACCOUNTED, TOTAL_ACCOUNTED, ACCOUNTED);
        if (refused == NO_FAULT && !species_closes(species)) { refused = species; }
    }
    if (refused != NO_FAULT) { reject(3u, refused); return; }
    if (!closes(TOTAL_INJECTED, TOTAL_ACCOUNTED, TOTAL_INJECTED)) { reject(4u, NO_FAULT); return; }
    for (var i = 0u; i < SPECIES * DIGITS; i++) {
        ledger.injected[i] = masses[INJECTED * DIGITS + i];
        ledger.horizontal[i] = masses[EXITS * DIGITS + i];
        ledger.airborne[i] = partials[params.root].digits[first_digit(AIRBORNE, 0u) + i];
    }
    for (var i = 0u; i < SUM_DIGITS; i++) { ledger.last[i] = partials[params.root].digits[i]; }
    ledger.status = vec4<u32>(0u, params.step, NO_FAULT, 1u);
}
