// Words of one input cell of the PBL diagnosis, and the magnitude of its surface stress (#113).
//
// `pbl_surface_input.wgsl` and `surface_stress_fill.wgsl` are compiled with this file. It has no
// entry point.
//
// REFERENCE: FLEXPART 11.2 `windfields_mod.f90:2407` (`readwind_ecmwf`):
//   sfcstress = sqrt(ewss^2 + nsss^2)

// Word offsets in `SurfaceCellInput` of `pbl_diagnostics.wgsl`; `src/gpu/pbl.rs` checks them at
// compile time.
const CELL_WORDS: u32 = 12u;
const PRESSURE: u32 = 0u;
const TEMPERATURE: u32 = 1u;
const WIND_EAST: u32 = 2u;
const WIND_NORTH: u32 = 3u;
const STRESS: u32 = 4u;
const HEAT_FLUX: u32 = 5u;
const SOLAR_RADIATION: u32 = 6u;
// Mixing height, u* and 1/L. Zero means "not provided": no provider field exists.
const FIRST_UNPROVIDED: u32 = 7u;
// Components of the stress. The fill works on them, so the canonical planes keep their values.
const STRESS_EAST: u32 = 10u;
const STRESS_NORTH: u32 = 11u;

/// Magnitude of the surface stress [N/m2].
fn stress_magnitude(east: f32, north: f32) -> f32 {
    return sqrt(east * east + north * north);
}
