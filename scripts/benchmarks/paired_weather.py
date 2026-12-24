#!/usr/bin/env python3
"""Shared synthetic weather of the paired early benchmark (#199).

``generate`` writes the regional GRIB1 members that FLEXPART 11.2 reads. ``decode``
reads the same bytes back with ecCodes and derives the single column that the GPU
candidate replicates. Neither engine therefore owns a second definition of the weather.
Runs inside the locked Fortran image.
"""

import argparse
import json
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path

import eccodes
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import generate_synthetic_grib as synthetic  # noqa: E402

PARAM_OROGRAPHY = 129
PARAM_LAND_SEA_MASK = 172
UPPER_AIR = {synthetic.PARAM_U: "wind_u", synthetic.PARAM_V: "wind_v",
             synthetic.PARAM_W: "omega", synthetic.PARAM_T: "temperature",
             synthetic.PARAM_Q: "specific_humidity"}
SURFACE = {synthetic.PARAM_SP: "surface_pressure", synthetic.PARAM_LNSP: "log_surface_pressure",
           synthetic.PARAM_T2M: "temperature2m", synthetic.PARAM_TD2M: "dewpoint2m",
           synthetic.PARAM_U10M: "wind_u10m", synthetic.PARAM_V10M: "wind_v10m",
           synthetic.PARAM_SSHF: "sensible_heat_flux", synthetic.PARAM_SSR: "solar_radiation",
           synthetic.PARAM_EWSS: "eastward_stress", synthetic.PARAM_NSSS: "northward_stress",
           synthetic.PARAM_LSP: "large_scale_precipitation",
           synthetic.PARAM_CP: "convective_precipitation", synthetic.PARAM_BLH: "boundary_layer_height",
           PARAM_OROGRAPHY: "orography", PARAM_LAND_SEA_MASK: "land_sea_mask"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def member_times(workload):
    start = datetime.strptime(workload["start_timestamp"], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    first = int(start.timestamp())
    return [datetime.fromtimestamp(first + offset, timezone.utc)
            for offset in (0, workload["coverage_seconds"])]


def profile(workload, levels):
    """Upper-air and surface values of the existing synthetic generator on this wind."""
    met = workload["meteorology"]
    upper = {
        synthetic.PARAM_U: [met["wind_u_m_s"]] * levels,
        synthetic.PARAM_V: [met["wind_v_m_s"]] * levels,
        synthetic.PARAM_W: [met["native_omega_pa_s"]] * levels,
        synthetic.PARAM_T: [max(synthetic.UPPER_TEMPERATURE_BASE_K
                                + synthetic.UPPER_TEMPERATURE_LEVEL_INCREMENT_K * (levels - k),
                                synthetic.UPPER_TEMPERATURE_FLOOR_K) for k in range(1, levels + 1)],
        synthetic.PARAM_Q: [synthetic.SPECIFIC_HUMIDITY_BASE
                            + synthetic.SPECIFIC_HUMIDITY_SPAN * (k / levels)
                            for k in range(1, levels + 1)],
    }
    surface = {
        synthetic.PARAM_SP: met["surface_pressure_pa"],
        synthetic.PARAM_LNSP: float(np.log(met["surface_pressure_pa"])),
        synthetic.PARAM_T2M: synthetic.TEMPERATURE_2M_K,
        synthetic.PARAM_TD2M: synthetic.DEWPOINT_2M_K,
        synthetic.PARAM_U10M: met["wind_u10m_m_s"], synthetic.PARAM_V10M: met["wind_v10m_m_s"],
        synthetic.PARAM_SSHF: 40.0, synthetic.PARAM_SSR: synthetic.SOLAR_RADIATION_W_M2,
        synthetic.PARAM_EWSS: synthetic.EASTWARD_SURFACE_STRESS_N_M2,
        synthetic.PARAM_NSSS: synthetic.NORTHWARD_SURFACE_STRESS_N_M2,
        synthetic.PARAM_LSP: 0.0, synthetic.PARAM_CP: 0.0, synthetic.PARAM_BLH: 800.0,
        PARAM_OROGRAPHY: 0.0, PARAM_LAND_SEA_MASK: 1.0,
    }
    return upper, surface


def write_message(stream, grid, moment, param, level_type, level, value):
    message = eccodes.codes_grib_new_from_samples("GRIB1")
    south, west = grid["ylat0_deg"], grid["xlon0_deg"]
    for key, content in {
        "centre": 98, "editionNumber": 1, "table2Version": 128,
        "dataDate": int(moment.strftime("%Y%m%d")), "dataTime": int(moment.strftime("%H%M")),
        "indicatorOfParameter": param, "indicatorOfTypeOfLevel": level_type, "level": level,
        "gridType": "regular_ll", "Ni": grid["nx"], "Nj": grid["ny"],
        "iDirectionIncrementInDegrees": grid["dx_deg"], "jDirectionIncrementInDegrees": grid["dy_deg"],
        "latitudeOfFirstGridPointInDegrees": south + (grid["ny"] - 1) * grid["dy_deg"],
        "longitudeOfFirstGridPointInDegrees": west, "latitudeOfLastGridPointInDegrees": south,
        "longitudeOfLastGridPointInDegrees": west + (grid["nx"] - 1) * grid["dx_deg"],
        "jScansPositively": 0, "PVPresent": 1,
    }.items():
        eccodes.codes_set(message, key, content)
    eccodes.codes_set_double_array(
        message, "pv", np.concatenate([synthetic.HALF_LEVEL_A, synthetic.HALF_LEVEL_B]).tolist())
    eccodes.codes_set(message, "packingType", "grid_simple")
    eccodes.codes_set(message, "bitsPerValue", 16)
    eccodes.codes_set_values(message, np.full(grid["nx"] * grid["ny"], value, dtype=np.float64))
    eccodes.codes_write(message, stream)
    eccodes.codes_release(message)


def generate(workload, directory):
    levels = len(synthetic.HALF_LEVEL_A) - 1
    upper, surface = profile(workload, levels)
    available = ["DATE      TIME     FILENAME     SPECIFICATIONS", "YYYYMMDD  HHMMSS",
                 "________ ________ __________ __________"]
    for moment in member_times(workload):
        name = moment.strftime("EN%Y%m%d%H")
        with (directory / name).open("xb") as stream:
            for level in range(1, levels + 1):
                for param, column in upper.items():
                    write_message(stream, workload["grid"], moment, param,
                                  synthetic.LEVEL_HYBRID, level, column[level - 1])
            for param, value in surface.items():
                write_message(stream, workload["grid"], moment, param, synthetic.LEVEL_SURFACE, 0, value)
        available.append(f"{moment:%Y%m%d} {moment:%H%M%S}      {name}      ON DISC")
    (directory / "AVAILABLE").write_text("\n".join(available) + "\n", encoding="ascii")


def binary32(value):
    """The value that a binary32 GRIB reader stores."""
    return struct.unpack("<f", struct.pack("<f", value))[0]


def decode_member(path):
    """Return grid, time, coefficients and the uniform value of every message."""
    grids, times, pvs, values = set(), set(), set(), {}
    with path.open("rb") as stream:
        while (message := eccodes.codes_grib_new_from_file(stream)) is not None:
            get = lambda key: eccodes.codes_get(message, key)  # noqa: E731
            require((get("gridType"), get("iScansNegatively"), get("jScansPositively"),
                     get("jPointsAreConsecutive")) == ("regular_ll", 0, 0, 0), "unsupported scan order")
            grids.add((get("Ni"), get("Nj"), get("longitudeOfFirstGridPointInDegrees"),
                       get("latitudeOfLastGridPointInDegrees"), get("iDirectionIncrementInDegrees"),
                       get("jDirectionIncrementInDegrees"), get("longitudeOfLastGridPointInDegrees"),
                       get("latitudeOfFirstGridPointInDegrees")))
            times.add((get("dataDate"), get("dataTime"), get("step")))
            pvs.add(tuple(eccodes.codes_get_double_array(message, "pv")))
            field = eccodes.codes_get_values(message)
            require(field.min() == field.max(), "nonuniform field")
            param, level = get("indicatorOfParameter"), get("level")
            name = UPPER_AIR.get(param) or SURFACE[param]
            key = (name, level if param in UPPER_AIR else 0)
            require(key not in values, f"duplicate message {key}")
            values[key] = binary32(float(field[0]))
            eccodes.codes_release(message)
    require(len(grids) == len(times) == len(pvs) == 1, "inconsistent messages in one member")
    nx, ny, west, south, dx, dy, east, north = grids.pop()
    require(east == west + (nx - 1) * dx and north == south + (ny - 1) * dy, "inconsistent grid corners")
    date, time, step = times.pop()
    require(step == 0, "member is not an analysis")
    moment = datetime.strptime(f"{date}{time:04d}", "%Y%m%d%H%M").replace(tzinfo=timezone.utc)
    pv = [binary32(value) for value in pvs.pop()]
    count = len(pv) // 2
    levels = count - 1
    return {
        "grid": {"nx": nx, "ny": ny, "xlon0_deg": west, "ylat0_deg": south, "dx_deg": dx, "dy_deg": dy},
        "epoch_seconds": int(moment.timestamp()), "messages": len(values),
        "hybrid_a_interface_pa": pv[:count], "hybrid_b_interface": pv[count:],
        "upper_air": {name: [values[name, level] for level in range(1, levels + 1)]
                      for name in UPPER_AIR.values()},
        "surface": {name: values[name, 0] for name in SURFACE.values()},
    }


def decode(workload, directory):
    members = [decode_member(directory / moment.strftime("EN%Y%m%d%H")) for moment in member_times(workload)]
    return {"schema": "flexpart-gpu.paired-weather-decode.v1", "members": members}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("generate", "decode"))
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    workload = json.loads(args.manifest.read_text(encoding="utf-8"))["candidate"]
    if args.command == "generate":
        generate(workload, args.directory)
    print(json.dumps(decode(workload, args.directory), indent=1))


if __name__ == "__main__":
    main()
