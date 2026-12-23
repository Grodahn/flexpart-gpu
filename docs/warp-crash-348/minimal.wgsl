// Smallest shader found that WARP 10.0.26100.10248 executes wrongly (#348).
// data[0] is the flag. Expected: data[1] = 1 and one count in data[2] per
// dispatch if it is 1; nothing written if it is 0.
@group(0) @binding(0) var<storage, read_write> data: array<u32>;
var<workgroup> proceed: u32;
var<workgroup> sums: array<u32, 64>;

@compute @workgroup_size(64)
fn main(@builtin(local_invocation_index) lane: u32) {
    if (lane == 0u) { proceed = data[0]; }
    if (workgroupUniformLoad(&proceed) == 0u) { return; }
    sums[lane] = lane;
    workgroupBarrier();
    if (lane != 0u) { return; }
    data[1] = sums[1];
    data[2] += 1u;
}
