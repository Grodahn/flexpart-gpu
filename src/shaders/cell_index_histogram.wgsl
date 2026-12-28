// First pass of the cell index order (#618): count the slots of each bucket.
// cell_index_key.wgsl is prepended. The host clears the counts in the encoder of the same step.
@group(0) @binding(0) var<storage, read> queries: array<Query>;
@group(0) @binding(1) var<storage, read_write> counts: array<atomic<u32>>;
@group(0) @binding(2) var<uniform> params: Params;

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let lane = gid.y * (nwg.x * WORKGROUP_SIZE) + gid.x;
    if (lane < params.capacity) {
        atomicAdd(&counts[bucket_of(queries[lane], lane, params)], 1u);
    }
}
