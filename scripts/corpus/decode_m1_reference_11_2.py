#!/usr/bin/env python3
"""Decode the #320 FLEXPART 11.2 trajectory executions (original-only).

Reuses the unchanged #280 trace parser, stage/branch checks and native NetCDF
particle decoder. Every decoded file is bound by SHA-256 so the host-side
publisher can verify that it consumes exactly these bytes. Needs netCDF4.
"""

import argparse
import hashlib
import json
from pathlib import Path

from netCDF4 import Dataset

import report_m1_wind_decision as wind

PRISTINE_MODES = ("pristine", "pristine-repeat")
OBSERVATION_MODES = ("observation", "trace", "update-xy")
GROUND_EXPECTED = ((0, 0, 10, 10, 10), (-0.03125, -0.03125, -18.125, 18.125, 18.125),
                   (0, -0.03125, 10, 10, 4.0625))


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
        wind.require((directory / "exit-code.txt").read_text().strip() == "0", f"{mode} did not exit 0")
        native[mode] = wind.native_particles(directory)
        for path in sorted((directory / "output").iterdir()):
            hashes[f"{mode}/output/{path.name}"] = digest(path)
        for name in ("stdout.log", "stderr.log", "gdb.log", "exit-code.txt", "staged.sha256"):
            if (directory / name).is_file():
                hashes[f"{mode}/{name}"] = digest(directory / name)
    frozen_raw, rows = wind.trace(trajectory / "trace")
    wind.check_trace(rows, wind.TIMES, wind.PARTICLES)
    ground_raw, ground = wind.trace(trajectory / "ground")
    wind.check_trace(ground, (0,), range(1, 4))
    controls = []
    for lane, expected in enumerate(GROUND_EXPECTED, 1):
        current, predictor, endpoint, _, final = (ground[0, lane, stage] for stage in wind.STAGES)
        observed = (current["applied_wind_m_s"][2], endpoint["applied_wind_m_s"][2],
                    predictor["position"]["z"], endpoint["position"]["z"], final["position"]["z"])
        wind.require(observed == expected, f"ground control {lane} did not hit its intended path")
        controls.append(list(observed))
    wind.require(all(row["sampled_wind_m_s"] == row["applied_wind_m_s"] for row in rows.values()
                     if "sampled_wind_m_s" in row), "frozen wind changed by the tracer")
    for time in wind.TIMES:
        for stage in wind.STAGES:
            sample = rows[time, 1, stage]
            wind.require(all({**rows[time, lane, stage], "ipart": 1} == sample for lane in wind.PARTICLES),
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
