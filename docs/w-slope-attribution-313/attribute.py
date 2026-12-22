#!/usr/bin/env python3
"""Stage and score the #313 W slope attribution on frozen FLEXPART 11.2 operands.

``stage``           writes the operand words of both sides from the committed #325 archives.
``counterfactual``  replaces the candidate heights by those of one corrected cause.
``analyze``         scores the original and device probes and publishes the fixture.
``verify``          re-derives the committed report offline from its archived raw words.

Diagnostic only. The scoring rule is the unchanged #186/#188 policy and no output is a
production input.
"""

import argparse
from collections import Counter
import csv
from fractions import Fraction
import hashlib
import io
import json
from pathlib import Path
import zipfile

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REBASELINE = ROOT / "fixtures/etex/m1-rebaseline-11.2-v1"
GEOMETRY = "comparison/native-geometry/points.zip"
WINDS = "comparison/prepared-wind/observations.zip"
CANDIDATE = "candidate/wind-294-candidate.json"
PIN = "d511c8cf8877a7fd1e57c48308706d0930687a62"
MEMBERS = ("1994102321", "1994102400", "1994102403")
CELLS = ((23, 20), (23, 21), (24, 19), (24, 20), (24, 21), (24, 22),
         (25, 19), (25, 20), (25, 21), (25, 22), (26, 20), (26, 21))
COLUMNS = ((24, 20), (24, 21), (25, 20), (25, 21))
LEVELS = 138
INTERIOR = slice(1, LEVELS - 1)
FIXTURE = HERE
RAW_KINDS = ("thermo", "probe", "matrix", "trace", "humidity", "logarithm")
STATE_WORDS = 4 + 7 * LEVELS
# Device scenario bits, set when the candidate operand is used.
FACTORS = {"neighbor_heights": 1, "center_heights": 2, "shared_target": 4, "prepared_uv": 8, "remapped_w": 16}
ALL = 31
# State lanes of both height integrations and stage names of the slope calculation.
T, Q, PRESSURE, TV, HEIGHT, LOG_PRESSURE, LOG_TV = range(7)
STAGES = ("upper_index", "dz1", "dz2", "dz", "slope_x_lower", "slope_x_upper", "slope_y_lower", "slope_y_upper",
          "slope_x", "slope_y", "dxconst", "dyconst", "inverse_cosine", "x_term", "y_term")
F = np.float32


class AttributionError(ValueError):
    """An operand, identity or observation is missing or contradicts the matrix."""


def require(condition, reason):
    if not condition:
        raise AttributionError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(Path(path).read_bytes())


def words(data, *shape):
    values = np.frombuffer(data, "<f4")
    require(values.size == int(np.prod(shape)) and np.isfinite(values).all(), f"incomplete stream for {shape}")
    return values.reshape(shape)


def limit(a, b):
    """#186/#188 combined velocity rule in m/s."""
    return 1e-6 + 1e-5 * np.maximum(np.abs(a), np.abs(b))


def archives():
    """The #325 archives, bound to the 11.2 handoff that published them."""
    handoff = load(REBASELINE / "handoff.json")
    require(handoff["reference"]["pinned_commit"] == PIN and handoff["case_id"] == "M1-ERA5-DET-320",
            "foreign rebaseline handoff")
    data = {}
    for name in (GEOMETRY, WINDS, CANDIDATE):
        data[name] = (REBASELINE / name).read_bytes()
        require(digest(data[name]) == handoff["artifacts"][name], f"changed archive {name}")
    return data


def frozen_streams(data):
    """Per member: original [column, quantity, slot], candidate, and the original target."""
    streams = {}
    with zipfile.ZipFile(io.BytesIO(data[WINDS])) as archive:
        for member in MEMBERS:
            raw = words(archive.read(f"{member}.original.f32"), LEVELS * 41)
            original = np.concatenate((raw[LEVELS:LEVELS * 25].reshape(4, 6, LEVELS),
                                       raw[LEVELS * 25:].reshape(4, 4, LEVELS)), axis=1)
            candidate = words(archive.read(f"{member}.candidate.f32"), 4, 7, LEVELS)
            streams[member] = (raw[:LEVELS], original, candidate)
    return streams


