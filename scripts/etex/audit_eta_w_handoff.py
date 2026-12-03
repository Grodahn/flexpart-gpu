#!/usr/bin/env python3
"""Replay the scoped #264 comparisons without downloading or preparing GRIB data."""

import argparse
import hashlib
from datetime import datetime, timezone
import json
import math
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile

import eccodes as ec
import numpy as np

from check_reader_envelope import (
    GRAVITY, SURFACE, describe, decode_inputs, compare, era5, grid, messages, values,
)
from replay_reader_w_inputs import stage_day, FORT_FILES
from prepare_reader_precipitation import audited_intervals, compare_members
from retrieve_reader_precipitation import digest, rain_directory
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vertical"))
from compare_oracle_column import (
    HEIGHT_ABS_TOL_M, HEIGHT_REL_TOL, PRESSURE_ABS_TOL_PA, PRESSURE_REL_TOL,
    VERTICAL_VELOCITY_ABS_TOL_MS, VERTICAL_VELOCITY_REL_TOL, read_oracle,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures/etex/native-mini"
GEOMETRY_LOCK = ROOT / "fixtures/etex/eta-w-handoff-v1/geometry-output.sha256.txt"
CASES = ("1994102315", "1994102318", "1994102321", "1994102400", "1994102403", "1994102406")
READER_CASES = CASES[2:]
DEPENDENCY = {
    "vertical-inputs.json": "41e2b3ba89d5b3da4d29759ba3716119327b2522fd90b9f0502eb1a80f58d7aa",
    "run-manifest.json": "cb71cda1af9feaffaed35b3f9fa7a0151e40d95bc0d87182d5fd6528491068fc",
    "comparison.json": "dc00319c7cbc42fb6cb2e77cd55b15606cd27dd3e60a23a088d6bfe497146c16",
}
GEOMETRY_ORACLE = "4deb0b71fc352eabca7d0fde4755cb6ca0f3f9d59aea4836c09649ee92df5847"
COLUMNS = {"etex": (-2., 48.), "pyrenees": (-.25, 43.25)}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    path.write_bytes((json.dumps(data, indent=2, allow_nan=False) + "\n").encode("utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verify(path, expected):
    require(digest(path) == expected, f"SHA-256 mismatch: {path}")


def decode(path, analysis, parameters):
    fields, packing = {}, {}
    pv = None
    for handle in messages(path):
        key = describe(handle, analysis)
        require(key[0] in parameters and key not in fields, f"Unexpected field {key}: {path}")
        fields[key] = values(handle)
        if key[0] not in SURFACE:
            coefficients = ec.codes_get_array(handle, "pv")
            if pv is None:
                pv = coefficients
            require(coefficients.shape == (276,) and np.isfinite(coefficients).all()
                    and np.array_equal(coefficients, pv), f"Invalid or inconsistent PV: {path}")
        if key[0] in (77, 134):
            packing[key] = math.ldexp(.5, ec.codes_get_long(handle, "binaryScaleFactor"))
            packing[key] *= 10. ** -ec.codes_get_long(handle, "decimalScaleFactor")
    for parameter, count in parameters.items():
        levels = [level for param, level in fields if param == parameter]
        expected = [0] if parameter in SURFACE else list(range(1, count + 1))
        require(levels == expected, f"Invalid level order/coverage for {parameter}: {path}")
    return fields, pv, packing


def regular_pressure(receipt, analysis, pv):
    archive = FIXTURE / receipt["file"]
    verify(archive, receipt["sha256"])
    selected = []
    time = int(analysis.strftime("%H")) * 100
    date = int(analysis.strftime("%Y%m%d"))
    for handle in messages(archive):
        if ec.codes_get_long(handle, "dataTime") != time:
            continue
        era5(handle)
        grid(handle)
        require(tuple(ec.codes_get(handle, k) for k in (
            "marsType", "paramId", "dataDate", "validityDate", "validityTime", "stepRange",
            "typeOfLevel", "level")) == ("an", 152, date, date, time, "0", "hybrid", 1)
            and np.array_equal(ec.codes_get_array(handle, "pv"), pv), f"Incompatible gridded lnsp: {archive}")
        selected.append(np.exp(values(handle)))
    require(len(selected) == 1, f"Missing or duplicate gridded lnsp: {archive}")
    return selected[0]


def recurrence(eta, pv, ps, affine=False):
    da, db = (delta[:, None] for delta in np.diff(pv.reshape(2, 138), axis=1))
    require(np.all(da + db * ps > 0) and np.all(da + db * 101325. > 0),
            "Nonpositive atmospheric layer thickness")
    scale = da / 101325. + db
    layer = (2 * eta / scale * (da + db * ps) if affine
             else 2 * eta * ps * (da / ps + db) / scale)
    result = np.zeros((138, ps.size))
    for k in range(137):
        result[k + 1] = layer[k] - result[k]
    return result


def compare_preparation(case, analysis, prepared, pv, packing, raw, regular, args, work):
    ps = prepared[134, 1]
    require(tuple(pv[[0, 137, 138, 275]]) == (0., 0., 0., 1.), "Invalid top/surface PV")
    eta = np.stack([raw[77, level] for level in range(1, 138)])
    w = np.stack([np.zeros_like(ps)] + [prepared[77, level] for level in range(1, 138)])
    physical = recurrence(eta, pv, ps)
    affine = recurrence(eta, pv, ps, affine=True)
    require(np.max(np.abs(physical - affine)) < 1e-12, "Operation-order sensitivity")
    w_half_step = np.array([0.] + [packing[77, level] for level in range(1, 138)])[:, None]
    pressure_bound = np.abs(recurrence(eta, pv, ps + 1.) - physical) * packing[134, 1]
    limit = np.maximum(1e-7, 3e-5 * np.abs(w)) + w_half_step + pressure_bound

    def summary(candidate):
        error = np.abs(candidate - w)
        require(candidate.shape == w.shape and np.isfinite(candidate).all()
                and np.all(candidate[0] == 0.), "Invalid interface field")
        return {"count": error.size, "outside": int(np.count_nonzero(error > limit)),
                "max_abs_pa_s": float(error.max()), "bottom_max_abs_pa_s": float(error[-1].max())}

    reference = summary(physical)
    require(reference["outside"] == 0, f"Packing-aware pressure W comparison failed: {case}")
    mismatched = summary(recurrence(eta, pv, regular))
    require(mismatched["outside"] > 0, f"Pressure mismatch control did not fail: {case}")
    pressure_error = np.abs(regular - ps)
    worst_cell = int(pressure_error.argmax())
    row, col = divmod(worst_cell, 65)
    exact_f32 = eta.astype("f").astype("d")
    wire32 = diagnostic(case, analysis, pv, ps, eta, args, work, "legacy")
    canonical32 = diagnostic(case, analysis, pv, ps, exact_f32, args, work, "explicit-f32")
    rounded_inputs = recurrence(exact_f32, pv, ps)
    require(np.array_equal(rounded_inputs.astype("f"), canonical32),
            f"Rust arithmetic or indexing differs from independent rounded-operand recurrence: {case}")
    require(np.array_equal(ps, ps.astype("f")) and np.array_equal(pv, pv.astype("f")),
            f"Pressure/PV rounding control failed: {case}")

    # Read the parsed binary32 operands from the diagnostic executable.
    trace = np.fromfile(work / f"{case}-legacy-eta.f32", dtype="<f4").reshape(137, 41, 65)[:, ::-1].reshape(eta.shape).astype("d")
    actual_inputs = recurrence(trace, pv, ps)
    require(np.array_equal(actual_inputs.astype("f"), wire32),
            f"Wire-rounded Rust operand trace does not explain the complete field: {case}")
    outliers = []
    for interface, cell in np.argwhere(np.abs(wire32 - w) > limit):
        row_i, col_i = divmod(int(cell), 65)
        idx = interface, cell
        outliers.append({
            "interface_top_zero": int(interface), "latitude": 53. - row_i / 4.,
            "longitude": -8. + col_i / 4., "prepared_pa_s": float(w[idx]),
            "rust_pa_s": float(wire32[idx]), "limit_pa_s": float(limit[idx]),
            "abs_error_pa_s": float(abs(wire32[idx] - w[idx])),
            "binary64_error_pa_s": float(physical[idx] - w[idx]),
            "grib_to_nearest_f32_shift_pa_s": float(rounded_inputs[idx] - physical[idx]),
            "json_midpoint_rounding_shift_pa_s": float(actual_inputs[idx] - rounded_inputs[idx]),
            "eta_levels_with_different_json_rounding": (
                np.flatnonzero(trace[:interface, cell] != exact_f32[:interface, cell]) + 1).tolist(),
        })
    return {
        "decoded_w_range_pa_s": [float(w.min()), float(w.max())],
        "binary64": reference, "gridded_lnsp_negative": mismatched,
        "max_w_packing_half_step_pa_s": float(w_half_step.max()),
        "ps_packing_half_step_pa": packing[134, 1],
        "max_ps_difference": {"abs_pa": float(pressure_error[worst_cell]),
                              "prepared_pa": float(ps[worst_cell]), "gridded_pa": float(regular[worst_cell]),
                              "latitude": 53. - row / 4., "longitude": -8. + col / 4.},
        "legacy_diagnostic": summary(wire32), "nearest_f32_diagnostic": summary(canonical32),
        "outliers": outliers,
    }


def snapshot(analysis, pv, pressure, nx, ny, longitude, latitude):
    result = load(ROOT / "fixtures/vertical/synthetic-column-v1.json")
    result["horizontal_grid"].update(nx=nx, ny=ny, xlon0_deg=longitude, ylat0_deg=latitude)
    a, b = pv.reshape(2, 138)
    reference = result["vertical_coordinate"]["reference_surface_pressure_pa"]
    interfaces = a + b * reference
    result["vertical_coordinate"].update(
        level_values=((interfaces[:-1] + interfaces[1:]) / 2.).tolist(),
        interface_values=interfaces.tolist(), hybrid_a_interface_pa=a.tolist(),
        hybrid_b_interface=b.tolist(),
    )
    for field in result["fields"]:
        if field["time"]["kind"] == "instantaneous":
            field["time"]["valid_time_epoch_seconds"] = int(analysis.replace(tzinfo=timezone.utc).timestamp())
    result["fields"][0].update(shape=[nx, ny], values=pressure.tolist())
    return result


def diagnostic(case, analysis, pv, ps, eta, args, work, label):
    # Canonical latitude indices increase northward. Restore GRIB order on return.
    path = work / f"{label}-snapshot.json"
    motion_path = work / f"{label}-motion.json"
    output = work / f"{label}-candidate.json"
    motion = {"kind": "eta_coordinate_velocity", "unit": "per_second",
              "sign": "positive_eta_increasing", "vertical_staggering": "level_center",
              "provenance": {"source_id": case}, "values": eta.reshape(137, 41, 65)[:, ::-1].ravel().tolist()}
    pressure = snapshot(analysis, pv, ps.reshape(41, 65)[::-1].ravel(), 65, 41, -8., 43.)
    pressure["fields"] = pressure["fields"][:1]
    write(path, pressure)
    write(motion_path, motion)
    command = [args.eta_report, path, motion_path, output]
    if label == "legacy":
        command.extend(["--trace-operands", work / f"{case}-legacy-eta.f32"])
    subprocess.run(command, check=True)
    report = load(output)
    verify(path, report["source_snapshot_sha256"])
    verify(motion_path, report["source_motion_sha256"])
    return np.array(report["result"]["values_interface_pa_s"], dtype="f").reshape(138, 41, 65)[:, ::-1].reshape(138, 2665)


def check_reader(case, analysis, directory, source, rain, frozen, replay):
    prior = frozen["cases"][case]
    current = replay["cases"][case]
    paths = {name: directory / name for name in prior["sha256"]}
    for name in ("fort.15", "fort.21"):
        paths[name] = source / name
    paths[rain.name] = rain
    for name, path in paths.items():
        # A fresh Fortran backtrace contains process-dependent addresses.
        # Keep the data streams locked to both runs and the logs to their run.
        if path.suffix != ".log":
            verify(path, prior["sha256"][name])
        verify(path, current["sha256"][name])
    require(current["positive_exit_code"] == 0 and current["negative_exit_code"] != 0
            and not (directory / "missing-rain.float32").exists()
            and "Conditions for precipitation interpolation not fulfilled!" in paths["missing-rain.log"].read_text(),
            f"Reader execution evidence failed: {case}")
    fields, pv = decode_inputs(paths["fort.15"], rain, paths["surface.grib"], analysis)
    return compare(fields, pv, paths["complete.float32"])


def reader_replay(path, frozen):
    report = load(path / "comparison.json")
    require(report["state"] == "PASS"
            and report["reader_sha256"] == frozen["reader_sha256"]
            and report["cds_responses"] == frozen["cds_responses"]
            and set(report["cases"]) == set(READER_CASES),
            "Reader replay does not attest the frozen executable, source and analysis scope")
    return report


def prepare_motion(prepared, cell=None):
    levels = np.stack([np.zeros(2665)] + [prepared[77, k] for k in range(1, 138)])
    if cell is not None:
        return levels[:, cell].tolist()
    return levels.reshape(138, 41, 65)[:, ::-1].ravel().tolist()


def full_geometry(case, analysis, prepared, surface, pv, source, args, work):
    def canonical(values):
        return np.asarray(values).reshape(-1, 41, 65)[:, ::-1].ravel().tolist()

    column = snapshot(analysis, pv, prepared[134, 1], 65, 41, -8., 43.)
    fields = {
        "surface_pressure": prepared[134, 1],
        "temperature": [prepared[130, k] for k in range(1, 138)],
        "specific_humidity": [prepared[133, k] for k in range(1, 138)],
        "temperature2m": surface[167, 0],
        "dewpoint2m": surface[168, 0],
        "orography": surface[129, 0] / GRAVITY,
    }
    for field in column["fields"]:
        field["values"] = canonical(fields[field["id"]])
        field["shape"][:2] = [65, 41]
        if field["vertical_staggering"] == "level_center":
            field["shape"][-1] = 137
    motion = load(ROOT / "fixtures/vertical/synthetic-omega-interface-v1.json")
    motion["values"] = prepare_motion(prepared)
    motion["provenance"]["source_id"] = f"fort.15:{digest(source / 'fort.15')}:{case}:full-grid"
    snapshot_path, motion_path, result_path = (
        work / name for name in ("full-snapshot.json", "full-motion.json", "full-geometry.json"))
    write(snapshot_path, column)
    write(motion_path, motion)
    subprocess.run([args.vertical_report, snapshot_path, result_path, motion_path], check=True)
    geometry = load(result_path)["result"]
    require((geometry["nx"], geometry["ny"], geometry["nz"]) == (65, 41, 137)
            and geometry["vertical_velocity"]["vertical_staggering"] == "level_interface"
            and geometry["vertical_velocity"]["provenance"]["source_id"] == motion["provenance"]["source_id"],
            f"Wrong full-grid typed motion shape/provenance: {case}")
    w = np.asarray(geometry["vertical_velocity"]["values_ms"]).reshape(138, 41, 65)
    require(np.isfinite(w).all() and np.all(w[0] == 0.), f"Invalid full-grid geometric W: {case}")
    return geometry


def check_column(case, name, analysis, lon, lat, prepared, surface, pv, source, args, work, full):
    row = int((53. - lat) * 4.)
    col = int((lon + 8.) * 4.)
    cell = row * 65 + col
    values_by_field = {
        "surface_pressure": [prepared[134, 1][cell]],
        "temperature": [prepared[130, k][cell] for k in range(1, 138)],
        "specific_humidity": [prepared[133, k][cell] for k in range(1, 138)],
        "temperature2m": [surface[167, 0][cell]],
        "dewpoint2m": [surface[168, 0][cell]],
        "orography": [surface[129, 0][cell] / GRAVITY],
    }
    column = snapshot(analysis, pv, np.array(values_by_field["surface_pressure"]), 1, 1, lon, lat)
    for field in column["fields"]:
        field["values"] = values_by_field[field["id"]]
        if field["vertical_staggering"] == "level_center":
            field["shape"][-1] = 137
    motion = load(ROOT / "fixtures/vertical/synthetic-omega-interface-v1.json")
    motion["values"] = prepare_motion(prepared, cell)
    motion["provenance"]["source_id"] = f"fort.15:{digest(source / 'fort.15')}:{case}:{row}:{col}"
    paths = {role: work / f"{name}-{role}" for role in (
        "snapshot.json", "motion.json", "candidate.json", "oracle-input.txt")}
    write(paths["snapshot.json"], column)
    write(paths["motion.json"], motion)
    subprocess.run([args.vertical_report, paths["snapshot.json"], paths["candidate.json"],
                    paths["motion.json"]], check=True)
    subprocess.run([sys.executable, ROOT / "scripts/vertical/prepare_oracle_column.py",
                    "--snapshot", paths["snapshot.json"], "--motion", paths["motion.json"],
                    "--output", paths["oracle-input.txt"]], check=True)
    stem = f"{source.name}-{name}"
    output = geometry_output(args, stem, "actual", paths["oracle-input.txt"], work)
    reference = read_oracle(output)
    require(reference["execution_mode"] == "pinned_routine", f"Wrong direct oracle header: {case} {name}")
    result = load(paths["candidate.json"])["result"]
    geometry = {}
    for group, keys in {
        "levels": ("level_pressure_pa", "height_agl_m", "height_asl_m"),
        "interfaces": ("interface_pressure_pa", "interface_height_agl_m", "interface_height_asl_m"),
    }.items():
        for key, quantity in zip(keys, ("pressure_pa", "height_agl_m", "height_asl_m")):
            tolerance = (PRESSURE_ABS_TOL_PA, PRESSURE_REL_TOL) if quantity == "pressure_pa" else (
                HEIGHT_ABS_TOL_M, HEIGHT_REL_TOL)
            geometry[key] = compare_array(result[key], [value[quantity] for value in reference[group]],
                                          *tolerance)
    normalized = result["vertical_velocity"]
    require(normalized["vertical_staggering"] == "level_interface"
            and normalized["provenance"]["source_id"] == motion["provenance"]["source_id"],
            f"Wrong typed motion handoff: {case} {name}")
    # The Rust and Fortran text readers can round a decimal at an f32
    # midpoint in opposite directions. The original input tokens are identical.
    nearest_w = np.array(motion["values"], dtype="f")
    oracle_w = np.array([item["omega_pa_s"] for item in reference["motion"]])
    input_error = np.abs(nearest_w - oracle_w)
    require(np.all(input_error <= np.spacing(np.abs(nearest_w))) and oracle_w[0] == 0.,
            f"Original driver motion values differ from the prepared W: {case} {name}")
    geometry["driver_input_rounding_pa_s"] = {"count": nearest_w.size, "max_abs": float(input_error.max())}
    geometry["geometric_w_ms"] = compare_array(
        normalized["values_ms"], [value["vertical_velocity_ms"] for value in reference["motion"]],
        VERTICAL_VELOCITY_ABS_TOL_MS, VERTICAL_VELOCITY_REL_TOL)
    unit_input = work / f"{name}-unit-input.txt"
    unit_tokens = paths["oracle-input.txt"].read_text().splitlines()
    unit_tokens[-138:] = ["1.0"] * 138
    unit_input.write_text("\n".join(unit_tokens) + "\n", encoding="utf-8")
    unit_output = geometry_output(args, stem, "output", unit_input, work)
    unit_reference = read_oracle(unit_output)
    require(unit_reference["execution_mode"] == "pinned_routine"
            and all(item["omega_pa_s"] == 1. for item in unit_reference["motion"]),
            f"Missing original pinmconv unit probe: {case} {name}")
    unit_motion_path = work / f"{name}-unit-motion.json"
    write(unit_motion_path, dict(motion, values=[1.] * 138))
    subprocess.run([args.vertical_report, paths["snapshot.json"], paths["candidate.json"],
                    unit_motion_path], check=True)
    derivative = load(paths["candidate.json"])["result"]["vertical_velocity"]["values_ms"]
    # Unit pressure motion makes the existing W error envelope numerically
    # identical to the pinmconv error envelope, in m/Pa.
    geometry["pinmconv_m_pa"] = compare_array(
        derivative, [value["vertical_velocity_ms"] for value in unit_reference["motion"]],
        VERTICAL_VELOCITY_ABS_TOL_MS, VERTICAL_VELOCITY_REL_TOL)
    if full is not None:
        canonical_row = 40 - row
        for key in ("level_pressure_pa", "height_agl_m", "height_asl_m", "interface_pressure_pa",
                    "interface_height_agl_m", "interface_height_asl_m"):
            require(np.array_equal(result[key], np.asarray(full[key]).reshape(-1, 41, 65)[:, canonical_row, col]),
                    f"Full-grid column placement differs for {key}: {case} {name}")
        require(np.array_equal(normalized["values_ms"],
                               np.asarray(full["vertical_velocity"]["values_ms"]).reshape(138, 41, 65)[:, canonical_row, col]),
                f"Full-grid geometric W placement differs: {case} {name}")
    return {"valid_time_epoch_seconds": column["fields"][0]["time"]["valid_time_epoch_seconds"],
            "pressure_source_sha256": digest(source / "fort.15"), "geometry": geometry,
            "original_driver_output_sha256": digest(output), "pinmconv_driver_output_sha256": digest(unit_output)}


def geometry_output(args, stem, suffix, input_path, work):
    name = f"{stem}.{suffix}"
    tokens = " ".join(input_path.read_text(encoding="utf-8").split()).encode("ascii")
    require(hashlib.sha256(tokens).hexdigest() == args.geometry_digests[name + ".tokens"],
            f"Original driver inputs differ from the frozen source column: {name}")
    if args.direct_oracle:
        output = work / name
        subprocess.run([args.direct_oracle, input_path, output], check=True)
    else:
        output = args.geometry_evidence / name
    verify(output, args.geometry_digests[name])
    return output


def negative_controls(args, work, source, regular_receipt, reader_report):
    # Reuse an actual reader-verified column. Raw producer encodings are also
    # refused before constructing the typed interface motion.
    snapshot_path = work / "etex-snapshot.json"
    baseline = load(work / "etex-motion.json")
    controls = {
        "missing_provenance": {key: value for key, value in baseline.items() if key != "provenance"},
        "wrong_units": dict(baseline, unit="per_second"),
        "truncated_interfaces": dict(baseline, values=baseline["values"][:-1]),
        "raw_eta_dot": dict(baseline, kind="eta_coordinate_velocity", unit="per_second",
                            sign="positive_eta_increasing", vertical_staggering="level_center",
                            values=baseline["values"][1:]),
        "center_staggered_omega": dict(baseline, vertical_staggering="level_center",
                                     values=baseline["values"][1:]),
    }
    outcomes = {}
    for name, motion in controls.items():
        motion_path = work / f"negative-{name}.json"
        output = work / f"negative-{name}-result.json"
        write(motion_path, motion)
        failed = subprocess.run([args.vertical_report, snapshot_path, output, motion_path], check=False,
                                capture_output=True, text=True)
        require(failed.returncode != 0 and not output.exists(), f"Unexpected typed handoff: {name}")
        outcomes[name] = {"exit": failed.returncode, "diagnostic": failed.stderr.strip().splitlines()[-1].strip()}
    fort15 = source / "fort.15"
    for name, path, expected in (
        ("incompatible_gridded_lnsp", FIXTURE / regular_receipt["file"], digest(fort15)),
        ("mismatched_reader_stream", fort15, reader_report["sha256"]["complete.float32"]),
        ("missing_preparation", work / "absent-fort.15", digest(fort15)),
    ):
        try:
            verify(path, expected)
        except (ValueError, FileNotFoundError):
            outcomes[name] = {"state": "REJECTED"}
        else:
            raise ValueError(f"Unexpected source admission: {name}")
    return outcomes


def compare_array(candidate, reference, absolute, relative):
    actual, expected = np.asarray(candidate), np.asarray(reference)
    require(actual.shape == expected.shape and np.isfinite(actual).all() and np.isfinite(expected).all(),
            "Invalid candidate/oracle shape or nonfinite value")
    distance = np.abs(actual - expected)
    require(np.all(distance <= np.maximum(absolute, relative * np.abs(expected))),
            f"Original geometry comparison exceeded the existing tolerance: {distance.max()}")
    return {"count": actual.size, "max_abs": float(distance.max())}


def verify_staging(inputs, ancillary, receipts):
    for day, hours in ((23, (15, 18, 21)), (24, (0, 3, 6))):
        for hour, fields in stage_day(day, hours, receipts, ancillary).items():
            work = inputs / f"run-{day}-{hour:02}"
            for filename in set(FORT_FILES.values()):
                expected = b"".join(message for (parameter, _), message in sorted(fields.items())
                                    if FORT_FILES.get(parameter) == filename)
                require((work / filename).read_bytes() == expected, f"Source staging differs: {work / filename}")
            expected_surface = b"".join(fields[param, 0] for param in SURFACE)
            require((work / "prepared.grib").read_bytes() == (work / "fort.15").read_bytes() + expected_surface,
                    f"Prepared W/pressure file and original surface fields are mismatched: {work}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("inputs", "reader-output", "rain", "eta-report", "vertical-report", "report"):
        parser.add_argument(f"--{name}", type=lambda path: Path(path).resolve(), required=True)
    oracle = parser.add_mutually_exclusive_group(required=True)
    oracle.add_argument("--direct-oracle", type=lambda path: Path(path).resolve())
    oracle.add_argument("--geometry-evidence", type=lambda path: Path(path).resolve())
    parser.add_argument("--ancillary-dir", type=Path)
    parser.add_argument("--handoff-dir", type=lambda path: Path(path).resolve(),
                        help="new directory for the four reader-verified typed #30 inputs")
    args = parser.parse_args()
    require(not args.report.exists(), "Comparison output file already exists")
    if args.handoff_dir:
        require(not args.report.is_relative_to(args.handoff_dir),
                "Comparison output must be outside the handoff directory")
    data_root = Path(os.environ["FLEXPART_DATA_ROOT"])
    require(data_root.is_absolute(), "FLEXPART_DATA_ROOT must be absolute")
    ancillary = args.ancillary_dir or data_root / "ERA5/ETEX-1994/cds-complete-reader-ancillary"
    if args.direct_oracle:
        verify(args.direct_oracle, GEOMETRY_ORACLE)
    args.geometry_digests = {
        name: sha256 for sha256, name in (line.split() for line in GEOMETRY_LOCK.read_text().splitlines())
    }
    audit(args, ancillary)


def audit(args, ancillary):
    receipt_dir = ROOT / "fixtures/etex/reader-envelope-v1"
    for filename, hash_value in DEPENDENCY.items():
        verify(receipt_dir / filename, hash_value)
    receipts = load(receipt_dir / "vertical-inputs.json")
    prior = load(receipt_dir / "comparison.json")
    replay = reader_replay(args.reader_output, prior)
    manifest = load(receipt_dir / "run-manifest.json")
    require(manifest["reader"]["binary_sha256"] == prior["reader_sha256"]
            and tuple(manifest["supported_analyses_utc"]) == READER_CASES,
            "Unexpected #266 reader identity or scope")
    times = {case: datetime.strptime(case, "%Y%m%d%H") for case in CASES}
    _, observations, _, responses = audited_intervals(rain_directory(), [times[case] for case in READER_CASES])
    require(responses == manifest["cds_responses"], "Missing matching original precipitation responses")
    verify_staging(args.inputs, ancillary, receipts)
    regular = {file["request"]["date"]: file for file in (
        load(path) for path in FIXTURE.glob("*-lnsp.request.json"))}
    if args.handoff_dir:
        require(not args.handoff_dir.exists(), "Handoff output directory already exists")
    with tempfile.TemporaryDirectory(prefix="issue-264-") as temp:
        result = {}
        for case, analysis in times.items():
            work = Path(temp) / case
            work.mkdir()
            source = args.inputs / analysis.strftime("run-%d-%H")
            for name, hash_value in receipts["cases"][source.name].items():
                verify(source / name, hash_value)
            calc_receipt = manifest["vertical_replay"][source.name]
            verify(source / "fort.4", calc_receipt["namelist_sha256"])
            verify(source / "calc.log", calc_receipt["calc_log_sha256"])
            require(calc_receipt["calc_exit_code"] == 0
                    and "CONGRATULATIONS" in (source / "calc.log").read_text(),
                    f"Missing successful original calc_etadot execution: {case}")
            prepared, pv, packing = decode(source / "fort.15", analysis, {77: 137, 130: 137, 131: 137, 132: 137, 133: 137, 134: 1})
            raw, raw_pv, _ = decode(source / "fort.21", analysis, {77: 137})
            require(np.array_equal(pv, raw_pv), f"Raw and prepared PV differ: {case}")
            prep = compare_preparation(case, analysis, prepared, pv, packing, raw,
                                       regular_pressure(regular[analysis.date().isoformat()], analysis, pv),
                                       args, work)
            reader = {"state": "MISSING_PRECIPITATION_SUPPORT"}
            if case in READER_CASES:
                member = args.rain / f"flux{case}"
                compare_members(member, analysis, observations)
                slots = check_reader(case, analysis, args.reader_output / case, source, member, prior, replay)
                reader = {"state": "PASS", "slots": {key: {k: v for k, v in field.items()
                                                          if k != "max_abs_error_by_slot"}
                                                    for key, field in slots.items()}}
            surface_path = work / "surface.grib"
            missing = (source / "prepared.grib").read_bytes()
            surface_path.write_bytes(missing[(source / "fort.15").stat().st_size:])
            surface, _, _ = decode(surface_path, analysis, dict.fromkeys(SURFACE, 1))
            full = full_geometry(case, analysis, prepared, surface, pv, source, args, work) if case in READER_CASES else None
            result[case] = {"reader": reader, "preparation": prep,
                            "typed_full_grid": {"model_levels": 137, "interfaces": 138, "points": 2665}
                            if full is not None else None, "columns": {
                name: check_column(case, name, analysis, lon, lat, prepared, surface, pv, source, args, work, full)
                for name, (lon, lat) in COLUMNS.items()}}
            if case == READER_CASES[0]:
                result[case]["negative_controls"] = negative_controls(
                    args, work, source, regular[analysis.date().isoformat()], prior["cases"][case])
            print(case, reader["state"], prep["legacy_diagnostic"]["outside"], flush=True)
        if args.handoff_dir:
            publish_handoff(args.handoff_dir, Path(temp), prior, result)
    report = {"state": "PASS_BOUNDED_OFFLINE_HANDOFF", "eccodes": ec.codes_get_api_version(),
              "reader_manifest_sha256": DEPENDENCY["run-manifest.json"],
              "pinmconv_driver_sha256": GEOMETRY_ORACLE,
              "direct_column_scope": "pinned routine, distinct from reader execution",
              "cases": result}
    with args.report.open("x", encoding="utf-8", newline="\n") as output:
        json.dump(report, output, indent=2, allow_nan=False)
        output.write("\n")


def publish_handoff(destination, staged, reader, result):
    destination.mkdir()
    manifest = {}
    for case in READER_CASES:
        case_dir = destination / case
        case_dir.mkdir()
        hashes = {}
        for role in ("snapshot", "motion"):
            source = staged / case / f"full-{role}.json"
            target = case_dir / f"{role}.json"
            shutil.copyfile(source, target)
            hashes[role + "_sha256"] = digest(target)
        manifest[case] = {
            **hashes,
            "fort15_sha256": reader["cases"][case]["sha256"]["fort.15"],
            "reader_slots_sha256": reader["cases"][case]["sha256"]["complete.float32"],
            "shape": result[case]["typed_full_grid"],
        }
    # Consumers require this final receipt and all matching digests.
    write(destination / "manifest.json", {
        "pressure_representation": "same_fort15_parameter_134_pa",
        "original_reader_manifest_sha256": DEPENDENCY["run-manifest.json"],
        "cases": manifest,
    })


if __name__ == "__main__":
    main()
