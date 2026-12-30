#!/usr/bin/env python3
"""Original values of the horizontal displacement with turbulence (#743).

``inputs`` writes the driver input from the registration. ``record`` keeps two equal original runs.
``report`` writes the results of the registered rule. ``device`` writes the rows of the device test with their
limits (`src/gpu/meteorology/turbulent_x_scaling_tests.rs`). ``check`` repeats all of it for the committed
files, without Docker and without a GPU.

The rule below audits the original rows, builds the wrong rules and gives the bounds. The oracle is the stored
output of the unmodified routines. There is no candidate and no device result here.
"""

import argparse
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vertical_boundaries as boundaries  # noqa: E402
from vertical_boundaries import ROOT, f32, load, probe, require, sha256, text  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/turbulent-x-743-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("turbulent_x_oracle.f90", "turbulent_x_oracle.sh")]
SCHEMA = "flexpart-gpu.turbulent-x-report.v1"
UNIT = 2.0**-24
PI, EARTH_RADIUS_M = f32(3.14159265), f32(6.371e6)  # par_mod.f90:61
COLUMNS = ("x", "y", "z", "u", "v", "ut", "vt", "wt")


# --- Prescribed rows -------------------------------------------------------------------------------

def rows(registration):
    """All rows in the order of the driver input."""
    sections, column = registration["sections"], registration["column"]
    interval = registration["time"]["interval_s"]
    result = []

    def add(section, position, velocity, wind, w=0.0, step=interval, levels=None, **extra):
        u1, v1, u2, v2 = wind if len(wind) == 4 else (*wind, *wind)
        first, second = levels or [u1] * 3, levels or [u2] * 3
        result.append({"section": section, "step_s": step, "position": [*position, column["z_m"]],
                       "velocity": [*velocity, w], "u1": first, "u2": second, "v1": v1, "v2": v2, **extra})

    main = sections["main"]
    for position in main["positions"]:
        for wind in main["winds"]:
            for velocity in main["velocities"]:
                add("main", position, velocity, wind)
    for wind in sections["frame"]["winds"]:
        for velocity in sections["frame"]["velocities"]:
            add("frame", sections["frame"]["position"], velocity, wind)
    local = sections["local_steps"]
    for wind in local["winds"]:
        for velocity in local["velocities"]:
            add("local_steps", local["position"], velocity, wind, step=local["local_step_s"])
    shear = sections["height"]
    for w in shear["w_over_sigw"]:
        for velocity in shear["velocities"]:
            add("height", shear["position"], velocity, [0, 0], w=w, levels=shear["u_at_levels"])
    for row in sections["edge"]["rows"]:
        add("edge", row["at"], row["velocity"], sections["edge"]["wind"], stops=row["stops"])
    return result


def input_text(registration):
    grid, column, time = (registration[name] for name in ("grid", "column", "time"))
    lines = [f"{grid['nx']} {grid['ny']} " + " ".join(text(grid[name]) for name in ("dx_deg", "dy_deg", "xlon0_deg", "ylat0_deg")),
             " ".join(map(text, (*column["height_m"], column["hmix_m"], column["ustar"], column["wstar"], column["inverse_obukhov"]))),
             f"{time['interval_s']} {time['memory_interval_s']}"]
    prescribed = rows(registration)
    lines.append(str(len(prescribed)))
    lines += [f"{row['step_s']} " + " ".join(map(text, (*row["position"], *row["velocity"], *row["u1"], *row["u2"], row["v1"], row["v2"])))
              for row in prescribed]
    return "\n".join(lines) + "\n"


def read_original(path):
    result = {"1": {}, "2": {}, "V": {}}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kind, *values = line.split()
        if kind == "G":
            require("G" not in result, "repeated grid row")
            result["G"] = tuple(f32(float(value)) for value in values)
            continue
        key = (int(values[0]), int(values[1])) if kind == "V" else int(values[0])
        require(kind in result and key not in result[kind], f"unexpected row {line[:20]}")
        numbers = [float(value) for value in values[2:10]]
        require(all(map(math.isfinite, numbers)), f"row {values[0]}: value is not finite")
        result[kind][key] = {**dict(zip(COLUMNS, numbers, strict=True)), "idt": int(values[10]), "nstop": values[11] == "T"}
    return result


