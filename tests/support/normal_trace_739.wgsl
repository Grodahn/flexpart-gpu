// The host appends this entry point to the normal probe for a separate dispatch.
@compute @workgroup_size(64)
fn trace_forced(@builtin(global_invocation_id) gid: vec3<u32>) {
    let index = gid.x;
    if (index >= arrayLength(&forced_words)) {
        return;
    }
    let words = forced_words[index];
    let trace = trace_box_muller(u32_to_uniform01(words.x), u32_to_uniform01(words.y));
    output[2u * index] = trace.xy;
    output[2u * index + 1u] = trace.zw;
}
