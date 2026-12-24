// Release initialization from #169 exact mass bits and #168 logical Philox addresses.
// Host input coordinates are the normalized lower bounds, in cell-relative units.
// Position sampling executes only here; the remaining particle words are preserved.
struct ParticleWords { words: array<u32, 24> };
struct Sampling {
    span: vec3<f32>,
    member_index: u32,
    strata: vec3<u32>,
    seeded: u32,
    key: vec2<u32>,
    pad: vec2<u32>,
};
struct Params { base_counter: vec4<u32>, count: u32, pad0: u32, pad1: u32, pad2: u32 };
@group(0) @binding(0) var<storage, read_write> particles: array<ParticleWords>;
@group(0) @binding(1) var<storage, read> sampling: array<Sampling>;
@group(0) @binding(2) var<uniform> params: Params;

const PHILOX_M0: u32 = 0xD2511F53u;
const PHILOX_M1: u32 = 0xCD9E8D57u;
const PHILOX_W0: u32 = 0x9E3779B9u;
const PHILOX_W1: u32 = 0xBB67AE85u;
const PHILOX_ROUNDS: u32 = 10u;
const U32_TO_UNIT_SCALE_24BIT: f32 = 1.0 / 16777216.0;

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

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let index = gid.y * nwg.x * 64u + gid.x;
    if (index >= params.count) { return; }
    let sample = sampling[index];
    var particle = particles[index];
    var fraction: vec3<f32>;
    if (sample.seeded != 0u) {
        let address = counter_add(params.base_counter, particle.words[23] - 1u);
        let block = philox4x32_10(address, sample.key);
        fraction = vec3<f32>(u32_to_uniform01(block.x), u32_to_uniform01(block.y), u32_to_uniform01(block.z));
    } else {
        let nx = sample.strata.x;
        let ny = sample.strata.y;
        let nz = sample.strata.z;
        let member = sample.member_index;
        let bin = vec3<u32>(member % nx, (member / nx) % ny, (member / (nx * ny)) % nz);
        fraction = (vec3<f32>(bin) + vec3<f32>(0.5)) / vec3<f32>(sample.strata);
    }
    // Preserve fixed point coordinates bit-for-bit, including their fractional offsets.
    if (sample.span.x != 0.0) {
        let x = bitcast<f32>(particle.words[0]) + fraction.x * sample.span.x;
        let cells = i32(floor(x));
        particle.words[0] = bitcast<u32>(x - f32(cells));
        particle.words[3] = bitcast<u32>(bitcast<i32>(particle.words[3]) + cells);
    }
    if (sample.span.y != 0.0) {
        let y = bitcast<f32>(particle.words[1]) + fraction.y * sample.span.y;
        let cells = i32(floor(y));
        particle.words[1] = bitcast<u32>(y - f32(cells));
        particle.words[4] = bitcast<u32>(bitcast<i32>(particle.words[4]) + cells);
    }
    if (sample.span.z != 0.0) {
        particle.words[2] = bitcast<u32>(bitcast<f32>(particle.words[2]) + fraction.z * sample.span.z);
    }
    particles[index] = particle;
}
