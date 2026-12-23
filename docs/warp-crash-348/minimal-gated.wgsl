// minimal.wgsl with the early return moved behind the last barrier (#348).
@group(0) @binding(0) var<storage, read_write> data: array<u32>;
var<workgroup> proceed: u32;
var<workgroup> sums: array<u32, 64>;

@compute @workgroup_size(64)
fn main(@builtin(local_invocation_index) lane: u32) {
    if (lane == 0u) { proceed = data[0]; }
    let accepted = workgroupUniformLoad(&proceed) != 0u;
    sums[lane] = lane;
    workgroupBarrier();
    if (lane != 0u || !accepted) { return; }
    data[1] = sums[1];
    data[2] += 1u;
}
