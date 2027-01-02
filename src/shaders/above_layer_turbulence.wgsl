// Turbulent velocity of a step above the boundary layer, with its random numbers (#643).
//
// REFERENCE: FLEXPART 11.2 `turbulence_mod.f90`, `turbulence_above_pbl` (187-227), called by
// `adv_above_pbl` (advance_mod.f90:351-447) once in an interval. With T = tropopause height [m above
// ground], n1, n2, n3 = the next normal numbers and dt > 0 in both directions of time:
//   z < T           ux, vy = n1, n2 * sqrt(2 D_TROP / dt)             wp = 0
//   z < T + 1000    ux, vy = n1, n2 * sqrt(2 D_TROP / dt * (1 - a))
//                   wp = n3 * sqrt(2 D_STRAT / dt * a) + D_STRAT / 1000,  a = (z - T) / 1000
//   else            ux = vy = 0                                       wp = n1 * sqrt(2 D_STRAT / dt)
// Both edges belong to the upper branch. The band mixes variances and not velocities, and the drift
// D_STRAT/1000 exists only there. ux and vy are velocities along x and y of the grid: the original
// adds them to u and v (389-390) and turns only the sums of the steps in the layer
// (advance_mod.f90:273, where they are zero for a particle that starts above). The transport
// multiplies the velocities with the signed step, as the original multiplies with `ldirect`, so a
// backward run mirrors the noise and the drift.
//
// No velocity has a memory. The stored state of the layer (along, across, w/sigw and the sign of the
// reflection) stays as it is until the particle is back in the layer (197-234).
//
// Tropopause: the point `int(x), int(y)` of the analysis at or before the start of the step in the
// direction of time, without interpolation (`interpol_htropo_hmix`, interpol_mod.f90:142-147, 1150).
// The original takes `int` of the position in binary32. So does this: the sum of cell and fraction
// is rounded, and a place less than half a step west of a grid point reads that point.
//
// Differences: a column without a tropopause ends the run (#651, #737); the original goes on with an
// old or undefined value. The numbers come from Philox, one block for each particle and step at an
// address of their own (`docs/logical-particle-identity.md`), with the limit of `gasdev1` (#739).
// A particle that leaves the layer inside an interval gets no step above it, because a step here is
// the whole interval. The exit time and the remaining time belong to #630.
//
// Requires `philox_core.wgsl`, `hanna_profiles.wgsl` and `langevin_update.wgsl`. Has no entry point.

const D_TROP_M2_S: f32 = 50.0;
const D_STRAT_M2_S: f32 = 0.1;
const TRANSITION_DEPTH_M: f32 = 1000.0;

// The next three numbers of the original, from the block at `counter`.
fn above_layer_numbers(counter: vec4<u32>, key: vec2<u32>) -> vec3<f32> {
    let words = philox4x32_10(counter, key);
    let pair = limited_normals(u32_to_uniform01(words.x), u32_to_uniform01(words.y));
    let third = limited_normals(u32_to_uniform01(words.z), u32_to_uniform01(words.w)).x;
    return vec3<f32>(pair, third);
}

// (ux, vy, wp) [m/s] at the height z [m].
fn above_layer_velocity(z: f32, tropopause_m: f32, dt_s: f32, numbers: vec3<f32>) -> vec3<f32> {
    let horizontal = 2.0 * D_TROP_M2_S / dt_s;
    let vertical = 2.0 * D_STRAT_M2_S / dt_s;
    if (z < tropopause_m) {
        return vec3<f32>(numbers.xy * sqrt(horizontal), 0.0);
    }
    if (z < tropopause_m + TRANSITION_DEPTH_M) {
        let weight = (z - tropopause_m) / TRANSITION_DEPTH_M;
        return vec3<f32>(
            numbers.xy * sqrt(horizontal * (1.0 - weight)),
            numbers.z * sqrt(vertical * weight) + D_STRAT_M2_S / TRANSITION_DEPTH_M);
    }
    return vec3<f32>(0.0, 0.0, numbers.x * sqrt(vertical));
}

// Column of a position given as cell and fraction, limited to the grid.
fn tropopause_column(cell: vec2<i32>, fraction: vec2<f32>, size: vec2<u32>) -> u32 {
    let place = vec2<i32>(vec2<f32>(cell) + fraction);
    let limited = clamp(place, vec2<i32>(0), vec2<i32>(size) - 1);
    return u32(limited.y) * size.x + u32(limited.x);
}
