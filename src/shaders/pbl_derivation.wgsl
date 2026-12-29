// u*, 1/L, w* and the Richardson mixing height of each column of one analysis (#667).
//
// REFERENCE: FLEXPART 11.2 `getfields_mod.f90`, ECMWF branch. `calcpar` (879-1151) calls for each
// cell `scalev` (1703-1736), `obukhov` (1391-1457) and `richardson` (1459-1701). With hf positive
// DOWNWARD:
//   rho    = ps / (R Tv), Tv at 2 m
//   u*     = max(sqrt(stress/rho), 1e-8)
//   theta* = hf / (rho cp u*)
//   L      = theta1 u*^2 / (k g theta*), limited to +-9999 m; 9999 m if |theta*| <= 1e-10.
//            theta1 is the (dry) potential temperature of the first model level
//   up to three passes, only one if hf >= 0:
//     thetaref = potential virtual temperature at 2 m + excess
//     level    = first one with Ri > 0.25 whose theta is above that of the level below
//     Ri       = g/thetaref (theta - thetaref)(z - 2 m) / max(du^2 + dv^2 + 100 u*^2, 0.1),
//                du and dv relative to the first model level
//     h        = first of 20 equal parts of this layer with Ri > 0.25, else the level itself
//     w*       = (-h g/thetaref hf/cp)^0.333, without density; excess = -8.5 hf/cp/w*
//   h      = h limited to 100 m .. 4500 m, after w*
// A column without such a level below the last one stops the original. Here it is a status.
//
// Differences from the original:
//   - H is positive UPWARD (docs/meteorology-contract.md), so hf = -H.
//   - `obukhov` forms the pressure of the first level from two half levels again; the uploaded
//     coefficients are the same means.
//   - No orography excess (LSUBGRID=1). There is no canonical input for it.
//   - Powers and logarithms have WGSL accuracy, see `native_column.wgsl`. The registered bounds are in
//     fixtures/turbulence/convective-pbl-63-v1/device-registration-667.json.
//
// Compiled with `native_column.wgsl` and `surface_stress_cell.wgsl`.

struct Params { nx: u32, ny: u32, levels: u32, _pad0: u32 }

const VON_KARMAN: f32 = 0.4;
const MIN_FRICTION_VELOCITY_M_S: f32 = 1.0e-8;
const MAX_OBUKHOV_LENGTH_M: f32 = 9999.0;
const CRITICAL_RICHARDSON: f32 = 0.25;
const REFERENCE_HEIGHT_M: f32 = 2.0;
const PARTS: u32 = 20u;
const PASSES: u32 = 3u;
const MIN_HEIGHT_M: f32 = 100.0;
const MAX_HEIGHT_M: f32 = 4500.0;

const STATUS_COMPLETE: u32 = 2u;
const STATUS_INVALID: u32 = 3u;
const STATUS_NONFINITE: u32 = 4u;
const STATUS_NO_STABLE_LAYER: u32 = 5u;

// [height AGL, U, V, surface pressure], ground plane first. The height is not used: `richardson`
// integrates its own from 2 m.
@group(0) @binding(0) var<storage, read> native: array<vec4<f32>>;
// [T, q], ground plane [T2m, Td2m] first.
@group(0) @binding(1) var<storage, read> thermodynamics: array<vec2<f32>>;
// [A, B] of the level centres. The entry of the ground is not used.
@group(0) @binding(2) var<storage, read> coefficients: array<vec2<f32>>;
// Words of `surface_stress_cell.wgsl`, after the fill of zero stress pairs.
@group(0) @binding(3) var<storage, read> surface: array<u32>;
// One plane for each grid of `PblBuffers`, in the order x * ny + y, then the selection:
// status + 16 * (passes + 16 * (part + 256 * level)).
@group(0) @binding(4) var<storage, read_write> grids: array<u32>;
@group(0) @binding(5) var<uniform> params: Params;

fn is_finite_value(value: f32) -> bool {
    return (bitcast<u32>(value) & 0x7f800000u) != 0x7f800000u;
}

fn is_positive(value: f32) -> bool {
    return is_finite_value(value) && value > 0.0;
}

fn level_pressure(column: u32, level: u32) -> f32 {
    return coefficients[level].x + coefficients[level].y * native[column].w;
}

fn wind(column: u32, level: u32) -> vec2<f32> {
    return native[level * params.nx * params.ny + column].yz;
}

fn thermodynamic_lane(column: u32, level: u32) -> vec2<f32> {
    return thermodynamics[level * params.nx * params.ny + column];
}

fn surface_value(column: u32, word: u32) -> f32 {
    return bitcast<f32>(surface[column * CELL_WORDS + word]);
}

fn inputs_are_valid(column: u32) -> bool {
    for (var word = 0u; word < CELL_WORDS; word++) {
        if (!is_finite_value(surface_value(column, word))) { return false; }
    }
    let ground = thermodynamic_lane(column, 0u);
    var below = native[column].w;
    if (!is_positive(below) || !is_positive(ground.x) || !is_positive(ground.y)) { return false; }
    for (var level = 1u; level < params.levels; level++) {
        let lane = thermodynamic_lane(column, level);
        let velocity = wind(column, level);
        let pressure = level_pressure(column, level);
        if (!is_positive(lane.x) || !is_finite_value(lane.y) || lane.y < 0.0 || lane.y > 1.0
            || !is_finite_value(velocity.x) || !is_finite_value(velocity.y)
            || !is_positive(pressure) || pressure >= below) {
            return false;
        }
        below = pressure;
    }
    return true;
}

