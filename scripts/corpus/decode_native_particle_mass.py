#!/usr/bin/env python3
"""Transcribe the native FLEXPART 11.2 particle masses of one corpus run (#564).

Runs in the qualified image, whose C library reads the NetCDF file. The result is a
faithful copy without a verdict: ``scripts/evaluate/invariants.py`` decides which
values are usable. What the original writes (FLEXPART 11.2):

- ``netcdf_output_mod.f90:2064-2071`` declares ``m001`` per species in kg with
  ``_FillValue`` -1, and ``update_partoutput_pointers`` numbers the particles from 1.
- ``output_mod.f90:223-236`` writes -1 for a particle that is not released yet, was
  released in this step, or was terminated more than one output interval ago.
  A particle that was terminated more recently keeps its last mass. The NetCDF file does not
  mark it, so the counters that ``output_mod.f90:385`` logs per output are copied too.

Usage (inside the image): decode_native_particle_mass.py PARTOUTPUT_DIRECTORY LOG
"""
import ctypes
import hashlib
import json
from pathlib import Path
import re
import struct
import sys

SCHEMA = "flexpart-gpu.native-particle-mass.v1"
# Global attributes that decide what the mass variable means.
RUN_MODE = ("ldirect", "ind_source", "mdomainfill", "ipin")
COUNTERS = re.compile(r"(?m)^\s*Alive:\s+(\d+)\s+Total spawned:\s+(\d+)\s+Terminated:\s+(\d+)\s*$")
NC_INT, NC_FLOAT = 4, 5


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def logged_counters(text):
    """Particle counters in the order of the particle outputs."""
    return [dict(zip(("alive", "spawned", "terminated"), map(int, row))) for row in COUNTERS.findall(text)]


def by_time(values, times, particles):
    """Turn the native (particle, time) order into one list of particles per output time."""
    if len(values) != times * particles:
        raise ValueError("particle mass has an unexpected size")
    return [list(values[time::times]) for time in range(times)]


def read_masses(path):
    """Read times, particle numbers and every mass variable from one partoutput file."""
    import inspect_oracle_netcdf as netcdf

    facts = netcdf.inspect(path)
    names = [dimension["name"] for dimension in facts["dimensions"]]
    lengths = {dimension["name"]: dimension["length"] for dimension in facts["dimensions"]}

    def text(attribute):
        return bytes.fromhex(attribute["bytes"]).decode().rstrip("\0")

    def shape(name):
        return [names[index] for index in facts["variables"][name]["dimensions"]]

    def values(name, expected_type, expected_shape):
        variable = facts["variables"][name]
        if variable["type"] != expected_type or shape(name) != expected_shape:
            raise ValueError(f"{name} has an unexpected type or shape")
        index, size = ctypes.c_int(), 1
        for dimension in expected_shape:
            size *= lengths[dimension]
        netcdf.call("nc_inq_varid", handle, name.encode(), ctypes.byref(index))
        data = netcdf.primitive_bytes(handle, variable["type"], size, "nc_get_var", index)
        return struct.unpack(f"<{size}{'i' if expected_type == NC_INT else 'f'}", data[:4 * size])

    handle = ctypes.c_int()
    netcdf.call("nc_open", str(path).encode(), 0, ctypes.byref(handle))
    try:
        species = []
        for name in sorted(name for name in facts["variables"] if re.fullmatch(r"m\d{3}", name)):
            attributes = facts["variables"][name]["attributes"]
            fill = attributes.get("_FillValue")
            species.append({
                "variable": name, "unit": text(attributes["units"]) if "units" in attributes else None,
                "fill_value": struct.unpack("<f", bytes.fromhex(fill["bytes"]))[0] if fill else None,
                "values": by_time(values(name, NC_FLOAT, ["particle", "time"]),
                                  lengths["time"], lengths["particle"])})
        return {"run_mode": {name: struct.unpack("<i", bytes.fromhex(facts["attributes"][name]["bytes"]))[0]
                             for name in RUN_MODE},
                "time_unit": text(facts["variables"]["time"]["attributes"]["units"]),
                "times_s": list(values("time", NC_INT, ["time"])),
                "particle_ids": list(values("particle", NC_INT, ["particle"])), "species": species}
    finally:
        netcdf.call("nc_close", handle)


def decode(native, log):
    """Bind the transcript to the exact native file and log."""
    return {"schema": SCHEMA, "native_file": native.name, "native_sha256": digest(native),
            "log_sha256": digest(log), **read_masses(native),
            "counters": logged_counters(log.read_text(encoding="utf-8", errors="replace"))}


def main():
    directory, log = map(Path, sys.argv[1:])
    native, = directory.glob("partoutput_*.nc")
    document = decode(native, log)
    if not document["species"]:
        raise ValueError("MASS is switched on, but the original wrote no particle mass")
    print(json.dumps(document))


if __name__ == "__main__":
    main()
