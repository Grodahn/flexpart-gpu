#!/usr/bin/env python3
"""Original thermal tropopause of prescribed and real columns (#651).

``extract`` reads the registered real columns (needs ecCodes and FLEXPART_DATA_ROOT). ``inputs`` writes the
synthetic columns. ``record`` keeps two equal original runs. ``report`` audits them against the documented
rule. ``check`` repeats the audit for the committed files, without Docker, ecCodes or a GPU.

The binary32 replay below only audits the original rows, builds the edge columns and the negative controls.
The oracle is the stored output of the unmodified ``calcpar``.
"""

import argparse
import json
import math
import os
from pathlib import Path
import re
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/turbulence")]
from convective_pbl import GA, R_AIR, Single, vapour_pressure  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402
from vertical_boundaries import load, require, sha256  # noqa: E402

FIXTURE = ROOT / "fixtures/meteorology/tropopause-651-v1"
SOURCES = [ROOT / "scripts/meteorology" / name for name in ("tropopause_oracle.f90", "tropopause_oracle.sh")]
INPUTS = ("real-columns.txt", "synthetic-columns.txt")
SCHEMA = "flexpart-gpu.tropopause-report.v1"
CONST = R_AIR / GA


def word(value):
    return struct.unpack("<I", struct.pack("<f", value))[0]


def number(text):
    return Single(struct.unpack("<f", struct.pack("<I", int(text, 16)))[0])


def step(value, count):
    """The binary32 number ``count`` steps away from a positive value."""
    return Single(struct.unpack("<f", struct.pack("<I", word(value) + count))[0])


# --- Logarithm of the pinned environment ------------------------------------------------------------

LOGF = (ROOT / "src/meteorology/vertical/pinned_logf.rs").read_text(encoding="utf-8")
LOGF_TABLE = [struct.unpack("<2d", struct.pack("<2Q", *(int(part.replace("_", ""), 16) for part in pair)))
              for pair in re.findall(r"^    \((0x\w+), (0x\w+)\),$", LOGF, re.M)]
QUARTIC, CUBIC, QUADRATIC = (float(re.search(rf"const {name}: f64 = (\S+);", LOGF)[1].replace("_", ""))
                             for name in ("QUARTIC", "CUBIC", "QUADRATIC"))


def log(value):
    """The binary32 logf of the pinned environment, in the form of its owner (pinned_logf.rs, #424)."""
    bits = word(value)
    offset = (bits - 0x3F330000) & 0xFFFFFFFF
    exponent = (offset >> 23) - (512 if offset >> 31 else 0)
    inverse, base = LOGF_TABLE[offset >> 19 & 15]
    reduced = struct.unpack("<f", struct.pack("<I", (bits - (offset & 0xFF800000)) & 0xFFFFFFFF))[0]
    r = reduced * inverse - 1.0
    square = r * r
    return Single((QUARTIC * square + (CUBIC * r + QUADRATIC)) * square + (base + exponent * math.log(2.0) + r))


# --- Documented rule ------------------------------------------------------------------------------

def level_heights(group, column):
    """calcpar (1081-1103): heights above ground of level 1 (ground) and all model levels."""
    ps, t2, td2 = column["surface"]
    tv_old, p_old, heights = t2 * (1.0 + Single(0.378) * vapour_pressure(td2) / ps), ps, [Single(0.0)]
    for a, b, t, q in zip(group["a"], group["b"], column["t"], column["q"], strict=True):
        pressure, tv = a + b * ps, t * (1.0 + Single(0.608) * q)
        if abs(tv - tv_old) > Single(0.2):
            heights.append(heights[-1] + CONST * log(p_old / pressure) * (tv - tv_old) / log(tv / tv_old))
        else:
            heights.append(heights[-1] + CONST * log(p_old / pressure) * tv)
        tv_old, p_old = tv, pressure
    return heights


def minimum_height(group, row):
    """calcpar (958-970), from the latitude of the row."""
    latitude = group["ylat0"] + Single(row) * group["dy"]
    if -20 <= latitude <= 20:
        return Single(5000.0)
    if 20 < latitude < 40:
        return 2500.0 + (40.0 - latitude) * 125.0
    if -40 < latitude < -20:
        return 2500.0 + (40.0 + latitude) * 125.0
    return Single(2500.0)


