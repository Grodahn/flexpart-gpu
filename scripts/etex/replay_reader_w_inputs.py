#!/usr/bin/env python3
"""Reproduce the #264 calc_etadot inputs and the byte-identical no-rain control."""

import argparse
import json
import os
from pathlib import Path
import subprocess

import eccodes as ec

from check_reader_envelope import ENV, SURFACE, VERTICAL_RECEIPTS
from prepare_reader_precipitation import era5, grid, keys, messages, require
from retrieve_reader_precipitation import digest

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures/etex/native-mini"
FORT_FILES = {77: "fort.21", 152: "fort.12", 130: "fort.11",
              131: "fort.10", 132: "fort.10", 133: "fort.17"}
NAMELIST = """&NAMGEN
  maxl = 65,
  maxb = 41,
  mlevel = 137,
  mlevelist = "1/to/137",
  mnauf = 639,
  metapar = 77,
  rlo0 = -8.0,
  rlo1 = 8.0,
  rla0 = 43.0,
  rla1 = 53.0,
  momega = 0,
  momegadiff = 0,
  mgauss = 0,
  msmooth = 0,
  meta = 1,
  metadiff = 0,
  mdpdeta = 1
/
"""


def verify(path, receipt):
    require(path.stat().st_size == receipt["bytes"] and digest(path) == receipt["sha256"],
            f"Original input does not match the retained CDS receipt: {path}")


def stage_day(day, hours, receipts, data_dir):
    day_receipts = [r for r in receipts["ancillary"] if r["request"]["date"] == f"1994-10-{day}"]
    sources = []
    for r in day_receipts:
        path = data_dir / r["file"]
        verify(path, r)
        sources.append(path)
    ml = json.loads((FIXTURE / ("request.json" if day == 23 else "request-next-day.json")).read_text())
    eta = next(r for r in json.loads((FIXTURE / "request-etadot.json").read_text())["files"]
               if r["date"] == f"1994-10-{day}")
    for r in (ml, eta):
        path = FIXTURE / r["file"]
        verify(path, r)
        sources.append(path)

    fields = {hour: {} for hour in hours}
    for source in sources:
        for handle in messages(source):
            parameter = ec.codes_get(handle, "paramId")
            if parameter == 135:
                # This is native full-level omega, excluded by #257.
                continue
            info = keys(handle, "dataDate dataTime validityDate validityTime stepRange level")
            hour = info["dataTime"] // 100
            require(info["dataDate"] == info["validityDate"] == 19941000 + day
                    and info["dataTime"] == info["validityTime"] == hour * 100
                    and hour in hours and info["stepRange"] == "0" and era5(handle)["marsType"] == "an",
                    f"Mismatched original analysis: {source} {info}")
            if parameter == 152:
                require(ec.codes_get(handle, "gridType") == "sh" and ec.codes_get(handle, "J") == 639,
                        "Expected original T639 spectral lnsp")
            else:
                grid(handle)
            key = parameter, info["level"]
            require(key not in fields[hour], f"Duplicate original field: {key}")
            fields[hour][key] = ec.codes_get_message(handle)
    return fields


def replay(binary, data_dir, root):
    receipts = json.loads(VERTICAL_RECEIPTS.read_text())
    expected = {(p, k) for p in (77, 130, 131, 132, 133) for k in range(1, 138)}
    expected |= {(152, 1)} | {(p, 0) for p in SURFACE}
    root.mkdir()
    for day, hours in ((23, (15, 18, 21)), (24, (0, 3, 6))):
        for hour, fields in stage_day(day, hours, receipts, data_dir).items():
            path = root / f"run-{day}-{hour:02}"
            path.mkdir()
            require(fields.keys() == expected, f"Incomplete original inputs: {expected ^ fields.keys()}")
            for name in set(FORT_FILES.values()):
                data = [message for (parameter, _), message in sorted(fields.items())
                        if FORT_FILES.get(parameter) == name]
                (path / name).write_bytes(b"".join(data))
            (path / "fort.4").write_text(NAMELIST)
            with (path / "calc.log").open("wb") as stream:
                subprocess.run([binary], cwd=path, stdout=stream, stderr=subprocess.STDOUT,
                               check=True, env=dict(os.environ, **ENV))
            fort15 = path / "fort.15"
            require("CONGRATULATIONS" in (path / "calc.log").read_text() and fort15.is_file(),
                    f"Missing calc_etadot success marker or output: {path}")
            incomplete = path / "prepared.grib"
            incomplete.write_bytes(fort15.read_bytes() + b"".join(fields[p, 0] for p in SURFACE))
            case = receipts["cases"][path.name]
            for filename, sha256 in case.items():
                require(digest(path / filename) == sha256, f"Original replay differs: {path / filename}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("calc_etadot", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--ancillary-dir", type=Path, help="directory with the original #264 CDS response bytes")
    args = parser.parse_args()
    source = args.ancillary_dir or (
        Path(os.environ["FLEXPART_DATA_ROOT"]) / "ERA5/ETEX-1994/cds-complete-reader-ancillary")
    replay(args.calc_etadot.resolve(), source.resolve(), args.output.resolve())