def native_heights(data):
    """Native center AGL [role][member][cell, slot], bottom up with the artificial ground."""
    heights = {role: {member: np.full((len(CELLS), LEVELS), np.nan, "<f4") for member in MEMBERS}
               for role in ("original", "candidate")}
    with zipfile.ZipFile(io.BytesIO(data[GEOMETRY])) as archive, archive.open("points.csv") as entry:
        for row in csv.DictReader(io.TextIOWrapper(entry, encoding="utf-8")):
            cell = (int(row["x"]), int(row["y"]))
            if row["quantity"] == "center_agl" and cell in CELLS:
                for role, table in heights.items():
                    table[row["member"]][CELLS.index(cell), LEVELS - 1 - int(row["level_top_down"])] = float(row[role])
    for table in heights.values():
        for profile in table.values():
            profile[:, 0] = 0
            require(np.isfinite(profile).all() and (np.diff(profile) > 0).all(), "incomplete native heights")
    return heights


def operands(data):
    """Role-major [role, 25 profiles, slot]: target, 12 heights, 4 x (U, V, remapped W)."""
    streams, heights = frozen_streams(data), native_heights(data)
    target = np.asarray(json.loads(data[CANDIDATE])["target"]["heights_m_agl"], "<f4")
    result = {}
    for member, (original_target, original, candidate) in streams.items():
        result[member] = np.stack([
            np.vstack((original_target, heights["original"][member], original[:, [3, 4, 7]].reshape(12, LEVELS))),
            np.vstack((target, heights["candidate"][member], candidate[:, [0, 1, 3]].reshape(12, LEVELS)))])
        require(result[member].shape == (2, 25, LEVELS), "operand shape")
    return result


def original_probe(raw):
    """Split one original probe stream; the order is defined by original_probe.f90."""
    sizes = (8, LEVELS, 12 * STATE_WORDS, 4 * 12 * LEVELS, 9 * 4 * 8 * LEVELS, 4 * 6 * LEVELS)
    values = words(raw, sum(sizes))
    metric, target, state, thermo_heights, runs, forced = np.split(values, np.cumsum(sizes)[:-1])
    state = state.reshape(12, STATE_WORDS)
    return {"metric": metric, "target": target, "surface": state[:, :4], "state": state[:, 4:].reshape(12, 7, LEVELS),
            "thermo_heights": thermo_heights.reshape(4, 12, LEVELS), "runs": runs.reshape(9, 4, 8, LEVELS),
            "forced": forced.reshape(4, 6, LEVELS)}


def stencil(column):
    """Cell indices of the center, east, west, north and south profiles of one wind column."""
    x, y = COLUMNS[column]
    return [CELLS.index(cell) for cell in ((x, y), (x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1))]


def slope_stages(heights, column, target, u, v, metric):
    """Binary32 replay of verttransform_mod.f90:625-655 (11.2) with every intermediate."""
    center, east, west, north, south = (heights[cell] for cell in stencil(column))
    goal = target[INTERIOR]
    upper = np.searchsorted(center, goal, side="left")
    lower = upper - 1
    require((lower >= 0).all() and (upper < LEVELS).all(), "target outside the native bracket")
    dz1, dz2 = goal - center[lower], center[upper] - goal
    dz = dz1 + dz2
    x1, x2 = (east[lower] - west[lower]) * F(0.5), (east[upper] - west[upper]) * F(0.5)
    y1, y2 = (north[lower] - south[lower]) * F(0.5), (north[upper] - south[upper]) * F(0.5)
    sx, sy = (x1 * dz2 + x2 * dz1) / dz, (y1 * dz2 + y2 * dz1) / dz
    dxconst, dyconst, cosine = metric
    full = np.full(goal.shape, 1, "<f4")
    return dict(zip(STAGES, (upper.astype("<f4"), dz1, dz2, dz, x1, x2, y1, y2, sx, sy, full * dxconst, full * dyconst,
                             full * cosine, sx * u[INTERIOR] * dxconst * cosine, sy * v[INTERIOR] * dyconst), strict=True))


