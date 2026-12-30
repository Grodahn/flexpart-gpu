// Isolated observation of the normal transform, without a particle update.
@group(0) @binding(0) var<storage, read> forced_words: array<vec2<u32>>;
@group(0) @binding(1) var<storage, read_write> output: array<vec2<f32>>;

fn normals(words: vec2<u32>) -> vec2<f32> {
    return box_muller_normals(u32_to_uniform01(words.x), u32_to_uniform01(words.y));
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let id = gid.x;
    let sample_size = (arrayLength(&output) - arrayLength(&forced_words)) / 3u;
    if (id < sample_size) {
        let key = vec2<u32>(3737180555u, 305419896u);
        let base = vec4<u32>(0u);
        let block0 = philox4x32_10(counter_add(base, 2u * id), key);
        let block1 = philox4x32_10(counter_add(base, 2u * id + 1u), key);
        output[3u * id] = normals(block0.xy);
        output[3u * id + 1u] = normals(block0.zw);
        output[3u * id + 2u] = normals(block1.xy);
    } else if (id - sample_size < arrayLength(&forced_words)) {
        output[3u * sample_size + id - sample_size] = normals(forced_words[id - sample_size]);
    }
}
