// Second pass of the cell index order (#618): replace the counts by exclusive prefix sums.
// cell_index_key.wgsl is prepended.
//
//   start[b] = sum of count[i] for i < b
//
// One workgroup does all work, so no pass depends on the progress of another workgroup. Each
// invocation owns a contiguous range of buckets; the ranges are combined in workgroup memory.
@group(0) @binding(0) var<storage, read_write> counts: array<atomic<u32>>;
@group(0) @binding(1) var<uniform> params: Params;
var<workgroup> sums: array<u32, WORKGROUP_SIZE>;

@compute @workgroup_size(64)
fn main(@builtin(local_invocation_index) lane: u32) {
    let range = (params.buckets + WORKGROUP_SIZE - 1u) / WORKGROUP_SIZE;
    let first = lane * range;
    let end = min(first + range, params.buckets);
    var own = 0u;
    for (var bucket = first; bucket < end; bucket += 1u) {
        own += atomicLoad(&counts[bucket]);
    }
    sums[lane] = own;
    workgroupBarrier();
    for (var stride = 1u; stride < WORKGROUP_SIZE; stride *= 2u) {
        var preceding = 0u;
        if (lane >= stride) { preceding = sums[lane - stride]; }
        workgroupBarrier();
        sums[lane] += preceding;
        workgroupBarrier();
    }
    var start = sums[lane] - own;
    for (var bucket = first; bucket < end; bucket += 1u) {
        let count = atomicLoad(&counts[bucket]);
        atomicStore(&counts[bucket], start);
        start += count;
    }
    // The capacity, if the histogram has counted every slot.
    if (lane == WORKGROUP_SIZE - 1u) { atomicStore(&counts[counted_lanes_word(params)], sums[lane]); }
}
