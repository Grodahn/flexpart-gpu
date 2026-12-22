// #312 diagnostic only: the binary32 operation graph of shared_height_uv.wgsl,
// value = (lower*dz2 + upper*dz1)/(dz1+dz2), split into one dispatch per operation.
// Every operand is loaded from storage, so no operation can be contracted with a
// neighbour. Words are stored as u32 bits; all outputs are read back unchanged.
struct Parameters { columns: u32, levels: u32, initialize: u32, padding: u32 }
@group(0) @binding(0) var<storage, read> native: array<vec4<f32>>;
@group(0) @binding(1) var<storage, read> targets: array<f32>;
@group(0) @binding(2) var<storage, read_write> words: array<u32>;
@group(0) @binding(3) var<uniform> params: Parameters;

const WORDS: u32 = 20u;
const COPIED: u32 = 0u; // bracket word of ground, top and above-top slots

fn at(id: vec3<u32>) -> u32 { return (id.x * params.levels + id.y) * WORDS; }
fn load(index: u32) -> f32 { return bitcast<f32>(words[index]); }
fn lane(level: u32, column: u32) -> vec4<f32> { return native[level * params.columns + column]; }
fn active_slot(id: vec3<u32>) -> bool {
    return id.x < params.columns && id.y < params.levels && words[at(id)] != COPIED;
}

@compute @workgroup_size(4, 64)
fn bracket(@builtin(global_invocation_id) id: vec3<u32>) {
    if (id.x >= params.columns || id.y >= params.levels) { return; }
    let z = targets[id.y];
    var upper = COPIED;
    if (id.y != 0u && id.y != params.levels - 1u && z <= lane(params.levels - 1u, id.x).x) {
        upper = 1u;
        while (upper < params.levels - 1u && lane(upper, id.x).x < z) { upper++; }
    }
    words[at(id)] = upper;
}

@compute @workgroup_size(4, 64)
fn difference(@builtin(global_invocation_id) id: vec3<u32>) {
    if (!active_slot(id)) { return; }
    let i = at(id);
    words[i + 1u] = bitcast<u32>(targets[id.y] - lane(words[i] - 1u, id.x).x);
    words[i + 2u] = bitcast<u32>(lane(words[i], id.x).x - targets[id.y]);
}

@compute @workgroup_size(4, 64)
fn product(@builtin(global_invocation_id) id: vec3<u32>) {
    if (!active_slot(id)) { return; }
    let i = at(id);
    let dz1 = load(i + 1u);
    let dz2 = load(i + 2u);
    words[i + 3u] = bitcast<u32>(dz1 + dz2);
    let low = lane(words[i] - 1u, id.x).yz * dz2;
    let high = lane(words[i], id.x).yz * dz1;
    words[i + 4u] = bitcast<u32>(low.x);
    words[i + 5u] = bitcast<u32>(high.x);
    words[i + 12u] = bitcast<u32>(low.y);
    words[i + 13u] = bitcast<u32>(high.y);
}

@compute @workgroup_size(4, 64)
fn numerator(@builtin(global_invocation_id) id: vec3<u32>) {
    if (!active_slot(id)) { return; }
    let i = at(id);
    let dz1 = load(i + 1u);
    let dz2 = load(i + 2u);
    let low = lane(words[i] - 1u, id.x).yz;
    let high = lane(words[i], id.x).yz;
    for (var c = 0u; c < 2u; c++) {
        let j = i + 4u + 8u * c;
        words[j + 2u] = bitcast<u32>(load(j) + load(j + 1u));
        // The two possible contractions of the numerator.
        words[j + 3u] = bitcast<u32>(fma(low[c], dz2, load(j + 1u)));
        words[j + 4u] = bitcast<u32>(fma(high[c], dz1, load(j)));
    }
}

@compute @workgroup_size(4, 64)
fn quotient(@builtin(global_invocation_id) id: vec3<u32>) {
    if (!active_slot(id)) { return; }
    let i = at(id);
    let denominator = load(i + 3u);
    for (var c = 0u; c < 2u; c++) {
        let j = i + 4u + 8u * c;
        words[j + 5u] = bitcast<u32>(load(j + 2u) / denominator);
        words[j + 6u] = bitcast<u32>(load(j + 3u) / denominator);
        words[j + 7u] = bitcast<u32>(load(j + 4u) / denominator);
    }
}
