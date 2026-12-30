"""Independent read-only scan of raw or prepared GRIB files with the Python binding of ecCodes (#614).

One file in memory and one decoded message at a time. It shares no code with the Rust decoder. For each parameter it
counts values, non-finite and missing points and extrema. For specific humidity it lists every
negative value with the packing of its message.

Usage: raw_scan.py <output.json> <file> [...]
"""
import hashlib, json, sys
import numpy as np
import eccodes as ec


def messages(data):
    """Handles of all messages. The messages must follow each other without a gap."""
    start = 0
    while start < len(data):
        edition = data[start + 7]
        length = int.from_bytes(data[start + 4:start + 7] if edition == 1 else data[start + 8:start + 16], "big")
        message = data[start:start + length]
        if not (message.startswith(b"GRIB") and message.endswith(b"7777")):
            raise ValueError(f"no complete GRIB message at byte {start}")
        yield ec.codes_new_from_message(message)
        start += length


def scan(path):
    fields, negative, packing = {}, [], {}
    with open(path, "rb") as source:
        data = source.read()
    number = 0
    for h in messages(data):
        number += 1
        get = lambda key: ec.codes_get(h, key)
        parameter, level = get("paramId"), get("level")
        if get("gridType") == "sh":  # spectral ln(ps): no grid point values
            entry = fields.setdefault(str(parameter), {"spectral": True, "records": 0})
            entry["records"] += 1
            ec.codes_release(h)
            continue
        values = ec.codes_get_values(h)
        entry = fields.setdefault(str(parameter), {"records": 0, "values": 0, "non_finite": 0, "missing": 0,
                                                   "negative": 0, "minimum": None, "maximum": None})
        low, high = float(values.min()), float(values.max())
        entry["records"] += 1
        entry["values"] += values.size
        entry["non_finite"] += int((~np.isfinite(values)).sum())
        entry["missing"] += get("numberOfMissing") + get("bitmapPresent")
        entry["negative"] += int((values < 0).sum())
        entry["minimum"] = low if entry["minimum"] is None else min(entry["minimum"], low)
        entry["maximum"] = high if entry["maximum"] is None else max(entry["maximum"], high)
        if parameter == 133:
            key = "/".join(str(get(k)) for k in ("edition", "packingType", "bitsPerValue", "decimalScaleFactor"))
            packing[key] = packing.get(key, 0) + 1
            where = np.flatnonzero(values < 0)
            if where.size:
                ni = get("Ni")
                e, d, r = get("binaryScaleFactor"), get("decimalScaleFactor"), get("referenceValue")
                west, north = get("longitudeOfFirstGridPointInDegrees"), get("latitudeOfFirstGridPointInDegrees")
                west = west - 360 if west > 180 else west
                step = 2.0 ** e / 10.0 ** d
                order = np.sort(values)
                negative.append({
                    "message": number, "parameter": parameter, "level": level,
                    "validity": f'{get("validityDate")}{get("validityTime"):04d}',
                    "units": get("units"), "short_name": get("shortName"), "table": get("table2Version") if get("edition") == 1 else None,
                    "class": get("marsClass"), "stream": get("marsStream"), "type": get("marsType"),
                    "expver": get("experimentVersionNumber"), "step_type": get("stepType"),
                    "edition": get("edition"), "packing_type": get("packingType"), "bits_per_value": get("bitsPerValue"),
                    "binary_scale_factor": e, "decimal_scale_factor": d, "reference_value": r,
                    "quantization_step": step, "field_maximum": high,
                    "smallest_non_negative": float(order[order >= 0][0]),
                    "cells": [{"cell": int(c), "longitude": west + (int(c) % ni) * 0.25, "latitude": north - (int(c) // ni) * 0.25,
                               "value": float(values[c]), "packed_integer": round((float(values[c]) * 10.0 ** d - r) / 2.0 ** e),
                               "steps_below_zero": -float(values[c]) / step} for c in where],
                })
        ec.codes_release(h)
    return {"file": path.rsplit("/", 1)[-1], "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "messages": number,
            "fields": fields, "humidity_packing": packing, "negative_humidity": negative}


if __name__ == "__main__":
    report = {"eccodes": ec.codes_get_api_version(), "files": [scan(p) for p in sys.argv[2:]]}
    with open(sys.argv[1], "x", encoding="utf-8", newline="\n") as out:
        json.dump(report, out, indent=1)
