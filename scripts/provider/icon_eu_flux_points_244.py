#!/usr/bin/env python3
"""Direct pinned-routine oracle for #244: ``dapoly`` point values from ICON-EU flux means.

Research tooling for issue #244 only. It builds no canonical snapshot and is not
imported by production code. Nothing here re-implements ``dapoly``: every point
value is produced by the unmodified ``disaggregation.dapoly`` of flex_extract
7.1.2 (``e0005c99``), loaded from its Git blob, and every edge record by the
unmodified ``EcFlexpart.deacc_fluxes``.

Three evidence sections are written to one JSON file:

``synthetic``
    Pinned ``dapoly`` on exact float64 sequences (constant, linear, cubic,
    quartic, diurnal sinusoid, abrupt change, spike, sign change, zeros and an
    unequal-interval control), each with an analytical expectation derived
    independently of the four weights (polynomial exactness, the quartic
    truncation term and the Fourier response ``(8 sin x - sin 2x) / (6x)``).
``deacc_fluxes``
    Pinned ``deacc_fluxes`` in pure-forecast mode on synthetic ECMWF-style
    GRIB1 accumulations of SSHF/SSR/EWSS/NSSS (hourly, three-hourly, and an
    out-of-domain mixed-cadence control). Pass-through wrappers record every
    ``dapoly`` call and every array the routine writes with its time label.
``real``
    Native-grid ICON-EU run-start averages (DWD Open Data, CC BY 4.0) decoded
    by ecCodes and by an independent libaec octet decoder, de-averaged with the
    #233 formula, and passed through pinned ``dapoly`` at every published
    boundary with a four-interval stencil. Statistics, full-grid output hashes
    and a compact frozen cell transcript are recorded.

Must run inside the pinned flex-extract oracle image (ecCodes Python bindings,
libaec, git). See docs/research/icon-eu-flux-point-reconstruction-244.md.
"""

import argparse
import datetime as dt
import hashlib
import inspect
import json
import math
import os
import shutil
import sys
import types

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "precipitation"))

import icon_eu_flux_audit as audit  # noqa: E402
import icon_eu_grib2_sections as sections  # noqa: E402
import icon_eu_precipitation_decision as octet_decoder  # noqa: E402
from flex_extract_member_trace import (  # noqa: E402
    FLEX_EXTRACT_BLOBS, FLEX_EXTRACT_PIN, extract_pinned_source)

EVIDENCE_SCHEMA = "flexpart-gpu.icon-eu-flux-points-evidence"
EVIDENCE_VERSION = 1
DISAGGREGATION_PATH = "Source/Python/Mods/disaggregation.py"
FIELDS = ("ASHFL_S", "ASOB_S", "AUMFL_S", "AVMFL_S")
# #233 sign normalization to the canonical convention, applied to interval means.
CANONICAL_SIGN = {"ASHFL_S": -1.0, "ASOB_S": 1.0, "AUMFL_S": 1.0, "AVMFL_S": 1.0}
MAIN_CYCLE = "2026121500"
INTERMEDIATE_CYCLE = "2026121503"
# Grid identity of every flux and coordinate message (octets, template 3.101).
NATIVE_GRID = {"template": 101, "number_of_points": 768608, "number_of_grid_used": 62,
               "number_of_grid_in_reference": 1,
               "uuid_of_horizontal_grid": "832c1507fbc73eb384139890094d2c60"}
# dapoly weights as published in disaggregation.py:97-100, used only to state
# the message-level error propagation; the oracle values come from the routine.
DAPOLY_WEIGHTS = (-1.0 / 12.0, 7.0 / 12.0, 7.0 / 12.0, -1.0 / 12.0)
# Coefficients of t_j*A_j for the five run-start averages of one stencil:
# c_j = w_(j-1) - w_j (w_-1 = w_4 = 0), the five-point derivative stencil.
AVERAGE_COEFFICIENTS = (1.0 / 12.0, -8.0 / 12.0, 0.0, 8.0 / 12.0, -1.0 / 12.0)
DECODER_RELATIVE_TOLERANCE = 1.0e-9
DECODER_ABSOLUTE_TOLERANCE = 1.0e-12
# Eastern-edge band of the #233 finding, located on the native grid.
EDGE_LATITUDES_DEG = (68.0, 70.0)
EDGE_LONGITUDE_MARGIN_DEG = 0.5
EDGE_LATITUDE_BIN_DEG = 0.25
# Location of the #233 regular lat-lon violations (three easternmost columns,
# 62.375-62.5 E, 68.0-69.9375 N), widened by half a 0.0625 deg cell.
BOX_233_LAT_DEG = (68.0 - 0.03125, 69.9375 + 0.03125)
BOX_233_LON_DEG = (62.375 - 0.03125, 62.5 + 0.03125)
CONTROL_CELLS = {
    "vienna_land": (48.21, 16.37),
    "north_sea": (54.5, 4.0),
    "alps": (46.5, 10.0),
    "madrid_land": (40.4, -3.7),
    "ionian_sea": (37.0, 19.0),
    "polar_interior_69n_55e": (69.0, 55.0),
    "box_233_eastern_columns": (69.0, 62.4375),
}