def select(group, row, column, heights, wrong=None):
    """calcpar (1105-1141): index of the tropopause level (0 is the ground) or None."""
    lowest = {"fixed_minimum": Single(2500.0), "from_ground": Single(0.0)}.get(wrong, minimum_height(group, row))
    temperature = [column["surface"][1], *column["t"]]
    if wrong == "virtual_lapse":
        temperature[1:] = [t * (1.0 + Single(0.608) * q) for t, q in zip(column["t"], column["q"])]
    count = len(heights)
    start = next((k for k in range(0 if wrong == "ground_starts_layer" else 1, count)
                  if (heights[k] > lowest if wrong == "above_minimum" else heights[k] >= lowest)
                  or wrong == "ground_starts_layer"), count - 1)
    for k in range(start, count):
        for above in range(k + 1, count):
            span = heights[above] - heights[k]
            lapse = (temperature[k] - temperature[above]) / span
            stable = lapse <= Single(0.002) if wrong == "lapse_allowed_equal" else lapse < Single(0.002)
            if span >= 2000.0 if wrong == "span_reached" else span > 2000.0:
                if stable:
                    return above if wrong == "upper_level" else k
                break
            if wrong == "wmo_all_levels" and not stable:
                break
    return None


# --- Columns --------------------------------------------------------------------------------------

def group_lines(group):
    """One group: header, level coefficients, then surface, temperature and humidity of each column."""
    def words(values):
        return " ".join(f"{word(value):08X}" for value in values)
    yield (f"{group['id']} {group['nx']} {group['ny']} {len(group['a'])} {int(group['keep'])} {int(group['trace'])} "
           f"{words([group['ylat0'], group['dy']])}")
    yield words(group["a"])
    yield words(group["b"])
    for column in group["columns"]:
        for name in ("surface", "t", "q"):
            yield words(column[name])


def read_groups(path):
    lines, groups = iter(path.read_text(encoding="ascii").splitlines()), []
    for header in lines:
        name, nx, ny, levels, keep, trace, ylat0, dy = header.split()
        group = {"id": name, "nx": int(nx), "ny": int(ny), "keep": keep == "1", "trace": trace == "1",
                 "ylat0": number(ylat0), "dy": number(dy)}

        def numbers(count):
            values = [number(value) for value in next(lines).split()]
            require(len(values) == count, f"{name}: incomplete column")
            return values
        group["a"], group["b"] = numbers(int(levels)), numbers(int(levels))
        group["columns"] = [{"surface": numbers(3), "t": numbers(int(levels)), "q": numbers(int(levels))}
                            for _ in range(group["nx"] * group["ny"])]
        groups.append(group)
    return groups


def write_groups(name, groups):
    lines = [line for group in groups for line in group_lines(group)]
    (FIXTURE / name).write_bytes(("\n".join(lines) + "\n").encode("ascii"))


def pressure_levels(heights, temperatures=None, ps=100000.0):
    """Pressures whose heights are near the given heights for these temperatures (isothermal 250 K if none)."""
    result, z0, t0, pressure = [], 0.0, (temperatures or [250.0])[0], ps
    for z1, t1 in zip(heights, temperatures or [250.0] * len(heights), strict=True):
        mean = t1 if t1 == t0 else (t1 - t0) / math.log(t1 / t0)
        pressure *= math.exp(-(z1 - z0) * 9.81 / (287.05 * mean))
        result.append(Single(pressure))
        z0, t0 = z1, t1
    return result


def dry(temperatures, ps=100000.0, ground=None, humidity=None):
    t = [Single(value) for value in temperatures]
    ground = Single(ground if ground is not None else t[0])
    return {"surface": [Single(ps), ground, Single(200.0)], "t": t,
            "q": [Single(value) for value in humidity or [0.0] * len(t)]}


def make_group(name, a, columns, *, b=None, ylat0=50.0, dy=1.0, nx=None, keep=False):
    nx = nx or len(columns)
    return {"id": name, "nx": nx, "ny": len(columns) // nx, "keep": keep, "trace": True, "ylat0": Single(ylat0),
            "dy": Single(dy), "a": a, "b": b or [Single(0.0)] * len(a), "columns": columns}


