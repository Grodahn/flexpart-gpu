// First pass of the forward mass audit (#38, #505, #511): check the state of every slot and sum
// the masses of up to MAX_TERMS slots per workgroup. exact_mass_sum.wgsl
// and pass_completion.wgsl are prepended.
//
// There is one particle population, so a slot is not compared with its earlier content. Its live
// flag and its retirement record must fit together instead (docs/mass-ledger.md, "Retired slots
// on one population"). A horizontal exit keeps its mass in the slot
// (advance_mod.f90:857-867), and the record names the one step that credits it.
// Particle mass begins at byte 24, which is not vec4-aligned.
struct ParticleWords { words: array<u32, 24> };
struct Params { capacity: u32, first_release: u32, release_count: u32, species: u32,
    step: u32, outgoing: u32, root: u32, slots: u32 };
const HORIZONTAL_REASON: u32 = 4u;
@group(0) @binding(0) var<storage, read> particles: array<ParticleWords>;
@group(0) @binding(1) var<storage, read> batch: array<ParticleWords>;
@group(0) @binding(2) var<storage, read> records: array<u32>;
@group(0) @binding(3) var<storage, read_write> partials: array<PartialSums>;
@group(0) @binding(4) var<storage, read_write> status: array<atomic<u32>>;
@group(0) @binding(5) var<uniform> params: Params;
// Not zeroed by the pipeline (ledger.rs): the first phase writes all of it.
var<workgroup> digits: array<atomic<u32>, 156>;
var<workgroup> first_fault: atomic<u32>;

fn alive(p: ParticleWords) -> bool { return (p.words[5] & 1u) != 0u; }
fn masses(p: ParticleWords) -> vec4<u32> {
    return vec4<u32>(p.words[6], p.words[7], p.words[8], p.words[9]);
}
fn valid(m: vec4<f32>) -> vec4<bool> {
    return (m >= vec4<f32>(0.0))
        & ((bitcast<vec4<u32>>(m) & vec4<u32>(0x7f800000u)) != vec4<u32>(0x7f800000u));
}

// Add the significand to the two digits that it overlaps. The bits are used directly, so
// the sum also holds subnormal masses that a device flushes in binary32 arithmetic.
fn add_mass(quantity: u32, species: u32, bits: u32) {
    let magnitude = bits & 0x7fffffffu;
    if (magnitude == 0u) { return; }
    let exponent = magnitude >> 23u;
    let significand = (magnitude & 0x7fffffu) | select(0x800000u, 0u, exponent == 0u);
    let position = max(exponent, 1u) - 1u;
    let shift = position % DIGIT_BITS;
    let digit = first_digit(quantity, species) + position / DIGIT_BITS;
    atomicAdd(&digits[digit], (significand << shift) & DIGIT_MASK);
    let upper = significand >> (DIGIT_BITS - shift);
    if (upper != 0u) { atomicAdd(&digits[digit + 1u], upper); }
}
fn add_masses(quantity: u32, bits: vec4<u32>) {
    for (var species = 0u; species < params.species; species++) {
        add_mass(quantity, species, bits[species]);
    }
}

@compute @workgroup_size(64)
fn main(@builtin(local_invocation_index) lane: u32, @builtin(workgroup_id) group: vec3<u32>,
        @builtin(num_workgroups) groups: vec3<u32>) {
    let part = group.y * groups.x + group.x;
    for (var i = lane; i < SUM_DIGITS; i += 64u) { atomicStore(&digits[i], 0u); }
    if (lane == 0u) { atomicStore(&first_fault, NO_FAULT); }
    workgroupBarrier();
    // Every lane reaches both barriers. An early return before one makes WARP crash
    // (docs/warp-crash-348.md).
    let none = vec4<u32>(0u);
    let begin = part * MAX_TERMS;
    let end = min(begin + MAX_TERMS, params.slots);
    for (var slot = begin + lane; slot < end; slot += 64u) {
        let p = particles[slot];
        let record = records[slot];
        let live = alive(p);
        // A record of step n holds n + 1 above the reason. A step without an outgoing interval
        // retires nothing, so its newest possible record is that of the step before.
        let retired_in = record >> 4u;
        let exits = params.outgoing != 0u && record == (((params.step + 1u) << 4u) | HORIZONTAL_REASON);
        let retired = (record & 15u) == HORIZONTAL_REASON
            && retired_in != 0u && retired_in <= params.step + params.outgoing;
        // Releases have reserved every slot before the end of the newest batch.
        let reserved = slot < params.first_release + params.release_count;
        let is_release = reserved && slot >= params.first_release;
        if ((live && (!reserved || record != 0u))
            || (!live && select(record != 0u, !retired, reserved))
            || (is_release && !live && !exits)) {
            atomicMin(&first_fault, slot * 4u);
        }
        let stored = masses(p);
        let airborne = select(none, stored, live);
        // The slot keeps the mass of its exit. Only the step that the record names credits it.
        let exit = select(none, stored, exits);
        let arrived = select(none, stored, is_release);
        var credit = none;
        if (is_release) { credit = masses(batch[slot - params.first_release]); }
        let current = select(none, stored, live || exits || is_release);
        let current_kg = bitcast<vec4<f32>>(current);
        let unused = vec4<u32>(0u, 1u, 2u, 3u) >= vec4<u32>(params.species);
        let bad = !valid(current_kg) | (unused & (current_kg != vec4<f32>(0.0)))
            | (arrived != credit);
        for (var species = 0u; species < SPECIES; species++) {
            if (bad[species]) { atomicMin(&first_fault, slot * 4u + species); }
        }
        add_masses(ARRIVED, arrived);
        add_masses(HORIZONTAL_EXIT, exit);
        add_masses(AIRBORNE, airborne);
    }
    workgroupBarrier();
    let used = begin < params.slots;
    if (used && lane == 0u) { partials[part].fault = atomicLoad(&first_fault); }
    if (used && lane < SUMS) {
        var carry = 0u;
        for (var i = 0u; i < DIGITS; i++) {
            let value = atomicLoad(&digits[lane * DIGITS + i]) + carry;
            partials[part].digits[lane * DIGITS + i] = value & DIGIT_MASK;
            carry = value >> DIGIT_BITS;
        }
    }
    if (lane == 0u) { atomicAdd(&status[completion_word(params.capacity, PARTIAL_SUMS)], 1u); }
}