# --- Registered rule and bound ---------------------------------------------------------------------

class Metric:
    """Conversion of metres to grid intervals on the registered grid."""

    def __init__(self, registration):
        grid = registration["grid"]
        self.dy, self.ylat0 = grid["dy_deg"], grid["ylat0_deg"]
        self.dxconst = 180.0 / (grid["dx_deg"] * EARTH_RADIUS_M * PI)
        self.dyconst = 180.0 / (self.dy * EARTH_RADIUS_M * PI)

    def latitude(self, y):
        return y * self.dy + self.ylat0

    def x(self, y):
        return self.dxconst / math.cos(self.latitude(y) * PI / 180.0)


def turned(wind, pair):
    """windalign, turbulence_mod.f90:612-663: (along, across) in the direction of the wind."""
    speed = max(math.hypot(*wind), 1e-30)
    cosine, sine = wind[0] / speed, wind[1] / speed
    return cosine * pair[0] - sine * pair[1], sine * pair[0] + cosine * pair[1]


def start(row):
    """The start that the driver used: cell and binary32 fraction."""
    result = []
    for value in row["position"][:2]:
        single = f32(value)
        result.append(math.floor(single) + f32(single - math.floor(single)))
    return result


def predict(metric, row, wind, half, pairs, step, wrong=None):
    """Positions after the first stage and after the correction. ``half`` is None without a correction."""
    x0, y0 = start(row)
    moves = [turned(wind, pair) if wrong != "turbulent pair taken as (x, y)" else pair for pair in pairs]
    dt = step * len(pairs)
    ut, vt = (sum(move[k] for move in moves) * step for k in (0, 1))
    y1 = y0 + (wind[1] * dt + vt) * metric.dyconst
    first = second = metric.x(y0)
    if wrong == "fixed scale at 50 degrees":
        first = second = metric.x((50.0 - metric.ylat0) / metric.dy)
    elif wrong == "first stage at the latitude of its end":
        first = second = metric.x(y1)
    elif wrong == "turbulent part at the latitude of the end":
        second = metric.x(y1)
    if wrong == "one conversion for each local step":
        x1, y = x0, y0
        for move in moves:
            x1 += (wind[0] + move[0]) * step * metric.x(y)
            y += (wind[1] + move[1]) * step * metric.dyconst
    else:
        x1 = x0 + wind[0] * dt * first + ut * second
    if half is None:
        return (x1, y1), (x1, y1)
    correction = first if wrong == "fixed scale at 50 degrees" else metric.x(y0 if wrong == "correction at the start latitude" else y1)
    x2, y2 = x1 + half[0] * dt * correction, y1 + half[1] * dt * metric.dyconst
    if wrong == "turbulent part in the correction":
        x2, y2 = x2 + 0.5 * ut * correction, y2 + 0.5 * vt * metric.dyconst
    return (x1, y1), (x2, y2)


def bounds(metric, row, wind, half, pairs, step):
    """Registered bound of X and Y in grid intervals."""
    y0 = start(row)[1]
    half = half or (0.0, 0.0)
    moves, dt = [turned(wind, pair) for pair in pairs], step * len(pairs)
    y1 = y0 + (wind[1] * dt + sum(move[1] for move in moves) * step) * metric.dyconst
    latitude = abs(metric.latitude(y0))
    factor = 20 + 2 * math.tan(math.radians(latitude)) * math.radians(abs(y0 * metric.dy) + 2 * latitude)
    size = [abs(wind[k]) * dt + sum(abs(move[k]) for move in moves) * step for k in (0, 1)]
    x_size = size[0] * metric.x(y0) + abs(half[0]) * dt * metric.x(y1)
    y_size = (size[1] + abs(half[1]) * dt) * metric.dyconst
    return UNIT * (2 + factor * x_size), UNIT * (2 + 12 * y_size)