def profile(heights, *corners):
    """Temperatures at nominal heights from (height, temperature) corners, linear in between."""
    values = []
    for z in heights:
        (z0, t0), (z1, t1) = next(pair for pair in zip(corners, corners[1:]) if pair[0][0] <= z <= pair[1][0])
        values.append(t0 + (t1 - t0) * (z - z0) / (z1 - z0))
    return values


def search(group, columns, met):
    """First column of a finite list whose replayed heights meet the wanted equality."""
    for column in columns:
        if met(column, level_heights(group, column)):
            return column
    raise ValueError(f"{group['id']}: no column has the wanted equality")


def changed(column, level, count):
    """The same column with one temperature moved by ``count`` binary32 steps."""
    result = {name: list(values) for name, values in column.items()}
    result["t"][level - 1] = step(result["t"][level - 1], count)
    return result


def edge_groups():
    """Three pairs of columns, each pair with levels whose nominal heights fit its own temperatures."""
    nominal = [1500.0, 2500.0, 3500.0, 4500.0, 5000.0, 7000.0, 8000.0, 10500.0, 13000.0]
    tries = [0, *(count for size in range(1, 20000) for count in (size, -size))]

    def pair(name, temperatures, make):
        group = make_group(name, pressure_levels(nominal, temperatures), [], nx=1)
        columns = make(group, dry(temperatures))
        return dict(group, columns=columns, nx=2, ny=1)

    # Levels 2 and 4 are 2000 m apart. The lapse between them is stable, that to level 5 is not.
    def span(group, base):
        def variants():
            yield from (changed(changed(base, 2, first), 4, count) for first in range(50) for count in tries[:200])
        return [search(group, variants(), lambda _, z: z[4] - z[2] == 2000.0),
                search(group, variants(), lambda _, z: 2000.0 < z[4] - z[2] < 2000.001)]

    # Level 2 is at exactly 2500 m, or at the last number below it.
    def height(group, base):
        exact = search(group, (changed(base, 2, count) for count in tries), lambda _, z: z[2] == 2500.0)
        return [exact, search(group, (changed(exact, 2, count) for count in tries), lambda _, z: z[2] == step(Single(2500.0), -1))]

    # The quotient from level 2 to level 5 is the binary32 number 0.002, or one of the last below it.
    def lapse(group, base):
        def variants():
            for first in range(400):
                middle = changed(base, 3, first)
                z = level_heights(group, middle)
                middle["t"][4] = Single(float(middle["t"][1]) - 0.002 * float(z[5] - z[2]))
                yield from (changed(middle, 5, count) for count in range(-3, 4))
        limit = Single(0.002)
        return [search(group, variants(), lambda column, z: edge_lapse(column, z) == limit),
                search(group, variants(), lambda column, z: step(limit, -4) <= edge_lapse(column, z) < limit)]

    return [pair("edge-span", [250.0, 250.0, 248.5, 247.0, 243.0, 226.0, 217.0, 205.0, 205.0], span),
            pair("edge-height", [250.0] * 9, height),
            pair("edge-lapse", [250.0, 250.0, 248.0, 246.0, 245.0, 230.0, 222.0, 205.0, 205.0], lapse)]


def edge_lapse(column, z):
    """Quotient from level 2 to the first level more than 2000 m above it."""
    above = next(k for k in range(3, len(z)) if z[k] - z[2] > 2000.0)
    return (column["t"][1] - column["t"][above - 1]) / (z[above] - z[2])


