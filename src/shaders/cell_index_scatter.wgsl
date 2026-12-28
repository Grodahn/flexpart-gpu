// Third pass of the cell index order (#618): write each slot number to the next place of its bucket.
// cell_index_key.wgsl is prepended.
//
// The result is a permutation of all slots, also of the inactive ones. The sequence within one
// bucket depends on the device and has no meaning.
@group(0) @binding(0) var<storage, read> queries: array<Query>;
@group(0) @binding(1) var<storage, read_write> cursors: array<atomic<u32>>;
@group(0) @binding(2) var<storage, read_write> slot_order: array<u32>;
@group(0) @binding(3) var<uniform> params: Params;

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>,
        @builtin(local_invocation_index) local: u32) {
    let lane = gid.y * (nwg.x * WORKGROUP_SIZE) + gid.x;
    if (lane >= params.capacity) { return; }
    let place = atomicAdd(&cursors[bucket_of(queries[lane], lane, params)], 1u);
    // Only a wrong histogram gives a place beyond the slots. The sampler then refuses the order.
    if (place < params.capacity) { slot_order[place] = lane; }
    if (local == 0u) {
        atomicAdd(&cursors[scattered_lanes_word(params)], min(WORKGROUP_SIZE, params.capacity - lane));
    }
}
