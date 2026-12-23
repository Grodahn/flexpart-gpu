#!/usr/bin/env python3
"""Decode the #320 FLEXPART 11.2 trajectory executions (original-only).

Parses the #280 stage trace, checks its branches and decodes the native NetCDF
particles. Every decoded file is bound by SHA-256 so the host-side comparison
can verify that it consumes exactly these bytes. Needs netCDF4.
"""

import argparse
import hashlib
import json
from pathlib import Path

TIMES = (0, 900, 1800, 2700)
PARTICLES = range(1, 17)
STAGES = ("current_pbl", "predictor_raw_pbl", "endpoint", "corrector_raw", "final")
NATIVE_PARTICLES = "partoutput_19941023233000_init.nc"
PRISTINE_MODES = ("pristine", "pristine-repeat")
OBSERVATION_MODES = ("observation", "trace", "update-xy")
GROUND_EXPECTED = ((0, 0, 10, 10, 10), (-0.03125, -0.03125, -18.125, 18.125, 18.125),
                   (0, -0.03125, 10, 10, 4.0625))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def trace(directory):
    raw = b"".join(line[len(b"M1_TRACE "):] + b"\n"
                   for line in (directory / "gdb.log").read_bytes().splitlines()
                   if line.startswith(b"M1_TRACE "))
    rows = {}
    for line in raw.splitlines():
        row = json.loads(line)
        key = row["itime"], row["ipart"], row["stage"]
        require(key not in rows, f"duplicate row: {key}")
        rows[key] = row
    return raw, rows


def check_trace(rows, times, particles):
    require(set(rows) == {(t, p, s) for t in times for p in particles for s in STAGES},
            "trace stage, time or particle coverage is incomplete")
    for t in times:
        members = [-9000, 1800] if t < 1800 else [1800, 12600]
        for p in particles:
            current, predictor, endpoint, corrector, final = (rows[t, p, s] for s in STAGES)
            height = current["pbl"]["h"]
            require(current["position"]["z"] <= height
                    and height == max(map(max, current["hmix_corners_m"])), "invalid PBL branch")
            require(current["grid"] == endpoint["grid"] == 0
                    and current["member_times_s"] == endpoint["member_times_s"] == members
                    and endpoint["sample_time_s"] == t + 900, "invalid grid/time bracket")
            raw_z = predictor["position"]["z"]
            corrected_z = corrector["position"]["z"]
            require(endpoint["position"]["z"] == (min(height, -raw_z) if raw_z < 0 else raw_z)
                    and final["position"]["z"] == (min(height, -corrected_z)
                                                    if corrected_z < 0 else corrected_z)
                    and final["nstop"] is False, "invalid lower boundary or stop state")


def native_particles(directory):
    from netCDF4 import Dataset

    with Dataset(directory / "output" / NATIVE_PARTICLES) as ds:
        require(ds["time"].units == "seconds since 1994-10-23 23:30"
                and ds["time"][:].tolist() == [1800, 3600]
                and ds["particle"][:].tolist() == list(PARTICLES), "native particle/time identity")
        result = {}
        for name, units in (("lon", "degrees_east"), ("lat", "degrees_north"),
                            ("z", "meters"), ("m001", "kg")):
            var = ds[name]
            values = var[:]
            require(var.units == units and var.dimensions == ("particle", "time")
                    and not values.mask.any(), f"invalid native {name} field")
            result[name] = values.tolist()
        return result


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def plain(value):
    """JSON-compatible copy of decoded NetCDF values; masked cells become null."""
    if hasattr(value, "filled") and getattr(value, "mask", False) is not False:
        value = value.astype(object).filled(None)
    if hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, list):
        return [plain(item) for item in value]
    if isinstance(value, bytes):
        return value.decode("ascii").rstrip("\x00 ")
    return value


def totals(path):
    """Every variable of the native totals.nc as plain JSON values."""
    from netCDF4 import Dataset

    with Dataset(path) as ds:
        variables = {}
        for name, var in ds.variables.items():
            variables[name] = {
                "dimensions": list(var.dimensions),
                "units": getattr(var, "units", None),
                "values": plain(var[:]),
            }
        return {"dimensions": {name: len(dim) for name, dim in ds.dimensions.items()},
                "variables": variables}


def decode(trajectory):
    hashes = {}
    native = {}
    for mode in PRISTINE_MODES + OBSERVATION_MODES + ("ground",):
        directory = trajectory / mode
        require((directory / "exit-code.txt").read_text().strip() == "0", f"{mode} did not exit 0")
        native[mode] = native_particles(directory)
        for path in sorted((directory / "output").iterdir()):
            hashes[f"{mode}/output/{path.name}"] = digest(path)
        for name in ("stdout.log", "stderr.log", "gdb.log", "exit-code.txt", "staged.sha256"):
            if (directory / name).is_file():
                hashes[f"{mode}/{name}"] = digest(directory / name)
    frozen_raw, rows = trace(trajectory / "trace")
    check_trace(rows, TIMES, PARTICLES)
    ground_raw, ground = trace(trajectory / "ground")
    check_trace(ground, (0,), range(1, 4))
    controls = []
    for lane, expected in enumerate(GROUND_EXPECTED, 1):
        current, predictor, endpoint, _, final = (ground[0, lane, stage] for stage in STAGES)
        observed = (current["applied_wind_m_s"][2], endpoint["applied_wind_m_s"][2],
                    predictor["position"]["z"], endpoint["position"]["z"], final["position"]["z"])
        require(observed == expected, f"ground control {lane} did not hit its intended path")
        controls.append(list(observed))
    require(all(row["sampled_wind_m_s"] == row["applied_wind_m_s"] for row in rows.values()
            if "sampled_wind_m_s" in row), "frozen wind changed by the tracer")
    for time in TIMES:
        for stage in STAGES:
            sample = rows[time, 1, stage]
            require(all({**rows[time, lane, stage], "ipart": 1} == sample for lane in PARTICLES),
                         "point-release lanes differ")
    reference = native["pristine"]
    identity = {mode: native[mode] == reference for mode in PRISTINE_MODES + OBSERVATION_MODES}
    return {
        "schema": "flexpart-gpu.m1-reference-11.2-decode.v1",
        "native_particles": reference,
        "native_identity_with_pristine": identity,
        "ground_native_differs": native["ground"] != reference,
        "ground_controls": controls,
        "frozen_trace": frozen_raw.decode("utf-8"),
        "ground_trace": ground_raw.decode("utf-8"),
        "totals": totals(trajectory / "pristine/output/totals.nc"),
        "sha256": hashes,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trajectory", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = decode(args.trajectory)
    with args.output.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, indent=2, allow_nan=False)
        stream.write("\n")