def scenario_operands(pair, probe, scenario, column):
    """Heights and target used by original probe scenario ``scenario`` (see original_probe.f90)."""
    heights = pair[0, 1:13].copy()
    center, *neighbors = stencil(column)
    if scenario == 8:
        heights[[center, *neighbors]] = probe["thermo_heights"][3][[center, *neighbors]]
    else:
        if scenario & 1:
            heights[neighbors] = pair[1, 1:13][neighbors]
        if scenario & 2:
            heights[center] = pair[1, 1 + center]
    return heights, pair[1 if scenario != 8 and scenario & 4 else 0, 0]


def same_bits(a, b):
    return np.array_equal(np.asarray(a, "<f4").view("<u4"), np.asarray(b, "<f4").view("<u4"))


def integrate(state, log_pressure, log_tv):
    """Binary32 replay of verttransform_ecmwf_heights from observed operands and logarithms."""
    tv, height = state[TV], [F(0)]
    scale = F(287.05) / F(9.81)
    for k in range(1, LEVELS):
        change = tv[k] - tv[k - 1]
        height.append(height[-1] + (scale * log_pressure[k] * change / log_tv[k] if abs(change) > F(0.2)
                                    else scale * log_pressure[k] * tv[k]))
    return np.asarray(height, "<f4")


def corrected_heights(probe, candidate_state, cause):
    """Candidate heights after correcting one cause; both corrections give the original heights."""
    if cause == "logarithm":
        # Genuine original integration of the candidate temperature, humidity and surface words.
        return probe["thermo_heights"][3]
    profiles = []
    for original, candidate in zip(probe["state"], candidate_state, strict=True):
        # Candidate logarithms, except where the corrected virtual temperature changes the argument.
        same = np.ones(LEVELS, bool)
        same[1:] = (original[TV][1:] == candidate[TV][1:]) & (original[TV][:-1] == candidate[TV][:-1])
        profiles.append(integrate(original, np.where(same, candidate[LOG_PRESSURE], original[LOG_PRESSURE]),
                                  np.where(same, candidate[LOG_TV], original[LOG_TV])))
    return np.stack(profiles)


def check_original(member, frozen, pair, probe):
    """Bind the probe to the frozen original and prove that the replay is exact in every scenario."""
    target, observed, _ = frozen
    baseline = probe["runs"][0]
    require(same_bits(probe["target"], target), f"{member}: original target changed")
    for lane, quantity in enumerate((3, 4, 7, 8, 9, 5)):
        require(same_bits(baseline[:, lane], observed[:, quantity]), f"{member}: original baseline lane {lane} changed")
    require(same_bits(probe["state"][:, HEIGHT], pair[0, 1:13]), f"{member}: original native heights changed")
    for scenario, run in enumerate(probe["runs"]):
        for column, lanes in enumerate(run):
            heights, goal = scenario_operands(pair, probe, scenario, column)
            metric = (*probe["metric"][4:6], probe["metric"][6 + COLUMNS[column][1] - 20])
            replay = slope_stages(heights, column, goal, lanes[0], lanes[1], metric)
            require(same_bits(replay["x_term"], lanes[6][INTERIOR]) and same_bits(replay["y_term"], lanes[7][INTERIOR]),
                    f"{member}: slope replay differs from the original routine in scenario {scenario}")


def check_candidate(member, frozen, pair, thermo, matrix):
    _, _, observed = frozen
    for control, quantity in enumerate((3, 4, 5, 2)):
        require(same_bits(matrix[ALL, :, control], observed[:, quantity]),
                f"{member}: device control {control} differs from the production output")
    endpoints = matrix[ALL][:, :4][..., [0, -1]]
    require(same_bits(endpoints, np.repeat(endpoints[:, :1], 4, axis=1)), f"{member}: slope changed a target endpoint")
    require(same_bits(thermo[:, 4:].reshape(12, 7, LEVELS)[:, HEIGHT], pair[1, 1:13]),
            f"{member}: candidate native heights changed")


