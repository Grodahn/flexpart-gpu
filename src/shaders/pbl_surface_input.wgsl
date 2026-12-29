// Canonical surface fields of one analysis as input cells of the PBL diagnosis (#113, P4).
//
// REFERENCE: FLEXPART 11.2 `getfields_mod.f90:879-1151` (`calcpar`) reads these fields cell by cell
// for each analysis. The reader has formed the stress magnitude before, see
// `surface_stress_cell.wgsl`.
//
// The magnitude here belongs to the components as decoded. If an analysis has cells with zero in
// both components, `surface_stress_fill.wgsl` follows and replaces them. Everything else is a copy
// of words: units and signs are canonical in both layouts.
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
// Planes are x-fastest: x + nx * y. All values are words of binary32 numbers.
@group(0) @binding(0) var<storage, read> plane0: array<u32>;
@group(0) @binding(1) var<storage, read> plane1: array<u32>;
@group(0) @binding(2) var<storage, read> plane2: array<u32>;
@group(0) @binding(3) var<storage, read> plane3: array<u32>;
// Cells in the order of the PBL grids: x * ny + y.
@group(0) @binding(4) var<storage, read_write> cells: array<u32>;
@group(0) @binding(5) var<uniform> params: Params;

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
        for (var word = FIRST_UNPROVIDED; word < STRESS_EAST; word++) {
            cells[cell + word] = 0u;
        }
    } else {
        let east = plane0[source];
        let north = plane1[source];
        cells[cell + STRESS] =
            bitcast<u32>(stress_magnitude(bitcast<f32>(east), bitcast<f32>(north)));
        cells[cell + STRESS_EAST] = east;
        cells[cell + STRESS_NORTH] = north;
        cells[cell + HEAT_FLUX] = plane2[source];
        cells[cell + SOLAR_RADIATION] = plane3[source];
    }
}