def synthetic_groups():
    latitude = [60.0 + 125.0 * index for index in range(1, 45)] + [8000.0, 9000.0]
    groups = [make_group("latitude", pressure_levels(latitude), [dry([250.0] * len(latitude))] * 83,
                         ylat0=-41.0, nx=1)]

    fine = [250.0 * index for index in range(1, 73)]
    top = (18000.0, 216.5)
    layers = [
        dry(profile(fine, (0.0, 288.0), (11000.0, 216.5), top)),                                     # standard
        dry(profile(fine, (0.0, 288.0), (500.0, 288.0), (1500.0, 294.0), (4500.0, 290.0), (12000.0, 240.0), (18000.0, 240.0))),
        dry(profile(fine, (0.0, 288.0), (3000.0, 268.5), (5500.0, 268.5), (11000.0, 232.0), (18000.0, 232.0))),
        dry(profile(fine, (0.0, 288.0), (9000.0, 229.5), (12000.0, 235.0), (18000.0, 235.0))),       # inversion
        dry(profile(fine, (0.0, 288.0), (8000.0, 236.0), (9000.0, 232.5), (10000.0, 236.0), (12500.0, 216.0), top)),
        dry(profile(fine, (0.0, 303.0), (3000.0, 290.0), (5250.0, 286.4), (12000.0, 240.0), (18000.0, 240.0)),
            humidity=[max(0.0, 0.020 - max(0.0, z - 3000.0) * 0.020 / 2000.0) for z in fine]),       # moist
        dry(profile(fine, (0.0, 270.0), (8000.0, 218.0), (18000.0, 218.0)), ground=230.0),           # cold ground
    ]
    groups.append(make_group("layers", pressure_levels(fine), layers))
    groups += edge_groups()

    standard = profile(fine, (0.0, 288.0), (11000.0, 216.5), top)
    sigma = [Single(float(value) / 100000.0) for value in pressure_levels(fine)]
    groups.append(make_group("terrain", [Single(0.0)] * len(sigma), [dry(standard, ps) for ps in (1.0e5, 8.5e4, 6.5e4)], b=sigma))

    coarse = [500.0 * index for index in range(1, 25)]
    steep = profile(coarse, (0.0, 288.0), (12000.0, 210.0))
    late = profile(coarse, (0.0, 288.0), (10250.0, 221.4), (12000.0, 221.4))
    low = [Single(float(value)) for value in pressure_levels([200.0 * index for index in range(1, 11)])]
    groups.append(make_group("missing", pressure_levels(coarse), [dry(steep), dry(late)]))
    groups.append(make_group("missing-low", low, [dry([250.0] * 10), dry([260.0] * 10)]))
    before = [dry(profile(coarse, (0.0, 288.0), (z, 288.0 - 0.0065 * z), (12000.0, 288.0 - 0.0065 * z)))
              for z in (5000.0, 6000.0, 7000.0, 8000.0)]
    after = [before[3], dry(steep), before[0], dry(late)]
    groups.append(make_group("stale-before", pressure_levels(coarse), before))
    groups.append(make_group("stale-after", pressure_levels(coarse), after, keep=True))
    return groups


# --- Real columns ---------------------------------------------------------------------------------

def read_analysis(path):
    """Binary32 fields of one prepared analysis, south row first, with the level centres of the original."""
    import eccodes
    fields, grid, pv = {}, None, None
    with open(path, "rb") as handle:
        while (message := eccodes.codes_grib_new_from_file(handle)) is not None:
            name = eccodes.codes_get(message, "shortName")
            if name in ("t", "q", "sp", "2t", "2d"):
                nx, ny = (eccodes.codes_get(message, key) for key in ("Ni", "Nj"))
                require(eccodes.codes_get(message, "jScansPositively") == 0, "rows must run from north to south")
                values = eccodes.codes_get_values(message)
                level = eccodes.codes_get(message, "level") if name in ("t", "q") else 0
                require((name, level) not in fields, f"repeated field {name} {level}")
                fields[name, level] = [values[row * nx:(row + 1) * nx] for row in reversed(range(ny))]
                found = (nx, ny, eccodes.codes_get(message, "latitudeOfLastGridPointInDegrees"),
                         eccodes.codes_get(message, "jDirectionIncrementInDegrees"))
                require(grid in (None, found), "fields on different grids")
                grid = found
                if name == "t" and pv is None:
                    pv = [Single(value) for value in eccodes.codes_get_array(message, "pv")]
            eccodes.codes_release(message)
    levels = len(pv) // 2 - 1
    require(len(fields) == 2 * levels + 3, "incomplete analysis")
    a, b = pv[:levels + 1], pv[levels + 1:]
    # readwind (windfields_mod.f90:741-762): interfaces from the ground up, centres are their means.
    centres = [[Single(0.5) * (half[k] + half[k - 1]) for k in range(levels, 0, -1)] for half in (a, b)]
    return {"fields": fields, "grid": grid, "a": centres[0], "b": centres[1], "levels": levels}


def real_column(analysis, x, y):
    def at(name, level=0):
        return Single(analysis["fields"][name, level][y][x])
    order = range(analysis["levels"], 0, -1)
    return {"surface": [at("sp"), at("2t"), at("2d")], "t": [at("t", k) for k in order], "q": [at("q", k) for k in order]}


