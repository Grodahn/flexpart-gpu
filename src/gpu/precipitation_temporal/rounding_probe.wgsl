// Diagnostic probes for the f32 rounding of precipitation_temporal.wgsl (#306).
// Test only: no production path loads this file.
// Each entry point evaluates one step of
//   r = (r0*dt2 + r1*dt1) / (dt/3)
// on operands read from storage, so a difference belongs to that step alone.
struct Item {
    r0: f32,
    r1: f32,
    dt1: f32,
    dt2: f32,
    dt: f32,
    // Host-rounded (IEEE 754 nearest-even) intermediate values.
    left: f32,
    right: f32,
    numerator: f32,
    dtt: f32,
    pad0: f32,
    pad1: f32,
    pad2: f32,
};
@group(0) @binding(0) var<storage, read> items: array<Item>;
@group(0) @binding(1) var<storage, read_write> results: array<f32>;

@compute @workgroup_size(64)
fn third(@builtin(global_invocation_id) id: vec3<u32>) {
    results[id.x] = items[id.x].dt / 3.0;
}
@compute @workgroup_size(64)
fn left_product(@builtin(global_invocation_id) id: vec3<u32>) {
    results[id.x] = items[id.x].r0 * items[id.x].dt2;
}
@compute @workgroup_size(64)
fn right_product(@builtin(global_invocation_id) id: vec3<u32>) {
    results[id.x] = items[id.x].r1 * items[id.x].dt1;
}
@compute @workgroup_size(64)
fn sum(@builtin(global_invocation_id) id: vec3<u32>) {
    results[id.x] = items[id.x].left + items[id.x].right;
}
// Products and sum in one invocation, as in production: may be contracted.
@compute @workgroup_size(64)
fn numerator(@builtin(global_invocation_id) id: vec3<u32>) {
    let item = items[id.x];
    let left = item.r0 * item.dt2;
    let right = item.r1 * item.dt1;
    results[id.x] = left + right;
}
@compute @workgroup_size(64)
fn quotient(@builtin(global_invocation_id) id: vec3<u32>) {
    results[id.x] = items[id.x].numerator / items[id.x].dtt;
}
@compute @workgroup_size(64)
fn reciprocal(@builtin(global_invocation_id) id: vec3<u32>) {
    results[id.x] = 1.0 / items[id.x].dtt;
}
@compute @workgroup_size(64)
fn reciprocal_product(@builtin(global_invocation_id) id: vec3<u32>) {
    results[id.x] = items[id.x].numerator * (1.0 / items[id.x].dtt);
}
@compute @workgroup_size(64)
fn complete(@builtin(global_invocation_id) id: vec3<u32>) {
    let item = items[id.x];
    let dtt = item.dt / 3.0;
    let left = item.r0 * item.dt2;
    let right = item.r1 * item.dt1;
    results[id.x] = (left + right) / dtt;
}
