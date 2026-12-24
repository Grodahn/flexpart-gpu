"""Inspect original benchmark GRIB and NetCDF bytes inside the locked image."""
import ctypes
import json
from pathlib import Path
import sys

import eccodes

sys.path.insert(0, "/repo/scripts/corpus")
import inspect_oracle_netcdf as netcdf


def weather(directory):
    result = {}
    parameters = {129, 130, 131, 132, 133, 134, 135, 165, 166, 167, 168}
    for path in sorted(directory.glob("EN*")):
        fields = {}
        with path.open("rb") as stream:
            while (handle := eccodes.codes_grib_new_from_file(stream)) is not None:
                try:
                    code = eccodes.codes_get(handle, "paramId")
                    if code in parameters:
                        fields.setdefault(str(code), []).append({
                            "level": eccodes.codes_get(handle, "level"),
                            "min": eccodes.codes_get(handle, "min"),
                            "max": eccodes.codes_get(handle, "max"),
                            "unit": eccodes.codes_get(handle, "units"),
                        })
                        if "grid" not in fields:
                            fields["grid"] = {key: eccodes.codes_get(handle, key) for key in (
                                "gridType", "Ni", "Nj", "iDirectionIncrementInDegrees",
                                "jDirectionIncrementInDegrees", "dataDate", "dataTime",
                            )}
                finally:
                    eccodes.codes_release(handle)
        if not {"131", "132", "134", "135"}.issubset(fields):
            raise ValueError(f"{path}: missing required observed weather fields")
        result[path.name] = fields
    if len(result) != 2:
        raise ValueError("unexpected meteorological member count")
    return result


def total_mass(path):
    handle, varid, time_dim, species_dim = (netcdf.INT() for _ in range(4))
    size = netcdf.SIZE()
    ref = ctypes.byref
    netcdf.call("nc_open", str(path).encode(), 0, ref(handle))
    try:
        netcdf.call("nc_inq_dimid", handle, b"time", ref(time_dim))
        netcdf.call("nc_inq_dimlen", handle, time_dim, ref(size))
        count = size.value
        netcdf.call("nc_inq_dimid", handle, b"species", ref(species_dim))
        netcdf.call("nc_inq_dimlen", handle, species_dim, ref(size))
        if size.value != 1:
            raise ValueError(f"{path}: expected one tracer species")
        result = {}
        for name, dtype, ctype in (("mass", "double", ctypes.c_double),
                                  ("time", "int", ctypes.c_int)):
            netcdf.call("nc_inq_varid", handle, name.encode(), ref(varid))
            rank = netcdf.INT()
            netcdf.call("nc_inq_varndims", handle, varid, ref(rank))
            dimensions = (netcdf.INT * rank.value)()
            netcdf.call("nc_inq_vardimid", handle, varid, dimensions)
            expected = [time_dim.value, species_dim.value] if name == "mass" else [time_dim.value]
            if list(dimensions) != expected:
                raise ValueError(f"{path}: unexpected {name} dimensions")
            native = (ctype * count)()
            netcdf.call("nc_get_var_" + dtype, handle, varid, native)
            netcdf.call("nc_inq_attlen", handle, varid, b"units", ref(size))
            unit = ctypes.create_string_buffer(size.value + 1)
            netcdf.call("nc_get_att_text", handle, varid, b"units", unit)
            result[name] = {"values": list(native), "units": unit.value.decode()}
        return result
    finally:
        netcdf.call("nc_close", handle)


def main():
    archive = Path(sys.argv[1])
    results = {}
    for run in sorted(archive.glob("original-*")):
        output = run / "output"
        initial = netcdf.inspect(output / "partoutput_20240101000000_init.nc")
        observed = total_mass(output / "totals.nc")
        results[run.name] = {"initial_dump_dimensions": initial["dimensions"],
                             "initial_dump_variables": sorted(initial["variables"]), **observed}
    print(json.dumps({"schema": "flexpart-gpu.early-baseline-original-audit.v1",
                      "weather": weather(Path(sys.argv[2])), "runs": results}, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
