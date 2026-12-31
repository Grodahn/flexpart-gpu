#!/usr/bin/env python3
"""Original values of the direction of the horizontal turbulent displacement (#757).

``inputs`` writes the driver input from the registration. ``record`` keeps two equal original runs.
``report`` writes the results of the registered rule. ``check`` repeats all of it for the committed files,
without Docker and without a GPU. ``device`` writes the input, original values and limits of the device
test. The conversion to grid units is the rule of #743 (`turbulent_x.py`).

The rule below audits the original rows, builds the wrong rules and gives the bounds. The oracle is the stored
output of the unmodified routines. There is no candidate and no device result here.
"""

import argparse
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import turbulent_x as scaling  # noqa: E402
import vertical_boundaries as boundaries  # noqa: E402
from vertical_boundaries import ROOT, load, probe, require, sha256, text  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/wind-frame-757-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("wind_frame_oracle.f90", "wind_frame_oracle.sh")]
UNIT = scaling.UNIT
MARGIN = 10


def rows(registration):
    """All rows in the order of the driver input."""
    interval, result = registration["time"]["interval_s"], []

    def add(section, velocity, first, second, direction=1, w=0.0, step=interval):
        result.append({"section": section, "direction": direction, "step_s": step, "velocity": [*velocity, w],
                       "position": [*registration["position"], registration["column"]["z_m"]], "first": first, "second": second})

    for name, section in registration["sections"].items():
        if name == "passes":
            levels = [section["u_at_levels"], section["v_at_levels"]]
            for direction in (1, -1):
                for w in section["w_over_sigw"]:
                    for velocity in section["velocities"]:
                        add(name, velocity, levels, levels, direction, w, section["local_step_s"])
            continue
        for wind in section["winds"]:
            first, second = ([[value] * 3 for value in part] for part in (wind[:2], wind[-2:]))
            for velocity in section["velocities"]:
                add(name, velocity, first, second, -1 if name == "backward" else 1)
    return result


def input_text(registration):
    grid, column, time = (registration[name] for name in ("grid", "column", "time"))
    lines = [f"{grid['nx']} {grid['ny']} " + " ".join(text(grid[name]) for name in ("dx_deg", "dy_deg", "xlon0_deg", "ylat0_deg")),
             " ".join(map(text, (*column["height_m"], column["hmix_m"], column["ustar"], column["wstar"], column["inverse_obukhov"]))),
             f"{time['interval_s']} {time['memory_interval_s']}"]
    prescribed = rows(registration)
    lines.append(str(len(prescribed)))
    lines += [f"{row['direction']} {row['step_s']} " + " ".join(map(text, (
        *row["position"], *row["velocity"], *row["first"][0], *row["first"][1], *row["second"][0], *row["second"][1]))) for row in prescribed]
    return "\n".join(lines) + "\n"


# --- Registered rule and bound ---------------------------------------------------------------------

def unit_vector(x, y):
    length = math.hypot(x, y)
    return (x / length, y / length) if length else (0.0, 0.0)


def turned(direction, pair):
    """windalign, turbulence_mod.f90:612-663."""
    cosine, sine = direction
    return cosine * pair[0] - sine * pair[1], sine * pair[0] + cosine * pair[1]


def total(vectors, step):
    return tuple(sum(vector[k] for vector in vectors) * step for k in (0, 1))