# deacc_fluxes trace: 3 x 3 regular grid, one analytical series per node.
TRACE_PPID = "4242"
TRACE_BASE = dt.datetime(2023, 11, 1, 0)
TRACE_PARAMS = {"SSHF": 146, "SSR": 176, "EWSS": 180, "NSSS": 181}
TRACE_NX = 3
TRACE_NY = 3
TRACE_BITS = 24
TRACE_VARIANTS = {
    "hourly": {"dtime": 1, "steps": list(range(0, 13))},
    "three_hourly": {"dtime": 3, "steps": list(range(0, 25, 3))},
    # Out of domain: flex_extract always retrieves 0/to/accmaxstep/by/dtime
    # (EcFlexpart.py:323-330); this control shows what the unmodified routine
    # does when a cadence change is fed to it anyway.
    "mixed_cadence_control": {"dtime": 1, "steps": [0, 1, 2, 3, 4, 5, 6, 9, 12]},
}
DIURNAL_PERIOD_H = 24.0


class OracleError(RuntimeError):
    """Missing, inconsistent or unverified evidence; never a pass."""


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    with open(path, "rb") as handle:
        return sha256_bytes(handle.read())


def array_sha256(values):
    return sha256_bytes(np.ascontiguousarray(values, dtype="<f8").tobytes())


def git(git_dir, *args):
    import subprocess  # noqa: PLC0415
    env = dict(os.environ, GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="safe.directory",
               GIT_CONFIG_VALUE_0="*")
    return subprocess.run(["git", "-C", git_dir] + list(args), check=True,
                          capture_output=True, env=env).stdout


def load_pinned_dapoly(git_dir):
    """Execute the unmodified pinned disaggregation module from the Git object store."""
    if git(git_dir, "rev-parse", FLEX_EXTRACT_PIN + "^{commit}").decode().strip() != FLEX_EXTRACT_PIN:
        raise OracleError("flex_extract pin does not resolve")
    listed = git(git_dir, "ls-tree", FLEX_EXTRACT_PIN, DISAGGREGATION_PATH).decode().split()
    if len(listed) < 3 or listed[2] != FLEX_EXTRACT_BLOBS[DISAGGREGATION_PATH]:
        raise OracleError("unexpected disaggregation.py blob")
    source = git(git_dir, "show", FLEX_EXTRACT_PIN + ":" + DISAGGREGATION_PATH)
    module = types.ModuleType("disaggregation")
    module.__file__ = DISAGGREGATION_PATH
    exec(compile(source, DISAGGREGATION_PATH, "exec"), module.__dict__)
    return module.dapoly, sha256_bytes(source)


# --------------------------------------------------------------------------- analytics


def sinusoid_gain(x):
    """Fourier response of the dapoly point value to cos(w t) for x = w*Delta.

    Derived from exact interval means of cos over the four intervals, not from
    the weights: (8 sin x - sin 2x) / (6x) = 1 - x^4/30 + O(x^6).
    """
    return (8.0 * math.sin(x) - math.sin(2.0 * x)) / (6.0 * x)


def polynomial_mean(coefficients, start, end):
    """Exact mean of sum(c_k t^k) over [start, end]."""
    total = 0.0
    for power, coefficient in enumerate(coefficients):
        total += coefficient * (end ** (power + 1) - start ** (power + 1)) / (power + 1)
    return total / (end - start)


def polynomial_value(coefficients, moment):
    return sum(c * moment ** k for k, c in enumerate(coefficients))


def cosine_mean(amplitude, omega, phase, start, end):
    return amplitude * (math.sin(omega * end + phase) - math.sin(omega * start + phase)) / (omega * (end - start))


def synthetic_cases():
    """Return (id, interval edges in hours, means, analytical expectation, basis)."""
    cases = []
    centre = 30.0

    def stencil(delta):
        return [(centre + k * delta, centre + (k + 1) * delta) for k in (-2, -1, 0, 1)]

    for delta in (1.0, 3.0):
        edges = stencil(delta)
        cases.append((f"constant_dt{int(delta)}h", edges, [137.25] * 4, 137.25,
                      "weights sum to one; exact for constants"))
        linear = (-40.0, 2.5)
        cases.append((f"linear_dt{int(delta)}h", edges, [polynomial_mean(linear, a, b) for a, b in edges],
                      polynomial_value(linear, centre), "exact for polynomials of degree <= 3"))
        cubic = (5.0, -0.7, 0.03, 0.0004)
        cases.append((f"cubic_dt{int(delta)}h", edges, [polynomial_mean(cubic, a, b) for a, b in edges],
                      polynomial_value(cubic, centre), "exact for polynomials of degree <= 3"))
        # f = (t - centre)^4: interval means 31/5, 1/5, 1/5, 31/5 times delta^4.
        means = [((b - centre) ** 5 - (a - centre) ** 5) / (5.0 * (b - a)) for a, b in edges]
        cases.append((f"quartic_dt{int(delta)}h", edges, means, -0.8 * delta ** 4,
                      "truncation term -(Delta^4/30) f'''' = -0.8 Delta^4 for (t-T)^4; true value 0"))
    for delta in (1.0, 3.0, 6.0):
        edges = stencil(delta)
        omega = 2.0 * math.pi / DIURNAL_PERIOD_H
        amplitude, phase = 250.0, 0.4
        means = [cosine_mean(amplitude, omega, phase, a, b) for a, b in edges]
        expected = amplitude * sinusoid_gain(omega * delta) * math.cos(omega * centre + phase)
        cases.append((f"diurnal_dt{int(delta)}h", edges, means, expected,
                      "Fourier response A*G(w*Delta)*cos(w*T+phi), G(x)=(8 sin x - sin 2x)/(6x); "
                      f"true value {amplitude * math.cos(omega * centre + phase)!r}"))
    edges = stencil(1.0)
    for label, means, expected, basis in (
            ("step_up_centred", [0.0, 0.0, 400.0, 400.0], 200.0, "symmetric step: centred value 1/2 of the jump"),
            ("step_up_late", [0.0, 0.0, 0.0, 400.0], -400.0 / 12.0, "undershoot -M/12 from non-negative means"),
            ("step_down_early", [400.0, 0.0, 0.0, 0.0], -400.0 / 12.0, "undershoot -M/12 from non-negative means"),
            ("plateau", [0.0, 400.0, 400.0, 0.0], 400.0 * 14.0 / 12.0, "largest overshoot 7/6 M above the largest mean"),
            ("valley", [400.0, 0.0, 0.0, 400.0], -400.0 * 2.0 / 12.0, "largest undershoot -M/6 from means in [0, M]"),
            ("spike_left", [0.0, 400.0, 0.0, 0.0], 400.0 * 7.0 / 12.0, "isolated non-zero mean enters with weight 7/12"),
            ("sign_change_antisymmetric", [-0.05, -0.02, 0.02, 0.05], 0.0, "antisymmetric means give exactly zero"),
            ("zeros", [0.0, 0.0, 0.0, 0.0], 0.0, "zero means give zero")):
        cases.append((label, edges, means, expected, basis))
    # Unequal intervals (78 -> 81 h change): dapoly is no longer exact for a line.
    edges = [(76.0, 77.0), (77.0, 78.0), (78.0, 81.0), (81.0, 84.0)]
    linear = (0.0, 1.0)
    cases.append(("unequal_1_1_3_3h_linear_control", edges,
                  [polynomial_mean(linear, a, b) for a, b in edges], 78.0,
                  "true value f(78)=78; equal-interval exactness does not hold, the pinned output differs"))
    return cases