class Score:
    """Signed effect statistics against the unchanged velocity rule."""

    def __init__(self):
        self.parts = {}

    def add(self, name, reference, changed):
        reference, changed = (np.asarray(part, float) for part in (reference, changed))
        self.parts.setdefault(name, []).append((reference.ravel(), changed.ravel()))

    def summary(self):
        result = {}
        for name, parts in self.parts.items():
            reference, changed = (np.concatenate(side) for side in zip(*parts, strict=True))
            effect = changed - reference
            result[name] = {"rows": effect.size, "nonzero": int(np.count_nonzero(effect)),
                            "over_limit": int((np.abs(effect) > limit(reference, changed)).sum()),
                            "min_signed_ms": float(effect.min()), "max_signed_ms": float(effect.max()),
                            "max_absolute_ms": float(np.abs(effect).max())}
        return result


def step_causes(original, candidate):
    """First differing operation behind every changed layer increment of one height column."""
    causes = Counter()
    offset = candidate[HEIGHT].astype(float) - original[HEIGHT]
    for k in np.flatnonzero(np.diff(offset)) + 1:
        curved = abs(original[TV][k] - original[TV][k - 1]) > F(0.2)
        if original[TV][k] != candidate[TV][k] or original[TV][k - 1] != candidate[TV][k - 1]:
            causes["humidity_word"] += 1
        elif original[LOG_PRESSURE][k] != candidate[LOG_PRESSURE][k]:
            causes["log_pressure_ratio"] += 1
        elif curved and original[LOG_TV][k] != candidate[LOG_TV][k]:
            causes["log_temperature_ratio"] += 1
        else:
            causes["rounding_of_carried_offset"] += 1
    return causes


