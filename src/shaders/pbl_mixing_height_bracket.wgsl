// Mixing height between two analyses (#113, P5).
//
// REFERENCE: FLEXPART 11.2 `interpol_mod.f90:1124-1163` (`interpol_htropo_hmix`):
//   h = largest hmix of the four corners of the cell at both analyses in memory
// `interpolhmix` is a constant `.false.` (`com_mod.f90:549`), so the height is not interpolated in
// time. The weights of the step do not take part, also at the time of an analysis.
//
// Candidate difference: this kernel takes the larger height of the two analyses for each cell. The
// maximum over the four corners belongs to the sample at a particle (#113, P6). Both maxima
// commute, so the split changes no value.

struct Params {
    cell_count: u32,
    _pad0: u32,
    _pad1: u32,
    _pad2: u32,
};

@group(0) @binding(0) var<storage, read> lower_height_m: array<f32>;
@group(0) @binding(1) var<storage, read> upper_height_m: array<f32>;
@group(0) @binding(2) var<storage, read_write> height_m: array<f32>;
@group(0) @binding(3) var<uniform> params: Params;

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let cell = gid.y * (nwg.x * 64u) + gid.x;
    if (cell >= params.cell_count) {
        return;
    }
    height_m[cell] = max(lower_height_m[cell], upper_height_m[cell]);
}
