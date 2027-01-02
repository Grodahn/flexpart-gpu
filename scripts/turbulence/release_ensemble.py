#!/usr/bin/env python3
"""Distribution and inputs of the initial turbulent state of the original (#650).

``inputs`` writes the driver input from the registration. ``record`` keeps two equal original runs.
``calibrate`` simulates correct and wrong implementations (needs numpy). ``report`` writes the results
of the registered rules. ``check`` repeats the report for the committed files, without Docker and GPU.

The later device test writes the same records (see ``parse_record``) and is judged by ``judge``. There
is no candidate value and no parity verdict here.
"""

import argparse
import json
import math
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vertical_boundaries as boundaries  # noqa: E402
from vertical_boundaries import ROOT, f32, load, probe, require, sha256  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/release-ensemble-650-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("release_ensemble_oracle.f90", "release_ensemble_oracle.sh")]
SCHEMA = "flexpart-gpu.release-ensemble-report.v1"
LIMIT = 3.0
ATOM = 2.9997
CLASSES = 34
COMPONENTS = ("u", "v", "w")
PAIRS = ("u-v", "u-w", "v-w")
PROFILE = ("ust", "wst", "ol", "h")
ROW = ("x", "y", "z", *PROFILE, "sigu", "sigv", "sigw", "dsigwdz", "tlw", "eta_u", "eta_v", "eta_w", "u", "v", "w")
ABOVE_SCALE = f32(0.3)
SYNCHRONIZATION_S = 300


def word(value):
    return struct.pack(">f", value).hex()


def real(text):
    value = struct.unpack(">f", bytes.fromhex(text))[0]
    require(math.isfinite(value), f"nonfinite original value: {text}")
    return value


def double(text):
    value = struct.unpack(">d", bytes.fromhex(text))[0]
    require(math.isfinite(value), f"nonfinite sum: {text}")
    return value


def next_above(value):
    return struct.unpack(">f", struct.pack(">I", struct.unpack(">I", struct.pack(">f", value))[0] + 1))[0]


# ---------------------------------------------------------------- reference distribution

def density(x):
    return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


def upper_tail(x):
    return 0.5 * math.erfc(x / math.sqrt(2))


def moments():
    """Second and fourth moment of a standard normal number that is limited to -3 and 3."""
    inside, edge = 1 - 2 * upper_tail(LIMIT), density(LIMIT)
    second = inside - 2 * LIMIT * edge + 2 * LIMIT**2 * upper_tail(LIMIT)
    fourth = 3 * inside - 2 * (LIMIT**3 + 3 * LIMIT) * edge + 2 * LIMIT**4 * upper_tail(LIMIT)
    return second, fourth


def quantile(probability):
    """The number with this lower probability, by bisection."""
    low, high = -9.0, 9.0
    for _ in range(80):
        middle = 0.5 * (low + high)
        low, high = (middle, high) if upper_tail(-middle) < probability else (low, middle)
    return 0.5 * (low + high)


def edges():
    outer = upper_tail(ATOM)
    inner = [quantile(outer + (1 - 2 * outer) * k / (CLASSES - 2)) for k in range(1, CLASSES - 2)]
    return [f32(value) for value in (-ATOM, *inner, ATOM)]


def class_probabilities():
    below = [upper_tail(-edge) for edge in edges()]
    return [below[0], *(b - a for a, b in zip(below, below[1:])), upper_tail(edges()[-1])]


def normal_p(z):
    return math.erfc(abs(z) / math.sqrt(2))


