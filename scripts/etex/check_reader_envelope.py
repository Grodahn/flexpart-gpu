#!/usr/bin/env python3
"""Assemble the genuine ETEX reader envelopes and independently check the slots."""

import argparse
from itertools import chain
import json
import math
import os
from pathlib import Path
import subprocess

import eccodes as ec
import numpy as np

from prepare_reader_precipitation import (
    ANALYSES, PARAMS, audited_intervals, compare_members, era5, grid, keys, messages,
    require, stamp, time_keys, validity, values,
)
from retrieve_reader_precipitation import VERTICAL_RECEIPTS, digest, rain_directory

SURFACE = (165, 166, 167, 168, 129)
LEVEL_COUNT = 137
INTERFACE_COUNT = LEVEL_COUNT + 1
NX, NY = 65, 41
MATRIX = (NY, NX)
GRAVITY = 9.81  # m/s², pinned FLEXPART par_mod.f90
UNITS = {77: "s**-1", 130: "K", 131: "m s**-1", 132: "m s**-1", 133: "kg kg**-1",
         134: "Pa", 142: "m", 143: "m", 165: "m s**-1", 166: "m s**-1",
         167: "K", 168: "K", 129: "m**2 s**-2"}
EXPECTED_MODEL = {(parameter, level) for parameter in (77, 130, 131, 132, 133)
                  for level in range(1, INTERFACE_COUNT)} | {(134, 1)}
ENV = {"OMP_NUM_THREADS": "1", "OMP_THREAD_LIMIT": "1", "OMP_DYNAMIC": "FALSE",
       "OMP_NESTED": "FALSE", "OMP_MAX_ACTIVE_LEVELS": "1", "OMP_SCHEDULE": "static",
       "OMP_PROC_BIND": "FALSE", "OMP_WAIT_POLICY": "PASSIVE"}
# The original reader's fatal diagnostic for the missing-rain envelope. The
# message is version-specific: 11.2 replaced the 11.1 check with
# check_precip_fields (windfields_mod.f90). Both must stop non-zero.
MISSING_RAIN_DIAGNOSTIC = {
    "11.1": "Conditions for precipitation interpolation not fulfilled!",
    "11.2": "precipitation fields missing in wind field file",
}


def describe(handle, analysis, rain=False):
    source = era5(handle)
    grid(handle)
    time = time_keys(handle)
    expected_time = validity(analysis)
    require((time["dataDate"], time["dataTime"]) == expected_time
            and (time["validityDate"], time["validityTime"]) == expected_time
            and time["startStep"] == time["endStep"] == 0 and time["stepRange"] == "0",
            f"Wrong prepared validity/member time: {time}, expected {analysis}")
    info = keys(handle, "edition paramId level units typeOfLevel")
    parameter = info["paramId"]
    surface = rain or parameter in SURFACE
    require(info["edition"] == (1 if surface else 2) and info["units"] == UNITS.get(parameter)
            and info["typeOfLevel"] == ("surface" if surface or parameter == 134 else "hybrid")
            and (not surface or (info["level"] == 0 and ec.codes_get(handle, "table2Version") == 128
                                 and ec.codes_get(handle, "indicatorOfParameter") == parameter)),
            f"Wrong prepared field coding: {info}")
    expected_type, expected_step_type = ("fc", "accum") if rain else ("an", "instant")
    require(source["marsType"] == expected_type and time["stepType"] == expected_step_type,
            f"Wrong prepared field type: {source} {time}")
    return parameter, info["level"]


def decode_inputs(fort15, rain, surface, analysis):
    fields = {}
    pv = None
    for handle in messages(fort15):
        key = describe(handle, analysis)
        require(key in EXPECTED_MODEL and key not in fields, f"Unexpected or duplicate fort.15 field: {key}")
        local_pv = ec.codes_get_array(handle, "pv")
        require(local_pv.shape == (2 * INTERFACE_COUNT,) and np.isfinite(local_pv).all(),
                f"Invalid L137 PV: {key}")
        if pv is None:
            pv = local_pv
        require(np.array_equal(pv, local_pv), f"Inconsistent L137 PV: {key}")
        fields[key] = values(handle)
    require(fields.keys() == EXPECTED_MODEL, f"Incomplete fort.15: {fields.keys() ^ EXPECTED_MODEL}")
    ancillary = list(chain(((describe(h, analysis, rain=True), values(h)) for h in messages(rain)),
                           ((describe(h, analysis), values(h)) for h in messages(surface))))
    require(len(ancillary) == 7 and set(key for key, _ in ancillary[:2]) == {(p, 0) for p in PARAMS}
            and [key for key, _ in ancillary[2:]] == [(p, 0) for p in SURFACE],
            f"Wrong precipitation/surface inventory or order: {[key for key, _ in ancillary]}")
    fields.update(ancillary)
    return fields, pv.reshape(2, INTERFACE_COUNT)


