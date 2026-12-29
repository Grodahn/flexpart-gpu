// Words of the native surface input of one column, and the magnitude of its surface stress (#113).
//
// `surface_stress_fill.wgsl` and `pbl_derivation.wgsl` are compiled with this file. It has no entry
// point.
//
// REFERENCE: FLEXPART 11.2 `windfields_mod.f90:2407` (`readwind_ecmwf`):
//   sfcstress = sqrt(ewss^2 + nsss^2)

// Columns are x-fastest: x + nx * y. `PblSurfaceSource` writes the words.
const CELL_WORDS: u32 = 4u;
const STRESS_EAST: u32 = 0u;
const STRESS_NORTH: u32 = 1u;
// Sensible heat flux [W/m2], positive upward.
const HEAT_FLUX: u32 = 2u;
const SOLAR_RADIATION: u32 = 3u;

/// Magnitude of the surface stress [N/m2].
fn stress_magnitude(east: f32, north: f32) -> f32 {
    return sqrt(east * east + north * north);
}
