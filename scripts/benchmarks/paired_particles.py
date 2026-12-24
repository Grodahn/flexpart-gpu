#!/usr/bin/env python3
"""Write the final particle state of FLEXPART 11.2 as raw binary32 columns (#199).

Runs inside the locked Fortran image. The output holds longitude, latitude, height and
mass of all particles, one column after the other. No unit is converted.
"""
import ctypes
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "corpus"))
from inspect_oracle_netcdf import call, inspect, primitive_bytes  # noqa: E402

VARIABLES = ("lon", "lat", "z", "m001")
NC_FLOAT = 5


def main():
    source, target = sys.argv[1:]
    layout = inspect(source)
    ncid = ctypes.c_int()
    call("nc_open", source.encode(), 0, ctypes.byref(ncid))
    with open(target, "xb") as stream:
        for name in VARIABLES:
            variable = layout["variables"][name]
            sizes = {layout["dimensions"][index]["name"]: layout["dimensions"][index]["length"]
                     for index in variable["dimensions"]}
            if variable["type"] != NC_FLOAT or set(sizes) != {"time", "particle"} or sizes["time"] != 1:
                raise SystemExit(f"unexpected layout of {name}: {sizes}")
            index = list(layout["variables"]).index(name)
            stream.write(primitive_bytes(ncid.value, NC_FLOAT, sizes["particle"], "nc_get_var", index))
    call("nc_close", ncid.value)


if __name__ == "__main__":
    main()
