// Moist air density and its vertical gradient on the common heights of the run (#625).
//
// FLEXPART 11.2 `verttransform_mod.f90`, eta=no, in this order:
//   1. density on model levels (`verttransform_ecmwf_heights`, 2019-2031)
//        ground   rho = ps / (r_air T2m (1 + 0.378 e(Td2m)/ps))
//        level k  rho = (A_k + B_k ps) / (r_air T (1 + 0.608 q))
//   2. linear remap to the common heights (`verttransform_ecmwf_windfields`, 538-539, 569-599);
//      ground and top are copied, above the top of a column its top value is used
//   3. difference quotient on the common heights (661-670): one-sided at the ground, centred and
//      not weighted for unequal spacing inside, copied at the top
//   `e` is Goff-Gratch over water (`qvsat_mod.f90`, function `ew`).
//
// Differences from the original:
//   - The original computes the density of all levels first. Here a column keeps only the two
//     levels around the common height. The operations and their order are the same.
//   - Powers and the logarithm have WGSL accuracy. They enter only the vapour pressure at the ground.
//   - The reader of the original sets a negative q to zero. The decoder rejects it, and so does
//     this kernel.
//
// Units: Pa, K, kg/kg, m AGL; output kg/m3 and kg/m4, positive when density increases upward.
struct Parameters { columns: u32, levels: u32, padding0: u32, padding1: u32 }

const R_AIR: f32 = 287.05;
const STATUS_RUNNING: u32 = 1u;
const STATUS_COMPLETE: u32 = 2u;
const STATUS_INVALID: u32 = 3u;
const STATUS_NONFINITE: u32 = 4u;

// [height AGL, U, V, surface pressure] of #184, with the artificial ground first.
@group(1) @binding(0) var<storage, read> native: array<vec4<f32>>;
// [T, q] with the ground plane [T2m, Td2m] first.
@group(1) @binding(1) var<storage, read> thermodynamics: array<vec2<f32>>;
// [A, B] of the levels. The entry of the ground is not used.
@group(1) @binding(2) var<storage, read> coefficients: array<vec2<f32>>;
@group(1) @binding(3) var<storage, read> shared_heights: array<f32>;
@group(1) @binding(4) var<storage, read> target_status: array<u32>;
@group(1) @binding(5) var<storage, read_write> density: array<f32>;
@group(1) @binding(6) var<storage, read_write> gradient: array<f32>;
@group(1) @binding(7) var<storage, read_write> status: array<u32>;
@group(2) @binding(0) var<uniform> params: Parameters;

fn finite(value: f32) -> bool { return abs(value) <= 3.402823466e38; }
fn positive(value: f32) -> bool { return finite(value) && value > 0.0; }

fn vapour_pressure_pa(temperature_k: f32) -> f32 {
    let y = 373.16 / temperature_k;
    let a = -7.90298 * (y - 1.0) + 5.02808 * 0.43429 * log(y);
    let c = -1.3816 * (pow(10.0, (1.0 - 1.0 / y) * 11.344) - 1.0) / 1.0e7;
    let d = 8.1328 * (pow(10.0, (1.0 - y) * 3.49149) - 1.0) / 1.0e3;
    return 101324.6 * pow(10.0, a + c + d);
}

fn ground_density(column: u32) -> f32 {
    let pressure = native[column].w;
    let lane = thermodynamics[column];
    let virtual_temperature = lane.x * (1.0 + 0.378 * vapour_pressure_pa(lane.y) / pressure);
    return pressure / (R_AIR * virtual_temperature);
}

fn model_density(column: u32, level: u32) -> f32 {
    let lane = thermodynamics[level * params.columns + column];
    let pressure = coefficients[level].x + coefficients[level].y * native[column].w;
    let virtual_temperature = lane.x * (1.0 + 0.608 * lane.y);
    return pressure / (R_AIR * virtual_temperature);
}

fn inputs_are_valid(column: u32) -> bool {
    if (!positive(native[column].w) || !positive(thermodynamics[column].x)
        || !positive(thermodynamics[column].y)) { return false; }
    var previous = -1.0;
    var previous_target = -1.0;
    for (var level = 0u; level < params.levels; level++) {
        let index = level * params.columns + column;
        let height = native[index].x;
        let target_height = shared_heights[level];
        if (!finite(height) || height <= previous || !finite(target_height) || target_height <= previous_target) {
            return false;
        }
        if (level == 0u) {
            if (height != 0.0 || target_height != 0.0) { return false; }
        } else {
            let lane = thermodynamics[index];
            if (!positive(lane.x) || !(lane.y >= 0.0 && lane.y <= 1.0)) { return false; }
        }
        previous = height;
        previous_target = target_height;
    }
    return true;
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) id: vec3<u32>) {
    let column = id.x;
    if (column >= params.columns) { return; }
    status[column] = STATUS_RUNNING;
    if (target_status[0] != STATUS_COMPLETE || !inputs_are_valid(column)) {
        status[column] = STATUS_INVALID;
        return;
    }
    let columns = params.columns;
    let top = params.levels - 1u;
    let top_height = native[top * columns + column].x;
    let top_density = model_density(column, top);
    var upper = 1u;
    var lower_density = ground_density(column);
    var upper_density = model_density(column, 1u);
    for (var level = 0u; level <= top; level++) {
        let z = shared_heights[level];
        var value = top_density;
        if (level == 0u) {
            value = lower_density;
        } else if (level != top && z <= top_height) {
            while (upper < top && native[upper * columns + column].x < z) {
                upper++;
                lower_density = upper_density;
                upper_density = model_density(column, upper);
            }
            let dz1 = z - native[(upper - 1u) * columns + column].x;
            let dz2 = native[upper * columns + column].x - z;
            value = (lower_density * dz2 + upper_density * dz1) / (dz1 + dz2);
        }
        if (!positive(value)) { status[column] = STATUS_NONFINITE; return; }
        density[level * columns + column] = value;
    }
    var slope = 0.0;
    for (var level = 0u; level <= top; level++) {
        if (level != top) {
            let below = max(level, 1u) - 1u;
            let above = level + 1u;
            slope = (density[above * columns + column] - density[below * columns + column])
                / (shared_heights[above] - shared_heights[below]);
        }
        if (!finite(slope)) { status[column] = STATUS_NONFINITE; return; }
        gradient[level * columns + column] = slope;
    }
    status[column] = STATUS_COMPLETE;
}