def wind_limit(first, half):
    """Admitted deviation of a sampled wind component [m/s]: the bilinear weights do not add up to exactly 1."""
    return UNIT * 8 * (abs(first) + abs(first + 2 * half)) / 2


def device_bounds(metric, row, wind, half, pairs, step):
    """Bound for the later device test: the bound of the row and the effect of the admitted wind deviation."""
    half, dt = half or (0.0, 0.0), step * len(pairs)
    scales = (metric.x(start(row)[1]), metric.dyconst)
    return tuple(limit + wind_limit(wind[k], half[k]) * dt * scales[k]
                 for k, limit in enumerate(bounds(metric, row, wind, half, pairs, step)))


# --- Audit of the original -------------------------------------------------------------------------

def resolved(registration, original, number, row):
    """Winds, half difference and velocities of a row, as the original used them."""
    interval = registration["time"]["interval_s"]
    fraction = interval / registration["time"]["memory_interval_s"]
    final = original["2"][number]
    if row["step_s"] != interval:
        steps = interval // row["step_s"]
        pairs = [(original["V"][number, k]["ut"], original["V"][number, k]["vt"]) for k in range(1, steps + 1)]
        wind = (final["u"], final["v"])
        half = None
        # The half difference that a correction would use. Only a wrong rule reads it.
        unused = tuple(0.5 * fraction * (row[f"{name}2"][0] - row[f"{name}1"][0] if name == "u" else row["v2"] - row["v1"])
                       for name in "uv")
    else:
        first = original["1"][number]
        require(all(first[name] == final[name] for name in ("ut", "vt", "wt")), f"row {number}: both calls differ before the correction")
        pairs, wind = [(final["ut"], final["vt"])], (first["u"], first["v"])
        half = unused = None if final["nstop"] else (final["u"], final["v"])
    if row["section"] != "height":
        given = (row["u1"][0], row["v1"])
        require(all(abs(a - b) <= wind_limit(b, 0.0) for a, b in zip(wind, given)), f"row {number}: wind {wind} instead of {given}")
        expected = tuple(0.5 * fraction * change for change in (row["u2"][0] - row["u1"][0], row["v2"] - row["v1"]))
        require(half is None or all(abs(a - b) <= wind_limit(first, b) for a, b, first in zip(half, expected, given)),
                f"row {number}: half difference {half} instead of {expected}")
    return wind, half, unused, pairs


def shear_wind(row, registration, z):
    levels, winds = registration["column"]["height_m"], row["u1"]
    k = next(k for k in range(len(levels) - 1) if z <= levels[k + 1])
    return winds[k] + (winds[k + 1] - winds[k]) * (z - levels[k]) / (levels[k + 1] - levels[k])


