#!/usr/bin/env python3
"""Synthetic GRIB1 weather of the corrected PBL corpus cases (#151, profile flexpart-synthetic-grib-v2).

``generate_synthetic_grib.py`` (profile v1) stays unchanged because retained runs bind its bytes. This
script uses its message writer and corrects what made the v1 cases unusable
(``docs/research/pbl-input-equivalence-151.md``):

- The surface sensible heat flux of a case is positive upward. GRIB parameter 146 and FLEXPART
  (``getfields_mod.f90:1434-1457``) use positive downward, so the sign changes here, once.
- Surface pressure, 2 m temperature and dew point, stress and radiation come from the case.
- The temperature column has its cold end at the top, a finite boundary layer and a stable layer above it.
- There is no boundary-layer height message: the ECMWF branch of the original derives the height.
"""

import argparse
import json
import math
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
PROFILE_ID = "flexpart-synthetic-grib-v2"
PROFILE_VERSION = 2


def load_profile(path_text):
    profile = json.loads((REPO / path_text).read_text(encoding="utf-8"))
    if (profile.get("id"), profile.get("version")) != (PROFILE_ID, PROFILE_VERSION):
        raise SystemExit(f"expected profile {PROFILE_ID} v{PROFILE_VERSION}, got {profile.get('id')!r}")
    return profile


def saturation_pressure_pa(temperature_k):
    """Magnus formula over water. Only the profile design uses it; the original has its own."""
    celsius = temperature_k - 273.15
    return 610.94 * math.exp(17.625 * celsius / (celsius + 243.04))


def column(profile, case_id, surface_pressure_pa, temperature_2m_k, dewpoint_2m_k):
    """Temperature [K] and specific humidity [kg/kg] of the full levels, from the top to the ground.

    Potential temperature is linear in height in two layers, so it is exponential in the Exner function:
    d(theta) = -gradient * cp/g * theta * d(exner). The heights are nominal: they shape the column and are
    no input of either model.
    """
    rule = profile["upper_air_profile"]
    layer = rule["columns"][case_id]
    kappa, scale = rule["kappa"], rule["cp_j_per_kg_k"] / rule["gravity_m_per_s2"]
    a, b = profile["hybrid_half_level_a_pa"], profile["hybrid_half_level_b"]
    exner = lambda pressure: (pressure / 100000.0) ** kappa  # noqa: E731
    ground = exner(surface_pressure_pa)
    theta0 = temperature_2m_k / ground
    vapour = saturation_pressure_pa(dewpoint_2m_k)
    humidity0 = 0.622 * vapour / (surface_pressure_pa - 0.378 * vapour)

    lower, upper, depth = (layer[key] for key in ("gradient_below_k_per_m", "gradient_above_k_per_m", "layer_top_m"))
    top = ground - (math.log1p(lower * depth / theta0) / (lower * scale) if lower else depth / (scale * theta0))
    theta_top = theta0 + lower * depth
    temperature, humidity = [], []
    for k in range(len(a) - 1):
        pi = exner(0.5 * (a[k] + a[k + 1]) + 0.5 * (b[k] + b[k + 1]) * surface_pressure_pa)
        if pi >= top:
            theta, above = theta0 * math.exp(lower * scale * (ground - pi)), 0.0
        else:
            theta = theta_top * math.exp(upper * scale * (top - pi))
            above = (theta - theta_top) / upper
        temperature.append(round(max(theta * pi, rule["temperature_floor_k"]), 2))
        humidity.append(round(humidity0 * math.exp(-above / rule["humidity_scale_height_m"]), 8))
    return temperature, humidity


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--column", required=True, help="case that owns the temperature column")
    for name in ("u-wind", "v-wind", "w-wind", "u10", "v10", "surface-pressure", "t2m", "td2m",
                 "upward-heat-flux", "surface-stress", "solar-radiation", "lsp", "cp"):
        parser.add_argument(f"--{name}", required=True, type=float)
    parser.add_argument("--start-date", required=True)
    parser.add_argument("--hours", required=True, type=int)
    return parser.parse_args(argv)


def fields(profile, args):
    """Level fields from the top to the ground and surface fields, by GRIB1 table 128 parameter."""
    temperature, humidity = column(profile, args.column, args.surface_pressure, args.t2m, args.td2m)
    levels = len(temperature)
    upper = {131: [args.u_wind] * levels, 132: [args.v_wind] * levels, 135: [args.w_wind] * levels,
             130: temperature, 133: humidity}
    surface = {134: args.surface_pressure, 152: math.log(args.surface_pressure), 167: args.t2m, 168: args.td2m,
               165: args.u10, 166: args.v10, 146: -args.upward_heat_flux, 176: args.solar_radiation,
               180: args.surface_stress, 181: 0.0, 142: args.lsp, 143: args.cp}
    return upper, surface


def main():
    args = arguments()
    profile = load_profile(args.profile)
    grid, cadence_s = profile["grid"], profile["temporal"]["cadence_s"]
    if args.hours <= 0 or args.hours * 3600 % cadence_s:
        raise SystemExit(f"--hours must be a positive multiple of {cadence_s} s")
    if args.upward_heat_flux == 0.0 or args.surface_stress <= 0.0:
        # windfields_mod.f90:2412-2437 replaces both fields by its profile method if one is zero everywhere.
        raise SystemExit("a zero heat flux or stress field makes the original discard both fields")

    sys.path.insert(0, str(REPO / "scripts"))
    import generate_synthetic_grib as writer
    import numpy as np

    # The message writer takes the vertical coordinate from its module.
    writer.HALF_LEVEL_A = np.array(profile["hybrid_half_level_a_pa"], dtype=np.float64)
    writer.HALF_LEVEL_B = np.array(profile["hybrid_half_level_b"], dtype=np.float64)
    nx, ny, nz = grid["nx"], grid["ny"], grid["nz"]
    upper, surface = fields(profile, args)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    available = ["DATE      TIME     FILENAME     SPECIFICATIONS", "YYYYMMDD  HHMMSS",
                 "________ ________ __________ __________"]
    for hour in range(0, args.hours + 1, cadence_s // 3600):
        name = f"EN{args.start_date}{hour:02d}"
        with (args.output_dir / name).open("wb") as stream:
            for level in range(1, nz + 1):
                for parameter, values in upper.items():
                    writer.write_grib1_message(stream, parameter, writer.LEVEL_HYBRID, level, nx, ny,
                                               np.full(nx * ny, values[level - 1]), int(args.start_date), hour * 10000, nz)
            for parameter, value in surface.items():
                writer.write_grib1_message(stream, parameter, writer.LEVEL_SURFACE, int(parameter == 152), nx, ny,
                                           np.full(nx * ny, value), int(args.start_date), hour * 10000, nz)
        available.append(f"{args.start_date} {hour * 10000:06d}      {name}      ON DISC")
    (args.output_dir / "AVAILABLE").write_text("\n".join(available) + "\n", encoding="ascii")
    print(f"generated {len(available) - 3} GRIB1 files in {args.output_dir}")


if __name__ == "__main__":
    main()
