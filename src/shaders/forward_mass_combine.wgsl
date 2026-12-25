// Inner passes of the forward mass audit (#505): add up to MAX_TERMS partial sums per
// workgroup until one is left. exact_mass_sum.wgsl and pass_completion.wgsl are prepended.
struct Params { first_input: u32, input_count: u32, first_output: u32, capacity: u32 };
@group(0) @binding(0) var<storage, read_write> partials: array<PartialSums>;
@group(0) @binding(1) var<storage, read_write> status: array<atomic<u32>>;
@group(0) @binding(2) var<uniform> params: Params;
// Not zeroed by the pipeline (ledger.rs): every element is written before the barrier.
var<workgroup> digits: array<u32, 208>;

@compute @workgroup_size(64)
fn main(@builtin(local_invocation_index) lane: u32, @builtin(workgroup_id) group: vec3<u32>) {
    let begin = group.x * MAX_TERMS;
    let end = min(begin + MAX_TERMS, params.input_count);
    for (var i = lane; i < SUM_DIGITS; i += 64u) {
        var sum = 0u;
        for (var part = begin; part < end; part++) {
            sum += partials[params.first_input + part].digits[i];
        }
        digits[i] = sum;
    }
    workgroupBarrier();
    let used = begin < params.input_count;
    let output = params.first_output + group.x;
    if (used && lane == 0u) {
        var fault = NO_FAULT;
        for (var part = begin; part < end; part++) {
            fault = min(fault, partials[params.first_input + part].fault);
        }
        partials[output].fault = fault;
    }
    if (used && lane < SUMS) {
        var carry = 0u;
        for (var i = 0u; i < DIGITS; i++) {
            let value = digits[lane * DIGITS + i] + carry;
            partials[output].digits[lane * DIGITS + i] = value & DIGIT_MASK;
            carry = value >> DIGIT_BITS;
        }
    }
    if (lane == 0u) { atomicAdd(&status[completion_word(params.capacity, COMBINED_SUMS)], 1u); }
}