def chi_square_p(value, degrees):
    """Upper tail for an odd number of degrees of freedom, as a finite sum."""
    require(degrees % 2 == 1, "the finite sum needs an odd number of degrees of freedom")
    half, result = 0.5 * value, math.erfc(math.sqrt(0.5 * value))
    term = math.exp(-half) * math.sqrt(half) / math.gamma(1.5)
    for k in range(1, (degrees - 1) // 2 + 1):
        result += term
        term *= half / (k + 0.5)
    return result


# ---------------------------------------------------------------- tests

def parse_record(fields):
    """Counts and sums of one ensemble: n, largest values, then the sums that the driver adds."""
    n, values = int(fields[0]), fields[1:]
    require(len(values) == 18, "a row of sums has another length")
    sums = [double(text) for text in values[3:18]]
    return {"n": n, "largest": [real(text) for text in values[:3]], "first": sums[0:3], "second": sums[3:6],
            "pair": sums[6:9], "squares": sums[9:12], "neighbour": sums[12:15], "bins": []}


def tests(records, first_step):
    """All registered p-values. ``first_step`` holds the nine sums over all records."""
    second, fourth = moments()
    expected = class_probabilities()
    result, total = {}, sum(record["n"] for record in records)

    def normal(name, value, variance):
        result[name] = {"value": value, "p": normal_p(value / math.sqrt(variance))}

    for cell, record in enumerate(records, 1):
        n = record["n"]
        for k, component in enumerate(COMPONENTS):
            require(sum(record["bins"][k]) == n and len(record["bins"][k]) == CLASSES, "incomplete classes")
            normal(f"{cell}/mean/{component}", record["first"][k] / n, second / n)
            normal(f"{cell}/variance/{component}", record["second"][k] / n - second, (fourth - second**2) / n)
            statistic = sum((count - n * p)**2 / (n * p) for count, p in zip(record["bins"][k], expected))
            result[f"{cell}/shape/{component}"] = {"value": statistic, "p": chi_square_p(statistic, CLASSES - 1)}
            normal(f"{cell}/neighbour/{component}", record["neighbour"][k] / (n - 1), second**2 / (n - 1))
        for k, pair in enumerate(PAIRS):
            normal(f"{cell}/correlation/{pair}", record["pair"][k] / n, second**2 / n)
            normal(f"{cell}/square_correlation/{pair}", record["squares"][k] / n - second**2,
                   (fourth**2 - second**4) / n)
    for k, component in enumerate(COMPONENTS):
        normal(f"pooled/mean/{component}", sum(r["first"][k] for r in records) / total, second / total)
        normal(f"pooled/variance/{component}", sum(r["second"][k] for r in records) / total - second,
               (fourth - second**2) / total)
    for k, value in enumerate(first_step):
        # Fortran order: the initial component changes fastest.
        normal(f"pooled/first_step/{COMPONENTS[k % 3]}-{COMPONENTS[k // 3]}", value / total, second**2 / total)
    return result


def judge(registration, records, first_step):
    """Verdict of the registered tests and the range rule."""
    result = tests(records, first_step)
    rule = registration["tests"]
    require(len(result) == rule["count"], f"{len(result)} tests instead of {rule['count']}")
    level = rule["family_false_alarm"] / rule["count"]
    limit = LIMIT * (1 + 1e-4)
    outside = [cell for cell, record in enumerate(records, 1) if max(record["largest"]) > limit]
    smallest = min(result, key=lambda name: result[name]["p"])
    return {"tests": len(result), "level": level, "failed": sorted(n for n, t in result.items() if t["p"] < level),
            "cells_outside_range": outside, "smallest_p": {"test": smallest, **result[smallest]}}


def passes(verdict):
    return not verdict["failed"] and not verdict["cells_outside_range"]


def detectable(registration):
    """Differences that one test finds with probability 0.99."""
    second, fourth = moments()
    level = registration["tests"]["family_false_alarm"] / registration["tests"]["count"]
    distance = -quantile(level / 2) - quantile(0.01)
    n = registration["ensemble"]["particles_per_cell"]
    cells = len(registration["ensemble"]["profiles"]) * len(registration["ensemble"]["zeta"])
    return {scope: {"mean_in_sigma": distance * math.sqrt(second / count),
                    "sigma_relative": 0.5 * distance * math.sqrt((fourth - second**2) / count) / second,
                    "correlation": distance / math.sqrt(count)}
            for scope, count in (("one_cell", n), ("pooled", n * cells))}


# ---------------------------------------------------------------- inputs

def regimes(registration):
    rows = {row["id"]: row for row in load(ROOT / registration["profiles_from"])["regimes"]}
    return {name: {key: f32(rows[name][key]) for key in PROFILE} for name in registration["ensemble"]["profiles"]}


def cells(registration):
    ensemble = registration["ensemble"]
    return [(name, zeta, f32(f32(zeta) * profile["h"]))
            for name, profile in regimes(registration).items() for zeta in ensemble["zeta"]]


def fields(registration):
    """Mixing height, u*, w* and 1/L by case: [quantity][analysis][corner]."""
    case, result = registration["profile_cases"], {}
    for name, inverse in [*((name, "inverse_obukhov_factor") for name in registration["ensemble"]["profiles"]),
                          ("changing-sign", "changing_sign_inverse_obukhov_factor")]:
        base = regimes(registration)["unstable" if name == "changing-sign" else name]
        scale = ((base["h"], "mixing_height_factor"), (base["ust"], "ustar_factor"),
                 (base["wst"], "wstar_factor"), (1 / base["ol"], inverse))
        result[name] = [[[f32(value * factor) for factor in analysis] for analysis in case[key]] for value, key in scale]
    return result


def interpolate(values, x, y, itime, times):
    """hor_interpol_2d and temporal_interpolation (interpol_mod.f90:178-200,505-508,541) in binary32."""
    rx, ry = f32(1 - x), f32(1 - y)
    weights = [f32(rx * ry), f32(x * ry), f32(rx * y), f32(x * y)]
    level = []
    for analysis in values:
        total = f32(weights[0] * analysis[0])
        for weight, value in zip(weights[1:], analysis[1:]):
            total = f32(total + f32(weight * value))
        level.append(total)
    before, after = f32(itime - times[0]), f32(times[1] - itime)
    factor = f32(1 / f32(before + after))
    return f32(f32(f32(level[0] * after) + f32(level[1] * before)) * factor)


def profile_rows(registration):
    case, result = registration["profile_cases"], []
    for number, values in enumerate(fields(registration).values(), 1):
        for x, y in case["positions"]:
            for itime in case["times_s"]:
                largest = max(max(analysis) for analysis in values[0])
                middle = interpolate(values[0], x, y, itime, case["analysis_times_s"])
                require(middle < largest, "the case does not separate the two mixing heights")
                for z in (0.25 * largest, 0.5 * (middle + largest), largest, next_above(largest), 1.5 * largest):
                    result.append((number, itime, x, y, f32(z)))
    return result


def input_text(registration):
    case, rows = fields(registration), profile_rows(registration)
    lines = [f"{len(cells(registration))} {registration['ensemble']['particles_per_cell']} {len(case)} {len(rows)}",
             " ".join(map(word, edges()))]
    for name, _, z in cells(registration):
        profile = regimes(registration)[name]
        lines.append(" ".join(map(word, [*(profile[key] for key in PROFILE), z])))
    for values in case.values():
        lines += [" ".join(map(word, analysis)) for quantity in values for analysis in quantity]
    lines += [f"{number:4d} {itime:6d} " + " ".join(map(word, (x, y, z))) for number, itime, x, y, z in rows]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- original output

def read_original(path):
    return parse_original(Path(path).read_text(encoding="utf-8").splitlines())


def parse_original(lines):
    """The records of an ensemble by kind of row. The form is that of the original driver.

    Only the profile rows ``P`` can repeat. Class rows follow the sums that they belong to, one for each component.
    """
    result, seen, owner = {"E": {}, "G": {}, "P": []}, set(), None
    for line in lines:
        kind, *values = line.split()
        if kind in ("TB", "EB"):
            require(owner == (kind[0], int(values[0])) and int(values[1]) == len(record["bins"]) + 1 <= len(COMPONENTS)
                    and len(values) == 2 + CLASSES, f"unexpected class row: {line[:40]}")
            record["bins"].append(list(map(int, values[2:])))
            continue
        name = (kind, int(values[0])) if kind in ("E", "G") else (kind,)
        require(kind == "P" or name not in seen, f"repeated row: {line[:40]}")
        seen.add(name)
        owner = (kind, int(values[0])) if kind in ("T", "E") else None
        if kind == "T":
            record = result["T"] = parse_record(values[1:])
        elif kind == "E":
            record = result["E"][name[1]] = parse_record(values[1:])
        elif kind == "G":
            result["G"][name[1]] = list(map(real, values[1:]))
        elif kind == "P":
            row = dict(zip(ROW, map(real, values[3:21]), strict=True))
            result["P"].append(row | {"case": int(values[1]), "itime": int(values[2]),
                                      "icbt": int(values[21]), "idt": int(values[22])})
        elif kind == "F":
            result["F"] = list(map(double, values))
        else:
            require(kind in ("M", "D", "X") and kind not in result, f"unexpected row: {line[:40]}")
            result[kind] = list(map(int, values))
    return result


def moments_beside_error(record):
    """Moments of the finite table, each with the standard error of an ideal sample of this size."""
    second, fourth = moments()
    n = record["n"]
    row = {"n": n, "largest": record["largest"], "limited_share": [(b[0] + b[-1]) / n for b in record["bins"]]}
    for name, offset, variance in (("mean", 0, second), ("second_moment", second, fourth - second**2)):
        source = record["first" if name == "mean" else "second"]
        row[name] = [value / n for value in source]
        row[f"{name}_deviation_in_standard_errors"] = [(value / n - offset) / math.sqrt(variance / n) for value in source]
    for name in ("pair", "neighbour"):
        row[f"{name}_correlation"] = [value / n / second for value in record[name]]
    return row


def predicted_profile(registration, row, wrong=None):
    """Mixing height, branch, u*, w* and L of a release, from the source crosswalk."""
    times = registration["profile_cases"]["analysis_times_s"]
    height, ust, wst, inverse = list(fields(registration).values())[row["case"] - 1]
    x, y, itime = row["x"], row["y"], row["itime"]
    if wrong == "first_analysis_only":
        itime = times[0]
    if wrong == "nearest_point":
        x, y = 0.0, 0.0
    h = max(max(analysis) for analysis in height)
    if wrong == "interpolated_mixing_height":
        h = interpolate(height, x, y, itime, times)
    inside = row["z"] < h if wrong == "layer_without_edge" else f32(row["z"] / h) <= 1.0
    at = [interpolate(values, x, y, itime, times) for values in (ust, wst)]
    if wrong == "interpolated_obukhov_length":
        length = interpolate([[f32(1 / value) for value in analysis] for analysis in inverse], x, y, itime, times)
    else:
        length = f32(1 / interpolate(inverse, x, y, itime, times))
    return {"h": h, "inside": inside, "ust": at[0], "wst": at[1], "ol": length}


def follows(registration, row, wrong=None):
    expected = predicted_profile(registration, row, wrong)
    observed_inside = row["sigu"] > 0
    if expected["h"] != row["h"] or expected["inside"] != observed_inside:
        return False
    if not observed_inside:
        return (row["u"] == f32(row["eta_u"] * ABOVE_SCALE) and row["v"] == f32(row["eta_v"] * ABOVE_SCALE)
                and row["w"] == 0 and row["sigw"] == 0 and row["idt"] == SYNCHRONIZATION_S)
    speed = f32(2 * abs(f32(row["w"] * row["sigw"])))
    bound = min(row["tlw"], f32(row["h"] / max(speed, f32(1e-5))), f32(0.5 / abs(row["dsigwdz"])), 600.0)
    return (all(expected[key] == row[key] for key in ("ust", "wst", "ol"))
            and row["u"] == f32(row["eta_u"] * row["sigu"]) and row["v"] == f32(row["eta_v"] * row["sigv"])
            and row["w"] == row["eta_w"] and row["idt"] == max(int(f32(bound * f32(f32(1) / f32(5)))), 1))


def initializations():
    """Calls of init_particle in the three archived original model runs of #630."""
    summary = load(ROOT / "fixtures/turbulence/timestep-630-v1/summary.json")["cases"]
    result = {}
    for name, case in summary.items():
        calls = sum(count for key, count in case["proposal_physical_limits"].items() if key.startswith("initial/"))
        result[name] = {"particles": case["particles"], "calls": calls,
                        "particle_intervals": case["substeps_per_particle_interval"]["count"]}
        require(calls == case["particles"], f"{name}: a particle was initialized more than once or never")
    return result


def report():
    registration = load(FIXTURE / "registration.json")
    original = read_original(FIXTURE / "output.txt")
    require(list(original["E"]) == list(range(1, len(cells(registration)) + 1)), "incomplete ensemble")
    total, distinct, wrong = original["D"]
    require(total == len(original["E"]) * registration["ensemble"]["particles_per_cell"], "incomplete ensemble")
    require(wrong == 0, f"{wrong} releases do not have the bits of three consecutive entries")
    require(max(original["T"]["largest"]) == LIMIT, "the table is not limited to 3")
    require(len(original["P"]) == len(profile_rows(registration)), "incomplete profile section")
    for row, declared in zip(original["P"], profile_rows(registration)):
        require((row["case"], row["itime"], row["x"], row["y"], row["z"]) == declared, "another release was run")
        require(row["icbt"] == 1, "the release does not start with the sign 1")
    different = [i for i, row in enumerate(original["P"], 1) if not follows(registration, row)]
    controls = {rule: sum(not follows(registration, row, rule) for row in original["P"])
                for rule in registration["negative_controls"]["profile"]}
    verdict = judge(registration, list(original["E"].values()), original["F"])
    size = original["M"][0]
    result = {
        "schema": SCHEMA, "issue": 650,
        "claim": "Unmodified original routines on synthetic fields. No candidate and no parity verdict.",
        "sha256": {name: sha256(FIXTURE / name) for name in ("registration.json", "input.txt", "output.txt")},
        "reference_distribution": dict(zip(("second_moment", "fourth_moment"), moments()),
                                       limited_share=2 * upper_tail(LIMIT)),
        "table": {"entries": size, **moments_beside_error(original["T"])},
        "ensemble": {"releases": total, "releases_with_other_bits": wrong, "different_start_positions": distinct,
                     "expected_different_start_positions": size * -math.expm1(-total / size),
                     "index_uniformity_p": index_p(original["X"], total, size), "verdict": verdict,
                     "passes": passes(verdict)},
        "detectable_difference": detectable(registration),
        "profile": {"rows": len(original["P"]), "above": sum(row["sigu"] <= 0 for row in original["P"]),
                    "rows_that_differ_from_the_crosswalk": different, "rows_rejecting_wrong_rule": controls},
        "model_runs_630": initializations(),
    }
    if (FIXTURE / "calibration.json").exists():
        result["calibration_sha256"] = sha256(FIXTURE / "calibration.json")
    return result


def index_p(counts, total, size):
    """Uniform start positions over 64 equal parts of the table; reported without a criterion."""
    width = (size + 63) // 64
    lengths = [min(width, size - 1 - k * width) for k in range(64)]
    statistic = sum((count - total * n / (size - 1))**2 / (total * n / (size - 1)) for count, n in zip(counts, lengths))
    return chi_square_p(statistic, 63)


# ---------------------------------------------------------------- random addresses

def address_ranges(population):
    """Offsets from the base counter: the domains of src/physics/rng.rs and the two free choices.

    Turbulence is the largest range that ``LogicalPhiloxLayout`` admits for this population.
    """
    require(1 <= population <= 2**31, "population outside logical_population_v1")
    release = 2**64
    return {
        "turbulence": (0, 2**32 * population * 2),
        "release_position": (release, release + population),
        "free: release sampling, step 1": (release + population, release + 2 * population),
        "free: own domain": (2 * release, 2 * release + population),
        "diagnostic route of #630, base zero": (2**96, 2**97),
    }


def overlaps(ranges):
    ordered = sorted((start, end, name) for name, (start, end) in ranges.items())
    require(ordered[-1][1] <= 2**128, "a range wraps")
    return [(a[2], b[2]) for a, b in zip(ordered, ordered[1:]) if b[0] < a[1]]


# ---------------------------------------------------------------- simulations

def calibrate():
    import numpy
    registration = load(FIXTURE / "registration.json")
    settings, n = registration["calibration"], registration["ensemble"]["particles_per_cell"]
    count = len(cells(registration))
    generator = numpy.random.default_rng(settings["seed"])
    bounds = numpy.array(edges(), dtype="f8")

    def limited(shape):
        return numpy.clip(generator.standard_normal(shape), -LIMIT, LIMIT)

    def summarize(x):
        y = x * x
        classes = [numpy.bincount(numpy.searchsorted(bounds, x[:, k], side="right"), minlength=CLASSES).tolist()
                   for k in range(3)]
        pairs = numpy.stack([x[:, 0] * x[:, 1], x[:, 0] * x[:, 2], x[:, 1] * x[:, 2]])
        return {"n": len(x), "largest": abs(x).max(0).tolist(), "first": x.sum(0).tolist(),
                "second": y.sum(0).tolist(), "pair": pairs.sum(1).tolist(), "squares": (pairs**2).sum(1).tolist(),
                "neighbour": (x[1:] * x[:-1]).sum(0).tolist(), "bins": classes}

    def simulate(change=None):
        records, cross = [], numpy.zeros((3, 3))
        for _ in range(count):
            x, later = limited((n, 3)), limited((n, 3))
            if change:
                x, later = change(x, later)
            records.append(summarize(x))
            cross += x.T @ later
        return records, cross.T.ravel().tolist()

    thresholds, below, alarms = (0.01, 0.001, 0.0001), [0, 0, 0], 0
    for _ in range(settings["simulations"]):
        records, cross = simulate()
        values = [test["p"] for test in tests(records, cross).values()]
        below = [total + sum(p < limit for p in values) for total, limit in zip(below, thresholds)]
        alarms += not passes(judge(registration, records, cross))

    def shared_block(x, later):
        x[1::2] = x[::2]
        return x, later

    def same_number(x, later):
        x[:, 2] = x[:, 0]
        return x, later

    half_width = math.sqrt(3 * moments()[0])
    changes = {
        "zero_state": lambda x, later: (0 * x, later),
        "not_limited": lambda x, later: (generator.standard_normal(x.shape), later),
        "wrong_scale": lambda x, later: (1.05 * x, later),
        "shifted": lambda x, later: (x + 0.05, later),
        "uniform": lambda x, later: (generator.uniform(-half_width, half_width, x.shape), later),
        "same_number_twice": same_number,
        "same_block_for_two_ids": shared_block,
        "transport_number_reused": lambda x, later: (x, x),
    }
    require(set(changes) == set(registration["negative_controls"]["distribution"]), "unregistered control")
    controls = {}
    for name, change in changes.items():
        verdict = judge(registration, *simulate(change))
        controls[name] = {"rejected": not passes(verdict), "cells_outside_range": len(verdict["cells_outside_range"]),
                          "failed_tests": len(verdict["failed"]),
                          "kinds": sorted({test.split("/", 1)[1].rsplit("/", 1)[0] if test.startswith("pooled")
                                           else test.split("/")[1] for test in verdict["failed"]})}
    probe.write_json(FIXTURE / "calibration.json", {
        "schema": "flexpart-gpu.release-ensemble-calibration.v1",
        "claim": "Simulated numbers of numpy. No original and no candidate value.",
        "numpy": numpy.__version__, "registration_sha256": sha256(FIXTURE / "registration.json"),
        "simulations": settings["simulations"], "p_values": settings["simulations"] * registration["tests"]["count"],
        "p_values_below": {str(limit): total for limit, total in zip(thresholds, below)},
        "failed_simulations": alarms, "negative_controls": controls})


def check_calibration(registration):
    result = load(FIXTURE / "calibration.json")
    require(result["registration_sha256"] == sha256(FIXTURE / "registration.json"), "calibration of another registration")
    require(result["p_values"] == registration["calibration"]["simulations"] * registration["tests"]["count"],
            "incomplete calibration")
    require(80 <= result["p_values_below"]["0.001"] <= 150, "the p-values are not calibrated")
    require(result["failed_simulations"] <= 4, "too many correct simulations fail")
    require(set(result["negative_controls"]) == set(registration["negative_controls"]["distribution"]), "missing control")
    accepted = [name for name, row in result["negative_controls"].items() if not row["rejected"]]
    require(not accepted, f"the tests accept wrong implementations: {accepted}")


# ---------------------------------------------------------------- record and check

def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    require(len(runs) == 2 and len({sha256(run / "output.txt") for run in runs}) == 1,
            "two equal original runs are required")
    view = probe.load_view(view_path)
    for path in (*SOURCES, FIXTURE / "input.txt"):
        used = view_path / "repository" / path.relative_to(ROOT)
        require(used.read_bytes() == path.read_bytes().replace(b"\r\n", b"\n"), f"the runs used another {path.name}")
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    files = [*SOURCES, *(FIXTURE / name for name in ("registration.json", "input.txt", "output.txt"))]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.release-ensemble-oracle.v1",
        "claim": "Output of unmodified routines on synthetic fields. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs),
        "driver_executable_sha256": [(run / "executable.sha256").read_text(encoding="utf-8").split()[0] for run in runs],
        "view": view, "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in files}})


def agree(a, b):
    """Equal documents. Real numbers may differ by the last digits, because libm differs between systems."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(agree(a[key], b[key]) for key in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(agree, a, b))
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-9)
    return type(a) is type(b) and a == b


def require_input(registration):
    """The committed driver input. Only the class edges come from libm; they may differ by rounding."""
    stored = (FIXTURE / "input.txt").read_text(encoding="utf-8").splitlines()
    derived = input_text(registration).splitlines()
    require(stored[:1] + stored[2:] == derived[:1] + derived[2:], "input.txt is stale")
    require(all(math.isclose(real(a), real(b), rel_tol=2e-7, abs_tol=1e-15)
                for a, b in zip(stored[1].split(), derived[1].split(), strict=True)), "input.txt has other class edges")


def check():
    registration = load(FIXTURE / "registration.json")
    require_input(registration)
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"changed after the original run: {name}")
    probe.require_committed_build(receipt["view"], registration["reference"]["environment"])
    check_calibration(registration)
    result = report()
    require(agree(load(FIXTURE / "report.json"), json.loads(json.dumps(result))), "report.json is stale")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("inputs", "calibrate", "report", "check"):
        commands.add_parser(name)
    keep = commands.add_parser("record")
    keep.add_argument("--view", type=Path, required=True)
    keep.add_argument("runs", type=Path, nargs=2)
    arguments = parser.parse_args()
    if arguments.command == "inputs":
        (FIXTURE / "input.txt").write_text(input_text(load(FIXTURE / "registration.json")), encoding="utf-8", newline="\n")
    elif arguments.command == "calibrate":
        calibrate()
    elif arguments.command == "record":
        record(arguments.view, arguments.runs)
    elif arguments.command == "report":
        probe.write_json(FIXTURE / "report.json", report())
    else:
        print(json.dumps(check()["ensemble"]["verdict"]))


if __name__ == "__main__":
    main()
