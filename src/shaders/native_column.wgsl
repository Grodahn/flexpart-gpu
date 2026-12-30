// Thermodynamics of one native column: vapour pressure, virtual and potential temperature, layer
// thickness. This file has no entry point. The host prepends it to the kernels that read the lanes
// [T, q] with the ground plane [T2m, Td2m] of `SharedHeightDensitySource`.
//
// REFERENCE: FLEXPART 11.2
//   e(T)     `qvsat_mod.f90:144-196` (`ew`), Goff-Gratch over water
//   Tv 2 m   T2m (1 + 0.378 e(Td2m)/ps), `getfields_mod.f90:1548` and `scalev`
//   Tv level T (1 + 0.608 q)
//   theta    Tv (100000/p)^(R/cp)
//   dz       R/g ln(p_below/p) Tm, `richardson` (1570-1578), Tm = (Tv - Tv_below)/ln(Tv/Tv_below)
//
// Differences from the original:
//   - Close to 1 the documented error of the WGSL logarithm is larger than the result needs. So
//     ln(a/b) of close values comes from its series in (a-b)/(a+b).
//   - The original uses Tm = Tv of the upper level if the difference is at most 0.2 K, to avoid 0/0.
//     The caller owns this branch (`layer_mean_temperature`).
//
// Units: Pa, K, kg/kg, m.

const R_AIR: f32 = 287.05;
const GRAVITY: f32 = 9.81;
const CP_AIR: f32 = 1004.6;
const KAPPA: f32 = 287.05 / 1004.6;
const R_OVER_G: f32 = 287.05 / 9.81;
const REFERENCE_PRESSURE_PA: f32 = 100000.0;
// Up to here the omitted terms of the series are below 1e-11.
const SERIES_LIMIT: f32 = 0.1;

fn vapour_pressure_pa(temperature_k: f32) -> f32 {
    let y = 373.16 / temperature_k;
    let a = -7.90298 * (y - 1.0) + 5.02808 * 0.43429 * log(y);
    let c = -1.3816 * (pow(10.0, (1.0 - 1.0 / y) * 11.344) - 1.0) / 1.0e7;
    let d = 8.1328 * (pow(10.0, (1.0 - y) * 3.49149) - 1.0) / 1.0e3;
    return 101324.6 * pow(10.0, a + c + d);
}

fn surface_virtual_temperature(temperature_k: f32, dew_point_k: f32, pressure_pa: f32) -> f32 {
    return temperature_k * (1.0 + 0.378 * vapour_pressure_pa(dew_point_k) / pressure_pa);
}

fn level_virtual_temperature(temperature_k: f32, humidity_kg_kg: f32) -> f32 {
    return temperature_k * (1.0 + 0.608 * humidity_kg_kg);
}

/// Factor from a temperature to its potential temperature.
fn potential_factor(pressure_pa: f32) -> f32 {
    return pow(REFERENCE_PRESSURE_PA / pressure_pa, KAPPA);
}

/// ln(a/b) divided by 2s, with s = (a-b)/(a+b).
fn logarithm_factor(s: f32) -> f32 {
    if (abs(s) <= SERIES_LIMIT) {
        let s2 = s * s;
        return 1.0 + s2 * (1.0 / 3.0 + s2 * (1.0 / 5.0 + s2 * (1.0 / 7.0 + s2 / 9.0)));
    }
    return log((1.0 + s) / (1.0 - s)) / (2.0 * s);
}

/// ln(a/b) of positive numbers.
fn logarithm_of_quotient(a: f32, b: f32) -> f32 {
    let s = (a - b) / (a + b);
    return 2.0 * s * logarithm_factor(s);
}

/// Mean virtual temperature of a layer in which it is linear in height.
fn layer_mean_temperature(upper_k: f32, lower_k: f32) -> f32 {
    if (abs(upper_k - lower_k) <= 0.2) {
        return upper_k;
    }
    return 0.5 * (upper_k + lower_k) / logarithm_factor((upper_k - lower_k) / (upper_k + lower_k));
}

/// Hydrostatic thickness of the layer between two pressures.
fn layer_thickness(lower_pa: f32, upper_pa: f32, mean_temperature_k: f32) -> f32 {
    return R_OVER_G * logarithm_of_quotient(lower_pa, upper_pa) * mean_temperature_k;
}
