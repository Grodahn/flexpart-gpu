#!/usr/bin/env python3
"""Inputs, record, replay and offline check of the original density and density gradient (#625).

``inputs`` writes the synthetic case inputs from the registration. ``install`` adds the reduced real
cases that the driver cut from the complete prepared grid. ``record`` keeps two equal original runs.
``report`` applies the registered criteria. ``check`` repeats all of it for the committed files,
without Docker and without a GPU.

The replay is a binary32 evaluation of the formulas that docs/research/air-density-gradient-625.md
documents. It shows that the source trace is right. It is not a production implementation.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_routine_probe as probe  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/density-gradient-625-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("density_gradient_oracle.f90", "density_gradient_oracle.sh")]
SCHEMA = "flexpart-gpu.density-gradient-report.v1"
R_AIR = 287.05


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(Path(path).read_bytes())


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def f32(value):
    return struct.unpack("f", struct.pack("f", value))[0]


def add(a, b):
    return f32(a + b)


def sub(a, b):
    return f32(a - b)


def mul(a, b):
    return f32(a * b)


def div(a, b):
    return f32(a / b)


def text(value):
    return f"{f32(value):.9g}"


# ---------------------------------------------------------------- inputs

def query_text(registration, kind):
    queries, state = registration[f"{kind}_queries"], registration["turbulence_state"]
    interval = registration["real"]["interval_s"] if kind == "real" else registration["interval_s"]
    lines = [" ".join([str(interval), *(text(state[key]) for key in (
        "ustar_m_s", "wstar_m_s", "inverse_obukhov_per_m", "h_m", "z_m", "dt_s"))]),
        f"{len(queries['points'])} {len(queries['levels'])}"]
    lines += [f"{time} {text(x)} {text(y)}" for time, x, y in queries["points"]]
    lines += [f"{level} {text(fraction)}" for level, fraction in queries["levels"]]
    return "\n".join(lines) + "\n"


def synthetic_text(registration, name):
    case = registration["synthetic"][name]
    temperature = registration["profiles"][case["profile"]]["t"]
    humidity = registration["humidity"][case["humidity"]]
    lines = [f"2 2 {len(temperature)}"]
    lines += [f"{text(a)} {text(b)}" for a, b in zip(registration["half_level_a_pa"], registration["half_level_b"], strict=True)]
    for columns in case["times"]:
        for pressure, t2m, d2m, offset, factor in columns:
            lines.append(" ".join(map(text, (pressure, t2m, d2m))))
            lines += [f"{text(t + offset)} {text(q * factor)}" for t, q in zip(temperature, humidity, strict=True)]
    return query_text(registration, "synthetic") + "\n".join(lines) + "\n"


def expected_inputs(registration):
    files = {f"input/{name}.txt": synthetic_text(registration, name) for name in registration["synthetic"]}
    return files | {"real-queries.txt": query_text(registration, "real")}


def case_names(registration):
    return [*registration["synthetic"], *registration["real"]["cells"]]


# ---------------------------------------------------------------- original files

def read_input(path):
    rows = iter([line.split() for line in Path(path).read_text(encoding="utf-8").splitlines()])
    case = {"interval": int(next(rows)[0])}
    points, levels = map(int, next(rows))
    case["points"] = [(int(t), f32(float(x)), f32(float(y))) for t, x, y in (next(rows) for _ in range(points))]
    case["levels"] = [(int(k), f32(float(f))) for k, f in (next(rows) for _ in range(levels))]
    nx, ny, layers = map(int, next(rows))
    values = lambda: [f32(float(value)) for value in next(rows)]  # noqa: E731
    half = [values() for _ in range(layers + 1)]
    case |= {"nx": nx, "ny": ny, "nz": layers + 1, "columns": {}}
    # Artificial ground level first, then the means of the adjacent coefficients.
    case["a"] = [0.0] + [mul(0.5, add(half[k + 1][0], half[k][0])) for k in range(layers)]
    case["b"] = [1.0] + [mul(0.5, add(half[k + 1][1], half[k][1])) for k in range(layers)]
    for memory in (1, 2):
        for y in range(ny):
            for x in range(nx):
                surface = values()
                case["columns"][memory, x, y] = (surface, [values() for _ in range(layers)])
    require(next(rows, None) is None, f"{path}: more rows than declared")
    return case


def read_output(path):
    nodes, samples, control = {}, {}, {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kind, *fields = line.split()
        key = tuple(map(int, fields[:4]))
        values = [f32(float(value)) for value in fields[4:]]
        require(all(map(math.isfinite, values)), f"nonfinite original row: {line}")
        if kind == "NODE":
            require(key not in nodes, f"repeated row: {line}")
            nodes[key] = dict(zip(("height", "uvheight", "rhoh", "rho", "drhodz"), values, strict=True))
        else:
            names, target = ((("z", "rho", "drhodz", "ratio", "drift", "drift_ratio"), samples) if kind == "SAMPLE"
                             else (("z", "ratio", "drift"), control))
            require(kind in ("SAMPLE", "QUOTIENT_FIRST") and key[:2] not in target, f"unexpected row: {line}")
            target[key[:2]] = dict(zip(names, values, strict=True)) | {"time": key[2], "indz": key[3]}
    require(samples.keys() == control.keys(), "samples and control rows differ")
    return nodes, samples, control


# ---------------------------------------------------------------- replay

def surface_density(pressure, t2m, d2m, humid=True):
    """verttransform_mod.f90:2019-2024 with ew of qvsat_mod.f90:184-194, powers in binary64."""
    y = 373.16 / d2m
    exponent = (-7.90298 * (y - 1) + 5.02808 * 0.43429 * math.log(y) - 1.3816e-7 * (10 ** ((1 - 1 / y) * 11.344) - 1)
                + 8.1328e-3 * (10 ** ((1 - y) * 3.49149) - 1))
    factor = 1 + 0.378 * 101324.6 * 10 ** exponent / pressure if humid else 1.0
    return pressure / (R_AIR * t2m * factor)


def model_density(case, k, pressure, t, q):
    """verttransform_mod.f90:2028-2031."""
    level_pressure = add(case["a"][k], mul(case["b"][k], pressure))
    virtual = mul(t, add(1.0, mul(f32(0.608), q)))
    return div(level_pressure, mul(f32(R_AIR), virtual))


def native_density(case, key, humid=True):
    (pressure, t2m, d2m), layers = case["columns"][key]
    return [f32(surface_density(pressure, t2m, d2m, humid))] + [
        model_density(case, k + 1, pressure, t, q if humid else 0.0) for k, (t, q) in enumerate(layers)]


def on_common_heights(heights, uvheights, native):
    """verttransform_mod.f90:489-521, 538-539 and 569-599."""
    nz, result, upper = len(heights), [], 1
    for k, height in enumerate(heights):
        if k in (0, nz - 1):
            result.append(native[k])
        elif height > uvheights[-1]:
            result.append(native[-1])
        else:
            while not uvheights[upper - 1] < height <= uvheights[upper]:
                upper += 1
            lower_weight, upper_weight = sub(uvheights[upper], height), sub(height, uvheights[upper - 1])
            result.append(div(add(mul(native[upper - 1], lower_weight), mul(native[upper], upper_weight)),
                              add(upper_weight, lower_weight)))
    return result


def gradient(heights, density):
    """verttransform_mod.f90:661-670: one-sided at the ground, copied at the top."""
    inner = [div(sub(density[k + 1], density[k - 1]), sub(heights[k + 1], heights[k - 1]))
             for k in range(1, len(heights) - 1)]
    return [div(sub(density[1], density[0]), sub(heights[1], heights[0])), *inner, inner[-1]]


def interpolate(case, heights, fields, point, z):
    """interpol_mod.f90:165-203, 220-245, 411-435, 486-552: horizontal, then time, then height."""
    time, x, y = point
    ix, iy = min(int(x), case["nx"] - 1), min(int(y), case["ny"] - 1)
    right, up = min(ix + 1, case["nx"] - 1), min(iy + 1, case["ny"] - 1)
    ddx, ddy = sub(x, float(ix)), sub(y, float(iy))
    rddx, rddy = sub(1.0, ddx), sub(1.0, ddy)
    weights = (mul(rddx, rddy), mul(ddx, rddy), mul(rddx, ddy), mul(ddx, ddy))
    corners = ((ix, iy), (right, iy), (ix, up), (right, up))
    nz = len(heights)
    if z <= heights[0]:
        lower, dz1, dz2 = 0, 0.0, 1.0
    elif z >= heights[-1]:
        lower, dz1, dz2 = nz - 2, 1.0, 0.0
    else:
        lower = next(k for k in range(1, nz) if heights[k] > z) - 1
        inverse = div(1.0, sub(heights[lower + 1], heights[lower]))
        dz1, dz2 = mul(sub(z, heights[lower]), inverse), mul(sub(heights[lower + 1], z), inverse)
    dt1, dt2 = float(time), float(case["interval"] - time)
    dtt = div(1.0, add(dt1, dt2))
    profile = []
    for level in (lower, lower + 1):
        members = []
        for memory in (1, 2):
            total = None
            for weight, corner in zip(weights, corners, strict=True):
                term = mul(weight, fields[(memory, *corner)][level])
                total = term if total is None else add(total, term)
            members.append(total)
        profile.append(mul(add(mul(members[0], dt2), mul(members[1], dt1)), dtt))
    return lower + 1, add(mul(profile[0], dz2), mul(profile[1], dz1))


def outside(a, b, rule):
    error = abs(a - b)
    return error > rule["absolute_kg_m3"] and error > rule["relative"] * max(abs(a), abs(b))


def relative(a, b):
    return abs(a - b) / max(abs(a), abs(b)) if a != b else 0.0


def evaluate(registration, name):
    """Replay one case and apply the registered criteria to its original output."""
    rule = registration["criteria"]["device"]["density"]
    case = read_input(FIXTURE / f"input/{name}.txt")
    nodes, samples, control = read_output(FIXTURE / f"output/{name}.txt")
    nz, stored = case["nz"], sorted({key[3] for key in nodes})
    require({key[:3] for key in nodes} == set(case["columns"]) and len(nodes) == len(case["columns"]) * len(stored),
            f"{name}: incomplete original columns")
    require(set(samples) == {(p + 1, v + 1) for p in range(len(case["points"])) for v in range(len(case["levels"]))},
            f"{name}: incomplete original samples")
    # Levels that a large case does not store lie above the contiguous lower part.
    lower = next((k for k in range(1, nz + 1) if k not in stored), nz + 1) - 1
    require(lower >= max(k for k, _ in case["levels"] if k < nz), f"{name}: samples need unstored levels")
    result = {"levels": nz, "columns": len(case["columns"]), "stored_levels": len(stored), "samples": len(samples)}
    fields, controls = {"rho": {}, "drhodz": {}}, {"dry_density": 0, "native_gradient": 0}
    surface, replayed = 0.0, 0
    for column in case["columns"]:
        rows = [nodes[(*column, k)] for k in range(1, lower + 1)]
        heights, uvheights = [row["height"] for row in rows], [row["uvheight"] for row in rows]
        original = [row["rhoh"] for row in rows]
        replay = native_density(case, column)
        require(not outside(replay[0], original[0], rule), f"{name} {column}: surface density differs")
        surface = max(surface, relative(replay[0], original[0]))
        for k in stored[1:]:
            require(replay[k - 1] == nodes[(*column, k)]["rhoh"], f"{name} {column} level {k}: model density differs")
        complete = lower == nz
        # The last stored lower level has no stored neighbour above it.
        used = nz if complete else lower - 1
        density = on_common_heights(heights, uvheights, original) if complete else partial(heights, uvheights, original)
        slope = gradient(heights[:len(density)], density)
        for k in range(used if complete else len(density) - 1):
            require(density[k] == rows[k]["rho"], f"{name} {column} level {k + 1}: density on common heights differs")
            require(slope[k] == rows[k]["drhodz"], f"{name} {column} level {k + 1}: gradient differs")
            replayed += 1
        top = nodes[(*column, nz)]
        require(top["rho"] == top["rhoh"] and top["drhodz"] == nodes[(*column, nz - 1)]["drhodz"],
                f"{name} {column}: top level")
        fields["rho"][column] = [row["rho"] for row in rows]
        fields["drhodz"][column] = [row["drhodz"] for row in rows]
        # Negative controls against the registered device rule.
        dry = native_density(case, column, humid=False)
        controls["dry_density"] += sum(outside(a, b, rule) for a, b in zip(dry[:lower], original, strict=True))
        native_slope = gradient(uvheights, original)

        def allowance(k):
            low, high = max(k - 1, 0), min(k + 1, lower - 1)
            total = sum(max(rule["absolute_kg_m3"], rule["relative"] * rows[i]["rho"]) for i in (low, high))
            return total / (heights[high] - heights[low])

        controls["native_gradient"] += sum(
            abs(native_slope[k] - rows[k]["drhodz"]) > allowance(k) for k in range(len(density) - 1))
    ratios, first_errors, order_errors, drift_errors, rejected = [], [], [], [], 0
    heights = [nodes[1, 0, 0, k]["height"] for k in range(1, lower + 1)]
    shift = 1.0 if case["nx"] == 3 else 0.0
    for (point, level), row in samples.items():
        time, x, y = case["points"][point - 1]
        index, fraction = case["levels"][level - 1]
        low = heights[index - 1]
        z = low if index == nz else add(low, mul(fraction, sub(heights[index], low)))
        require(z == row["z"] and time == row["time"], f"{name}: sample {point}/{level} is at another position")
        values = {field: interpolate(case, heights, fields[field], (time, add(shift, x), y), z) for field in fields}
        require(values["rho"] == (row["indz"], row["rho"]) and values["drhodz"] == (row["indz"], row["drhodz"]),
                f"{name}: sample {point}/{level} differs")
        require(row["ratio"] == div(row["drhodz"], row["rho"]), f"{name}: quotient {point}/{level} differs")
        require(row["drift"] == row["drift_ratio"], f"{name}: turbulence_pbl does not divide after the interpolation")
        ratios.append(row["ratio"])
        other = control[point, level]
        order_errors.append(relative(other["ratio"], row["ratio"]))
        drift_errors.append(relative(other["drift"], row["drift"]))
        rejected += abs(other["ratio"] - row["ratio"]) > 1e-6 and order_errors[-1] > rule["relative"]
        first_errors.append(abs(other["ratio"] - row["ratio"]))
    slopes = [row["drhodz"] for row in nodes.values()]
    result |= {
        "surface_density_max_relative_difference": surface, "replayed_nodes_equal": replayed,
        "gradient_kg_m4": [min(slopes), max(slopes)], "sampled_ratio_per_m": [min(ratios), max(ratios)],
        "quotient_first": {"max_relative_difference": max(order_errors), "max_absolute_per_m": max(first_errors),
                           "max_relative_drift_difference": max(drift_errors), "rejected_samples": rejected},
        "rejected_controls": controls}
    return result


def partial(heights, uvheights, native):
    """Common heights whose bracketing model levels are stored."""
    count = sum(height <= uvheights[-1] for height in heights)
    # A sentinel level keeps the end rules of the complete column out of the stored part.
    return on_common_heights([*heights[:count], math.inf], [*uvheights, math.inf], [*native, 0.0])[:count]


def report(registration):
    result = {"schema": SCHEMA, "cases": {name: evaluate(registration, name) for name in case_names(registration)}}
    cases = result["cases"]
    result["quotient_order"] = "SAMPLE_THEN_DIVIDE"
    require(cases["order"]["quotient_first"]["rejected_samples"] > 0, "the case 'order' does not separate the orders")
    result["device_rule_sensitivity"] = {
        "dry_density": cases["moist"]["rejected_controls"]["dry_density"] > 0,
        "native_gradient": cases["relief"]["rejected_controls"]["native_gradient"] > 0,
        "quotient_first": cases["order"]["quotient_first"]["rejected_samples"] > 0}
    result["output_sha256"] = {name: sha256(FIXTURE / f"output/{name}.txt") for name in cases}
    return rounded(result)


def rounded(value):
    if isinstance(value, dict):
        return {key: rounded(item) for key, item in value.items()}
    if isinstance(value, list):
        return [rounded(item) for item in value]
    return float(f"{value:.4g}") if isinstance(value, float) else value


def matches(committed, fresh):
    """Derived summaries may differ in the last digit, because libm differs between platforms."""
    if isinstance(committed, dict) and isinstance(fresh, dict):
        return committed.keys() == fresh.keys() and all(matches(committed[key], fresh[key]) for key in committed)
    if isinstance(committed, list) and isinstance(fresh, list):
        return len(committed) == len(fresh) and all(map(matches, committed, fresh))
    if isinstance(committed, float) and isinstance(fresh, float):
        return math.isclose(committed, fresh, rel_tol=1e-3, abs_tol=2e-7)
    return committed == fresh


# ---------------------------------------------------------------- actions

def write_inputs(registration):
    (FIXTURE / "input").mkdir(exist_ok=True)
    for name, content in expected_inputs(registration).items():
        (FIXTURE / name).write_bytes(content.encode())


def install(registration, run):
    """Join the registered queries and the columns that the original reader delivered."""
    for name in registration["real"]["cells"]:
        columns = (run / f"grid/{name}.input.txt").read_text(encoding="utf-8")
        (FIXTURE / f"input/{name}.txt").write_bytes((query_text(registration, "real") + columns).encode())


def record(registration, view_path, runs):
    names = case_names(registration)
    require(len(runs) == 2, "two original runs are required")
    grid = {}
    for name in names:
        outputs = [(run / f"output/{name}.txt").read_bytes() for run in runs]
        require(outputs[0] == outputs[1], f"{name}: the two original runs differ")
        if name in registration["real"]["cells"]:
            for run in runs:
                full = (run / f"grid/{name}.output.txt").read_bytes()
                require(full == outputs[0], f"{name}: the complete grid gives other values")
                columns = (run / f"grid/{name}.input.txt").read_text(encoding="utf-8")
                require((FIXTURE / f"input/{name}.txt").read_text(encoding="utf-8")
                        == query_text(registration, "real") + columns, f"{name}: input is not from this grid")
            grid[name] = hashlib.sha256(outputs[0]).hexdigest()
        (FIXTURE / "output").mkdir(exist_ok=True)
        (FIXTURE / f"output/{name}.txt").write_bytes(outputs[0])
    for run in runs:
        for member, digest in registration["real"]["analyses"].items():
            require(sha256(run / f"analyses/{member}/complete.grib") == digest, f"{member}: other analysis")
    selection = [line for line in (runs[0] / "grid/run.log").read_text(encoding="utf-8").splitlines()
                 if line.startswith("real-")]
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    files = [*SOURCES, FIXTURE / "registration.json", FIXTURE / "real-queries.txt",
             *(FIXTURE / f"{kind}/{name}.txt" for name in names for kind in ("input", "output"))]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.density-gradient-oracle.v1",
        "claim": "Output of unmodified routines with prescribed columns. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs), "view": view,
        "complete_grid": {"equal_output_sha256": grid, "analyses": registration["real"]["analyses"],
                          "selection": "name, reference column i j, cell i j (from 0)", "columns": selection},
        "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in files}})


def check(registration):
    for name, content in expected_inputs(registration).items():
        require((FIXTURE / name).read_bytes() == content.encode(), f"{name} is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    for name in case_names(registration):
        for kind in ("input", "output"):
            require(f"{FIXTURE.relative_to(ROOT).as_posix()}/{kind}/{name}.txt" in receipt["sha256"],
                    f"{kind} of {name} has no receipt")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    fresh = report(registration)
    require(matches(load(FIXTURE / "report.json"), fresh), "report.json is stale")
    print(f"density gradient originals: {len(fresh['cases'])} cases replay")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("inputs")
    action = commands.add_parser("install")
    action.add_argument("run", type=Path)
    action = commands.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    commands.add_parser("report")
    commands.add_parser("check")
    args = parser.parse_args()
    registration = load(FIXTURE / "registration.json")
    try:
        if args.action == "inputs":
            write_inputs(registration)
        elif args.action == "install":
            install(registration, args.run)
        elif args.action == "record":
            record(registration, args.view, args.runs)
        elif args.action == "report":
            probe.write_json(FIXTURE / "report.json", report(registration))
        else:
            check(registration)
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"density gradient originals failed: {error}")


if __name__ == "__main__":
    main()