def derive(raw):
    """Score all raw words. ``raw[member][kind]`` are bytes; every identity check precedes scoring."""
    data = archives()
    frozen, pairs = frozen_streams(data), operands(data)
    baseline, terms, corrections, logs = Score(), Score(), Score(), Counter()
    stages, causes, words_changed, height_rows, rows = Counter(), Counter(), Counter(), Counter(), []
    one_ulp = {"x_slope": Counter(), "y_slope": Counter()}
    metric = None
    for member in MEMBERS:
        streams, pair = raw[member], pairs[member]
        require(set(streams) == set(RAW_KINDS), f"{member}: incomplete raw evidence")
        probe = original_probe(streams["probe"])
        thermo = words(streams["thermo"], 12, STATE_WORDS)
        matrix = words(streams["matrix"], 32, 4, 6, LEVELS)
        trace = words(streams["trace"], 2, 4, len(STAGES), LEVELS)
        fixed = {cause: words(streams[cause], 4, 6, LEVELS) for cause in ("humidity", "logarithm")}
        check_original(member, frozen[member], pair, probe)
        check_candidate(member, frozen[member], pair, thermo, matrix)
        candidate_state = thermo[:, 4:].reshape(12, 7, LEVELS)
        require(same_bits(thermo[:, :3], probe["surface"][:, :3]), f"{member}: surface operands differ")

        for original, candidate in zip(probe["state"], candidate_state, strict=True):
            for name, state in (("original", original), ("candidate", candidate)):
                require(same_bits(integrate(state, state[LOG_PRESSURE], state[LOG_TV]), state[HEIGHT]),
                        f"{member}: {name} height replay is not exact")
                for lane, ratio in ((LOG_PRESSURE, state[PRESSURE][:-1] / state[PRESSURE][1:]),
                                    (LOG_TV, state[TV][1:] / state[TV][:-1])):
                    logs[f"{name}_not_correctly_rounded"] += int(
                        (np.log(ratio.astype(float)).astype("<f4") != state[lane][1:]).sum())
                    logs[f"{name}_words"] += LEVELS - 1
            causes += step_causes(original, candidate)
            for name, lane in (("temperature", T), ("specific_humidity", Q), ("pressure", PRESSURE),
                               ("virtual_temperature", TV), ("height", HEIGHT)):
                words_changed[name] += int((original[lane] != candidate[lane]).sum())

        runs, forced = probe["runs"], probe["forced"]
        metric = probe["metric"]
        for column, (x, y) in enumerate(COLUMNS):
            own_metric = (*metric[4:6], metric[6 + y - 20])
            replay = slope_stages(pair[0, 1:13], column, pair[0, 0], runs[0, column, 0], runs[0, column, 1], own_metric)
            other = slope_stages(pair[1, 1:13], column, pair[1, 0], runs[0, column, 0], runs[0, column, 1], own_metric)
            height_rows["bracket_changes"] += int((replay["upper_index"] != other["upper_index"]).sum())
            for lane, name in enumerate(STAGES):
                stages[name] += int((trace[0, column, lane, INTERIOR] != replay[name]).sum())
            shifted = slope_stages(pair[0, 1:13], column, pair[0, 0], runs[0, column, 0], runs[0, column, 1],
                                   (*metric[4:6], trace[0, column, STAGES.index("inverse_cosine"), 1]))
            upper = replay["upper_index"].astype(int)
            record = {}
            for name, lane, control, wind, factor, sides in (
                    ("x_slope", 6, 1, 0, float(own_metric[0]) * float(own_metric[2]), (1, 2)),
                    ("y_slope", 7, 2, 1, float(own_metric[1]), (3, 4))):
                reference = runs[0, column, lane, INTERIOR]
                extracted = runs[0, column, 2 + control].astype(float) - runs[0, column, 2]
                device = matrix[:, column, 3 + control][:, INTERIOR]
                device_extracted = matrix[:, column, control].astype(float) - matrix[:, column, 0]
                baseline.add(name, extracted[INTERIOR], device_extracted[ALL, INTERIOR])
                terms.add(f"{name}/direct_total", reference, device[ALL])
                terms.add(f"{name}/original_extraction_rounding", reference, extracted[INTERIOR])
                terms.add(f"{name}/device_extraction_rounding", device[ALL], device_extracted[ALL, INTERIOR])
                terms.add(f"{name}/device_arithmetic", reference, device[0])
                terms.add(f"{name}/inverse_cosine_word", replay[f"{name[0]}_term"], shifted[f"{name[0]}_term"])
                effects = {"arithmetic": device[0].astype(float) - reference}
                for label, bit in FACTORS.items():
                    if label == "remapped_w":
                        continue
                    terms.add(f"{name}/only_{label}", device[0], device[bit])
                    terms.add(f"{name}/all_except_{label}", extracted[INTERIOR], device_extracted[ALL ^ bit, INTERIOR])
                    effects[label] = device[bit].astype(float) - device[0]
                for label, scenario in (("neighbor_heights", 1), ("center_heights", 2), ("shared_target", 4)):
                    terms.add(f"{name}/original_routine_only_{label}", reference, runs[scenario, column, lane, INTERIOR])
                accepted = forced[column, 4 + wind, INTERIOR] == 1
                terms.add(f"{name}/original_routine_only_prepared_uv", reference[accepted],
                          forced[column, 2 + wind, INTERIOR][accepted])
                total = device[ALL].astype(float) - reference
                effects["interaction"] = total - sum(effects.values())
                terms.add(f"{name}/interaction", np.zeros_like(total), effects["interaction"])
                effects["extraction_rounding"] = (device_extracted[ALL, INTERIOR] - extracted[INTERIOR]) - total
                # One ULP of the larger neighbor height, carried through both bracket ends.
                spacing = np.spacing(np.maximum(*(pair[0, 1 + stencil(column)[side]][upper] for side in sides)))
                unit = 0.5 * spacing.astype(float) * np.abs(runs[0, column, wind, INTERIOR]) * factor
                sensitive = unit > limit(reference, reference)
                one_ulp[name]["rows"] += int(sensitive.sum())
                if sensitive.any():
                    first = int(np.flatnonzero(sensitive)[0]) + 1
                    one_ulp[name]["lowest_slot"] = min(one_ulp[name].get("lowest_slot", LEVELS), first)
                record[name] = (extracted, device_extracted[ALL], effects)
                for cause, values in fixed.items():
                    corrections.add(f"{name}/{cause}_corrected", extracted[INTERIOR],
                                    (values[column, control].astype(float) - values[column, 0])[INTERIOR])
            full, candidate_full = runs[0, column, 5], matrix[ALL, column, 3]
            baseline.add("full_w", full, candidate_full)
            baseline.add("zero_slope_w", runs[0, column, 2], matrix[ALL, column, 0])
            terms.add("full_w/device_arithmetic", full, matrix[0, column, 3])
            for label, bit in FACTORS.items():
                terms.add(f"full_w/only_{label}", matrix[0, column, 3], matrix[bit, column, 3])
                terms.add(f"full_w/all_except_{label}", full, matrix[ALL ^ bit, column, 3])
            for cause, values in fixed.items():
                corrections.add(f"full_w/{cause}_corrected", full, values[column, 3])
            corrections.add("full_w/both_corrected", full, matrix[ALL ^ 3, column, 3])
            for slot in range(LEVELS):
                a, b = float(full[slot]), float(candidate_full[slot])
                row = {"member": member, "x": x, "y": y, "slot": slot, "full_original": a, "full_candidate": b,
                       "full_over": int(abs(b - a) > limit(a, b)),
                       "zero_original": float(runs[0, column, 2, slot]), "zero_candidate": float(matrix[ALL, column, 0, slot])}
                for name, (left, right, effects) in record.items():
                    inside = 0 < slot < LEVELS - 1
                    p, q = float(left[slot]), float(right[slot])
                    require(inside or p == q == 0, "slope correction reached an endpoint")
                    row |= {f"{name}_original": p, f"{name}_candidate": q, f"{name}_over": int(abs(q - p) > limit(p, q))}
                    row |= {f"{name}_{label}": float(effect[slot - 1]) if inside else 0.0
                            for label, effect in effects.items()}
                rows.append(row)
    failing = {name: [row for row in rows if row[f"{name}_over"]] for name in ("x_slope", "y_slope")}
    shares = {name: [row[f"{name}_neighbor_heights"] / (row[f"{name}_candidate"] - row[f"{name}_original"]) for row in group]
              for name, group in failing.items()}
    first = next(row for row in rows if row["full_over"])
    require(height_rows["bracket_changes"] == 0, "a substitution changed a selected bracket")
    return {
        "baseline": baseline.summary(), "terms": terms.summary(), "corrections": corrections.summary(),
        "neighbor_height_share_of_failing_rows": {name: {"min": min(v), "max": max(v)} for name, v in shares.items()},
        "bracket_changes": height_rows["bracket_changes"],
        "metric": {"original": dict(zip(("dx_deg", "dy_deg", "ylat0_deg", "pi180", "dxconst", "dyconst",
                                         "inverse_cosine_y20", "inverse_cosine_y21"), map(float, metric), strict=True)),
                   "device_inverse_cosine_y20": float(trace[0, 0, STAGES.index("inverse_cosine"), 1]),
                   "device_inverse_cosine_y21": float(trace[0, 1, STAGES.index("inverse_cosine"), 1])},
        "device_stage_words_differing_on_original_operands": {name: stages[name] for name in STAGES},
        "height_origin": {"source_words_differing": dict(words_changed), "layer_steps_by_first_cause": dict(causes),
                          "logarithms": dict(logs)},
        "one_neighbor_height_ulp_exceeds_limit": {name: dict(value) for name, value in one_ulp.items()},
        "first_exceedance": first,
    }, rows


