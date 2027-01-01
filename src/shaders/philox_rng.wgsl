// WGSL Philox4x32-10 random generator.
//
// Buffer contract:
//   - binding 0: output `vec4<f32>[sample_count]`, one block/thread
//   - binding 1: uniform params (`key`, `base_counter`, `sample_count`)
//
// The implementation mirrors `src/physics/rng.rs` so GPU/CPU parity is exact.

struct PhiloxParams {
    key0: u32,
    key1: u32,
    counter0: u32,
    counter1: u32,
    counter2: u32,
    counter3: u32,
    sample_count: u32,
    pad0: u32,
};

@group(0) @binding(0)
var<storage, read_write> output_uniforms: array<vec4<f32>>;

@group(0) @binding(1)
var<uniform> params: PhiloxParams;

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let sample_index = gid.y * (nwg.x * 64u) + gid.x;
    if (sample_index >= params.sample_count) {
        return;
    }

    let key = vec2<u32>(params.key0, params.key1);
    let base_counter = vec4<u32>(
        params.counter0,
        params.counter1,
        params.counter2,
        params.counter3
    );
    let counter = counter_add(base_counter, sample_index);
    let block = philox4x32_10(counter, key);

    output_uniforms[sample_index] = vec4<f32>(
        u32_to_uniform01(block.x),
        u32_to_uniform01(block.y),
        u32_to_uniform01(block.z),
        u32_to_uniform01(block.w)
    );
}
