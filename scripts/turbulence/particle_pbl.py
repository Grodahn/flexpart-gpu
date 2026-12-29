#!/usr/bin/env python3
"""Inputs, record, replay and offline check of the PBL values that FLEXPART 11.2 gives a particle (#113 P6).

``inputs`` writes the case inputs from the registration. ``record`` keeps two equal original runs.
``report`` applies the registered criteria. ``device`` writes the expected values and bounds of the
device rule. ``check`` repeats all of it for the committed files, without Docker and without a GPU.

``replay`` is a binary32 evaluation of interpol_mod.f90 (128-185, 187-203, 486-542, 719-750,
1124-1163). It shows that the source trace is right. It is not a production implementation.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import random
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_routine_probe as probe  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/particle-pbl-113-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("particle_pbl_oracle.f90", "particle_pbl_oracle.sh")]
FIELDS = ("ustar", "wstar", "oli", "hmix")
# interpol_mod.f90:744-748: the length when the interpolated 1/L is exactly zero.
NEUTRAL_LENGTH_M = 99999.0


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(Path(path).read_bytes())


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def word(value):
    return struct.pack(">f", value).hex()


# ---------------------------------------------------------------- inputs

def nodes(registration, name):
    """Values of the case: for each analysis one dictionary (i, j) -> (u*, w*, 1/L, mixing height)."""
    case, ranges = registration["cases"][name], registration["ranges"]
    nx, ny = case["grid"]
    cells = [(i, j) for j in range(ny) for i in range(nx)]
    draw = random.Random(case["seed"])
    if case["values"] == "random":
        pick = lambda field: ranges[field][0] + (ranges[field][1] - ranges[field][0]) * draw.random()  # noqa: E731
    else:
        pick = lambda field: draw.choice(registration["limits"][field])  # noqa: E731
    result = [{cell: [pick(field) for field in FIELDS] for cell in cells} for _ in range(2)]
    if "uniform" in case:
        result = [dict.fromkeys(cells, case["uniform"]) for _ in range(2)]
    for memory, rows in enumerate(case.get("oli", [])):
        for j, row in enumerate(rows):
            for i, value in enumerate(row):
                result[memory][i, j] = [*result[memory][i, j][:2], value, result[memory][i, j][3]]
    if "largest_height_m" in case:
        # Block k (columns 2k and 2k+1) has its largest height at node k: four corners, two analyses.
        for block in range(8):
            corner = (2 * block + block % 2, block // 2 % 2)
            result[block // 4][corner][3] = case["largest_height_m"]
    return [{cell: tuple(map(f32, values)) for cell, values in memory.items()} for memory in result]


def queries(registration, name):
    case = registration["cases"][name]
    return [(time, f32(x), f32(y)) for x, y in case["positions"] for time in case["times"]]


def expected_inputs(registration):
    files = {}
    for name, case in registration["cases"].items():
        nx, ny = case["grid"]
        rows = [f"{nx} {ny} {case['interval_s']}"]
        rows += [" ".join(f"{value:.9g}" for value in memory[i, j])
                 for memory in nodes(registration, name) for j in range(ny) for i in range(nx)]
        points = queries(registration, name)
        rows += [str(len(points)), *(f"{time} {x:.9g} {y:.9g}" for time, x, y in points)]
        files[f"input/{name}.txt"] = "\n".join(rows) + "\n"
    return files


def read_output(registration, name):
    """Grid indices ix, jy, ixp, jyp and the words of u*, w*, L and the mixing height of every query."""
    rows = [line.split() for line in (FIXTURE / f"output/{name}.txt").read_text(encoding="utf-8").splitlines()]
    require([row[0] for row in rows] == [str(k + 1) for k in range(len(queries(registration, name)))],
            f"{name}: incomplete original output")
    result = [(tuple(map(int, row[1:5])), tuple(struct.unpack(">f", bytes.fromhex(w))[0] for w in row[5:])) for row in rows]
    require(all(len(values) == 4 and all(map(math.isfinite, values)) for _, values in result), f"{name}: nonfinite word")
    return result


# ---------------------------------------------------------------- rule of the original

def corners(case, x, y):
    nx, ny = case["grid"]
    ix, jy = max(min(int(x), nx - 1), 0), max(min(int(y), ny - 1), 0)
    return ix, jy, min(ix + 1, nx - 1), min(jy + 1, ny - 1)


def stencil(case, x, y):
    ix, jy, ixp, jyp = corners(case, x, y)
    return (ix, jy), (ixp, jy), (ix, jyp), (ixp, jyp)


def horizontal_weights(case, x, y):
    ix, jy, _, _ = corners(case, x, y)
    ddx, ddy = f32(x - ix), f32(y - jy)
    rddx, rddy = f32(1 - ddx), f32(1 - ddy)
    return f32(rddx * rddy), f32(ddx * rddy), f32(rddx * ddy), f32(ddx * ddy)


def weighted(weights, values):
    total = f32(weights[0] * values[0])
    for weight, value in zip(weights[1:], values[1:], strict=True):
        total = f32(total + f32(weight * value))
    return total


def in_time(case, time, lower, upper):
    dt1, dt2 = f32(time), f32(case["interval_s"] - time)
    return f32(f32(f32(lower * dt2) + f32(upper * dt1)) * f32(1 / f32(dt1 + dt2)))


def interpolated(case, memory, query, field):
    """Bilinear at each analysis, then linear in time."""
    time, x, y = query
    weights, cells = horizontal_weights(case, x, y), stencil(case, x, y)
    return in_time(case, time, *(weighted(weights, [values[cell][field] for cell in cells]) for values in memory))


def largest_height(case, memory, query):
    """Largest corner of both analyses. No weight takes part, also not a weight of zero."""
    return max(values[cell][3] for values in memory for cell in stencil(case, *query[1:]))


def replay(case, memory, query):
    """u*, w*, 1/L and the mixing height."""
    return *(interpolated(case, memory, query, field) for field in range(3)), largest_height(case, memory, query)


def length(inverse):
    return f32(1 / inverse) if inverse != 0 else NEUTRAL_LENGTH_M


# ---------------------------------------------------------------- wrong rules

def nearest_cell(case, memory, query):
    """The rule of the candidate before P6, for each of the two analyses."""
    cell = corners(case, *query[1:])[:2]
    near = [dict.fromkeys(values, values[cell]) for values in memory]
    return replay(case, near, query)


def exchanged_axes(case, memory, query):
    time, x, y = query
    ix, jy, _, _ = corners(case, x, y)
    weights = horizontal_weights(case, ix + (y - jy), jy + (x - ix))
    cells = stencil(case, x, y)
    sampled = [in_time(case, time, *(weighted(weights, [v[c][field] for c in cells]) for v in memory)) for field in range(3)]
    return *sampled, largest_height(case, memory, query)


def one_analysis(case, memory, query):
    return replay(case, [memory[0], memory[0]], query)


def exchanged_analyses(case, memory, query):
    return replay(case, memory[::-1], query)


def interpolated_length(case, memory, query):
    lengths = [{cell: (*v[:2], length(v[2]), v[3]) for cell, v in values.items()} for values in memory]
    ustar, wstar, _, height = replay(case, memory, query)
    mean = interpolated(case, lengths, query, 2)
    return ustar, wstar, f32(1 / mean) if mean != 0 else math.inf, height


def interpolated_height(case, memory, query):
    return *replay(case, memory, query)[:3], interpolated(case, memory, query, 3)


def height_with_weight_only(case, memory, query):
    """Leaves out the corners and the analysis whose weight is zero."""
    time, x, y = query
    weights = horizontal_weights(case, x, y)
    active = [values for values, off in zip(memory, (time == case["interval_s"], time == 0), strict=True) if not off]
    height = max(v[c][3] for v in active for c, w in zip(stencil(case, x, y), weights, strict=True) if w > 0)
    return *replay(case, memory, query)[:3], height


def time_before_space(case, memory, query):
    """The same mathematics in another order: only rounding separates it from the original."""
    time, x, y = query
    weights, cells = horizontal_weights(case, x, y), stencil(case, x, y)
    sampled = [weighted(weights, [in_time(case, time, memory[0][c][field], memory[1][c][field]) for c in cells])
               for field in range(3)]
    return *sampled, largest_height(case, memory, query)


CONTROLS = {rule.__name__: rule for rule in (
    nearest_cell, exchanged_axes, one_analysis, exchanged_analyses, interpolated_length, interpolated_height,
    height_with_weight_only)}


# ---------------------------------------------------------------- criteria

def evaluate(registration, name):
    case, memory = registration["cases"][name], nodes(registration, name)
    points, rows = queries(registration, name), read_output(registration, name)
    result = {"queries": len(points), "zero_inverse_lengths": 0, "words_changed_by_time_before_space": 0}
    for number, (query, (indices, original)) in enumerate(zip(points, rows, strict=True), 1):
        require(indices == corners(case, *query[1:]), f"{name}: query {number} has other corners")
        ustar, wstar, inverse, height = replay(case, memory, query)
        require(tuple(map(word, (ustar, wstar, length(inverse), height))) == tuple(map(word, original)),
                f"{name}: the replay of query {number} differs from the original")
        result["zero_inverse_lengths"] += inverse == 0
        require(inverse == 0 or original[2] != NEUTRAL_LENGTH_M, f"{name}: query {number} is ambiguous")
        other = time_before_space(case, memory, query)
        result["words_changed_by_time_before_space"] += sum(
            word(a) != word(b) for a, b in zip(other[:3], (ustar, wstar, inverse), strict=True))
    return result


def report(registration):
    cases = {name: evaluate(registration, name) for name in registration["cases"]}
    require(cases["distinct"]["words_changed_by_time_before_space"] > 0, "no case shows the order of space and time")
    for name in ("cancelling-space", "cancelling-time"):
        require(cases[name]["zero_inverse_lengths"] > 0, f"{name}: 1/L is never exactly zero")
    return {"schema": "flexpart-gpu.particle-pbl-report.v1",
            "verdict": "The documented rule gives every word of the original. No device result.", "cases": cases}


# ---------------------------------------------------------------- device rule

def rounded_up(value):
    """Four digits, not below the value, so that the committed numbers do not depend on the platform."""
    return float(f"{value * 1.0005:.3e}")


def device_bounds(rule, case, memory, query):
    """Largest difference that rounding can cause for u*, w* and 1/L."""
    time, x, y = query
    ix, jy, _, _ = corners(case, x, y)
    ddx, ddy, late = x - ix, y - jy, time / case["interval_s"]
    weights = ((1 - ddx) * (1 - ddy), ddx * (1 - ddy), (1 - ddx) * ddy, ddx * ddy)
    return [rounded_up(rule["rounding_relative"] * math.fsum(
        share * weight * abs(values[cell][field])
        for share, values in zip((1 - late, late), memory, strict=True)
        for weight, cell in zip(weights, stencil(case, x, y), strict=True))) for field in range(3)]


def meets_device_rule(expected, candidate, bounds):
    """u*, w* and 1/L inside their bounds and the same word for the mixing height."""
    return (all(abs(c - e) <= b for c, e, b in zip(candidate[:3], expected[:3], bounds, strict=True))
            and word(candidate[3]) == word(expected[3]))


def device_cases(registration, rule):
    result, rejecting = {}, {}
    for name, case in registration["cases"].items():
        memory, points = nodes(registration, name), queries(registration, name)
        expected = [replay(case, memory, query) for query in points]
        bounds = [device_bounds(rule, case, memory, query) for query in points]
        require(all(meets_device_rule(e, time_before_space(case, memory, q), b)
                    for q, e, b in zip(points, expected, bounds, strict=True)), f"{name}: rounding alone breaks the rule")
        rejecting[name] = {control: sum(not meets_device_rule(e, wrong(case, memory, q), b)
                                        for q, e, b in zip(points, expected, bounds, strict=True))
                           for control, wrong in CONTROLS.items()}
        result[name] = {"inverse_obukhov_per_m": [e[2] for e in expected], "bounds": bounds}
    require(registration["negative_controls"].keys() == CONTROLS.keys(), "other controls than registered")
    for control, name in registration["negative_controls"].items():
        require(rejecting[name][control] > 0, f"the device rule accepts {control} in {name}")
    return result


def device_registration(registration):
    """The hand-written rule with its evaluated cases, one line for each case."""
    document = load(FIXTURE / "device-registration.json")
    cases = device_cases(registration, document["criteria"]["interpolated"])
    lines = ",\n".join(f"    {json.dumps(name)}: {json.dumps(case)}" for name, case in cases.items())
    head = json.dumps({key: value for key, value in document.items() if key != "cases"}, indent=2)
    return head.removesuffix("\n}") + ',\n  "cases": {\n' + lines + "\n  }\n}\n"


# ---------------------------------------------------------------- actions

def write_inputs(registration):
    (FIXTURE / "input").mkdir(exist_ok=True)
    for name, content in expected_inputs(registration).items():
        (FIXTURE / name).write_bytes(content.encode())


def fixture_files(registration):
    return [FIXTURE / "registration.json", *(FIXTURE / f"{kind}/{name}.txt"
                                             for name in registration["cases"] for kind in ("input", "output"))]


def record(registration, view_path, runs):
    require(len(runs) == 2, "two original runs are required")
    (FIXTURE / "output").mkdir(exist_ok=True)
    for name in registration["cases"]:
        outputs = [(run / f"output/{name}.txt").read_bytes() for run in runs]
        require(outputs[0] == outputs[1], f"{name}: the two original runs differ")
        (FIXTURE / f"output/{name}.txt").write_bytes(outputs[0])
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.particle-pbl-oracle.v1",
        "claim": "Output of unmodified routines for prescribed PBL grids. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs), "view": view,
        "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in [*SOURCES, *fixture_files(registration)]}})


def check(registration):
    for name, content in expected_inputs(registration).items():
        require((FIXTURE / name).read_bytes() == content.encode(), f"{name} is stale")
    receipt = load(FIXTURE / "oracle.json")
    require(receipt["sha256"].keys() == {path.relative_to(ROOT).as_posix() for path in [*SOURCES, *fixture_files(registration)]},
            "the receipt names other files")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    fresh = report(registration)
    require(load(FIXTURE / "report.json") == fresh, "report.json is stale")
    require((FIXTURE / "device-registration.json").read_text(encoding="utf-8") == device_registration(registration),
            "device-registration.json is stale")
    print(f"particle PBL originals: {sum(case['queries'] for case in fresh['cases'].values())} queries replay")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="action", required=True)
    action = commands.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    for name in ("inputs", "report", "device", "check"):
        commands.add_parser(name)
    args = parser.parse_args()
    registration = load(FIXTURE / "registration.json")
    try:
        if args.action == "inputs":
            write_inputs(registration)
        elif args.action == "record":
            record(registration, args.view, args.runs)
        elif args.action == "report":
            probe.write_json(FIXTURE / "report.json", report(registration))
        elif args.action == "device":
            (FIXTURE / "device-registration.json").write_bytes(device_registration(registration).encode())
        else:
            check(registration)
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"particle PBL originals failed: {error}")


if __name__ == "__main__":
    main()