/// 1/L [1/m].
fn inverse_obukhov_length(column: u32, density: f32, ustar: f32, upward_flux: f32) -> f32 {
    let scale_temperature = -upward_flux / (density * CP_AIR * ustar);
    var length = MAX_OBUKHOV_LENGTH_M;
    if (abs(scale_temperature) > 1.0e-10) {
        let potential = thermodynamic_lane(column, 1u).x * potential_factor(level_pressure(column, 1u));
        length = potential * (ustar * ustar) / (VON_KARMAN * GRAVITY * scale_temperature);
    }
    return 1.0 / clamp(length, -MAX_OBUKHOV_LENGTH_M, MAX_OBUKHOV_LENGTH_M);
}

struct Pass {
    height_m: f32,
    // Zero if no level qualifies.
    level: u32,
    part: u32,
}

fn richardson_number(theta: f32, reference: f32, height: f32, shear: vec2<f32>, friction: f32) -> f32 {
    return GRAVITY / reference * (theta - reference) * (height - REFERENCE_HEIGHT_M)
        / max(shear.x * shear.x + shear.y * shear.y + friction, 0.1);
}

/// One pass of the search. `surface_tv` is the virtual temperature at 2 m.
fn critical_height(column: u32, surface_tv: f32, reference: f32, friction: f32) -> Pass {
    let first_wind = wind(column, 1u);
    var pressure_below = native[column].w;
    var tv_below = surface_tv;
    var theta_below = reference;
    var height_below = REFERENCE_HEIGHT_M;
    var wind_below = wind(column, 0u);
    // The original refuses the last level, too.
    for (var level = 1u; level + 1u < params.levels; level++) {
        let lane = thermodynamic_lane(column, level);
        let pressure = level_pressure(column, level);
        let tv = level_virtual_temperature(lane.x, lane.y);
        let theta = tv * potential_factor(pressure);
        let height = height_below
            + layer_thickness(pressure_below, pressure, layer_mean_temperature(tv, tv_below));
        let velocity = wind(column, level);
        let number = richardson_number(theta, reference, height, velocity - first_wind, friction);
        if (number > CRITICAL_RICHARDSON && theta_below < theta) {
            for (var part = 1u; part <= PARTS; part++) {
                let fraction = f32(part) / f32(PARTS);
                let part_height = height_below + fraction * (height - height_below);
                let part_theta = theta_below + fraction * (theta - theta_below);
                let part_wind = wind_below + fraction * (velocity - wind_below);
                let part_number = richardson_number(
                    part_theta, reference, part_height, part_wind - first_wind, friction);
                if (part_number > CRITICAL_RICHARDSON || part == PARTS) {
                    return Pass(part_height, level, part);
                }
            }
        }
        pressure_below = pressure;
        tv_below = tv;
        theta_below = theta;
        height_below = height;
        wind_below = velocity;
    }
    return Pass(0.0, 0u, 0u);
}

@compute @workgroup_size(64)
fn main(@builtin(global_invocation_id) gid: vec3<u32>, @builtin(num_workgroups) nwg: vec3<u32>) {
    let columns = params.nx * params.ny;
    let column = gid.y * (nwg.x * 64u) + gid.x;
    if (column >= columns) { return; }
    let cell = (column % params.nx) * params.ny + column / params.nx;
    let selection = 7u * columns + cell;
    if (!inputs_are_valid(column)) {
        grids[selection] = STATUS_INVALID;
        return;
    }
    let pressure = native[column].w;
    let ground = thermodynamic_lane(column, 0u);
    let upward_flux = surface_value(column, HEAT_FLUX);
    let stress = stress_magnitude(surface_value(column, STRESS_EAST), surface_value(column, STRESS_NORTH));

    let surface_tv = surface_virtual_temperature(ground.x, ground.y, pressure);
    let density = pressure / (R_AIR * surface_tv);
    let ustar = max(sqrt(stress / density), MIN_FRICTION_VELOCITY_M_S);
    let inverse_length = inverse_obukhov_length(column, density, ustar, upward_flux);

    let surface_theta = surface_tv * potential_factor(pressure);
    let friction = 100.0 * (ustar * ustar);
    var excess = 0.0;
    var wstar = 0.0;
    var found: Pass;
    var passes = 0u;
    while (passes < PASSES) {
        passes++;
        let reference = surface_theta + excess;
        found = critical_height(column, surface_tv, reference, friction);
        if (found.level == 0u) {
            grids[selection] = STATUS_NO_STABLE_LAYER;
            return;
        }
        if (!(upward_flux > 0.0)) { break; }
        wstar = pow(found.height_m * GRAVITY / reference * upward_flux / CP_AIR, 0.333);
        excess = 8.5 * upward_flux / CP_AIR / wstar;
    }

    let results = array<f32, 7>(
        ustar,
        wstar,
        clamp(found.height_m, MIN_HEIGHT_M, MAX_HEIGHT_M),
        inverse_length,
        upward_flux,
        max(surface_value(column, SOLAR_RADIATION), 0.0),
        stress,
    );
    // The excess of the last pass is not used, but it is finite if every pass was.
    var usable = is_finite_value(excess) && is_finite_value(found.height_m);
    for (var plane = 0u; plane < 7u; plane++) {
        usable = usable && is_finite_value(results[plane]);
    }
    if (!usable) {
        grids[selection] = STATUS_NONFINITE;
        return;
    }
    for (var plane = 0u; plane < 7u; plane++) {
        grids[plane * columns + cell] = bitcast<u32>(results[plane]);
    }
    grids[selection] = STATUS_COMPLETE + 16u * (passes + 16u * (found.part + 256u * found.level));
}
