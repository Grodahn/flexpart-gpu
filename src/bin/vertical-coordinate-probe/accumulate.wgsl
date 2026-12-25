// Research kernel (#405), appended to one height candidate: one invocation adds all supplied
// binary32 displacements of one case and publishes the state after every step.
struct Case { start: vec2<u32>, threshold: vec2<u32>, threshold_m: f32, first: u32, steps: u32, zero: u32 };
var<private> opaque_zero: u32;
@group(0) @binding(0) var<storage, read> cases: array<Case>;
@group(0) @binding(1) var<storage, read> displacements_m: array<f32>;
// x, y = stored words; z = binary32 projection; w = decisions, bit 0 native, bit 1 projected.
@group(0) @binding(2) var<storage, read_write> states: array<vec4<u32>>;
@compute @workgroup_size(1)
fn main(@builtin(global_invocation_id) gid: vec3<u32>) {
    let c = cases[gid.x];
    opaque_zero = c.zero;
    var h = c.start;
    for (var step = 0u; step < c.steps; step++) {
        h = add(h, displacements_m[c.first + step]);
        let projected = project(h);
        let decisions = select(0u, 1u, at_least(h, c.threshold)) | select(0u, 2u, projected >= c.threshold_m);
        states[c.first + step] = vec4<u32>(h, bitcast<u32>(projected), decisions);
    }
}