def nearest_direct(text):
    """Round decimal text once to binary32 (ties to even), as the candidate JSON reader does."""
    twice = F(float(text))
    neighbors = {float(np.nextafter(twice, F(-np.inf))), float(twice), float(np.nextafter(twice, F(np.inf)))}
    exact = Fraction(text)
    return F(min(neighbors, key=lambda v: (abs(Fraction(v) - exact), int(F(v).view("<u4")) & 1)))


def humidity_words(members, raw):
    """Show that single and double rounding of the staged decimals give the two humidity words."""
    lock = load(REBASELINE / CANDIDATE)["input"]["staged_members"]
    result = Counter()
    example = None
    for member, staged in zip(MEMBERS, lock, strict=True):
        source = (members / f"{member}.json").read_bytes()
        require(digest(source) == staged["candidate_snapshot_sha256"], f"foreign member {member}")
        fields = {row["id"]: row["values"] for row in json.loads(source, parse_float=str)["fields"]}
        original = original_probe(raw[member]["probe"])["state"]
        candidate = words(raw[member]["thermo"], 12, STATE_WORDS)[:, 4:].reshape(12, 7, LEVELS)
        for name, lane in (("temperature", T), ("specific_humidity", Q)):
            for index, (x, y) in enumerate(CELLS):
                for slot, text in enumerate(fields[name][y * 65 + x::65 * 41][::-1], 1):
                    once, twice = nearest_direct(str(text)), F(float(text))
                    require(once == candidate[index, lane, slot] and twice == original[index, lane, slot],
                            f"{member}: {name} rounding does not explain the operand")
                    result[f"{name}_words"] += 1
                    result[f"{name}_differing"] += int(once != twice)
                    if original[index, TV, slot] != candidate[index, TV, slot]:
                        example = {"member": member, "x": x, "y": y, "slot": slot, "field": name, "decimal": str(text),
                                   "candidate_direct": float(once), "original_through_binary64": float(twice)}
    return dict(result) | {"only_virtual_temperature_change": example}


