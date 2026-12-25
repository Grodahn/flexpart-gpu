// Last pass of the #38 stable forward audit: test the closure of the summed step and book it into
// the reservoirs. exact_mass_sum.wgsl and pass_completion.wgsl are prepended.
//
// Every sum, difference and comparison of masses is exact (#505). Only a finished residual
// and its allowance are rounded to binary32, so the accepted tolerance is the same.
//
// The expected stock follows from booked transfers only (#509): the injection that the release
// producer booked on the host, minus the credited exits. No observed stock is ever carried into
// a later step, so an error of the observation cannot become its own reference. An equal
// relative error of all device sums does not cancel either, because the injection is not one
// of them (docs/mass-ledger.md, "Independent inventory").
//
// The step has already changed the particles in place and cannot be undone. A refusal ends the
// run: it is sticky here and raises the run status, which every later transport and release reads.
struct State {
    // Sticky error code, first bad step, first bad particle/species lane, accepted step.
    status: vec4<u32>,
    // Exact cumulative booked transfers, DIGITS words per species.
    injected: array<u32, 52>, horizontal: array<u32, 52>,
    // Reservoirs without a producer. Any mass in them is an error until one owns it.
    wet: vec4<f32>, dry: vec4<f32>, decayed: vec4<f32>, age_exit: vec4<f32>,
    min_mass_exit: vec4<f32>, age_and_mass_exit: vec4<f32>,
    // For the reports only, no clause reads them: the booked release of the last accepted step, then
    // its observed stocks before the release, at the sample, and after the exits, with the exits
    // before the last. The stock before is the closing stock of the previous step.
    released: array<u32, 52>, last: array<u32, 208>,
}
struct Params { capacity: u32, first_release: u32, release_count: u32, species: u32,
    step: u32, outgoing: u32, root: u32, slots: u32,
    // Workgroups of each transport pass, of the partial sums and of all combined sums.
    transport_groups: u32, partial_groups: u32, combined_groups: u32, pad: u32,
    // Released mass of this step as the release producer booked it, DIGITS words per species.
    booked: array<vec4<u32>, 13> };
@group(0) @binding(0) var<storage, read> partials: array<PartialSums>;
@group(0) @binding(1) var<storage, read_write> advection: array<atomic<u32>>;
@group(0) @binding(2) var<storage, read_write> ledger: State;
@group(0) @binding(3) var<uniform> params: Params;
const RELATIVE_TOLERANCE: f32 = 1e-4;
const INFINITY_BITS: u32 = 0x7f800000u;
// Lane of code 5 if the audit of an earlier step is missing, after the counted passes.
const MASS_AUDIT: u32 = COUNTED_PASSES;

// Working sums, DIGITS words each. One flat array, because the HLSL compiler of the DX12
// backend cannot index an array that a function takes or returns.
// Registers 0 to 2 hold the observed quantities of the current species.
const RELEASED: u32 = 3u;
const EXPECTED_SAMPLE: u32 = 4u;
const ACCOUNTED: u32 = 5u;
const CHANGE: u32 = 6u;
const RESIDUAL: u32 = 7u;
const TOTAL_INJECTED: u32 = 8u;
const TOTAL_ACCOUNTED: u32 = 9u;
const INJECTED: u32 = 10u; // One register per species from here,
const EXITS: u32 = 14u;    // and from here.
var<private> masses: array<u32, 234>;