def predict(metric, row, winds, pairs, half, wrong=None):
    """Positions after the first stage and after the correction. ``half`` is None without a correction."""
    x0, y0 = scaling.start(row)
    step, sign = row["step_s"], row["direction"]
    mean, pair = total(winds, step), total(pairs, step)
    towards = mean
    if wrong == "direction after the X scaling":
        towards = (mean[0] * metric.x(y0), mean[1] * metric.dyconst)
    elif wrong == "direction of the mean of both winds":
        towards = tuple(winds[0][k] + half[k] for k in (0, 1))
    elif wrong == "direction of the signed displacement":
        towards = (sign * mean[0], sign * mean[1])
    elif wrong == "direction of the first pass":
        towards = winds[0]
    elif wrong == "direction of the last pass":
        towards = winds[-1]
    move = turned(unit_vector(*towards), pair)
    if wrong == "pair taken as (x, y)":
        move = pair
    elif wrong == "across to the right":
        move = turned(unit_vector(*towards), (pair[0], -pair[1]))
    elif wrong == "no turbulence in weak wind":
        move = (0.0, 0.0)
    elif wrong == "own direction in each pass":
        move = total([turned(unit_vector(*wind), one) for wind, one in zip(winds, pairs, strict=True)], step)
    x1 = x0 + sign * (mean[0] + move[0]) * metric.x(y0)
    y1 = y0 + sign * (mean[1] + move[1]) * metric.dyconst
    if half is None:
        return (x1, y1), (x1, y1)
    return (x1, y1), (x1 + sign * half[0] * step * metric.x(y1), y1 + sign * half[1] * step * metric.dyconst)


def bounds(metric, row, winds, pairs, half, device=False):
    """Registered bound of X and Y in grid intervals; ``device`` adds the term of the sampled wind."""
    y0, step, passes = scaling.start(row)[1], row["step_s"], len(winds)
    y1 = predict(metric, row, winds, pairs, half)[0][1]
    mean, pair, half = total(winds, step), total(pairs, step), half or (0.0, 0.0)
    length = math.hypot(*mean)
    cosine, sine = map(abs, unit_vector(*mean))
    winds_size, pairs_size = (total([[abs(value) for value in vector] for vector in part], step) for part in (winds, pairs))
    latitude = abs(metric.latitude(y0))
    factor = 20 + 2 * math.tan(math.radians(latitude)) * math.radians(abs(y0 * metric.dy) + 2 * latitude)
    result = []
    for k, (along, across, factor, scale, later) in enumerate((
            (cosine, sine, factor, metric.x(y0), metric.x(y1)), (sine, cosine, 12, metric.dyconst, metric.dyconst))):
        part = along * pairs_size[0] + across * pairs_size[1]
        size = (winds_size[k] + part) * scale + abs(half[k]) * step * later
        angle = passes * (sine * winds_size[0] + cosine * winds_size[1]) / length if length else 0.0
        limit = 2 + (factor + passes - 1) * size + ((14 + passes) * part + angle * math.hypot(*pair)) * scale
        if device:
            limit += (8 * (abs(winds[0][k]) + abs(winds[0][k] + 2 * half[k])) / 2 * step + 16 * sine * cosine * math.hypot(*pair)) * scale
        result.append(UNIT * limit)
    return result


# --- Audit of the original -------------------------------------------------------------------------

def level_wind(registration, row, z):
    lower, upper = registration["column"]["height_m"][:2]
    return [values[0] + (values[1] - values[0]) * (z - lower) / (upper - lower) for values in row["first"]]