def extreme_cell(analysis, name):
    """Cell of the lowest or highest replayed tropopause on every fourth row and column."""
    nx, ny, south, dy = analysis["grid"]
    found = []
    for y in range(0, ny, 4):
        group = {"a": analysis["a"], "b": analysis["b"], "ylat0": Single(south), "dy": Single(dy)}
        for x in range(0, nx, 4):
            column = real_column(analysis, x, y)
            heights = level_heights(group, column)
            level = select(group, y, column, heights)
            require(level is not None, "a real column has no tropopause")
            found.append((float(heights[level]), x, y))
    return (min if name == "lowest" else max)(found)[1:]


def extract(registration):
    section, analyses, groups, sources = registration["real_columns"], {}, [], {}
    for name, source in section["sources"].items():
        root = ROOT if source["root"] == "repository" else Path(os.environ["FLEXPART_DATA_ROOT"])
        analyses[name] = read_analysis(root / source["path"])
        sources[name] = {"path": source["path"], "sha256": sha256(root / source["path"]),
                         "grid": dict(zip(("nx", "ny", "ylat0", "dy"), analyses[name]["grid"]))}
    cells = {}
    for entry in section["groups"]:
        analysis = analyses[entry["source"]]
        _, _, south, dy = analysis["grid"]
        if "select" in entry:
            (x0, y0), (sx, sy), (nx, ny) = extreme_cell(analysis, entry["select"].split()[0]), (1, 1), (1, 1)
        else:
            (x0, y0), (sx, sy), (nx, ny) = entry["first_cell"], entry["stride"], entry["size"]
        columns = [real_column(analysis, x0 + sx * i, y0 + sy * j) for j in range(ny) for i in range(nx)]
        cells[entry["id"]] = {"first_cell": [x0, y0], "stride": [sx, sy], "size": [nx, ny]}
        groups.append({"id": entry["id"], "nx": nx, "ny": ny, "keep": False, "trace": False,
                       "ylat0": Single(south + dy * y0), "dy": Single(dy * sy), "a": analysis["a"], "b": analysis["b"],
                       "columns": columns})
    write_groups("real-columns.txt", groups)
    probe.write_json(FIXTURE / "real-columns.json", {
        "schema": "flexpart-gpu.tropopause-real-columns.v1", "note": section["note"], "sources": sources,
        "cells": cells, "sha256": sha256(FIXTURE / "real-columns.txt")})


# --- Audit ----------------------------------------------------------------------------------------

def read_original(path):
    heights, traces = {}, {}
    for line in Path(path).read_text(encoding="ascii").splitlines():
        kind, group, x, y, *values = line.split()
        key = (group, int(x), int(y))
        rows = {"T": heights, "Z": traces}[kind]
        require(key not in rows, f"repeated row: {line[:60]}")
        rows[key] = (number(values[0]), int(values[1])) if kind == "T" else [number(value) for value in values]
    return heights, traces