// The first counted pass whose workgroups did not all finish in this step or an earlier one,
// or COUNTED_PASSES. The products wrap like the counters.
fn first_incomplete_pass() -> u32 {
    let transports = params.step + params.outgoing;
    let reductions = params.step + 1u;
    for (var counted = 0u; counted < COUNTED_PASSES; counted++) {
        var expected = transports * params.transport_groups;
        if (counted == PARTIAL_SUMS) { expected = reductions * params.partial_groups; }
        if (counted == COMBINED_SUMS) { expected = reductions * params.combined_groups; }
        if (atomicLoad(&advection[completion_word(params.capacity, counted)]) != expected) { return counted; }
    }
    return COUNTED_PASSES;
}
// Whether the audit of the step before accepted it. The audit has no counter: it reads them. If it
// did not run, a step without a release or an exit would leave no other trace (#530).
fn follows_accepted_step() -> bool {
    if (params.step == 0u) { return ledger.status.w == 0u; }
    return ledger.status.w == 1u && ledger.status.y + 1u == params.step;
}
fn transport_failed() -> bool {
    for (var i = 0u; i < 6u; i++) {
        if (atomicLoad(&advection[i * (params.capacity + 1u)]) != 0u) { return true; }
    }
    return atomicLoad(&advection[6u * (params.capacity + 1u)]) != 0u;
}
fn reject(code: u32, lane: u32) {
    ledger.status = vec4<u32>(code, params.step, lane, 0u);
    atomicOr(&advection[6u * (params.capacity + 1u)], 2u);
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
fn booked(digit: u32) -> u32 { return params.booked[digit / 4u][digit % 4u]; }
fn load(species: u32) {
    for (var i = 0u; i < 3u * DIGITS; i++) {
        let quantity = i / DIGITS;
        masses[i] = partials[params.root].digits[first_digit(quantity, species) + i % DIGITS];
    }
    for (var i = 0u; i < DIGITS; i++) {
        masses[RELEASED * DIGITS + i] = booked(species * DIGITS + i);
        masses[(INJECTED + species) * DIGITS + i] = ledger.injected[species * DIGITS + i];
        masses[(EXITS + species) * DIGITS + i] = ledger.horizontal[species * DIGITS + i];
    }
}
// The closure clauses of one species after the transfers of this step.
fn species_closes(species: u32) -> bool {
    if (ledger.wet[species] != 0.0 || ledger.dry[species] != 0.0 || ledger.decayed[species] != 0.0
        || ledger.age_exit[species] != 0.0 || ledger.min_mass_exit[species] != 0.0
        || ledger.age_and_mass_exit[species] != 0.0) { return false; }
    // Release: what arrived in the population is what the producer booked.
    if (!closes(RELEASED, ARRIVED, RELEASED)) { return false; }
    // Exit: the stock falls by the credit, and to exactly zero after a complete debit. The stock
    // before the transport is not observed. The booked transfers define it.
    if (exceeds(HORIZONTAL_EXIT, EXPECTED_SAMPLE) || exceeds(AIRBORNE, EXPECTED_SAMPLE)) { return false; }
    subtract(CHANGE, EXPECTED_SAMPLE, AIRBORNE);
    if (!closes(HORIZONTAL_EXIT, CHANGE, HORIZONTAL_EXIT)) { return false; }
    // Closing stock: what all transfers up to this step leave airborne.
    subtract(CHANGE, EXPECTED_SAMPLE, HORIZONTAL_EXIT);
    if (!closes(CHANGE, AIRBORNE, CHANGE)) { return false; }
    // Run: injected mass is airborne or has left. The other reservoirs are zero here.
    return closes(INJECTED + species, ACCOUNTED, INJECTED + species);
}

// One invocation: no barrier, so an early return is safe on every backend.
@compute @workgroup_size(1)
fn main() {
    if (ledger.status.x != 0u) { return; }
    // First, because the results of an incomplete pass decide nothing (#530).
    let incomplete = first_incomplete_pass();
    if (incomplete != COUNTED_PASSES) { reject(5u, incomplete); return; }
    if (!follows_accepted_step()) { reject(5u, MASS_AUDIT); return; }
    if (transport_failed()) { reject(1u, NO_FAULT); return; }
    let fault = partials[params.root].fault;
    if (fault != NO_FAULT) { reject(2u, fault); return; }
    var refused = NO_FAULT;
    for (var species = 0u; species < SPECIES; species++) {
        load(species);
        add(INJECTED + species, INJECTED + species, RELEASED);
        // An accepted step never credits more than the injected mass.
        let owned = !exceeds(EXITS + species, INJECTED + species);
        if (owned) { subtract(EXPECTED_SAMPLE, INJECTED + species, EXITS + species); }
        add(EXITS + species, EXITS + species, HORIZONTAL_EXIT);
        add(ACCOUNTED, AIRBORNE, EXITS + species);
        add(TOTAL_INJECTED, TOTAL_INJECTED, INJECTED + species);
        add(TOTAL_ACCOUNTED, TOTAL_ACCOUNTED, ACCOUNTED);
        if (refused == NO_FAULT && !(owned && species_closes(species))) { refused = species; }
    }
    if (refused != NO_FAULT) { reject(3u, refused); return; }
    if (!closes(TOTAL_INJECTED, TOTAL_ACCOUNTED, TOTAL_INJECTED)) { reject(4u, NO_FAULT); return; }
    for (var i = 0u; i < SPECIES * DIGITS; i++) {
        ledger.injected[i] = masses[INJECTED * DIGITS + i];
        ledger.horizontal[i] = masses[EXITS * DIGITS + i];
        ledger.released[i] = booked(i);
    }
    for (var species = 0u; species < SPECIES; species++) {
        var carry = 0u;
        for (var i = 0u; i < DIGITS; i++) {
            let at = species * DIGITS + i;
            let before = ledger.last[3u * SPECIES * DIGITS + at];
            let sample = before + partials[params.root].digits[first_digit(ARRIVED, species) + i] + carry;
            ledger.last[at] = before;
            ledger.last[SPECIES * DIGITS + at] = sample & DIGIT_MASK;
            carry = sample >> DIGIT_BITS;
            ledger.last[2u * SPECIES * DIGITS + at] = partials[params.root].digits[first_digit(HORIZONTAL_EXIT, species) + i];
            ledger.last[3u * SPECIES * DIGITS + at] = partials[params.root].digits[first_digit(AIRBORNE, species) + i];
        }
    }
    ledger.status = vec4<u32>(0u, params.step, NO_FAULT, 1u);
}
