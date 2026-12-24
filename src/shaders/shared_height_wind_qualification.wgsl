// Qualification of one prepared shared-height analysis for transport (#476).
//
// FLEXPART 11.2 prepares a wind field once and then only reads it (`getfields_mod.f90:159-165`).
// This kernel gives the device the same lifetime: it proves U, V and W of one analysis once, and
// every timestep reads the verdict (shared_height_wind_sample.wgsl).
//
// The verdict counts proven columns. A column counts only if the run target, its U/V and its W
// preparation have completed and all its values are finite. A verdict that was never written, a
// scan that did not run for every analysis, and a failed column therefore all give a count that
// is too small. No value of the verdict means "not checked yet".
@group(0) @binding(0) var<storage, read> target_status: array<u32>;
@group(0) @binding(1) var<storage, read> uv_status: array<u32>;
@group(0) @binding(2) var<storage, read> w_status: array<u32>;
// Prepared fields, x-fastest: values[level * columns + column].
@group(0) @binding(3) var<storage, read> u: array<f32>;
@group(0) @binding(4) var<storage, read> v: array<f32>;
@group(0) @binding(5) var<storage, read> w: array<f32>;
@group(0) @binding(6) var<storage, read_write> qualified_columns: atomic<u32>;
// columns, levels
@group(0) @binding(7) var<uniform> params: vec4<u32>;

// Completed state of #184 and #188.
const COMPLETE: u32 = 2u;

fn finite(value: f32) -> bool { return (bitcast<u32>(value) & 0x7f800000u) != 0x7f800000u; }

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) id: vec3<u32>, @builtin(num_workgroups) groups: vec3<u32>) {
    let column = id.y * (groups.x * 64u) + id.x;
    let columns = params.x;
    if (column >= columns) { return; }
    var valid = target_status[0] == COMPLETE && uv_status[column] == COMPLETE && w_status[column] == COMPLETE;
    for (var level = 0u; level < params.y; level += 1u) {
        let index = level * columns + column;
        valid = valid && finite(u[index]) && finite(v[index]) && finite(w[index]);
    }
    if (valid) { atomicAdd(&qualified_columns, 1u); }
}
