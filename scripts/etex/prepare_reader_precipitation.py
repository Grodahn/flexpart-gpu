#!/usr/bin/env python3
"""Audit hourly ERA5 accumulations and run pinned flex_extract RRINT=0."""

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import eccodes as ec
import numpy as np

from retrieve_reader_precipitation import (
    CDS_URL, DATASET, FORECASTS, check_frozen_response, digest, rain_directory, request,
)

HOUR = timedelta(hours=1)
PARAMS = (142, 143)
ANALYSES = tuple(datetime(1994, 10, day, hour)
                 for day, hours in ((23, (15, 18, 21)), (24, (0, 3, 6))) for hour in hours)


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def stamp(time):
    return time.strftime("%Y%m%d%H")


def messages(path):
    with path.open("rb") as stream:
        while (handle := ec.codes_grib_new_from_file(stream)) is not None:
            try:
                yield handle
            finally:
                ec.codes_release(handle)
        require(stream.tell() == path.stat().st_size, f"Unread bytes: {path}")


def keys(handle, names):
    return {name: ec.codes_get(handle, name) for name in names.split()}


def grid(handle):
    metadata = keys(handle, "gridType Ni Nj scanningMode latitudeOfFirstGridPointInDegrees "
                    "longitudeOfFirstGridPointInDegrees latitudeOfLastGridPointInDegrees "
                    "longitudeOfLastGridPointInDegrees iDirectionIncrementInDegrees "
                    "jDirectionIncrementInDegrees bitmapPresent numberOfMissing")
    for name in ("longitudeOfFirstGridPointInDegrees", "longitudeOfLastGridPointInDegrees"):
        metadata[name] %= 360
    require(list(metadata.values()) == ["regular_ll", 65, 41, 0, 53., 352., 43., 8., .25, .25, 0, 0],
            f"Wrong ETEX grid or missing data: {metadata}")
    return metadata


def era5(handle):
    metadata = keys(handle, "centre marsClass marsStream marsType experimentVersionNumber")
    require(list(metadata.values())[:3] == ["ecmf", "ea", "oper"]
            and int(metadata["experimentVersionNumber"]) == 1, f"Incompatible ERA5 source: {metadata}")
    return metadata


def time_keys(handle):
    return keys(handle, "dataDate dataTime validityDate validityTime startStep endStep stepRange stepType")


def validity(time):
    return int(time.strftime("%Y%m%d")), int(time.strftime("%H%M"))


def values(handle):
    result = ec.codes_get_values(handle)
    require(result.shape == (65 * 41,) and np.isfinite(result).all(), "Invalid ETEX data values")
    return result


def raw_intervals(directory, forecasts):
    observations = {}
    audit = []
    responses = []
    for date, hour, steps in forecasts:
        stem = f"era5-{date}-{hour}-rain"
        path = directory / f"{stem}.grib"
        expected_receipt = {"dataset": DATASET, "provider": CDS_URL, "request": request(date, hour, steps),
                            "bytes": path.stat().st_size, "sha256": digest(path)}
        require(json.loads(path.with_suffix(".request.json").read_text()) == expected_receipt,
                f"Archive provenance mismatch: {path}")
        check_frozen_response(expected_receipt)
        responses.append(expected_receipt)
        base = datetime.fromisoformat(f"{date}T{hour}:00")
        observed = set()
        for handle in messages(path):
            product = era5(handle)
            geometry = grid(handle)
            time = time_keys(handle)
            encoding = keys(handle, "edition paramId indicatorOfParameter table2Version units "
                            "typeOfLevel level stepUnits packingType")
            step = time["endStep"]
            parameter = encoding["paramId"]
            end = base + step * HOUR
            require(product["marsType"] == "fc" and encoding == {
                "edition": 1, "paramId": parameter, "indicatorOfParameter": parameter, "table2Version": 128,
                "units": "m", "typeOfLevel": "surface", "level": 0, "stepUnits": 1,
                "packingType": "grid_simple",
            } and parameter in PARAMS, f"Wrong ERA5 rain encoding: {product} {encoding}")
            require((time["dataDate"], time["dataTime"]) == validity(base)
                    and (time["validityDate"], time["validityTime"]) == validity(end)
                    and step in steps and time["startStep"] == step - 1
                    and time["stepType"] == "accum",
                    f"Wrong hourly ERA5 accumulation interval: {time}")
            require((end, parameter) not in observations, f"Duplicate rain interval ending {end}")
            observations[end, parameter] = values(handle)
            observed.add((step, parameter))
            audit.append(dict(file=path.name, **product, **time, **encoding, **geometry))
        require(observed == {(step, param) for step in steps for param in PARAMS},
                f"Incomplete rain inventory: {path}")
    return observations, audit, responses