def compare(fields, pv, path):
    reader = np.fromfile(path, dtype="<f4")
    cursor = 0
    summary = {}

    def check(name, reference, rounded_operation=False):
        nonlocal cursor
        expected = np.asarray(reference, dtype=np.float64)
        actual = reader[cursor:cursor + expected.size].reshape(expected.shape)
        cursor += expected.size
        distance = np.abs(actual - expected)
        # Direct copies must equal round-to-nearest binary32 exactly. The
        # reported error retains the independent binary64 decode as reference.
        nearest = expected.astype(np.float32)
        if rounded_operation:
            # One f32 operation after loading f32 operands; permit one ULP
            # for rounding the operand and one for the arithmetic result.
            tolerance = 2 * np.spacing(np.abs(nearest)).astype(np.float64)
            require(np.all(distance <= tolerance), f"Reader arithmetic mismatch: {name}")
        else:
            require(np.array_equal(actual, nearest), f"Reader field mismatch: {name}, max={distance.max()}")
        require(np.isfinite(actual).all(), f"Nonfinite reader field: {name}")
        summary[name] = dict(count=actual.size, max_abs_error=float(distance.max()),
                             min_reader=float(actual.min()), max_reader=float(actual.max()))
        if expected.ndim == 3:
            summary[name]["max_abs_error_by_slot"] = distance.max(axis=(1, 2)).tolist()
        return actual

    def field(parameter, level=0):
        # GRIB starts at the northwest corner; FLEXPART j=0 is the south edge.
        return fields[parameter, level].reshape(MATRIX)[::-1]

    check("grid_degrees", [-8., 43., .25, .25])
    a, b = pv[:, ::-1]
    require((a[0], b[0], a[-1], b[-1]) == (0., 1., 0., 0.), "Invalid surface/top hybrid endpoints")
    check("interface_a_pa", a)
    check("interface_b", b)
    check("model_a_pa", np.r_[0., (a[:-1] + a[1:]) / 2.], rounded_operation=True)
    check("model_b", np.r_[1., (b[:-1] + b[1:]) / 2.], rounded_operation=True)
    w = check("w_pa_s", np.stack([field(77, level) for level in range(LEVEL_COUNT, 0, -1)]
                                + [np.zeros(MATRIX)]))
    require(np.all(w[-1].view(np.uint32) == 0), "Expected an exact positive top zero at every grid point")
    summary["bottom_w_pa_s"] = dict(count=w[0].size, min_reader=float(w[0].min()),
                                   max_reader=float(w[0].max()),
                                   max_abs_error=summary["w_pa_s"]["max_abs_error_by_slot"][0])
    ps = check("surface_pressure_pa", field(134, 1))
    require(np.all(ps > 0), "Nonpositive prepared surface pressure")
    pressure = a[:, None, None] + b[:, None, None] * ps
    require(np.all(np.diff(pressure, axis=0) < 0.), "Nonmonotonic hybrid pressure")
    check("orography_m", field(129) / GRAVITY, rounded_operation=True)
    for parameter, name in ((165, "u10_m_s"), (166, "v10_m_s"), (167, "t2m_k"), (168, "td2m_k"),
                            (142, "lsp_member_mm_h"), (143, "cp_member_mm_h")):
        expected = field(parameter)
        check(name, np.maximum(expected, 0.) if parameter in PARAMS else expected)
    require(reader.size == cursor, f"Invalid stream length: {reader.size}, expected {cursor}")
    return summary