def audit(registration, original):
    metric, prescribed = Metric(registration), rows(registration)
    require(original["G"] == tuple(map(f32, (metric.dxconst, metric.dyconst))) or all(
        abs(a - b) <= 4 * UNIT * b for a, b in zip(original["G"], (metric.dxconst, metric.dyconst))), "other grid constants")
    interval, ceiling = registration["time"]["interval_s"], registration["bound"]["ceiling"]
    numbers = set(range(1, len(prescribed) + 1))
    single = {n for n in numbers if prescribed[n - 1]["step_s"] == interval}
    steps = {(n, k) for n in numbers - single for k in range(1, interval // prescribed[n - 1]["step_s"] + 1)}
    require((set(original["1"]), set(original["2"]), set(original["V"])) == (single, numbers, steps), "missing or additional rows")

    wrong_rules, margin = registration["audit"]["wrong_rules"], 10
    result = {name: {"rows": 0, "corrected": 0, "stopped": 0, "largest_bound": 0.0, "largest_device_bound": 0.0, "largest_error_over_bound": 0.0,
                     "wrong_rules": {rule: 0.0 for rule in wrong_rules.get(name, [])}} for name in registration["sections"]}
    frame_gap, heights = 0.0, []
    for number, row in enumerate(prescribed, 1):
        section, final = result[row["section"]], original["2"][number]
        wind, half, unused, pairs = resolved(registration, original, number, row)
        limit = bounds(metric, row, wind, half, pairs, row["step_s"])
        device = device_bounds(metric, row, wind, half, pairs, row["step_s"])
        require(max(device) <= ceiling, f"row {number}: the bound {max(device)} is above the ceiling")
        stages = predict(metric, row, wind, half, pairs, row["step_s"])
        found = [original["1"][number], final] if row["step_s"] == interval else [final, final]
        ratio = max(abs(stage[k] - values[name]) / limit[k]
                    for stage, values in zip(stages, found, strict=True) for k, name in enumerate("xy"))
        require(ratio <= 1, f"row {number}: the original does not follow the registered rule, {ratio:.3g} times the bound")

        nx, ny = registration["grid"]["nx"], registration["grid"]["ny"]
        x1, y1 = stages[0]
        outside = x1 < 0 or x1 >= nx - 1 or y1 < 0 or y1 > ny - 1
        require(final["nstop"] == outside == row.get("stops", False), f"row {number}: unexpected stop at the edge")
        corrected = row["step_s"] == interval and not outside
        require((final["idt"] == interval) == (row["step_s"] == interval), f"row {number}: unexpected proposal {final['idt']}")
        section["rows"] += 1
        section["corrected"] += corrected
        section["stopped"] += outside
        section["largest_bound"] = max(section["largest_bound"], *limit)
        section["largest_device_bound"] = max(section["largest_device_bound"], *device)
        section["largest_error_over_bound"] = max(section["largest_error_over_bound"], ratio)

        for rule in section["wrong_rules"]:
            if rule == "correction wind at the height before the turbulence":
                other = predict(metric, row, wind, (0.0, half[1]), pairs, row["step_s"])
            elif rule == "correction in spite of shorter local steps":
                other = predict(metric, row, wind, unused, pairs, row["step_s"])
            else:
                other = predict(metric, row, wind, half, pairs, row["step_s"], rule)
            gap = max(abs(other[1][k] - final[name]) / limit[k] for k, name in enumerate("xy"))
            section["wrong_rules"][rule] = max(section["wrong_rules"][rule], gap)
        if row["section"] == "frame":
            other = predict(metric, row, wind, half, pairs, row["step_s"], "turbulent pair taken as (x, y)")[1]
            frame_gap = max(frame_gap, math.hypot(other[0] - final["x"], other[1] - final["y"]))
        if row["section"] == "height":
            z0, z1 = row["position"][2], original["1"][number]["z"]
            expected = 0.5 * (shear_wind(row, registration, z1) - shear_wind(row, registration, z0))
            require(abs(half[0] - expected) <= registration["audit"]["height_absolute_m_s"],
                    f"row {number}: the correction wind is not read at the height after the turbulence")
            heights.append({"z_before_m": z0, "z_after_m": z1, "half_difference_m_s": half[0]})

    for name, section in result.items():
        for rule, gap in section["wrong_rules"].items():
            require(gap > margin, f"{name}: the rows accept the wrong rule '{rule}' ({gap:.3g} times the bound)")
    calm = [n for n, row in enumerate(prescribed, 1) if row["section"] == "frame" and not any((*row["u1"], row["v1"]))]
    require(calm and all((original["2"][n]["x"], original["2"][n]["y"]) == tuple(start(prescribed[n - 1])) for n in calm),
            "the original moved a particle without a mean wind")
    result["frame"].update(largest_difference_of_grid_frame=frame_gap, rows_without_wind_and_displacement=len(calm))
    result["height"]["heights"] = heights
    return result


def report():
    registration, original = load(FIXTURE / "registration.json"), read_original(FIXTURE / "output.txt")
    return {"schema": SCHEMA, "claim": "Original values and their registered rule. No candidate and no device result.",
            "unit": "grid intervals of 0.5 degrees; wrong rules in multiples of the bound", "sections": audit(registration, original)}


# --- Rows of the device test -------------------------------------------------------------------------

def device_rows(registration, original):
    """Original values, limits and prescribed input of the registered device rows. Positions are not rounded."""
    metric, prescribed = Metric(registration), rows(registration)
    result = []
    for number, row in enumerate(prescribed, 1):
        if row["section"] not in ("main", "edge"):
            continue
        wind, half, _, pairs = resolved(registration, original, number, row)
        first, final = original["1"][number], original["2"][number]
        limit = [float(f"{value:.6g}") for value in device_bounds(metric, row, wind, half, pairs, row["step_s"])]
        singles = [f32(value) for value in row["position"][:2]]
        result.append({
            "row": number, "section": row["section"],
            "cell": [math.floor(value) for value in singles], "fraction": [f32(value - math.floor(value)) for value in singles],
            "analyses_m_s": [[row["u1"][0], row["v1"]], [row["u2"][0], row["v2"]]], "turbulent_m_s": list(pairs[0]),
            "winds_m_s": [list(wind), None if half is None else [wind[k] + 2 * half[k] for k in (0, 1)]],
            "wind_limit_m_s": [wind_limit(wind[k], half[k] if half else 0.0) for k in (0, 1)],
            "first": [first["x"], first["y"]], "final": [final["x"], final["y"]], "bound": limit, "stops": final["nstop"]})
    grid, time = registration["grid"], registration["time"]
    return {"schema": "flexpart-gpu.turbulent-x-device-rows.v1",
            "claim": "Input, original values and limits of the device test, from output.txt and registration.json. No device result.",
            "grid": grid, "interval_s": time["interval_s"], "memory_interval_s": time["memory_interval_s"],
            "dxconst": original["G"][0], "dyconst": original["G"][1], "rows": result}


def device_text(registration, original):
    """One line for each row."""
    content = device_rows(registration, original)
    lines = ",\n".join("  " + json.dumps(row) for row in content.pop("rows"))
    return json.dumps(content, indent=1)[:-2] + ',\n "rows": [\n' + lines + "\n ]\n}\n"


# --- Record and offline check ----------------------------------------------------------------------

def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    require(len(runs) == 2 and len({sha256(run / "output.txt") for run in runs}) == 1, "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    files = [*SOURCES, *(FIXTURE / name for name in ("registration.json", "input.txt", "output.txt"))]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.turbulent-x-oracle.v1",
        "claim": "Output of the unmodified routine advance with prescribed fields. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs),
        "driver_executable_sha256": [(run / "executable.sha256").read_text(encoding="utf-8").split()[0] for run in runs],
        "view": view, "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in files}})


def check():
    registration = load(FIXTURE / "registration.json")
    require((FIXTURE / "input.txt").read_bytes() == input_text(registration).encode(), "input.txt is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"]
            and reference["environment"] == registration["reference"]["environment"], "original of another reference")
    probe.require_committed_build(receipt["view"], reference["environment"])
    result = report()
    require(boundaries.matches(load(FIXTURE / "report.json"), json.loads(json.dumps(boundaries.rounded(result)))), "report.json is stale")
    rows_text = device_text(registration, read_original(FIXTURE / "output.txt"))
    require((FIXTURE / "device-rows.json").read_bytes() == rows_text.encode(), "device-rows.json is stale")
    print("turbulent X originals: " + ", ".join(f"{name} {section['rows']}" for name, section in result["sections"].items()) + " rows")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("inputs")
    action = sub.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    sub.add_parser("report")
    sub.add_parser("device")
    sub.add_parser("check")
    args = parser.parse_args()
    try:
        if args.action == "inputs":
            (FIXTURE / "input.txt").write_bytes(input_text(load(FIXTURE / "registration.json")).encode())
        elif args.action == "record":
            record(args.view, args.runs)
        elif args.action == "report":
            (FIXTURE / "report.json").write_bytes((json.dumps(boundaries.rounded(report()), indent=1) + "\n").encode())
        elif args.action == "device":
            values = device_text(load(FIXTURE / "registration.json"), read_original(FIXTURE / "output.txt"))
            (FIXTURE / "device-rows.json").write_bytes(values.encode())
        else:
            check()
    except (ValueError, KeyError, TypeError, OSError) as error:
        sys.exit(f"turbulent X originals failed: {type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
