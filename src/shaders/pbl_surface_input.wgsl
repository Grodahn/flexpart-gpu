// Canonical surface fields of one analysis as input cells of the PBL diagnosis (#113, P4).
//
// REFERENCE: FLEXPART 11.2 `windfields_mod.f90:2407` (`readwind_ecmwf`):
//   sfcstress = sqrt(ewss^2 + nsss^2)
// Order in the original: the reader fills cells with zero in both components (2371-2410), takes
// this magnitude, and `calcpar` derives u* from it for each analysis.
//
// Candidate difference: there is no fill here. The host refuses an analysis with such a cell
// before anything is uploaded (docs/research/zero-surface-stress-649.md, Z-1; #113 owns the
// fill, Z-2). Everything else is a copy: units and signs are canonical in both layouts.
//
// One dispatch reads four planes, so that the pass stays within eight storage buffers. Two
// dispatches (`part` 0 and 1) write one complete `SurfaceCellInput` of `pbl_diagnostics.wgsl`.

struct Params {
    nx: u32,
    ny: u32,
    part: u32,
    _pad0: u32,
};

// Part 0: surface pressure, 2 m temperature, 10 m wind to the east, 10 m wind to the north.
// Part 1: stress to the east, stress to the north, sensible heat flux, solar radiation.
// Planes are x-fastest: x + nx * y.
@group(0) @binding(0) var<storage, read> plane0: array<f32>;
@group(0) @binding(1) var<storage, read> plane1: array<f32>;
@group(0) @binding(2) var<storage, read> plane2: array<f32>;
@group(0) @binding(3) var<storage, read> plane3: array<f32>;
// Words of `SurfaceCellInput`, with cells in the order of the PBL grids: x * ny + y.
@group(0) @binding(4) var<storage, read_write> cells: array<f32>;
@group(0) @binding(5) var<uniform> params: Params;

// Word offsets in `SurfaceCellInput`; `src/gpu/pbl.rs` checks them at compile time.
const CELL_WORDS: u32 = 12u;
const PRESSURE: u32 = 0u;
const TEMPERATURE: u32 = 1u;
const WIND_EAST: u32 = 2u;
const WIND_NORTH: u32 = 3u;
const STRESS: u32 = 4u;
const HEAT_FLUX: u32 = 5u;
const SOLAR_RADIATION: u32 = 6u;
// Mixing height, u*, 1/L and padding. Zero means "not provided": no provider field exists.
const FIRST_UNPROVIDED: u32 = 7u;

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let source = gid.y * (nwg.x * 64u) + gid.x;
    if (source >= params.nx * params.ny) {
        return;
    }
    let x = source % params.nx;
    let y = source / params.nx;
    let cell = (x * params.ny + y) * CELL_WORDS;
    if (params.part == 0u) {
        cells[cell + PRESSURE] = plane0[source];
        cells[cell + TEMPERATURE] = plane1[source];
        cells[cell + WIND_EAST] = plane2[source];
        cells[cell + WIND_NORTH] = plane3[source];
        for (var word = FIRST_UNPROVIDED; word < CELL_WORDS; word++) {
            cells[cell + word] = 0.0;
        }
    } else {
        let east = plane0[source];
        let north = plane1[source];
        cells[cell + STRESS] = sqrt(east * east + north * north);
        cells[cell + HEAT_FLUX] = plane2[source];
        cells[cell + SOLAR_RADIATION] = plane3[source];
    }
}
