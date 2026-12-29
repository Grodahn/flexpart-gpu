// Fill of the cells without a surface stress in one analysis (#113 Z-2, contract
// `zero-surface-stress-649-v1` in docs/research/zero-surface-stress-649.md).
//
// REFERENCE: FLEXPART 11.2 `windfields_mod.f90:2371-2410` (`readwind_ecmwf`):
//   for each column from west to east, for each row from south to north:
//     if both components are zero: replace each one by the mean of its 8 neighbours,
//     5 at an edge and 3 at a corner of the grid
//     sfcstress = sqrt(ewss^2 + nsss^2)
//
// The original works in place. A later cell uses the values that the scan has written before, so
// the direction of the scan is part of the result. Zero neighbours count in the mean. A cell whose
// mean is zero stays zero and is not visited again.
//
// One invocation does the complete scan. The cells of equal 2x + y do not depend on each other, but
// a dispatch for each such group would cost about 2 nx + ny dispatches for the few cells of a rare
// analysis. The host divides a large grid into bands of columns, which run one after the other.
//
// Candidate differences: the predicate tests bits, because WGSL may flush a subnormal number to
// zero. Sum, quotient and root have the accuracy of WGSL; the bounds are registered in
// fixtures/turbulence/zero-surface-stress-649-v1/device-registration.json.
//
// Only the working copy in the input cells changes. The canonical components keep their words.

struct Params {
    nx: u32,
    ny: u32,
    first_column: u32,
    // First column after the band.
    end_column: u32,
};

// Cells of `surface_stress_cell.wgsl`, x * ny + y, after both parts of `pbl_surface_input.wgsl`.
@group(0) @binding(0) var<storage, read_write> cells: array<u32>;
@group(0) @binding(1) var<uniform> params: Params;

const SIGN_CLEARED: u32 = 0x7fffffffu;

// Neighbours in the order in which the original adds them. With this order an exact cancellation in
// the original is exact here. The row is 3 * (0 west, 1 inside, 2 east) + (0 south, 1 inside,
// 2 north). Edges use 5 and corners 3 entries.
var<private> neighbours: array<array<vec2<i32>, 8>, 9> = array<array<vec2<i32>, 8>, 9>(
    array<vec2<i32>, 8>(vec2(1, 1), vec2(1, 0), vec2(0, 1), vec2(0, 0), vec2(0, 0), vec2(0, 0), vec2(0, 0), vec2(0, 0)),
    array<vec2<i32>, 8>(vec2(1, 1), vec2(1, 0), vec2(0, 1), vec2(0, -1), vec2(1, -1), vec2(0, 0), vec2(0, 0), vec2(0, 0)),
    array<vec2<i32>, 8>(vec2(1, -1), vec2(1, 0), vec2(0, -1), vec2(0, 0), vec2(0, 0), vec2(0, 0), vec2(0, 0), vec2(0, 0)),
    array<vec2<i32>, 8>(vec2(1, 1), vec2(1, 0), vec2(-1, 0), vec2(0, 1), vec2(-1, 1), vec2(0, 0), vec2(0, 0), vec2(0, 0)),
    array<vec2<i32>, 8>(vec2(-1, -1), vec2(1, 1), vec2(1, 0), vec2(-1, 0), vec2(0, 1), vec2(0, -1), vec2(-1, 1), vec2(1, -1)),
    array<vec2<i32>, 8>(vec2(1, -1), vec2(1, 0), vec2(-1, 0), vec2(0, -1), vec2(-1, -1), vec2(0, 0), vec2(0, 0), vec2(0, 0)),
    array<vec2<i32>, 8>(vec2(-1, 1), vec2(-1, 0), vec2(0, 1), vec2(0, 0), vec2(0, 0), vec2(0, 0), vec2(0, 0), vec2(0, 0)),
    array<vec2<i32>, 8>(vec2(-1, 1), vec2(-1, 0), vec2(0, 1), vec2(0, -1), vec2(-1, -1), vec2(0, 0), vec2(0, 0), vec2(0, 0)),
    array<vec2<i32>, 8>(vec2(-1, -1), vec2(-1, 0), vec2(0, -1), vec2(0, 0), vec2(0, 0), vec2(0, 0), vec2(0, 0), vec2(0, 0)),
);

fn first_word(position: vec2<i32>) -> u32 {
    return (u32(position.x) * params.ny + u32(position.y)) * CELL_WORDS;
}

/// 0 at the first, 2 at the last and 1 at every other index. The host requires two cells.
fn border_class(index: u32, count: u32) -> u32 {
    return select(select(1u, 2u, index == count - 1u), 0u, index == 0u);
}

/// Mean of both stress components over the neighbours of a cell [N/m2].
fn neighbour_mean(x: u32, y: u32) -> vec2<f32> {
    let column_class = border_class(x, params.nx);
    let row_class = border_class(y, params.ny);
    let inside = u32(column_class == 1u) + u32(row_class == 1u);
    let count = array<u32, 3>(3u, 5u, 8u)[inside];
    var total = vec2<f32>(0.0);
    for (var index = 0u; index < count; index++) {
        let offset = neighbours[3u * column_class + row_class][index];
        let source = first_word(vec2<i32>(i32(x), i32(y)) + offset);
        total += vec2<f32>(bitcast<f32>(cells[source + STRESS_EAST]),
                           bitcast<f32>(cells[source + STRESS_NORTH]));
    }
    return total / f32(count);
}

@compute @workgroup_size(1)
fn main() {
    for (var x = params.first_column; x < params.end_column; x++) {
        for (var y = 0u; y < params.ny; y++) {
            let cell = (x * params.ny + y) * CELL_WORDS;
            let pair = cells[cell + STRESS_EAST] | cells[cell + STRESS_NORTH];
            if ((pair & SIGN_CLEARED) != 0u) {
                continue;
            }
            let mean = neighbour_mean(x, y);
            cells[cell + STRESS_EAST] = bitcast<u32>(mean.x);
            cells[cell + STRESS_NORTH] = bitcast<u32>(mean.y);
            cells[cell + STRESS] = bitcast<u32>(stress_magnitude(mean.x, mean.y));
        }
    }
}