def compare_w_preprocessing(fort15, raw77, fields, pv, analysis):
    # #70/#264 tolerance for equivalent arithmetic plus the actual GRIB
    # half-steps for prepared W and surface pressure. The recurrence is
    # affine in PS, so its slope propagates the coefficient of pressure error.
    raw = {}
    for handle in messages(raw77):
        parameter, level = describe(handle, analysis)
        require(parameter == 77 and level not in raw and np.array_equal(
            ec.codes_get_array(handle, "pv"), pv.ravel()), "Raw eta-dot input does not match prepared levels/PV")
        raw[level] = values(handle)
    require(set(raw) == set(range(1, INTERFACE_COUNT)), "Incomplete raw eta-dot profile")
    eta = np.stack([raw[level] for level in range(1, INTERFACE_COUNT)])
    da, db = (delta[:, None] for delta in np.diff(pv, axis=1))
    ps = fields[134, 1]
    reference_pressure_pa = 101325.
    factor = 2. * eta / (da / reference_pressure_pa + db)
    interface = np.zeros((INTERFACE_COUNT, NX * NY))
    derivative = np.zeros_like(interface)
    for level in range(LEVEL_COUNT):
        interface[level + 1] = factor[level] * (da[level] + db[level] * ps) - interface[level]
        derivative[level + 1] = factor[level] * db[level] - derivative[level]
    packing = {}
    for handle in messages(fort15):
        parameter, level = (ec.codes_get(handle, key) for key in ("paramId", "level"))
        if parameter in (77, 134):
            step = math.ldexp(1., ec.codes_get(handle, "binaryScaleFactor"))
            step *= 10. ** -ec.codes_get(handle, "decimalScaleFactor")
            packing[parameter, level] = step / 2.
    prepared = np.stack([np.zeros_like(ps)] + [fields[77, level] for level in range(1, INTERFACE_COUNT)])
    w_packing = np.array([0.] + [packing[77, level] for level in range(1, INTERFACE_COUNT)])[:, None]
    limit = (np.maximum(1e-7, 3e-5 * np.abs(prepared))
             + w_packing + np.abs(derivative) * packing[134, 1])
    error = np.abs(interface - prepared)
    outside = np.count_nonzero(error > limit)
    require(outside == 0 and np.isfinite(error).all(),
            f"Prepared W differs from independent recurrence at {outside} cells: {analysis}")
    return {"count": error.size, "outside": int(outside), "max_abs_error_pa_s": float(error.max()),
            "bottom_max_abs_error_pa_s": float(error[-1].max()),
            "max_abs_error_by_interface_top_down_pa_s": error.max(axis=1).tolist()}


def run_reader(binary, work, name):
    output = work / f"{name}.float32"
    log = work / f"{name}.log"
    with log.open("wb") as stream:
        result = subprocess.run([binary, str(work) + "/", f"{name}.grib", output],
                                stdout=stream, stderr=subprocess.STDOUT, env=dict(os.environ, **ENV))
    return result.returncode, log, output


def check_negative_controls(fort15, rain, surface, analysis, work):
    results = {}
    controls = {
        "nonzero_step": ("stepRange", "1", "Wrong prepared validity/member time"),
        "wrong_parameter_table": ("table2Version", 129, "Wrong prepared field coding"),
        "foreign_mars_class": ("marsClass", "od", "Incompatible ERA5 source"),
        "missing_member": (None, None, "Wrong precipitation/surface inventory or order"),
    }
    for name, (key, value, error) in controls.items():
        path = work / f"control-{name}.grib"
        with path.open("wb") as stream:
            for index, handle in enumerate(messages(rain)):
                if index == 0:
                    if key is None:
                        continue
                    ec.codes_set(handle, key, value)
                ec.codes_write(handle, stream)
        try:
            decode_inputs(fort15, path, surface, analysis)
        except ValueError as exc:
            require(error in str(exc), f"{name} rejected for the wrong reason: {exc}")
            results[name] = {"rejected": True, "diagnostic": str(exc), "sha256": digest(path)}
        else:
            raise ValueError(f"Invalid source accepted: {name}")
    return results


def verified_reader_hash(binary, reference="11.1"):
    root = Path(__file__).resolve().parents[2]
    pin = json.loads((root / f"reference/flexpart-{reference}.json").read_text())["pinned_commit"]
    for when in ("before", "after"):
        require((binary.parent / f"checkout-{when}.txt").read_text().strip() == pin,
                f"Reader build does not attest the pinned checkout {when} compilation")
    receipt = (binary.parent / "build.sha256").read_text().splitlines()
    expected_hashes = [line.split(maxsplit=1)[0] for line in receipt
                       if Path(line.split(maxsplit=1)[1]).name == "era5-reader-oracle"]
    sha256 = digest(binary)
    require(expected_hashes == [sha256], f"Reader binary differs from its build receipt: {binary}")
    return sha256