def synthetic_section(dapoly):
    rows = []
    for case_id, edges, means, expected, basis in synthetic_cases():
        inputs = [np.array([value], dtype=np.float64) for value in means]
        output = float(dapoly([a.copy() for a in inputs])[0])
        rows.append({
            "id": case_id,
            "interval_edges_h": [list(edge) for edge in edges],
            "means": [float(v) for v in means],
            "pinned_output": output,
            "analytical_expectation": float(expected),
            "absolute_difference": abs(output - float(expected)),
            "basis": basis,
        })
    return rows


# --------------------------------------------------------------------------- deacc_fluxes trace


def trace_series(node, step_count, delta):
    """Interval means (W m-2 or N m-2) per node for one trace variant."""
    centres = [(k + 0.5) * delta for k in range(step_count)]
    omega = 2.0 * math.pi / DIURNAL_PERIOD_H
    if node == 0:
        return [120.0] * step_count
    if node == 1:
        return [polynomial_mean((-30.0, 4.0), k * delta, (k + 1) * delta) for k in range(step_count)]
    if node == 2:
        return [polynomial_mean((2.0, 0.5, -0.06, 0.002), k * delta, (k + 1) * delta) for k in range(step_count)]
    if node == 3:
        return [cosine_mean(300.0, omega, -2.0, k * delta, (k + 1) * delta) for k in range(step_count)]
    if node == 4:
        return [0.0 if c < step_count * delta / 2 else 250.0 for c in centres]
    if node == 5:
        return [250.0 if k == step_count // 2 else 0.0 for k in range(step_count)]
    if node == 6:
        return [-0.4 + 0.1 * k for k in range(step_count)]
    if node == 7:
        return [0.0] * step_count
    return [0.25 * (-1.0) ** k for k in range(step_count)]


def write_trace_inputs(input_dir, variant):
    from eccodes import (codes_grib_new_from_samples, codes_release, codes_set,  # noqa: PLC0415
                         codes_set_values, codes_write)
    steps, delta = variant["steps"], variant["dtime"]
    intervals = [(a, b) for a, b in zip(steps, steps[1:])]
    means = {}
    for name, param in TRACE_PARAMS.items():
        scale = 1.0 if name in ("SSHF", "SSR") else 0.004
        means[name] = {node: [scale * v for v in trace_series(node, len(intervals), 1.0)]
                       for node in range(TRACE_NX * TRACE_NY)}
    # The trace series are defined per interval index; the analytic shapes use
    # the hourly interval index so that the edge structure, not the shape, is tested.
    path = os.path.join(input_dir, "FCOG_acc_SL.{}.{}.1".format(TRACE_BASE.strftime("%Y%m%d%H"), TRACE_PPID))
    with open(path, "wb") as handle:
        for index, step in enumerate(steps):
            for name, param in TRACE_PARAMS.items():
                accumulated = []
                for node in range(TRACE_NX * TRACE_NY):
                    # ECMWF accumulation since forecast start in J m-2 (N m-2 s).
                    accumulated.append(3600.0 * sum(means[name][node][k] * (intervals[k][1] - intervals[k][0])
                                                    for k in range(index)))
                gid = codes_grib_new_from_samples("regular_ll_sfc_grib1")
                codes_set(gid, "centre", 98)
                codes_set(gid, "table2Version", 128)
                codes_set(gid, "indicatorOfParameter", param)
                codes_set(gid, "Ni", TRACE_NX)
                codes_set(gid, "Nj", TRACE_NY)
                codes_set(gid, "latitudeOfFirstGridPointInDegrees", 52.0)
                codes_set(gid, "longitudeOfFirstGridPointInDegrees", 10.0)
                codes_set(gid, "latitudeOfLastGridPointInDegrees", 50.0)
                codes_set(gid, "longitudeOfLastGridPointInDegrees", 12.0)
                codes_set(gid, "iDirectionIncrementInDegrees", 1.0)
                codes_set(gid, "jDirectionIncrementInDegrees", 1.0)
                codes_set(gid, "dataDate", int(TRACE_BASE.strftime("%Y%m%d")))
                codes_set(gid, "dataTime", TRACE_BASE.hour * 100)
                codes_set(gid, "step", step)
                codes_set(gid, "bitsPerValue", TRACE_BITS)
                codes_set_values(gid, np.array(accumulated, dtype=np.float64))
                codes_write(gid, handle)
                codes_release(gid)
    return path, intervals, means


class TraceRecorder:
    """Observes the original routine; arguments and results pass through unchanged."""

    def __init__(self):
        self.dapoly_calls = []
        self.writes = []
        self._pending_values = None

    @staticmethod
    def _frame():
        frame = inspect.currentframe().f_back.f_back
        while frame is not None and frame.f_code.co_name != "deacc_fluxes":
            frame = frame.f_back
        if frame is None:
            raise OracleError("instrumentation called outside deacc_fluxes")
        return frame.f_locals

    def _state(self, with_series=False):
        local = self._frame()
        param = local.get("parId")
        state = {"paramId": param, "read_step_h": local.get("step"),
                 "t_dt": str(local.get("t_dt")), "t_m2dt": str(local.get("t_m2dt"))}
        if with_series:
            state["deac_vals"] = [[float(v) for v in a] for a in local.get("deac_vals", {}).get(param, [])]
        return state

    def wrap_dapoly(self, original):
        def dapoly(alist):
            state = self._state()
            before = [[float(v) for v in a] for a in alist]
            result = original(alist)
            self.dapoly_calls.append({"caller": state, "inputs": before,
                                      "result": [float(v) for v in result]})
            return result
        return dapoly

    def wrap_set_values(self, original):
        def codes_set_values(gid, values):
            self._pending_values = [float(v) for v in values]
            return original(gid, values)
        return codes_set_values

    def wrap_write(self, original):
        from eccodes import codes_get  # noqa: PLC0415

        def codes_write(gid, handle):
            state = self._state(with_series=True)
            self.writes.append({
                "file": os.path.basename(handle.name),
                "paramId": state["paramId"],
                "read_step_h": state["read_step_h"],
                "deac_vals_at_write": state["deac_vals"],
                "stepRange": codes_get(gid, "stepRange", str),
                "dataDate": codes_get(gid, "dataDate"),
                "dataTime": codes_get(gid, "dataTime"),
                "values_set": self._pending_values,
            })
            return original(gid, handle)
        return codes_write


def run_deacc_trace(source_root, name, variant, work_dir):
    python_root = os.path.join(source_root, "Source", "Python")
    if python_root not in sys.path:
        sys.path.insert(0, python_root)
    import eccodes  # noqa: PLC0415
    from Classes import EcFlexpart as ec_module  # noqa: PLC0415
    from Classes.UioFiles import UioFiles  # noqa: PLC0415

    if os.path.exists(work_dir):
        shutil.rmtree(work_dir)
    input_dir = os.path.join(work_dir, "input")
    os.makedirs(input_dir)
    input_path, intervals, means = write_trace_inputs(input_dir, variant)
    input_sha256 = sha256_file(input_path)
    control = types.SimpleNamespace(
        rrint=0, purefc=1, marsclass="OD", dtime=str(variant["dtime"]), basetime=None,
        start_date=TRACE_BASE.strftime("%Y%m%d"), end_date=TRACE_BASE.strftime("%Y%m%d"),
        maxstep=variant["steps"][-1], accmaxstep=str(variant["steps"][-1]), inputdir=input_dir)
    flexpart = ec_module.EcFlexpart.__new__(ec_module.EcFlexpart)
    flexpart.params = {"OG_acc_SL": ["SSHF/SSR/EWSS/NSSS", "SFC", "1", "1.0/1.0"]}
    flexpart.number = "OFF"

    recorder = TraceRecorder()
    # deacc_fluxes imports these names from eccodes at call time, so the
    # module attributes are the ones it uses.
    saved = (ec_module.disaggregation.dapoly, None, eccodes.codes_set_values, eccodes.codes_write)
    ec_module.disaggregation.dapoly = recorder.wrap_dapoly(saved[0])
    eccodes.codes_set_values = recorder.wrap_set_values(saved[2])
    eccodes.codes_write = recorder.wrap_write(saved[3])
    # The routine's log prints absolute output paths, so it stays a run artifact
    # and is not hashed into the evidence.
    log_path = os.path.join(work_dir, "deacc_fluxes.log")
    stdout = sys.stdout
    try:
        with open(log_path, "w") as log:
            sys.stdout = log
            flexpart.deacc_fluxes(UioFiles(input_dir, "*OG_acc_SL*." + TRACE_PPID + ".*"), control)
    finally:
        sys.stdout = stdout
        ec_module.disaggregation.dapoly = saved[0]
        eccodes.codes_set_values = saved[2]
        eccodes.codes_write = saved[3]
    return {
        "control": {k: v for k, v in vars(control).items() if k != "inputdir"},
        "input_sha256": input_sha256,
        "interval_edges_h": [list(i) for i in intervals],
        "interval_means": {name: {str(node): series for node, series in nodes.items()}
                           for name, nodes in means.items()},
        "dapoly_calls": recorder.dapoly_calls,
        "writes": recorder.writes,
        "edge_records": classify_trace_writes(recorder, variant),
    }


def interval_of_entry(steps, read_step, length, position):
    """Physical interval of position ``position`` in a deac_vals list of ``length`` entries.

    The list holds the de-accumulated means of the last ``length`` messages read
    up to ``read_step`` (EcFlexpart.py:1134-1143); the entry of step 0 is the
    fabricated zero ``A(0)/dtime`` with no physical interval.
    """
    message = steps.index(read_step) - (length - 1 - position)
    if message == 0:
        return None
    return [steps[message - 1], steps[message]]


def classify_trace_writes(recorder, variant):
    """Identify each written array by exact equality with recorded quantities.

    For every record the routine writes, report the time label it gives
    (``stepRange``) and what the array is: one de-accumulated interval mean
    (with its physical interval) or a dapoly result (with the boundary at the
    centre of its four input intervals). Nothing is recomputed.
    """
    steps = variant["steps"]
    rows = []
    for write in recorder.writes:
        label_h = int(write["stepRange"].split("-")[-1])
        values = write["values_set"]
        row = {"paramId": write["paramId"], "label_h": label_h, "file": write["file"],
               "read_step_h": write["read_step_h"], "identity": "unclassified"}
        for call in recorder.dapoly_calls:
            if call["caller"]["paramId"] == write["paramId"] and call["result"] == values:
                index = steps.index(call["caller"]["read_step_h"])
                row.update({"identity": "dapoly_result", "dapoly_centre_h": steps[index - 2],
                            "dapoly_input_intervals_h": [
                                interval_of_entry(steps, call["caller"]["read_step_h"], 4, p) for p in range(4)]})
                break
        if row["identity"] == "unclassified":
            series = write["deac_vals_at_write"]
            for position, mean in enumerate(series):
                if mean == values:
                    row.update({"identity": "interval_mean",
                                "interval_h": interval_of_entry(steps, write["read_step_h"], len(series), position)})
                    break
        rows.append(row)
    return rows


def deacc_section(source_root, work_root):
    return {name: run_deacc_trace(source_root, name, variant, os.path.join(work_root, name))
            for name, variant in TRACE_VARIANTS.items()}


# --------------------------------------------------------------------------- real ICON data


def read_manifest(sample):
    path = os.path.join(sample, "retrieval-manifest.json")
    # Hashes are LF-canonical (repository convention for fixture text); the
    # fetcher may have written CRLF on Windows.
    with open(path, "rb") as handle:
        raw = handle.read().replace(b"\r\n", b"\n")
    manifest = json.loads(raw)
    with open(os.path.join(sample, "sample-request.json"), "rb") as handle:
        request = handle.read().replace(b"\r\n", b"\n")
    if sha256_bytes(request) != manifest["request_sha256"]:
        raise OracleError(f"{sample}: request does not match its manifest")
    return manifest, sha256_bytes(raw), manifest["request_sha256"]


def message_bytes(sample, manifest, cycle, variable, step):
    relative = f"{cycle}/{variable}/PT{step:03d}H00M.grib2"
    entry = [f for f in manifest["files"] if f["path"] == relative]
    if len(entry) != 1:
        raise OracleError(f"{relative}: not exactly one manifest entry")
    with open(os.path.join(sample, relative), "rb") as handle:
        data = handle.read()
    if sha256_bytes(data) != entry[0]["grib2_sha256"] or len(data) != entry[0]["grib2_bytes"]:
        raise OracleError(f"{relative}: bytes differ from the retrieval manifest")
    return data, entry[0]["grib2_sha256"]


def decode_message(data, libaec, eccodes):
    """Values by ecCodes and by the independent octet reader plus libaec; must agree."""
    messages = sections.split_messages(data)
    if len(messages) != 1:
        raise OracleError("expected exactly one GRIB message per file")
    message = messages[0]
    parsed = sections.parse(message)
    grid = parsed["grid"]
    if {k: grid.get(k) for k in NATIVE_GRID} != NATIVE_GRID:
        raise OracleError(f"unexpected horizontal grid {grid}")
    rep = parsed["representation"]
    integers = octet_decoder.decode_integers(message, libaec, np)
    independent = (rep["reference_value"] / 10.0 ** rep["decimal_scale_factor"]
                   + integers.astype(np.float64) * (2.0 ** rep["binary_scale_factor"]
                                                    / 10.0 ** rep["decimal_scale_factor"]))
    handle = eccodes.codes_new_from_message(message)
    try:
        values = np.asarray(eccodes.codes_get_double_array(handle, "values"), dtype=np.float64)
        keys = {k: eccodes.codes_get(handle, k) for k in ("binaryScaleFactor", "decimalScaleFactor",
                                                           "bitsPerValue", "referenceValue",
                                                           "numberOfDataPoints")}
    finally:
        eccodes.codes_release(handle)
    if (keys["binaryScaleFactor"] != rep["binary_scale_factor"]
            or keys["decimalScaleFactor"] != rep["decimal_scale_factor"]
            or keys["bitsPerValue"] != rep["bits_per_value"]
            or keys["referenceValue"] != rep["reference_value"]
            or keys["numberOfDataPoints"] != grid["number_of_points"]):
        raise OracleError("ecCodes keys differ from the octet reader")
    difference = np.abs(values - independent)
    limit = DECODER_ABSOLUTE_TOLERANCE + DECODER_RELATIVE_TOLERANCE * np.abs(independent)
    if values.shape != independent.shape or not np.all(difference <= limit) or not np.isfinite(values).all():
        raise OracleError("ecCodes and the independent libaec decoder disagree")
    return parsed, values, float(difference.max())


def load_coordinates(sample, libaec, eccodes):
    manifest, manifest_sha, request_sha = read_manifest(sample)
    cycle = json.load(open(os.path.join(sample, "sample-request.json")))["cycle"]
    coordinates = {}
    for variable in ("CLAT", "CLON"):
        data, digest = message_bytes(sample, manifest, cycle, variable, 0)
        _, values, _ = decode_message(data, libaec, eccodes)
        coordinates[variable] = values
    lat, lon = coordinates["CLAT"], coordinates["CLON"]
    if lat.min() < -90 or lat.max() > 90:
        raise OracleError("implausible cell latitudes")
    return lat, np.where(lon > 180.0, lon - 360.0, lon), {
        "manifest_sha256": manifest_sha, "request_sha256": request_sha, "cycle": cycle,
        "lat_range_deg": [float(lat.min()), float(lat.max())],
        "lon_range_deg": [float(lon.min()), float(lon.max())]}


def schedule(manifest, cycle, variable):
    steps = sorted(int(f["path"].split("/PT")[1][:3]) for f in manifest["files"]
                   if f["path"].startswith(f"{cycle}/{variable}/"))
    return steps


def classify_boundary(cycle_steps, boundary, complete_cycle=True):
    """Temporal class of a published boundary in one cycle (#244 decision rule).

    ``cycle_steps`` are the octet-verified published leads of the sample. With
    ``complete_cycle`` they start at the run start and end at the last
    published lead; otherwise the sample is a window and its edges have no
    stencil inside the sample. Returns (class, stencil steps or None).
    """
    if boundary not in cycle_steps:
        return "not_published", None
    index = cycle_steps.index(boundary)
    if not complete_cycle and (index < 2 or index > len(cycle_steps) - 3):
        return "outside_sample_window", None
    if boundary == 0:
        return "run_start", None
    if index < 2:
        return "first_boundary", None
    if index > len(cycle_steps) - 3:
        return "last_boundaries", None
    stencil = cycle_steps[index - 2:index + 3]
    lengths = {b - a for a, b in zip(stencil, stencil[1:])}
    if len(lengths) != 1:
        return "cadence_change", stencil
    return "interior_uniform", stencil


def point_bound(stencil, errors):
    """Message-level packing bound of one dapoly point value (equal intervals only)."""
    delta = stencil[1] - stencil[0]
    return sum(abs(c) * t * e for c, t, e in zip(AVERAGE_COEFFICIENTS, stencil, errors)) / delta


def naive_bound(stencil, errors):
    """Sum of |w_k| times interval bounds, treating the four means as independent."""
    bounds = [audit.quantization_bound(a, errors[i], b, errors[i + 1])
              for i, (a, b) in enumerate(zip(stencil, stencil[1:]))]
    return sum(abs(w) * b for w, b in zip(DAPOLY_WEIGHTS, bounds))


def edge_band_mask(lat, lon):
    """Cells within EDGE_LONGITUDE_MARGIN_DEG of the easternmost cell per latitude bin, 68-70 N."""
    mask = np.zeros(lat.shape, dtype=bool)
    lower = EDGE_LATITUDES_DEG[0]
    while lower < EDGE_LATITUDES_DEG[1]:
        band = (lat >= lower) & (lat < lower + EDGE_LATITUDE_BIN_DEG)
        if band.any():
            mask |= band & (lon >= lon[band].max() - EDGE_LONGITUDE_MARGIN_DEG)
        lower += EDGE_LATITUDE_BIN_DEG
    return mask


def nearest_cell(lat, lon, target):
    lat0, lon0 = target
    distance = (lat - lat0) ** 2 + ((lon - lon0) * math.cos(math.radians(lat0))) ** 2
    return int(np.argmin(distance))


class FieldSeries:
    """Decoded run-start averages of one field and cycle, with per-message metadata."""

    def __init__(self, sample, manifest, cycle, variable, libaec, eccodes):
        self.cycle = cycle
        self.variable = variable
        self.steps = schedule(manifest, cycle, variable)
        self.averages = {}
        self.messages = []
        moment = audit.cycle_time(cycle)
        for step in self.steps:
            data, digest = message_bytes(sample, manifest, cycle, variable, step)
            parsed, values, decoder_difference = decode_message(data, libaec, eccodes)
            problems = audit.identity_problems(parsed, variable, moment, step)
            if problems:
                raise OracleError(f"{cycle} {variable} {step}: {problems}")
            rep = parsed["representation"]
            if rep["template"] != 42:
                raise OracleError("packing template is not 5.42")
            if step == 0 and np.any(values != 0.0):
                raise OracleError(f"{cycle} {variable}: step 0 is not exactly zero")
            self.averages[step] = values
            self.messages.append({
                "cycle": cycle, "variable": variable, "step_h": step, "grib2_sha256": digest,
                "reference_value": rep["reference_value"], "binary_scale_factor": rep["binary_scale_factor"],
                "decimal_scale_factor": rep["decimal_scale_factor"], "bits_per_value": rep["bits_per_value"],
                "packing_error_bound": audit.packing_error_bound(rep),
                "decoder_max_abs_difference": decoder_difference,
                "values_sha256_f8le": array_sha256(values),
            })
        self.errors = {m["step_h"]: m["packing_error_bound"] for m in self.messages}

    def interval_mean(self, start, end, sign=1.0):
        mean = audit.interval_mean(start, self.averages[start], end, self.averages[end])
        return sign * mean


def night_masks(lat, lon, cycle, steps):
    moment = audit.cycle_time(cycle)
    return {(a, b): audit.night_mask(lat, lon, moment, a, b) for a, b in zip(steps, steps[1:])}


def box_233_mask(lat, lon):
    return ((lat >= BOX_233_LAT_DEG[0]) & (lat <= BOX_233_LAT_DEG[1])
            & (lon >= BOX_233_LON_DEG[0]) & (lon <= BOX_233_LON_DEG[1]))


def asob_interval_checks(series, nights, regions):
    """#233 rule 5 on the native grid, per interval, with region maxima of |mean|/bound."""
    rows = []
    for a, b in zip(series.steps, series.steps[1:]):
        mean = series.interval_mean(a, b)
        bound = audit.quantization_bound(a, series.errors[a], b, series.errors[b])
        below = audit.below(mean, bound)
        night_outside = audit.beyond(mean, bound) & nights[(a, b)]
        rows.append({"start_h": a, "end_h": b, "interval_bound": bound,
                     "below_minus_bound_cells": int(below.sum()),
                     "night_cells": int(nights[(a, b)].sum()),
                     "night_beyond_bound_cells": int(night_outside.sum()),
                     "min": float(mean.min()),
                     "max_abs_over_bound": {name: float(np.abs(mean[mask]).max() / bound)
                                            for name, mask in regions.items()},
                     "night_fraction": {name: float(nights[(a, b)][mask].mean()) for name, mask in regions.items()},
                     "rejected": bool(below.any() or night_outside.any()),
                     "_mask": below | night_outside})
    return rows


def real_section(flux_sample, coordinate_sample, dapoly, libaec, eccodes):
    lat, lon, coordinate_meta = load_coordinates(coordinate_sample, libaec, eccodes)
    manifest, manifest_sha, request_sha = read_manifest(flux_sample)
    edge = edge_band_mask(lat, lon)
    box = box_233_mask(lat, lon)
    selected = {name: nearest_cell(lat, lon, target) for name, target in CONTROL_CELLS.items()}
    edge_indices = np.flatnonzero(edge)
    for position, index in enumerate(edge_indices[np.argsort(lat[edge_indices])][::max(1, len(edge_indices) // 4)][:4]):
        selected[f"eastern_edge_{position}"] = int(index)
    result = {
        "inputs": {"flux_manifest_sha256": manifest_sha, "flux_request_sha256": request_sha,
                   "coordinates": coordinate_meta, "grid": NATIVE_GRID,
                   "edge_band": {"latitudes_deg": list(EDGE_LATITUDES_DEG),
                                 "longitude_margin_deg": EDGE_LONGITUDE_MARGIN_DEG,
                                 "latitude_bin_deg": EDGE_LATITUDE_BIN_DEG,
                                 "cells": int(edge.sum()),
                                 "lon_range_deg": [float(lon[edge].min()), float(lon[edge].max())]},
                   "box_233": {"lat_deg": list(BOX_233_LAT_DEG), "lon_deg": list(BOX_233_LON_DEG),
                               "cells": int(box.sum())}},
        "schedules": {}, "messages": [], "points": [], "asob_interval_checks": {},
        "operation_order": {}, "cells": {},
    }
    stencil_cache = {}
    for cycle in (MAIN_CYCLE, INTERMEDIATE_CYCLE):
        cycle_steps = None
        nights = None
        for variable in FIELDS:
            series = FieldSeries(flux_sample, manifest, cycle, variable, libaec, eccodes)
            if cycle_steps is None:
                cycle_steps = series.steps
                result["schedules"][cycle] = cycle_steps
                nights = night_masks(lat, lon, cycle, cycle_steps)
            elif series.steps != cycle_steps:
                raise OracleError(f"{cycle}: field schedules differ")
            result["messages"].extend(series.messages)
            sign = CANONICAL_SIGN[variable]
            rejected_intervals = {}
            if variable == "ASOB_S":
                checks = asob_interval_checks(series, nights, {"edge_band": edge, "box_233": box})
                rejected_intervals = {(r["start_h"], r["end_h"]): r.pop("_mask") for r in checks}
                result["asob_interval_checks"][cycle] = checks
            means = {(a, b): series.interval_mean(a, b, sign) for a, b in zip(cycle_steps, cycle_steps[1:])}
            if variable in ("AUMFL_S", "AVMFL_S"):
                stencil_cache[(cycle, variable)] = means
            for boundary in cycle_steps:
                temporal_class, stencil = classify_boundary(cycle_steps, boundary, cycle == MAIN_CYCLE)
                row = {"cycle": cycle, "field": variable, "boundary_h": boundary, "class": temporal_class}
                if stencil is None:
                    result["points"].append(row)
                    continue
                intervals = list(zip(stencil, stencil[1:]))
                inputs = [means[i] for i in intervals]
                output = dapoly([m.copy() for m in inputs])
                errors = [series.errors[s] for s in stencil]
                row.update({
                    "stencil_steps_h": stencil,
                    "interval_lengths_h": [b - a for a, b in intervals],
                    "output_sha256_f8le": array_sha256(output),
                    "min": float(output.min()), "max": float(output.max()),
                })
                if temporal_class == "interior_uniform":
                    bound = point_bound(stencil, errors)
                    correction = output - 0.5 * (inputs[1] + inputs[2])
                    low = np.minimum.reduce(inputs)
                    high = np.maximum.reduce(inputs)
                    row.update({
                        "point_bound": bound,
                        "naive_interval_weight_bound": naive_bound(stencil, errors),
                        "interval_bounds": [audit.quantization_bound(a, series.errors[a], b, series.errors[b])
                                            for a, b in intervals],
                        "max_abs_correction_vs_mean_of_adjacent": float(np.abs(correction).max()),
                        "fraction_correction_within_point_bound": float(np.mean(np.abs(correction) <= bound)),
                        "cells_above_stencil_max_plus_bound": int((output > high + bound).sum()),
                        "cells_below_stencil_min_minus_bound": int((output < low - bound).sum()),
                    })
                    if variable == "ASOB_S":
                        night_stencil = np.logical_and.reduce([nights[i] for i in intervals])
                        contaminated = np.logical_or.reduce([rejected_intervals[i] for i in intervals])
                        night_values = np.abs(output[night_stencil])
                        clipped_inputs = [np.where((m < 0.0) & (m >= -audit.quantization_bound(
                            a, series.errors[a], b, series.errors[b])), 0.0, m) for m, (a, b) in zip(inputs, intervals)]
                        clipped_output = dapoly([m.copy() for m in clipped_inputs])
                        row.update({
                            "negative_cells": int((output < 0.0).sum()),
                            "below_minus_point_bound_cells": int(audit.below(output, bound).sum()),
                            "below_minus_point_bound_outside_night_stencil": int(
                                (audit.below(output, bound) & ~night_stencil).sum()),
                            "night_stencil_cells": int(night_stencil.sum()),
                            "night_stencil_beyond_point_bound_cells": int(
                                audit.beyond(output, bound)[night_stencil].sum()),
                            "night_stencil_max_abs_over_point_bound": (
                                float(night_values.max() / bound) if night_values.size else None),
                            "stencil_contains_rejected_interval_cells": int(contaminated.sum()),
                            "edge_band_contaminated_cells": int((contaminated & edge).sum()),
                            "max_abs_difference_clip_before_dapoly": float(np.abs(clipped_output - output).max()),
                        })
                    if variable == "ASHFL_S":
                        raw = dapoly([series.interval_mean(a, b).copy() for a, b in intervals])
                        row["negation_commutes_bitwise"] = bool(np.array_equal(-raw, output))
                    if variable == "AVMFL_S":
                        east = stencil_cache[(cycle, "AUMFL_S")]
                        east_inputs = [east[i] for i in intervals]
                        east_point = dapoly([m.copy() for m in east_inputs])
                        magnitude_first = dapoly([np.hypot(e, n) for e, n in zip(east_inputs, inputs)])
                        component_first = np.hypot(east_point, output)
                        row["stress_magnitude"] = {
                            "component_first_output_sha256_f8le": array_sha256(component_first),
                            "max_abs_difference_magnitude_first": float(np.abs(magnitude_first - component_first).max()),
                            "p99_abs_difference_magnitude_first": float(np.quantile(np.abs(magnitude_first - component_first), 0.99)),
                        }
                elif temporal_class == "cadence_change":
                    row["note"] = "diagnostic only: unequal interval lengths, rejected by the #244 rule"
                result["points"].append(row)
            for name, index in selected.items():
                cell = result["cells"].setdefault(name, {"index": index, "lat_deg": float(lat[index]),
                                                         "lon_deg": float(lon[index]), "edge_band": bool(edge[index]),
                                                         "series": {}})
                cell["series"].setdefault(cycle, {})[variable] = {
                    "steps_h": cycle_steps,
                    "averages": [float(series.averages[s][index]) for s in cycle_steps],
                    "canonical_interval_means": [float(means[i][index]) for i in zip(cycle_steps, cycle_steps[1:])],
                    "pinned_points": {str(p["boundary_h"]): float(dapoly(
                        [means[i][index:index + 1].copy() for i in zip(p["stencil_steps_h"], p["stencil_steps_h"][1:])])[0])
                        for p in result["points"]
                        if p["cycle"] == cycle and p["field"] == variable and "stencil_steps_h" in p},
                }
            del series, means
        if cycle == MAIN_CYCLE:
            result["edge_band_night"] = {
                "intervals_fully_night_in_edge_band": int(sum(bool(m[edge].all()) for m in nights.values())),
                "intervals": len(nights)}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--flex-extract-git", required=True)
    parser.add_argument("--flux-sample", required=True)
    parser.add_argument("--coordinates", required=True)
    parser.add_argument("--out", required=True, help="new or empty directory")
    parser.add_argument("--image-id", required=True, help="docker image id of the execution environment")
    args = parser.parse_args(argv)
    if os.path.isdir(args.out) and os.listdir(args.out):
        raise OracleError(f"{args.out} is not empty")
    os.makedirs(args.out, exist_ok=True)
    import eccodes  # noqa: PLC0415
    libaec = sections.load_libaec()
    if libaec is None:
        raise OracleError("libaec is required for the independent decoder")

    source_root = os.path.join(args.out, "flex_extract_src")
    archived = extract_pinned_source(args.flex_extract_git, source_root)
    dapoly, dapoly_source_sha = load_pinned_dapoly(args.flex_extract_git)
    evidence = {
        "schema": EVIDENCE_SCHEMA,
        "version": EVIDENCE_VERSION,
        "issue": 244,
        "flex_extract": {"pinned_commit": FLEX_EXTRACT_PIN, "blobs": FLEX_EXTRACT_BLOBS,
                         "archived_sha256": archived, "disaggregation_source_sha256": dapoly_source_sha,
                         "routines": {"dapoly": "Source/Python/Mods/disaggregation.py:62-103",
                                      "deacc_fluxes": "Source/Python/Classes/EcFlexpart.py:917-1271"}},
        "environment": {"image_id": args.image_id, "python": sys.version.split()[0],
                        "numpy": np.__version__, "eccodes": eccodes.codes_get_api_version()},
        # LF-canonical, so the hash equals the committed blob on any checkout.
        "script_sha256": sha256_bytes(open(os.path.abspath(__file__), "rb").read().replace(b"\r\n", b"\n")),
        "synthetic": synthetic_section(dapoly),
        "deacc_fluxes": deacc_section(source_root, os.path.join(args.out, "deacc-trace")),
        "real": real_section(args.flux_sample, args.coordinates, dapoly, libaec, eccodes),
    }
    path = os.path.join(args.out, "evidence.json")
    with open(path, "w", newline="\n") as handle:
        json.dump(evidence, handle, indent=1, sort_keys=True, allow_nan=False)
        handle.write("\n")
    print(path, sha256_file(path))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except OracleError as error:
        print(f"icon_eu_flux_points_244: FAILED: {error}", file=sys.stderr)
        sys.exit(1)
