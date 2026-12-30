#!/usr/bin/env python3
"""Inputs, record, replay and offline check of the zero-stress branch of the original reader (#649).

``inputs`` writes the case inputs from the registration. ``members`` prepares a run directory for the
local check of the genuine stage B analyses. ``record`` keeps two equal original runs. ``report``
applies the registered criteria. ``device`` writes the cells and bounds of the device rule (#113).
``check`` repeats all of it for the committed files, without Docker.

``repair`` is a binary32 evaluation of the rule that docs/research/zero-surface-stress-649.md
documents. It shows that the source trace is right. It is not a production implementation.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import shutil
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_routine_probe as probe  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/zero-surface-stress-649-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("zero_stress_oracle.f90", "zero_stress_oracle.sh")]
MISSING = 9999.0
# Offsets of the neighbours in the order in which windfields_mod.f90 adds them.
INTERIOR = ((-1, -1), (1, 1), (1, 0), (-1, 0), (0, 1), (0, -1), (-1, 1), (1, -1))
BORDER = {  # (west, east, south, north) edge of the grid
    (True, False, True, False): ((1, 1), (1, 0), (0, 1)),
    (False, True, False, True): ((-1, -1), (-1, 0), (0, -1)),
    (True, False, False, True): ((1, -1), (1, 0), (0, -1)),
    (False, True, True, False): ((-1, 1), (-1, 0), (0, 1)),
    (True, False, False, False): ((1, 1), (1, 0), (0, 1), (0, -1), (1, -1)),
    (False, True, False, False): ((-1, 1), (-1, 0), (0, 1), (0, -1), (-1, -1)),
    (False, False, True, False): ((1, 1), (1, 0), (-1, 0), (0, 1), (-1, 1)),
    (False, False, False, True): ((1, -1), (1, 0), (-1, 0), (0, -1), (-1, -1)),
}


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

def number(value):
    """A registered number in N/m2 or W/m2: an integer counts units of 1e-4."""
    if value == "missing":
        return MISSING
    return float(value) if isinstance(value, str) else value / 10000


def case_input(registration, name):
    """Encoding and prescribed fields, indexed by (i, j) from the south-west."""
    case = registration["cases"][name]
    fields = [{(i, j): value for j, row in enumerate(registration[key]) for i, value in enumerate(row)}
              for key in ("eastward", "northward", "heat_flux")]
    if "zero_component" in case:
        component = ("eastward", "northward").index(case["zero_component"])
        fields[component] = dict.fromkeys(fields[component], 0)
    if "heat" in case:
        fields[2] = dict.fromkeys(fields[2], case["heat"])
    for i, j, eastward, northward in case["set"]:
        require((i, j) in fields[0], f"{name}: cell outside the grid")
        fields[0][i, j], fields[1][i, j] = eastward, northward
    return case.get("encoding", "packed"), [{cell: number(v) for cell, v in field.items()} for field in fields]


def expected_inputs(registration):
    nx, ny = registration["grid"]["nx"], registration["grid"]["ny"]
    files = {}
    for name in registration["cases"]:
        encoding, fields = case_input(registration, name)
        rows = [" ".join(repr(field[i, j]) for field in fields) for j in range(ny) for i in range(nx)]
        files[f"input/{name}.txt"] = "\n".join([f"{encoding} {nx} {ny}", *rows]) + "\n"
    return files


def read_output(path, registration):
    """Words of the decoded eastward, northward and heat flux, then original stress and heat flux."""
    *lines, last = Path(path).read_text(encoding="utf-8").splitlines()
    marker, count = last.split()
    require(marker == "NO_FLUX_DATA" and count in ("0", "1"), f"{path}: no method marker")
    fields = [{} for _ in range(5)]
    for line in lines:
        i, j, *words = line.split()
        require((int(i), int(j)) not in fields[0], f"{path}: repeated cell")
        for field, value in zip(fields, words, strict=True):
            field[int(i), int(j)] = struct.unpack(">f", bytes.fromhex(value))[0]
    grid = registration["grid"]
    require(len(fields[0]) == grid["nx"] * grid["ny"], f"{path}: incomplete grid")
    require(all(math.isfinite(v) for field in fields for v in field.values()), f"{path}: nonfinite word")
    return fields, count == "1"


# ---------------------------------------------------------------- rule of the original

def extent(field):
    return max(i for i, _ in field) + 1, max(j for _, j in field) + 1


def neighbours(cell, nx, ny):
    i, j = cell
    border = (i == 0, i == nx - 1, j == 0, j == ny - 1)
    return [(i + di, j + dj) for di, dj in (BORDER[border] if any(border) else INTERIOR)]


def mean(field, cells):
    total = field[cells[0]]
    for cell in cells[1:]:
        total = f32(total + field[cell])
    return f32(total / len(cells))


def is_pair(eastward, northward, cell):
    """Both components are zero. Negative zero counts, a tiny value does not."""
    return eastward[cell] == 0 and northward[cell] == 0


def magnitude(eastward, northward):
    return {cell: f32(math.sqrt(f32(f32(value * value) + f32(northward[cell] * northward[cell]))))
            for cell, value in eastward.items()}


def scan(nx, ny):
    """Columns from west to east, in each column rows from south to north."""
    return [(i, j) for i in range(nx) for j in range(ny)]


def repair(eastward, northward, groups=None, test=is_pair):
    """windfields_mod.f90:2371-2410. Cells of one group see only values of earlier groups."""
    nx, ny = extent(eastward)
    eastward, northward = dict(eastward), dict(northward)
    for group in groups or [[cell] for cell in scan(nx, ny)]:
        filled = {cell: (mean(eastward, neighbours(cell, nx, ny)), mean(northward, neighbours(cell, nx, ny)))
                  for cell in group if test(eastward, northward, cell)}
        for cell, (east, north) in filled.items():
            eastward[cell], northward[cell] = east, north
    return eastward, northward


def wavefronts(nx, ny):
    """Groups of equal 2i+j. The scan order between neighbours is the order of these groups."""
    return [[(i, j) for i, j in scan(nx, ny) if 2 * i + j == front] for front in range(2 * (nx - 1) + ny)]


# ---------------------------------------------------------------- wrong rules

def without_fill(eastward, northward):
    return magnitude(eastward, northward)


def simultaneous_fill(eastward, northward):
    return magnitude(*repair(eastward, northward, groups=[list(eastward)]))


def rows_first_scan(eastward, northward):
    order = sorted(eastward, key=lambda cell: (cell[1], cell[0]))
    return magnitude(*repair(eastward, northward, groups=[[cell] for cell in order]))


def mean_of_magnitudes(eastward, northward):
    values = magnitude(eastward, northward)
    zero = dict.fromkeys(values, 0.0)
    return repair(values, zero)[0]


def any_component_zero(eastward, northward):
    return magnitude(*repair(eastward, northward, test=lambda e, n, cell: e[cell] == 0 or n[cell] == 0))


def nonzero_neighbours_only(eastward, northward):
    nx, ny = extent(eastward)
    eastward, northward = dict(eastward), dict(northward)
    for cell in scan(nx, ny):
        if is_pair(eastward, northward, cell):
            cells = [c for c in neighbours(cell, nx, ny) if not is_pair(eastward, northward, c)]
            if cells:
                eastward[cell], northward[cell] = mean(eastward, cells), mean(northward, cells)
    return magnitude(eastward, northward)


def repeat_until_filled(eastward, northward):
    for _ in range(len(eastward)):
        eastward, northward = repair(eastward, northward)
    return magnitude(eastward, northward)


CONTROLS = {"no_fill": without_fill, "simultaneous_fill": simultaneous_fill, "rows_first_scan": rows_first_scan,
            "mean_of_magnitudes": mean_of_magnitudes, "any_component_zero": any_component_zero,
            "nonzero_neighbours_only": nonzero_neighbours_only, "repeat_until_filled": repeat_until_filled}


# ---------------------------------------------------------------- criteria

def words(field):
    return {cell: word(value) for cell, value in field.items()}


def differing(left, right):
    left, right = words(left), words(right)
    require(left.keys() == right.keys(), "grids differ")
    return sum(left[cell] != right[cell] for cell in left)


def is_registered(decoded, registered, encoding):
    """ecCodes unpacks in binary32, so a packed word can miss the nearest one by a few last places."""
    if encoding == "ieee" or registered == MISSING:
        return word(decoded) == word(f32(registered))
    return (decoded == 0) == (registered == 0) and round(decoded * 10000) == round(registered * 10000)


def evaluate(registration, name):
    case = registration["cases"][name]
    (eastward, northward, heat, stress, original_heat), profile = read_output(FIXTURE / f"output/{name}.txt", registration)
    encoding, prescribed = case_input(registration, name)
    for label, decoded, registered in zip(("eastward", "northward", "heat flux"), (eastward, northward, heat),
                                          prescribed, strict=True):
        require(all(is_registered(decoded[cell], value, encoding) for cell, value in registered.items()),
                f"{name}: decoded {label} is not the registered value")
    require(profile == (case.get("expect") == "profile"), f"{name}: the original took the other method")
    pairs = [cell for cell in eastward if is_pair(eastward, northward, cell)]
    result = {"zero_pairs": len(pairs), "profile_method": profile}
    if profile:
        return result
    require(differing(heat, original_heat) == 0, f"{name}: the original changed the heat flux")
    nx, ny = extent(eastward)
    filled = repair(eastward, northward)
    require(differing(magnitude(*filled), stress) == 0, f"{name}: the replay differs from the original")
    grouped = repair(eastward, northward, groups=wavefronts(nx, ny))
    require(all(differing(a, b) == 0 for a, b in zip(filled, grouped, strict=True)), f"{name}: the wavefront order differs")
    return result | {
        "stress_zero_after": sum(value == 0 for value in stress.values()),
        "cells_changed": differing(stress, without_fill(eastward, northward)),
        "cells_rejecting": {control: count for control, rule in CONTROLS.items()
                            if (count := differing(stress, rule(eastward, northward)))}}


def report(registration):
    cases = {name: evaluate(registration, name) for name in registration["cases"]}
    require(registration["negative_controls"].keys() == CONTROLS.keys(), "other controls than registered")
    for control, name in registration["negative_controls"].items():
        require(control in cases[name]["cells_rejecting"], f"{name} does not reject {control}")
    profile = [read_output(FIXTURE / f"output/{name}.txt", registration)[0][3:]
               for name, case in cases.items() if case["profile_method"]]
    require(len(profile) == 2 and all(differing(a, b) == 0 for a, b in zip(*profile, strict=True)),
            "the profile method depends on the present records")
    return {"schema": "flexpart-gpu.zero-surface-stress-report.v1",
            "verdict": "The documented rule gives every word of the original. No device result.", "cases": cases}


# ---------------------------------------------------------------- device rule (#113, Z-2)

def device_bounds(rule, eastward, northward):
    """Largest difference that rounding can cause between a device magnitude and the original, for each cell."""
    unit, nx, ny = 2.0 ** -23, *extent(eastward)
    components = []
    raw = eastward, northward
    for field, filled in zip(raw, repair(*raw), strict=True):
        # The scan has not reached the later neighbours, so they still have their decoded words.
        value, bound = dict(field), dict.fromkeys(field, 0.0)
        for cell in scan(nx, ny):
            if is_pair(*raw, cell):
                cells = neighbours(cell, nx, ny)
                size = math.fsum(abs(value[c]) + bound[c] for c in cells)
                additions = rule["addition"] * unit * (len(cells) - 1) * size
                value[cell] = filled[cell]
                bound[cell] = ((math.fsum(bound[c] for c in cells) + additions) / len(cells)
                               + rule["division"] * unit * abs(filled[cell]))
        components.append((value, bound))
    (east, east_bound), (north, north_bound) = components
    return {cell: east_bound[cell] + north_bound[cell] + rule["underflow_n_m2"]
            + rule["magnitude"] * unit * math.sqrt(east[cell] ** 2 + north[cell] ** 2) for cell in scan(nx, ny)}


def rounded_up(value):
    """Four digits, not below the value, so that the committed numbers do not depend on the platform."""
    return float(f"{value * 1.0005:.3e}")


def meets_device_rule(original, candidate, bounds):
    """The complete rule for one case: equal zeros, and every magnitude inside its bound."""
    return all((candidate[cell] == 0) == (original[cell] == 0)
               and abs(candidate[cell] - original[cell]) <= bounds[cell] for cell in original)


def device_cases(registration, rule):
    result = {}
    for name, case in registration["cases"].items():
        if case.get("expect") == "profile":
            continue
        (eastward, northward, _, stress, _), _ = read_output(FIXTURE / f"output/{name}.txt", registration)
        bounds = {cell: rounded_up(bound) for cell, bound in device_bounds(rule, eastward, northward).items()}
        require(meets_device_rule(stress, magnitude(*repair(eastward, northward)), bounds), f"{name}: replay outside")
        for control in (c for c, case_name in registration["negative_controls"].items() if case_name == name):
            require(not meets_device_rule(stress, CONTROLS[control](eastward, northward), bounds),
                    f"the device rule accepts {control} in {name}")
        order = sorted(bounds, key=lambda cell: (cell[1], cell[0]))
        result[name] = {"filled": [list(cell) for cell in order if is_pair(eastward, northward, cell)],
                        "zero_after": [list(cell) for cell in order if stress[cell] == 0],
                        "magnitude_bound_n_m2": [bounds[cell] for cell in order]}
    return result


def device_registration(registration):
    """The hand-written rule with its evaluated cases, one line for each case."""
    document = load(FIXTURE / "device-registration.json")
    cases = device_cases(registration, document["epsilons"])
    lines = ",\n".join(f"    {json.dumps(name)}: {json.dumps(case)}" for name, case in cases.items())
    head = json.dumps({key: value for key, value in document.items() if key != "cases"}, indent=2)
    return head.removesuffix("\n}") + ',\n  "cases": {\n' + lines + "\n  }\n}\n"


# ---------------------------------------------------------------- genuine analyses, local only

def genuine_members(registration):
    return load(ROOT / registration["genuine"]["digests"])


def write_members(registration, prepared, run):
    """Copy the prepared analyses of the committed manifest into a run directory."""
    manifest = load(ROOT / registration["genuine"]["dataset"])
    names = []
    for entry in manifest["analyses"]:
        name, source = Path(entry["file"]).parent.name, prepared / entry["file"]
        require(sha256(source) == entry["sha256"], f"{source}: not the file of the committed manifest")
        (run / "analyses" / name).mkdir(parents=True)
        shutil.copyfile(source, run / "analyses" / name / "complete.grib")
        names.append(name)
    (run / "analyses/members.txt").write_bytes("\n".join([str(len(names)), *names, ""]).encode())


def genuine_record(registration, run):
    digests, result = genuine_members(registration), {}
    nx, ny = digests["grid"]["nx"], digests["grid"]["ny"]
    for name, committed in digests["analyses"].items():
        data = (run / f"genuine/{name}.f32").read_bytes()
        size = 4 * nx * ny
        require(len(data) == 3 * size, f"{name}: incomplete original words")
        parts = [data[k * size:(k + 1) * size] for k in range(3)]
        for part, field in zip(parts, ("surface_stress_eastward", "surface_stress_northward")):
            require(hashlib.sha256(part).hexdigest() == committed["f32_le_sha256"][field], f"{name}: other {field}")
        eastward, northward, stress = (
            {(k % nx, k // nx): value for k, value in enumerate(struct.unpack(f"<{nx * ny}f", part))} for part in parts)
        pairs = sum(is_pair(eastward, northward, cell) for cell in eastward)
        require(pairs == committed["unfilled_zero_stress_cells"] == 0, f"{name}: {pairs} zero pairs")
        require(differing(magnitude(*repair(eastward, northward)), stress) == 0, f"{name}: the replay differs from the original")
        result[name] = {"zero_pairs": pairs, "cells": nx * ny, "stress_magnitude_f32_le_sha256": hashlib.sha256(parts[2]).hexdigest()}
    return result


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
    genuine = [genuine_record(registration, run) for run in runs]
    require(genuine[0] == genuine[1], "the two genuine runs differ")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    files = [*SOURCES, ROOT / registration["grid"]["base"], *fixture_files(registration)]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.zero-surface-stress-oracle.v1",
        "claim": "Output of the unmodified reader for prescribed flux records. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs), "view": view, "genuine_stage_b": genuine[0],
        "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in files}})


def check(registration):
    for name, content in expected_inputs(registration).items():
        require((FIXTURE / name).read_bytes() == content.encode(), f"{name} is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    for path in fixture_files(registration):
        require(path.relative_to(ROOT).as_posix() in receipt["sha256"], f"{path.name} has no receipt")
    require(receipt["genuine_stage_b"].keys() == genuine_members(registration)["analyses"].keys(), "other genuine analyses")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    fresh = report(registration)
    require(load(FIXTURE / "report.json") == fresh, "report.json is stale")
    require((FIXTURE / "device-registration.json").read_text(encoding="utf-8") == device_registration(registration),
            "device-registration.json is stale")
    print(f"zero surface stress originals: {len(fresh['cases'])} cases replay")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("inputs")
    action = commands.add_parser("members")
    action.add_argument("prepared", type=Path)
    action.add_argument("run", type=Path)
    action = commands.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    commands.add_parser("report")
    commands.add_parser("device")
    commands.add_parser("check")
    args = parser.parse_args()
    registration = load(FIXTURE / "registration.json")
    try:
        if args.action == "inputs":
            write_inputs(registration)
        elif args.action == "members":
            write_members(registration, args.prepared, args.run)
        elif args.action == "record":
            record(registration, args.view, args.runs)
        elif args.action == "report":
            probe.write_json(FIXTURE / "report.json", report(registration))
        elif args.action == "device":
            (FIXTURE / "device-registration.json").write_bytes(device_registration(registration).encode())
        else:
            check(registration)
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"zero surface stress originals failed: {error}")


if __name__ == "__main__":
    main()