def compare_members(path, analysis, observations):
    expected_parameters = set(PARAMS)
    report = {}
    for handle in messages(path):
        grid(handle)
        era5(handle)
        time = time_keys(handle)
        parameter = ec.codes_get(handle, "paramId")
        require(parameter in expected_parameters and ec.codes_get(handle, "edition") == 1
                and ec.codes_get(handle, "indicatorOfParameter") == parameter
                and ec.codes_get(handle, "table2Version") == 128
                and time["stepRange"] == "0"
                and (time["validityDate"], time["validityTime"]) == validity(analysis),
                f"Wrong prepared rain member at {analysis}: {parameter} {time}")
        expected_parameters.remove(parameter)
        # Independently check the two terms in equation (older four-interval
        # disaggregation) against the original writer, allowing its GRIB packing.
        a, b, c, d = (np.maximum(observations[analysis + offset * HOUR, parameter] * 1000., 0.)
                      for offset in (-1, 0, 1, 2))
        left = np.divide(b * c, a + c, out=b * .5, where=a + c > 0.)
        right = np.divide(b * c, b + d, out=c * .5, where=b + d > 0.)
        actual = values(handle)
        error = np.abs(actual - (left + right))
        # ecCodes packingError includes quantization and stored reference-value error.
        packing_error = ec.codes_get_double(handle, "packingError")
        limit = packing_error + 16 * np.finfo(np.float64).eps * np.maximum(1., left + right)
        require(np.all(error <= limit), f"Rain reconstruction mismatch: {analysis} {parameter} "
                f"(max {error.max()}, packing error {packing_error})")
        report[parameter] = dict(time, packing_error_mm_h=packing_error,
                                 max_abs_error_mm_h=float(error.max()), min_mm_h=float(actual.min()),
                                 max_mm_h=float(actual.max()), count=actual.size)
    require(not expected_parameters, f"Missing prepared rain members at {analysis}: {expected_parameters}")
    return report


def audited_intervals(directory, analyses):
    needed = {analysis + offset * HOUR for analysis in analyses for offset in (-1, 0, 1, 2)}
    forecasts = []
    for date, hour, steps in FORECASTS:
        base = datetime.fromisoformat(f"{date}T{hour}:00")
        if any(base + step * HOUR in needed for step in steps):
            forecasts.append((date, hour, steps))
    observations, input_audit, responses = raw_intervals(directory, forecasts)
    ends = sorted({end for end, _ in observations})
    require(needed.issubset(ends) and all(b - a == HOUR for a, b in zip(ends, ends[1:])),
            "Preprocessing needs continuous one-hour intervals covering all four supports per member")
    return forecasts, observations, input_audit, responses


def prepare(directory, checkout, out, analyses):
    # Reuse the #202 archive and source blob verification without its OD fixture
    # or trace instrumentation. The original routines and ecCodes write the bytes.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "precipitation"))
    from flex_extract_member_trace import FLEX_EXTRACT_PIN, extract_pinned_source

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", f"safe.directory={checkout}", "-C", str(checkout), *args], text=True).strip()

    def verify():
        require(git("rev-parse", "HEAD") == FLEX_EXTRACT_PIN and not git("status", "--porcelain"),
                "flex_extract checkout must be clean at the pin")

    verify()
    forecasts, observations, input_audit, responses = audited_intervals(directory, analyses)
    out.mkdir()
    source = out / "source"
    hashes = extract_pinned_source(str(checkout), str(source))
    sys.path.insert(0, str(source / "Source/Python"))
    from Classes.EcFlexpart import EcFlexpart
    from Classes.UioFiles import UioFiles

    # Build the ecCodes index in scratch; the CDS archives remain in the shared
    # data root. A file list of absolute paths works with the pinned indexer.
    files = UioFiles(str(directory), "era5-*-rain.grib")
    files.files = [str(directory / f"era5-{date}-{hour}-rain.grib") for date, hour, _ in forecasts]
    control = SimpleNamespace(rrint=0, purefc=0, marsclass="EA", dtime="1", basetime=None,
                              start_date="19941023", end_date="19941024", maxstep=12, inputdir=str(out))
    producer = EcFlexpart.__new__(EcFlexpart)
    producer.params = {"OG_acc_SL": ["LSP/CP", "SFC", "1", "0.25/0.25"]}
    producer.number = "OFF"
    producer.deacc_fluxes(files, control)

    report = {}
    for analysis in analyses:
        member = out / f"flux{stamp(analysis)}"
        report[stamp(analysis)] = {"sha256": digest(member), "fields": compare_members(member, analysis, observations)}
    verify()
    (out / "audit.json").write_text(json.dumps({
        "flex_extract_commit": FLEX_EXTRACT_PIN, "source_sha256": hashes, "eccodes": ec.codes_get_api_version(),
        "python": sys.version, "numpy": np.__version__, "rrint": 0, "dtime_hours": 1,
        "purefc": 0, "basetime": None, "cds_responses": responses, "source": input_audit, "prepared": report,
    }, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--analysis", action="append", choices=tuple(map(stamp, ANALYSES)),
                        help="prove selected analyses on a continuous series of contributing forecasts")
    args = parser.parse_args()
    directory = rain_directory()
    analyses = tuple(time for time in ANALYSES if not args.analysis or stamp(time) in args.analysis)
    prepare(directory.resolve(), args.checkout.resolve(), args.out.resolve(), analyses)