def evaluate(binary, preprocessed, rain_dir, output, analyses, reference="11.1"):
    require(reference in MISSING_RAIN_DIAGNOSTIC, f"Unsupported FLEXPART reference: {reference}")
    reader_hash = verified_reader_hash(binary, reference)
    audit = json.loads((rain_dir / "audit.json").read_text())
    _, observations, _, responses = audited_intervals(rain_directory(), analyses)
    pin = json.loads((Path(__file__).resolve().parents[2] / "reference/flex-extract.json").read_text())["pinned_commit"]
    require(audit.get("flex_extract_commit") == pin and audit.get("cds_responses") == responses
            and audit.get("rrint") == 0 and audit.get("dtime_hours") == 1
            and audit.get("purefc") == 0 and "basetime" in audit and audit["basetime"] is None,
            "Precipitation audit does not bind the pinned hourly ERA5 profile and CDS responses")
    receipts = json.loads(VERTICAL_RECEIPTS.read_text())["cases"]
    report = {}
    output.mkdir()
    for analysis in analyses:
        member = rain_dir / f"flux{stamp(analysis)}"
        prepared_receipt = audit["prepared"][stamp(analysis)]
        require(digest(member) == prepared_receipt["sha256"],
                f"Prepared rain member changed: {member}")
        compare_members(member, analysis, observations)
        original_dir = preprocessed / analysis.strftime("run-%d-%H")
        fort15 = original_dir / "fort.15"
        raw77 = original_dir / "fort.21"
        incomplete = original_dir / "prepared.grib"
        for path in (fort15, raw77, incomplete):
            require(digest(path) == receipts[original_dir.name][path.name],
                    f"Prepared vertical data differs from the #264 provenance lock: {path}")
        work = output / stamp(analysis)
        work.mkdir()
        # Keep the byte-identical #264 envelope for the original negative
        # control and insert the original precipitation bytes after fort.15.
        missing_bytes = incomplete.read_bytes()
        model_bytes = fort15.read_bytes()
        require(missing_bytes.startswith(model_bytes), f"Negative control is not paired with {fort15}")
        surface = work / "surface.grib"
        surface.write_bytes(missing_bytes[len(model_bytes):])
        negative = work / "missing-rain.grib"
        negative.write_bytes(missing_bytes)
        fields, pv = decode_inputs(fort15, member, surface, analysis)
        full = work / "complete.grib"
        full.write_bytes(model_bytes + member.read_bytes() + surface.read_bytes())
        status, log, negative_output = run_reader(binary, work, "missing-rain")
        require(status != 0 and not negative_output.exists()
                and MISSING_RAIN_DIAGNOSTIC[reference] in log.read_text(),
                f"Missing-rain control did not reproduce the original failure: {log}")
        positive_status, positive_log, slots = run_reader(binary, work, "complete")
        require(positive_status == 0 and slots.is_file(), f"Original reader failed: {positive_log}")
        summary = compare(fields, pv, slots)
        report[stamp(analysis)] = {
            "negative_exit_code": status, "positive_exit_code": positive_status, "slot_comparison": summary,
            "w_preprocessing": compare_w_preprocessing(fort15, raw77, fields, pv, analysis),
            "sha256": {p.name: digest(p) for p in (negative, log, fort15, raw77, surface, member, full, positive_log, slots)},
        }
        if analysis == analyses[0]:
            report[stamp(analysis)]["admission_negative_controls"] = check_negative_controls(
                fort15, member, surface, analysis, work)
        print(f"{analysis.isoformat()}Z PASS (missing-rain control exit {status})", flush=True)
    (output / "comparison.json").write_text(json.dumps({
        "state": "PASS", "reader_sha256": reader_hash, "independent_eccodes": ec.codes_get_api_version(),
        **({} if reference == "11.1" else {"flexpart_reference": reference}),
        "cds_responses": responses,
        "cases": report,
    }, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("binary", "preprocessed", "rain_dir", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--analysis", action="append", choices=tuple(map(stamp, ANALYSES)))
    parser.add_argument("--reference-version", choices=tuple(MISSING_RAIN_DIAGNOSTIC), default="11.1",
                        help="FLEXPART pin the reader build attests (default: frozen 11.1 #266 replay)")
    args = parser.parse_args()
    analyses = tuple(time for time in ANALYSES if not args.analysis or stamp(time) in args.analysis)
    evaluate(args.binary.resolve(), args.preprocessed.resolve(), args.rain_dir.resolve(), args.output.resolve(),
             analyses, args.reference_version)
