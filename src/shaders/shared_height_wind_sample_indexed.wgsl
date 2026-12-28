// Second entry point of the transport sampler: visit the slots in the cell index order (#618).
//
// shared_height_wind_sample.wgsl is prepended and owns the sample, its bindings and the reference.
// This file only selects the slot of an invocation. Reads and writes use the original slot.
//
// `slot_order` holds `capacity` slots, then the lanes that the histogram counted and those that the
// scatter wrote. Both numbers equal the capacity only if all passes of the order ran completely.
// Then every slot occurs once. Otherwise the stage fails like one with a rejected lane.
@group(0) @binding(12) var<storage, read> slot_order: array<u32>;

@compute @workgroup_size(64)
fn indexed_main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>,
        @builtin(local_invocation_index) local: u32) {
    let invocation = gid.y * (nwg.x * 64u) + gid.x;
    if (invocation == 0u && (slot_order[params.capacity] != params.capacity
        || slot_order[params.capacity + 1u] != params.capacity)) {
        for (var component = 0u; component < COMPONENTS; component += 1u) {
            atomicOr(&status[(params.stage * COMPONENTS + component) * (params.capacity + 1u)], 1u);
        }
    }
    if (invocation < params.capacity) { sample_vector(slot_order[invocation]); }
    if (local == 0u) { atomicAdd(&status[completion_word(params.capacity, select(FIRST_SAMPLE, SECOND_SAMPLE, params.stage != 0u))], 1u); }
}
