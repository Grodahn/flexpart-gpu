#!/usr/bin/env python3
"""Read native NetCDF values and metadata using the qualified image's C library.

Checks exact logical bytes independently of NetCDF/HDF5 storage metadata.
Only primitive NetCDF types used by the frozen corpus cases are supported.
"""
import ctypes as c
import hashlib
import json
from pathlib import Path
import sys
import math

lib = c.CDLL("libnetcdf.so")
lib.nc_strerror.restype = c.c_char_p
INT = c.c_int
SIZE = c.c_size_t
REF = c.byref


def call(name, *args):
    status = getattr(lib, name)(*args)
    if status:
        raise ValueError(f"{name}: {lib.nc_strerror(status).decode()}")


def primitive_bytes(ncid, dtype, length, function, *args):
    if not 1 <= dtype <= 11:
        raise ValueError(f"unsupported nonprimitive NetCDF type {dtype}")
    size = SIZE()
    call("nc_inq_type", ncid, dtype, None, REF(size))
    values = c.create_string_buffer(size.value * length)
    call(function, ncid, *args, values)
    return bytes(values)


def attributes(ncid, varid, count):
    result = {}
    for index in range(count):
        name = c.create_string_buffer(257)
        call("nc_inq_attname", ncid, varid, index, name)
        dtype, length = INT(), SIZE()
        call("nc_inq_att", ncid, varid, name, REF(dtype), REF(length))
        values = primitive_bytes(ncid, dtype.value, length.value, "nc_get_att", varid, name)
        result[name.value.decode()] = {"type": dtype.value, "length": length.value,
                                       "bytes": values.hex()}
    return result


def inspect(path):
    ncid = INT()
    call("nc_open", str(path).encode(), 0, REF(ncid))
    try:
        dimensions, variables, attrs, unlimited = INT(), INT(), INT(), INT()
        call("nc_inq", ncid, REF(dimensions), REF(variables), REF(attrs), REF(unlimited))
        result = {"dimensions": [], "variables": {}, "attributes": attributes(ncid, -1, attrs.value),
                  "unlimited": unlimited.value}
        for index in range(dimensions.value):
            name, length = c.create_string_buffer(257), SIZE()
            call("nc_inq_dim", ncid, index, name, REF(length))
            result["dimensions"].append({"name": name.value.decode(), "length": length.value})
        for index in range(variables.value):
            name, dtype, rank, count = c.create_string_buffer(257), INT(), INT(), INT()
            call("nc_inq_var", ncid, index, name, REF(dtype), REF(rank), None, REF(count))
            dims = (INT * rank.value)()
            call("nc_inq_vardimid", ncid, index, dims)
            length = math.prod(result["dimensions"][d]["length"] for d in dims)
            values = primitive_bytes(ncid, dtype.value, length, "nc_get_var", index)
            result["variables"][name.value.decode()] = {
                "type": dtype.value, "dimensions": list(dims),
                "values_sha256": hashlib.sha256(values).hexdigest(),
                "attributes": attributes(ncid, index, count.value),
            }
        return result
    finally:
        call("nc_close", ncid)


if __name__ == "__main__":
    print(json.dumps({str(path): inspect(path) for path in map(Path, sys.argv[1:])},
                     sort_keys=True))
