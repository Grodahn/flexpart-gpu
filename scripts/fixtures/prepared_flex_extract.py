#!/usr/bin/env python3
"""Fixtures of the prepared flex_extract decoder (#540), decoded without the Rust code.

* ``synthetic`` writes a small file of the class with invented values. It tests the mapping
  and the rejections. It is no output of ``calc_etadot``.
* ``install FILE`` admits the genuine prepared analysis 1994-10-23 21 UTC of the 65 x 41 M1
  grid. Its hashes are those that the original FLEXPART 11.2 reader run recorded (#320).
* ``check`` decodes both files again and compares the committed digests. A missing file fails.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

import eccodes as ec
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures/meteorology/prepared-flex-extract-v1"
READER_REPORT = ROOT / "fixtures/etex/m1-reference-11.2-v1/reader/comparison.json"
GENUINE = "1994102321"
EVIDENCE = {
    "synthetic": "synthetic values, no calc_etadot output",
    GENUINE: "genuine calc_etadot and deacc_fluxes output of ERA5, read by the original in #320",
}
GRAVITY = 9.81  # m/s2, par_mod.f90
# Order of member.f32 (prepare_m1_scale.py): parameter and canonical name.
SURFACE = ((134, "surface_pressure"), (129, "orography"), (167, "temperature2m"),
           (168, "dewpoint2m"), (165, "wind_u10m"), (166, "wind_v10m"))
MODEL = ((130, "temperature"), (133, "specific_humidity"), (131, "wind_u"), (132, "wind_v"))
# Synthetic case. No two extents are equal, and the grid crosses the Greenwich meridian.
NX, NY, LEVELS, WEST, SOUTH, DX, DY = 5, 4, 3, -1.0, 50.0, 0.5, 0.25
HYBRID = [0.0, 2000.0, 1000.0, 0.0, 0.0, 0.25, 0.75, 1.0]


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def messages(data):
    """Offset behind each message and its handle."""
    offset = 0
    while offset < len(data):
        edition = data[offset + 7]
        length = int.from_bytes(data[offset + 4:offset + 7] if edition == 1 else data[offset + 8:offset + 16], "big")
        frame = data[offset:offset + length]
        require(frame[:4] == b"GRIB" and frame[-4:] == b"7777", f"damaged message at byte {offset}")
        offset += length
        handle = ec.codes_new_from_message(frame)
        yield offset, handle
        ec.codes_release(handle)


def digests(data, evidence):
    """Declaration and binary32 digests of one file, from the ecCodes Python bindings."""
    fields, model_end, first, table = {}, 0, None, None
    for end, handle in messages(data):
        key = ec.codes_get(handle, "paramId"), ec.codes_get(handle, "level")
        require(key not in fields, f"duplicate record: {key}")
        shape = ec.codes_get(handle, "Nj"), ec.codes_get(handle, "Ni")
        fields[key] = ec.codes_get_values(handle).reshape(shape)[::-1]
        if ec.codes_get(handle, "edition") == 2:
            model_end = end
            table = ec.codes_get_array(handle, "pv").reshape(2, -1)
        if first is None:
            first = {name: ec.codes_get(handle, name) for name in (
                "validityDate", "validityTime", "longitudeOfFirstGridPointInDegrees",
                "latitudeOfLastGridPointInDegrees", "iDirectionIncrementInDegrees", "jDirectionIncrementInDegrees")}
    levels = range(1, table.shape[1])
    west = first["longitudeOfFirstGridPointInDegrees"]
    time = datetime.strptime(f"{first['validityDate']}{first['validityTime']:04}", "%Y%m%d%H%M")
    encoded = {name: next(v for (p, _), v in fields.items() if p == parameter) for parameter, name in SURFACE}
    encoded["orography"] = encoded["orography"] / GRAVITY
    encoded |= {name: np.stack([fields[parameter, k] for k in levels]) for parameter, name in MODEL}
    motion = np.stack([np.zeros(shape)] + [fields[77, k] for k in levels])
    encoded = {name: values.astype("<f4").tobytes() for name, values in encoded.items()}
    encoded["interface_motion"] = motion.astype("<f4").tobytes()
    return {
        "evidence": evidence, "bytes": len(data), "file_sha256": sha256(data),
        "fort15_sha256": sha256(data[:model_end]), "message_count": len(fields),
        "valid_time_epoch_seconds": int(time.replace(tzinfo=timezone.utc).timestamp()),
        "grid": {"nx": shape[1], "ny": shape[0], "xlon0_deg": west - 360 if west > 180 else west,
                 "ylat0_deg": first["latitudeOfLastGridPointInDegrees"],
                 "dx_deg": first["iDirectionIncrementInDegrees"], "dy_deg": first["jDirectionIncrementInDegrees"],
                 "longitude_domain": "minus180_to180"},
        "hybrid_a_interface_pa": table[0].tolist(), "hybrid_b_interface": table[1].tolist(),
        "f32_le_sha256": {name: sha256(values) for name, values in encoded.items()},
        "member_f32_sha256": sha256(b"".join(encoded.values()))}


def synthetic_value(parameter, level, column, northward_row):
    """Asymmetric in every index. All values are exact in 16 bit packing."""
    index = column + 8 * northward_row + 32 * level
    base, scale = {77: (-1.0, 1 / 64), 129: (-64.0, 8.0), 130: (200.0, 0.25), 133: (0.0, 1 / 1024),
                   134: (90000.0, 32.0), 142: (0.0, 0.25), 143: (0.0, 0.5), 167: (270.0, 0.25),
                   168: (260.0, 0.25)}.get(parameter, (-parameter / 8, 1 / 8))
    return base + scale * index


def synthetic():
    """Rewrite one real GRIB2 and one real GRIB1 message as every record of the class."""
    model = next(messages((ROOT / "fixtures/etex/native-mini/era5-19941023-151821-ml.grib").read_bytes()))[1]
    prepared = ROOT / "fixtures/accumulation/grib2-cp-units-v2/prepared/prepared-grib1/EN23110112.grib"
    single = next(h for _, h in messages(prepared.read_bytes()) if ec.codes_get(h, "paramId") == 165)
    north, east = SOUTH + (NY - 1) * DY, WEST + (NX - 1) * DX

    def message(source, code, layer, **extra):
        handle = ec.codes_clone(source)
        first_longitude = WEST if ec.codes_get(handle, "edition") == 1 else WEST % 360
        settings = {"dataDate": 19941023, "dataTime": 2100, "Ni": NX, "Nj": NY,
                    "latitudeOfFirstGridPointInDegrees": north, "longitudeOfFirstGridPointInDegrees": first_longitude,
                    "latitudeOfLastGridPointInDegrees": SOUTH, "longitudeOfLastGridPointInDegrees": east,
                    "iDirectionIncrementInDegrees": DX, "jDirectionIncrementInDegrees": DY, "bitsPerValue": 16}
        for key, value in (settings | extra).items():
            ec.codes_set(handle, key, value)
        ec.codes_set_values(handle, [synthetic_value(code, layer, column, row)
                                     for row in reversed(range(NY)) for column in range(NX)])
        return ec.codes_get_message(handle)

    def hybrid(parameter, level, **extra):
        return message(model, parameter, level, paramId=parameter, **extra, level=level)

    ec.codes_set_array(model, "pv", HYBRID)
    output = [hybrid(parameter, level) for parameter in (131, 132, 77, 130, 133) for level in range(1, LEVELS + 1)]
    output.append(hybrid(134, 1, typeOfLevel="surface"))
    source = {"marsClass": "ea", "marsStream": "oper"}
    for parameter in (142, 143):
        output.append(message(single, parameter, 0, **source, marsType="fc", indicatorOfParameter=parameter,
                              timeRangeIndicator=4))
    for parameter in (165, 166, 167, 168, 129):
        output.append(message(single, parameter, 0, **source, indicatorOfParameter=parameter))
    return b"".join(output)


def write(name, data):
    document = digests(data, EVIDENCE[name])
    FIXTURE.mkdir(parents=True, exist_ok=True)
    (FIXTURE / f"{name}.grib").write_bytes(data)
    (FIXTURE / f"{name}.json").write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"{FIXTURE.relative_to(ROOT)}/{name}.grib: {len(data)} bytes, {document['file_sha256']}")


def genuine_receipt():
    return json.loads(READER_REPORT.read_text(encoding="utf-8"))["cases"][GENUINE]["sha256"]


def check(name):
    path = FIXTURE / f"{name}.grib"
    require(path.is_file(), f"missing fixture: {path.relative_to(ROOT)}")
    data = path.read_bytes()
    recorded = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    require(digests(data, EVIDENCE[name]) == recorded, f"digests differ from the independent decode: {name}")
    if name == GENUINE:
        receipt = genuine_receipt()
        require((recorded["file_sha256"], recorded["fort15_sha256"]) == (receipt["complete.grib"], receipt["fort.15"]),
                "the genuine fixture is not the file of the #320 reader run")
    print(f"{name}: PASS, {recorded['message_count']} messages, {recorded['evidence']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("synthetic")
    commands.add_parser("install").add_argument("file", type=Path)
    commands.add_parser("check").add_argument("name", nargs="*", default=list(EVIDENCE))
    args = parser.parse_args()
    if args.command == "synthetic":
        write("synthetic", synthetic())
    elif args.command == "install":
        data = args.file.read_bytes()
        require(sha256(data) == genuine_receipt()["complete.grib"], f"not the prepared analysis {GENUINE}: {args.file}")
        write(GENUINE, data)
    else:
        failures = []
        for name in args.name:
            try:
                check(name)
            except (OSError, ValueError) as error:
                failures.append(f"{name}: FAIL, {error}")
        print("\n".join(failures), end="\n" if failures else "")
        sys.exit(bool(failures))


if __name__ == "__main__":
    main()