def write_json(path, value):
    path.write_text(json.dumps(value, indent=1, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8", newline="\n")


def deterministic_zip(path, entries):
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in entries.items():
            archive.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)


def table(rows):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue().encode()


def run_streams(run):
    """Collect one run after its repeats proved every original and device word."""
    raw = {}
    device, repeat = (load(run / name / "device.json") for name in ("device", "device-repeat"))
    require(device == repeat, "device repeat changed")
    require(device["calculation_path"] == "wgsl_device" and device["adapter"]["adapter_class"] == "hardware_gpu",
            "hardware execution missing")
    for member in MEMBERS:
        def one(directory, kind):
            return (run / directory / f"{member}.{kind}.f32").read_bytes()
        require(one("original", "probe") == one("original-repeat", "probe"), "original repeat changed")
        raw[member] = {"thermo": one("operands", "thermo"), "probe": one("original", "probe")}
        for kind in ("matrix", "trace"):
            raw[member][kind] = one("device", kind)
            require(digest(raw[member][kind]) == device["outputs_sha256"][f"{member}.{kind}.f32"], "device output changed")
        for cause in ("humidity", "logarithm"):
            fixed = load(run / f"device-{cause}" / "device.json")
            value = one(f"device-{cause}", "matrix")
            require(fixed["shader_sha256"] == device["shader_sha256"]
                    and digest(value) == fixed["outputs_sha256"][f"{member}.matrix.f32"], "counterfactual identity")
            # Only the all-candidate scenario of a corrected-height run is used.
            raw[member][cause] = words(value, 32, 4, 6, LEVELS)[ALL].tobytes()
    return raw, device


def stage(args):
    args.output.mkdir(parents=True, exist_ok=False)
    for member, values in operands(archives()).items():
        (args.output / f"{member}.operands.f32").write_bytes(values.astype("<f4").tobytes())
    print(json.dumps({"state": "STAGED", "output": str(args.output)}))


def counterfactual(args):
    output = args.run / f"operands-{args.cause}"
    output.mkdir(exist_ok=False)
    for member, pair in operands(archives()).items():
        probe = original_probe((args.run / "original" / f"{member}.probe.f32").read_bytes())
        thermo = words((args.run / "operands" / f"{member}.thermo.f32").read_bytes(), 12, STATE_WORDS)
        pair = pair.copy()
        pair[1, 1:13] = corrected_heights(probe, thermo[:, 4:].reshape(12, 7, LEVELS), args.cause)
        (output / f"{member}.operands.f32").write_bytes(pair.astype("<f4").tobytes())
    print(json.dumps({"state": "STAGED", "output": str(output)}))


def analyze(args):
    raw, device = run_streams(args.run)
    findings, rows = derive(raw)
    build = load(args.run.parent / "build-status.json")
    receipts = dict(line.split(None, 1)[::-1] for line in (args.run / "original/run.sha256").read_text().splitlines())
    args.output.mkdir(parents=True, exist_ok=False)
    deterministic_zip(args.output / "observations.zip",
                      {f"{member}.{kind}.f32": raw[member][kind] for member in MEMBERS for kind in RAW_KINDS}
                      | {"rows.csv": table(rows)})
    write_json(args.output / "report.json", {
        "schema": "flexpart-gpu.m1-w-slope-attribution.v1", "issue": 313, "case_id": "M1-ERA5-DET-320",
        "evidence_level": "direct pinned-routine and WGSL numerical attribution on frozen diagnostic operands",
        "verdict": "INPUT_MISMATCH", "policy": "1e-6 m/s + 1e-5 * max(|GPU|, |original|)",
        "inputs_sha256": {name: digest(value) for name, value in archives().items()},
        "original": {"revision": PIN, "version": "11.2", "environment": "resolute-eccodes-2.34.1",
                     "build_cache_key": build["cache_key"], "image": build["docker_image_id"],
                     "probe_executable_sha256": receipts["w-slope-313-probe"],
                     "objects_sha256": dict(line.split()[::-1] for line in
                                            (args.run / "original/objects.sha256").read_text().splitlines()),
                     "toolchain": (args.run / "original/toolchain.txt").read_text().splitlines(),
                     "repeat_identical": True},
        "candidate": {key: device[key] for key in ("adapter", "executable_sha256", "shader_sha256",
                                                   "instrumented_shader_sha256")} | {"repeat_identical": True},
        "observations_sha256": digest((args.output / "observations.zip").read_bytes()),
        "humidity_rounding": humidity_words(args.members, raw), "findings": findings})
    print(json.dumps({"state": "PUBLISHED", "output": str(args.output)}))


def fixture_streams(fixture):
    report = load(fixture / "report.json")
    data = (fixture / "observations.zip").read_bytes()
    require(digest(data) == report["observations_sha256"], "observation archive hash mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        raw = {member: {kind: archive.read(f"{member}.{kind}.f32") for kind in RAW_KINDS} for member in MEMBERS}
        return report, raw, archive.read("rows.csv")


def verify(args):
    report, raw, stored_rows = fixture_streams(args.fixture)
    require(report["original"]["revision"] == PIN and report["verdict"] == "INPUT_MISMATCH", "foreign report")
    require(report["inputs_sha256"] == {name: digest(value) for name, value in archives().items()}, "changed inputs")
    findings, rows = derive(raw)
    require(json.loads(json.dumps(findings)) == report["findings"], "report differs from its raw evidence")
    require(table(rows) == stored_rows, "row table differs from its raw evidence")
    print(json.dumps({"state": "REPRODUCED", "verdict": report["verdict"]}))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("stage")
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(action=stage)
    command = commands.add_parser("counterfactual")
    command.add_argument("--run", type=Path, required=True)
    command.add_argument("--cause", choices=("humidity", "logarithm"), required=True)
    command.set_defaults(action=counterfactual)
    command = commands.add_parser("analyze")
    command.add_argument("--run", type=Path, required=True)
    command.add_argument("--members", type=Path, required=True)
    command.add_argument("--output", type=Path, default=FIXTURE)
    command.set_defaults(action=analyze)
    command = commands.add_parser("verify")
    command.add_argument("--fixture", type=Path, default=FIXTURE)
    command.set_defaults(action=verify)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
