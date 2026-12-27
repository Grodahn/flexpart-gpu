#!/usr/bin/env python3
"""Prepare the M1-SCALE analyses for FLEXPART 11.2 and for the candidate (#466).

Runs inside the locked flex_extract image. The pinned original routines write every prepared
byte: ``calc_etadot`` the interface motion and pressure (``fort.15``), ``deacc_fluxes`` the
rain member. This tool only stages their inputs, checks their results and assembles:

* ``members/<analysis>/complete.grib`` - the envelope that the original reader consumes;
* ``members/<analysis>/member.f32`` - the same decoded fields as nearest binary32, from south
  to north and from top to bottom, for ``m1-scale-run``.

The accepted M1 tools of ``scripts/etex`` own the field checks. Their grid is a module
constant of the 65x41 M1 domain, so this tool replaces it in its own process only.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import eccodes as ec
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
for folder in ("scripts/etex", "scripts/precipitation", "scripts/scale"):
    sys.path.insert(0, str(ROOT / folder))
import check_reader_envelope as envelope  # noqa: E402
from era5_dataset import CALC_ETADOT_SHA256, FLUX_PREPARATION  # noqa: E402
import prepare_reader_precipitation as rain_tools  # noqa: E402
from flex_extract_member_trace import FLEX_EXTRACT_PIN, extract_pinned_source  # noqa: E402
from replay_reader_w_inputs import FORT_FILES  # noqa: E402
from retrieve_m1_scale import DOMAINS, requests, verify  # noqa: E402
from retrieve_reader_precipitation import digest  # noqa: E402

LEVELS = 137
HOUR = timedelta(hours=1)
SPACING = 0.25
# Order of the binary32 bundle. Every field is x-fastest and northward.
SURFACE_ORDER = (("surface_pressure", 134, 1), ("orography", 129, 0), ("temperature2m", 167, 0),
                 ("dewpoint2m", 168, 0), ("wind_u10m", 165, 0), ("wind_v10m", 166, 0))
# Hourly amounts of the raw files, with their units. The prepared headers keep these units.
RAIN_UNITS = {142: "m", 143: "m"}
FLUX_UNITS = {146: "J m**-2", 180: "N m**-2 s", 181: "N m**-2 s", 176: "J m**-2"}
MODEL_ORDER = (("temperature", 130), ("specific_humidity", 133), ("wind_u", 131), ("wind_v", 132))
require = rain_tools.require


class Domain:
    """Grid of one stage or declared dataset (#578), and the grid checks of the M1 tools for it."""

    def __init__(self, name, spec=None):
        self.name = name
        self.spec = spec or DOMAINS[name]
        self.north, self.west, self.south, self.east = map(float, self.spec["area"].split("/"))
        self.nx = round((self.east - self.west) / SPACING) + 1
        self.ny = round((self.north - self.south) / SPACING) + 1
        for module in (rain_tools, envelope):
            module.grid, module.values = self.grid, self.values
        envelope.NX, envelope.NY, envelope.MATRIX = self.nx, self.ny, (self.ny, self.nx)

    def grid(self, handle):
        metadata = rain_tools.keys(
            handle, "gridType Ni Nj scanningMode latitudeOfFirstGridPointInDegrees "
            "longitudeOfFirstGridPointInDegrees latitudeOfLastGridPointInDegrees "
            "longitudeOfLastGridPointInDegrees iDirectionIncrementInDegrees "
            "jDirectionIncrementInDegrees bitmapPresent numberOfMissing")
        for name in ("longitudeOfFirstGridPointInDegrees", "longitudeOfLastGridPointInDegrees"):
            metadata[name] %= 360
        expected = ["regular_ll", self.nx, self.ny, 0, self.north, self.west % 360, self.south, self.east % 360,
                    SPACING, SPACING, 0, 0]
        require(list(metadata.values()) == expected, f"Wrong {self.name} grid or missing data: {metadata}")
        return metadata

    def values(self, handle):
        result = ec.codes_get_values(handle)
        require(result.shape == (self.nx * self.ny,) and np.isfinite(result).all(), "Invalid data values")
        return result

    def namelist(self):
        return f"""&NAMGEN
  maxl = {self.nx},
  maxb = {self.ny},
  mlevel = 137,
  mlevelist = "1/to/137",
  mnauf = 639,
  metapar = 77,
  rlo0 = {self.west},
  rlo1 = {self.east},
  rla0 = {self.south},
  rla1 = {self.north},
  momega = 0,
  momegadiff = 0,
  mgauss = 0,
  msmooth = 0,
  meta = 1,
  metadiff = 0,
  mdpdeta = 1
/
"""

    def analyses(self):
        return [datetime.fromisoformat(f"{date}T{hour}:00")
                for date, hours in self.spec["analyses"].items() for hour in hours.split("/")]


def analysis_fields(domain, raw, date):
    """Original messages of one day, keyed by analysis and then by parameter and level."""
    fields = {}
    for kind in ("surface", "spectral-lnsp", "ml"):
        for handle in rain_tools.messages(raw / f"era5-{date}-{kind}.grib"):
            parameter = ec.codes_get(handle, "paramId")
            info = rain_tools.keys(handle, "dataDate dataTime validityDate validityTime stepRange level")
            time = datetime.strptime(f"{info['dataDate']}{info['dataTime']:04}", "%Y%m%d%H%M")
            require((info["dataDate"], info["dataTime"]) == (info["validityDate"], info["validityTime"])
                    and info["stepRange"] == "0" and rain_tools.era5(handle)["marsType"] == "an",
                    f"Mismatched analysis: {info}")
            if parameter == 152:
                require(ec.codes_get(handle, "gridType") == "sh" and ec.codes_get(handle, "J") == 639,
                        "Expected original T639 spectral lnsp")
            else:
                domain.grid(handle)
            key = parameter, info["level"]
            require(key not in fields.setdefault(time, {}), f"Duplicate field: {key}")
            fields[time][key] = ec.codes_get_message(handle)
    return fields


def run_calc_etadot(domain, binary, work, fields):
    expected = {(p, k) for p in (77, 130, 131, 132, 133) for k in range(1, LEVELS + 1)}
    expected |= {(152, 1)} | {(p, 0) for p in envelope.SURFACE}
    require(fields.keys() == expected, f"Incomplete inputs: {expected ^ fields.keys()}")
    for name in set(FORT_FILES.values()):
        (work / name).write_bytes(b"".join(
            message for (parameter, _), message in sorted(fields.items()) if FORT_FILES.get(parameter) == name))
    (work / "surface.grib").write_bytes(b"".join(fields[p, 0] for p in envelope.SURFACE))
    (work / "fort.4").write_text(domain.namelist())
    with (work / "calc.log").open("wb") as stream:
        subprocess.run([binary], cwd=work, stdout=stream, stderr=subprocess.STDOUT, check=True,
                       env=dict(os.environ, **envelope.ENV))
    require("CONGRATULATIONS" in (work / "calc.log").read_text() and (work / "fort.15").is_file(),
            f"Missing calc_etadot success marker or output: {work}")


def hourly_amounts(domain, raw, forecasts, kind="rain", units=RAIN_UNITS):
    """Decoded hourly accumulations by interval end and parameter."""
    observations = {}
    for date, hour, steps in forecasts:
        base = datetime.fromisoformat(f"{date}T{hour}:00")
        found = set()
        for handle in rain_tools.messages(raw / f"era5-{date}-{hour}-{kind}.grib"):
            domain.grid(handle)
            time, step = rain_tools.time_keys(handle), ec.codes_get(handle, "endStep")
            parameter, end = ec.codes_get(handle, "paramId"), base + step * HOUR
            require(rain_tools.era5(handle)["marsType"] == "fc" and time["stepType"] == "accum"
                    and time["startStep"] == step - 1 and ec.codes_get(handle, "units") == units.get(parameter)
                    and (time["dataDate"], time["dataTime"]) == rain_tools.validity(base)
                    and (time["validityDate"], time["validityTime"]) == rain_tools.validity(end)
                    and (end, parameter) not in observations, f"Wrong hourly accumulation: {time}")
            observations[end, parameter] = domain.values(handle)
            found.add((step, parameter))
        require(found == {(s, p) for s in steps for p in units}, f"Incomplete {kind}: {date} {hour}")
    return observations


def load_deacc_fluxes(checkout, source):
    """The pinned original classes, and the hashes of their source files."""
    hashes = extract_pinned_source(str(checkout), str(source))
    sys.path.insert(0, str(source / "Source/Python"))
    from Classes.EcFlexpart import EcFlexpart
    from Classes.UioFiles import UioFiles
    return hashes, (EcFlexpart, UioFiles)


def split_member(member):
    """Cut a member of ``deacc_fluxes`` into rain and surface fluxes. Together they are the member.

    The accepted rain checks know only the rain, and the file must stay the original bytes.
    """
    parts = {name: member.with_name(f"{member.name}.{name}") for name in ("rain", "fluxes")}
    messages = [(ec.codes_get(handle, "paramId"), ec.codes_get_message(handle))
                for handle in rain_tools.messages(member)]
    for name, units in (("rain", RAIN_UNITS), ("fluxes", FLUX_UNITS)):
        parts[name].write_bytes(b"".join(message for parameter, message in messages if parameter in units))
    require(parts["rain"].read_bytes() + parts["fluxes"].read_bytes() == member.read_bytes(),
            f"Rain does not precede the surface fluxes: {member}")
    return parts


def compare_fluxes(domain, path, analysis, observations):
    """Check prepared surface fluxes against the equation of ``dapoly``. Nothing is corrected here.

    Only a value from all four hours around the analysis passes. The original also writes edge
    values, which are plain hourly means, but none of an analysis.
    """
    report = {}
    for handle in rain_tools.messages(path):
        domain.grid(handle)
        time, parameter = rain_tools.time_keys(handle), ec.codes_get(handle, "paramId")
        info = rain_tools.keys(handle, "edition table2Version indicatorOfParameter units typeOfLevel level")
        require(parameter in FLUX_UNITS and parameter not in report and list(info.values()) == [
            1, 128, parameter, FLUX_UNITS[parameter], "surface", 0]
                and rain_tools.era5(handle)["marsType"] == "fc" and time["stepType"] == "accum"
                and time["stepRange"] == "0"
                and (time["dataDate"], time["dataTime"]) == rain_tools.validity(analysis)
                and (time["validityDate"], time["validityTime"]) == rain_tools.validity(analysis),
                f"Wrong prepared surface flux at {analysis}: {parameter} {info} {time}")
        a, b, c, d = (observations[analysis + offset * HOUR, parameter] / 3600. for offset in (-1, 0, 1, 2))
        expected = (7. * (b + c) - (a + d)) / 12.
        actual = domain.values(handle)
        error, packing_error = np.abs(actual - expected), ec.codes_get_double(handle, "packingError")
        limit = packing_error + 16 * np.finfo(np.float64).eps * (abs(a) + abs(b) + abs(c) + abs(d))
        require(np.all(error <= limit), f"Surface flux differs from dapoly: {analysis} {parameter} "
                f"(max {error.max()}, packing error {packing_error})")
        report[parameter] = {
            "units_of_values": "W m**-2" if parameter in (146, 176) else "N m**-2", "header": info | time,
            "count": actual.size, "min": float(actual.min()), "max": float(actual.max()),
            "max_abs_error": float(error.max()), "packing_error": packing_error}
    require(report.keys() == FLUX_UNITS.keys(), f"Missing prepared surface flux at {analysis}: {sorted(report)}")
    return report


def run_deacc_fluxes(domain, raw, classes, out, analyses, forecasts, flux_raw=None):
    """Members of the pinned RRINT=0 path, checked against its equations.

    With the folder ``flux_raw`` the original also reads the surface fluxes. Then each member
    lies next to its two parts from ``split_member``.
    """
    EcFlexpart, UioFiles = classes
    observations = hourly_amounts(domain, raw, forecasts)
    if flux_raw:
        observations |= hourly_amounts(domain, flux_raw, forecasts, "pbl-fluxes", FLUX_UNITS)
    ends = sorted({end for end, _ in observations})
    require({a + k * HOUR for a in analyses for k in (-1, 0, 1, 2)} <= set(ends)
            and all(b - a == HOUR for a, b in zip(ends, ends[1:])), "Rain must be continuous around every analysis")
    files = UioFiles(str(raw), "era5-*-rain.grib")
    files.files = [str(folder / f"era5-{date}-{hour}-{kind}.grib")
                   for folder, kind in ((raw, "rain"), (flux_raw, "pbl-fluxes")) if folder
                   for date, hour, _ in forecasts]
    control = SimpleNamespace(rrint=0, purefc=0, marsclass="EA", dtime="1", basetime=None, maxstep=12,
                              start_date=analyses[0].strftime("%Y%m%d"), end_date=analyses[-1].strftime("%Y%m%d"),
                              inputdir=str(out))
    producer = EcFlexpart.__new__(EcFlexpart)
    group = FLUX_PREPARATION["og_acc_sl"] if flux_raw else "LSP/CP"
    producer.params = {"OG_acc_SL": [group, "SFC", "1", "0.25/0.25"]}
    producer.number = "OFF"
    producer.deacc_fluxes(files, control)
    report = {}
    for analysis in analyses:
        member = out / f"flux{rain_tools.stamp(analysis)}"
        parts = split_member(member) if flux_raw else {"rain": member}
        checks = {"rain": rain_tools.compare_members(parts["rain"], analysis, observations)}
        if flux_raw:
            checks["fluxes"] = compare_fluxes(domain, parts["fluxes"], analysis, observations)
        report[rain_tools.stamp(analysis)] = checks
    return report


def write_bundle(domain, fields, path):
    """Nearest binary32 of every decoded field, south to north and top to bottom."""
    def northward(values):
        return values.reshape(domain.ny, domain.nx)[::-1].astype("<f4").tobytes()

    with path.open("wb") as stream:
        for name, parameter, level in SURFACE_ORDER:
            values = fields[parameter, level]
            stream.write(northward(values / envelope.GRAVITY if name == "orography" else values))
        for _, parameter in MODEL_ORDER:
            for level in range(1, LEVELS + 1):
                stream.write(northward(fields[parameter, level]))
        # Interface motion: zero at the model top, then the 137 prepared lower interfaces.
        stream.write(bytes(4 * domain.nx * domain.ny))
        for level in range(1, LEVELS + 1):
            stream.write(northward(fields[77, level]))


def assemble(domain, analysis, work, rain, bundle=True, fluxes=None):
    """Join the original files to ``complete.grib``. ``fluxes`` follow the rain, as the original writes them."""
    fields, pv = envelope.decode_inputs(work / "fort.15", rain, work / "surface.grib", analysis)
    recurrence = envelope.compare_w_preprocessing(work / "fort.15", work / "fort.21", fields, pv, analysis)
    complete = work / "complete.grib"
    complete.write_bytes((work / "fort.15").read_bytes() + rain.read_bytes() + (work / "surface.grib").read_bytes())
    record = {}
    if fluxes:
        # The file without the fluxes is the analysis of the base dataset.
        record["without_fluxes_sha256"] = digest(complete)
        complete.write_bytes(b"".join(path.read_bytes() for path in (
            work / "fort.15", rain, fluxes, work / "surface.grib")))
    names = ["fort.15", "surface.grib", "complete.grib"]
    if bundle:
        write_bundle(domain, fields, work / "member.f32")
        names.append("member.f32")
    record |= {"epoch_s": int((analysis - datetime(1970, 1, 1)).total_seconds()),
              "w_recurrence": {key: recurrence[key] for key in ("count", "outside", "max_abs_error_pa_s")},
              "sha256": {name: digest(work / name) for name in names},
              "bytes": {name: (work / name).stat().st_size for name in names[2:]}}
    for name in set(FORT_FILES.values()):
        (work / name).unlink()  # Staged copies of raw bytes. The archive keeps the originals.
    return record, pv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("domain", choices=DOMAINS)
    parser.add_argument("raw", type=Path)
    parser.add_argument("calc_etadot", type=Path)
    parser.add_argument("flex_extract", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    domain = Domain(args.domain)
    raw = {name: verify(args.raw / name, request)["sha256"] for name, request in requests(args.domain).items()}
    require(digest(args.calc_etadot) == CALC_ETADOT_SHA256, "Unqualified calc_etadot executable")
    analyses = domain.analyses()
    members = args.output / "members"
    members.mkdir(parents=True)
    (args.output / "rain").mkdir()
    for date in DOMAINS[args.domain]["analyses"]:
        fields = analysis_fields(domain, args.raw, date)
        for time in fields:
            (members / rain_tools.stamp(time)).mkdir()
        with ThreadPoolExecutor(max_workers=args.jobs) as pool:
            list(pool.map(lambda time: run_calc_etadot(
                domain, args.calc_etadot, members / rain_tools.stamp(time), fields[time]), fields))
        print(f"calc_etadot {date} complete", flush=True)
    sources, classes = load_deacc_fluxes(args.flex_extract, args.output / "rain/source")
    rain = run_deacc_fluxes(domain, args.raw, classes, args.output / "rain", analyses, domain.spec["rain"])
    report, hybrid = {}, None
    for analysis in analyses:
        stamp = rain_tools.stamp(analysis)
        record, pv = assemble(domain, analysis, members / stamp, args.output / "rain" / f"flux{stamp}")
        require(hybrid is None or np.array_equal(pv, hybrid), "Analyses with different hybrid coefficients")
        hybrid = pv
        report[stamp] = record | rain[stamp]
        print(f"{stamp} PASS", flush=True)
    document = {
        "schema": "flexpart-gpu.m1-scale-preparation.v1", "state": "PASS", "domain": args.domain,
        "grid": {"nx": domain.nx, "ny": domain.ny, "xlon0_deg": domain.west, "ylat0_deg": domain.south,
                 "dx_deg": SPACING, "dy_deg": SPACING},
        "model_levels": LEVELS, "hybrid_a_interface_pa": hybrid[0].tolist(), "hybrid_b_interface": hybrid[1].tolist(),
        "bundle": {"file": "member.f32", "dtype": "f32le", "order": "x_fastest, south to north, top to bottom",
                   "surface": [name for name, _, _ in SURFACE_ORDER], "model_level": [name for name, _ in MODEL_ORDER],
                   "interface": ["pressure_velocity_omega"], "units": "SI; interface motion Pa/s, positive downward"},
        "preparation": {"flex_extract_commit": FLEX_EXTRACT_PIN, "flex_extract_sources_sha256": sources,
                        "calc_etadot_sha256": CALC_ETADOT_SHA256, "eccodes": ec.codes_get_api_version(),
                        "numpy": np.__version__, "namelist": domain.namelist(), "rrint": 0},
        "raw_sha256": raw, "members": report}
    (args.output / "preparation.json").write_text(json.dumps(document, indent=1) + "\n")


if __name__ == "__main__":
    main()