def resolved(registration, original, number, row):
    """Winds, velocities of each pass and half difference of a row, as the original used them."""
    interval, final = registration["time"]["interval_s"], original["2"][number]
    near = lambda found, given, size: all(abs(a - b) <= scaling.wind_limit(c, 0.0) for a, b, c in zip(found, given, size, strict=True))  # noqa: E731
    if row["step_s"] != interval:
        passes = [original["V"][number, k] for k in range(1, interval // row["step_s"] + 1)]
        heights = [row["position"][2], *(one["z"] for one in passes[:-1])]
        winds = [(one["u"], one["v"]) for one in passes]
        for wind, z in zip(winds, heights, strict=True):
            size = [max(map(abs, values)) for values in row["first"]]
            require(near(wind, level_wind(registration, row, z), size), f"row {number}: wind {wind} of another height")
        return winds, [(one["ut"], one["vt"]) for one in passes], None
    first = original["1"][number]
    require(all(first[name] == final[name] for name in ("ut", "vt", "wt")), f"row {number}: both calls differ before the correction")
    wind, half = (first["u"], first["v"]), None if final["nstop"] else (final["u"], final["v"])
    given, later = ([values[0] for values in row[name]] for name in ("first", "second"))
    require(near(wind, given, given), f"row {number}: wind {wind} instead of {given}")
    fraction = interval / registration["time"]["memory_interval_s"]
    expected = [0.5 * fraction * (b - a) for a, b in zip(given, later, strict=True)]
    size = [abs(a) + abs(b) for a, b in zip(given, expected, strict=True)]
    require(half is None or near(half, expected, size), f"row {number}: half difference {half} instead of {expected}")
    return [wind], [(final["ut"], final["vt"])], half


def stored_frame():
    """Positions, winds and velocities of the rows of #743 with the same input."""
    registration = load(scaling.FIXTURE / "registration.json")
    original = scaling.read_original(scaling.FIXTURE / "output.txt")
    numbers = [n for n, row in enumerate(scaling.rows(registration), 1) if row["section"] == "frame"]
    return [(original["1"][n], original["2"][n]) for n in numbers]


def audit(registration, original):
    metric, prescribed = scaling.Metric(registration), rows(registration)
    interval, ceiling = registration["time"]["interval_s"], registration["bound"]["ceiling"]
    numbers = set(range(1, len(prescribed) + 1))
    single = {n for n in numbers if prescribed[n - 1]["step_s"] == interval}
    steps = {(n, k) for n in numbers - single for k in range(1, interval // prescribed[n - 1]["step_s"] + 1)}
    require((set(original["1"]), set(original["2"]), set(original["V"])) == (single, numbers, steps), "missing or additional rows")
    frame = [(original["1"][n], original["2"][n]) for n in sorted(numbers) if prescribed[n - 1]["section"] == "frame"]
    require(frame == stored_frame(), "the frame rows differ from the stored rows of #743")

    result = {name: {"rows": 0, "corrected": 0, "without_wind": 0, "largest_bound": 0.0, "largest_device_bound": 0.0,
                     "largest_error_over_bound": 0.0, "wrong_rules": {rule: 0.0 for rule in rules}}
              for name, rules in registration["audit"]["wrong_rules"].items()}
    underflow = []
    for number, row in enumerate(prescribed, 1):
        final, begin = original["2"][number], scaling.start(row)
        if row["section"] == "underflow":
            underflow.append({"wind_m_s": [values[0] for values in row["first"]], "turbulent_m_s": row["velocity"][:2],
                              "moved_grid_intervals": [final[name] - start for name, start in zip("xy", begin)], "stopped": final["nstop"]})
            continue
        section = result[row["section"]]
        winds, pairs, half = resolved(registration, original, number, row)
        require(not final["nstop"], f"row {number}: unexpected stop")
        require((final["idt"] == interval) == (row["step_s"] == interval), f"row {number}: unexpected proposal {final['idt']}")
        limit = bounds(metric, row, winds, pairs, half)
        device = bounds(metric, row, winds, pairs, half, device=True)
        require(max(device) <= ceiling, f"row {number}: the bound {max(device)} is above the ceiling")
        found = [original["1"][number], final] if row["step_s"] == interval else [final, final]
        ratio = max(abs(stage[k] - values[name]) / limit[k] for stage, values in zip(
            predict(metric, row, winds, pairs, half), found, strict=True) for k, name in enumerate("xy"))
        require(ratio <= 1, f"row {number}: the original does not follow the registered rule, {ratio:.3g} times the bound")
        calm = not any(map(any, winds))
        require(not calm or [final["x"], final["y"]] == begin, f"row {number}: the original moved a particle without a mean wind")
        section["rows"] += 1
        section["corrected"] += half is not None
        section["without_wind"] += calm
        for name, value in (("largest_bound", max(limit)), ("largest_device_bound", max(device)), ("largest_error_over_bound", ratio)):
            section[name] = max(section[name], value)
        for rule in section["wrong_rules"]:
            other = predict(metric, row, winds, pairs, half, rule)[1]
            gap = max(abs(other[k] - final[name]) / limit[k] for k, name in enumerate("xy"))
            section["wrong_rules"][rule] = max(section["wrong_rules"][rule], gap)
    for name, section in result.items():
        for rule, gap in section["wrong_rules"].items():
            require(gap > MARGIN, f"{name}: the rows accept the wrong rule '{rule}' ({gap:.3g} times the bound)")
    return result | {"underflow": underflow}


def report():
    return {"schema": "flexpart-gpu.wind-frame-report.v1", "claim": "Original values and their registered rule. No candidate and no device result.",
            "unit": "grid intervals of 0.5 degrees; wrong rules in multiples of the bound",
            "sections": audit(load(FIXTURE / "registration.json"), scaling.read_original(FIXTURE / "output.txt"))}


# --- Input of the device test ----------------------------------------------------------------------

DEVICE_SECTIONS = ("frame", "oblique", "turning", "weak", "backward")


def device_rows(registration, original):
    """Original values, limits and prescribed input of the registered device rows. Positions are not rounded."""
    metric, result = scaling.Metric(registration), []
    for number, row in enumerate(rows(registration), 1):
        if row["section"] not in DEVICE_SECTIONS:
            continue
        [wind], [pair], half = resolved(registration, original, number, row)
        require(half is not None, f"row {number}: the original did not correct the position")
        first, final = original["1"][number], original["2"][number]
        singles = [boundaries.f32(value) for value in row["position"][:2]]
        result.append({
            "row": number, "section": row["section"], "cell": [math.floor(value) for value in singles],
            "fraction": [boundaries.f32(value - math.floor(value)) for value in singles],
            "analyses_m_s": [[values[0] for values in row[name]] for name in ("first", "second")], "turbulent_m_s": list(pair),
            "winds_m_s": [list(wind), [wind[k] + 2 * half[k] for k in (0, 1)]],
            "wind_limit_m_s": [scaling.wind_limit(wind[k], half[k]) for k in (0, 1)],
            "first": [first["x"], first["y"]], "final": [final["x"], final["y"]],
            "bound": [float(f"{value:.6g}") for value in bounds(metric, row, [wind], [pair], half, device=True)]})
    time = registration["time"]
    return {"schema": "flexpart-gpu.wind-frame-device-rows.v1",
            "claim": "Input, original values and limits of the device test, from output.txt and registration.json. No device result.",
            "grid": registration["grid"], "height_m": registration["column"]["z_m"], "interval_s": time["interval_s"],
            "memory_interval_s": time["memory_interval_s"], "dxconst": original["G"][0], "dyconst": original["G"][1], "rows": result}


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
        "schema": "flexpart-gpu.wind-frame-oracle.v1",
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
    rows_text = device_text(registration, scaling.read_original(FIXTURE / "output.txt"))
    require((FIXTURE / "device-rows.json").read_bytes() == rows_text.encode(), "device-rows.json is stale")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    action = sub.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    for name in ("inputs", "report", "device", "check"):
        sub.add_parser(name)
    args = parser.parse_args()
    try:
        if args.action == "inputs":
            (FIXTURE / "input.txt").write_bytes(input_text(load(FIXTURE / "registration.json")).encode())
        elif args.action == "record":
            record(args.view, args.runs)
        elif args.action == "report":
            (FIXTURE / "report.json").write_bytes((json.dumps(boundaries.rounded(report()), indent=1) + "\n").encode())
        elif args.action == "device":
            values = device_text(load(FIXTURE / "registration.json"), scaling.read_original(FIXTURE / "output.txt"))
            (FIXTURE / "device-rows.json").write_bytes(values.encode())
        else:
            check()
    except (ValueError, KeyError, TypeError, OSError) as error:
        sys.exit(f"wind frame originals failed: {type(error).__name__}: {error}")
    print(f"wind frame originals: {args.action} done")


if __name__ == "__main__":
    main()