def cells(group):
    return [(index % group["nx"], index // group["nx"], column) for index, column in enumerate(group["columns"])]


def audit_edges(traces, groups):
    """The equalities that make the edge pairs meaningful, in the heights of the original itself."""
    z = {name: [traces[f"edge-{name}", x, 0] for x in range(2)] for name in ("span", "height", "lapse")}
    require(z["span"][0][4] - z["span"][0][2] == 2000.0 < z["span"][1][4] - z["span"][1][2] < 2000.001, "edge-span is void")
    require(z["height"][0][2] == 2500.0 and z["height"][1][2] == step(Single(2500.0), -1), "edge-height is void")
    columns = next(group for group in groups if group["id"] == "edge-lapse")["columns"]
    exact, below = (edge_lapse(column, heights) for column, heights in zip(columns, z["lapse"], strict=True))
    require(exact == Single(0.002) and step(Single(0.002), -4) <= below < Single(0.002), "edge-lapse is void")


def audit(registration, groups, output):
    """Compare every original row with the documented rule and require that each wrong rule fails."""
    original, traces = output
    expected = {(group["id"], x, y) for group in groups for x, y, _ in cells(group)}
    require(original.keys() == expected, "missing or unexpected original rows")
    require(traces.keys() == {key for key in expected if next(g for g in groups if g["id"] == key[0])["trace"]},
            "missing or unexpected height rows")
    wrong_rows = dict.fromkeys(registration["controls"]["ids"], 0)
    summary, before, replayed, replay_equal = {}, {}, 0, 0
    for group in groups:
        found = {"rows": 0, "missing": 0, "lowest_m": None, "highest_m": None}
        for x, y, column in cells(group):
            key = (group["id"], x, y)
            value, level = original[key]
            heights = level_heights(group, column)
            if group["trace"]:
                require(len(traces[key]) == len(heights), f"{key}: height count")
                replayed += len(heights)
                replay_equal += sum(a == b for a, b in zip(traces[key], heights))
                heights = traces[key]             # select from the heights of the original
            rule = select(group, y, column, heights)
            found["rows"] += 1
            if rule is None:
                keeps = before[x, y] if group["keep"] else Single(registration["prefill_m"])
                # The driver only looks bits up. An old value can equal a level of the new column (stale-after 1).
                require(value == keeps, f"{key}: a missing tropopause must keep the old value")
                found["missing"] += 1
            else:
                require(level == rule + 1, f"{key}: level {level} instead of {rule + 1}")
                require(not group["trace"] or value == heights[rule], f"{key}: height of another level")
                require(abs(value / heights[rule] - 1.0) < 1.0e-6, f"{key}: height {float(value)}")
                found["lowest_m"] = min(found["lowest_m"] or float(value), float(value))
                found["highest_m"] = max(found["highest_m"] or float(value), float(value))
            for name in wrong_rows:
                wrong_rows[name] += select(group, y, column, heights, name) != rule
        before = {(x, y): original[group["id"], x, y][0] for x, y, _ in cells(group)}
        summary[group["id"]] = found
    audit_edges(traces, groups)
    accepted = [name for name, count in wrong_rows.items() if count == 0]
    require(not accepted, f"the columns accept the wrong rules {accepted}")
    return {"schema": SCHEMA, "claim": "Original values and their registered rule. No candidate and no parity verdict.",
            "groups": summary, "rows_that_reject_a_wrong_rule": wrong_rows,
            "replayed_level_heights": {"values": replayed, "equal_bits": replay_equal}}


def report():
    groups = [group for name in INPUTS for group in read_groups(FIXTURE / name)]
    return audit(load(FIXTURE / "registration.json"), groups, read_original(FIXTURE / "output.txt"))


def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    require(len(runs) == 2 and len({sha256(run / "output.txt") for run in runs}) == 1, "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    files = [*SOURCES, *(FIXTURE / name for name in ("registration.json", "real-columns.json", *INPUTS, "output.txt"))]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.tropopause-oracle.v1",
        "claim": "Output of unmodified calcpar and verttransform_ecmwf_heights for prescribed columns. No model run.",
        "compiler": compiler, "equal_runs": len(runs),
        "driver_executable_sha256": [(run / "executable.sha256").read_text(encoding="utf-8").split()[0] for run in runs],
        "view": view, "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in files}})


def check():
    registration = load(FIXTURE / "registration.json")
    expected = [line for group in synthetic_groups() for line in group_lines(group)]
    require((FIXTURE / "synthetic-columns.txt").read_text(encoding="ascii").splitlines() == expected, "synthetic columns are stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    require(load(FIXTURE / "real-columns.json")["sha256"] == sha256(FIXTURE / "real-columns.txt"), "real columns changed")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    result = report()
    require(load(FIXTURE / "report.json") == json.loads(json.dumps(result)), "report.json is stale")
    print(f"tropopause originals: {sum(row['rows'] for row in result['groups'].values())} columns, "
          f"{sum(row['missing'] for row in result['groups'].values())} without a tropopause")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("extract", "inputs", "report", "check"):
        sub.add_parser(name)
    action = sub.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        if args.action == "extract":
            extract(load(FIXTURE / "registration.json"))
        elif args.action == "inputs":
            write_groups("synthetic-columns.txt", synthetic_groups())
        elif args.action == "record":
            record(args.view, args.runs)
        elif args.action == "report":
            (FIXTURE / "report.json").write_bytes((json.dumps(report(), indent=1) + "\n").encode())
        else:
            check()
    except (ValueError, KeyError, TypeError, OSError) as error:
        sys.exit(f"tropopause originals failed: {type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
