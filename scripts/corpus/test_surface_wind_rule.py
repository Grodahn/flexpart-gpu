#!/usr/bin/env python3
"""Rounding rules for the surface values and the wind of the R2 cases (#151). Offline: stored values only.

Three sources: the exports and traces of FLEXPART 11.2, the device readbacks of PR #831, and changed copies. The
readbacks were known before the registration, and no number of a rule comes from them. They belong to a readback test, not
to a scored run, so no test here says anything about the verdict of a case.

``paths`` prints the derivation of the registered table. ``original-wind`` and ``readbacks`` rebuild the two extracts.
"""

import argparse
import copy
import hashlib
import itertools
import json
import math
from pathlib import Path
import re
import struct
import sys
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / name) for name in ("corpus", "turbulence", "")]

import calcpar_device as device  # noqa: E402
import calcpar_real as calcpar  # noqa: E402
import density_pair  # noqa: E402
import field_evidence as gate  # noqa: E402
import original_resolved_inputs as exports  # noqa: E402
import pbl_case_inputs as inputs  # noqa: E402
import surface_wind_rule as rules  # noqa: E402
from test_original_resolved_inputs import evaluate, synthetic_candidate  # noqa: E402

CASES = STABLE, NEUTRAL, UNSTABLE = inputs.CASES
FOLDER = "original-resolved-151-v2"
SHA256 = {rules.SURFACE: "04408257e72b3ac6a1b23b608d5e00c2f462ebc7539183a267d28fc87245469e",
          rules.LIMIT: "ab97d7e61ee81a7555a729599bdc3cce6e22aa33485b0dcec222e5ff1557a769",
          rules.WIND: "03fb510389eedd7b8fbe2df1de8fcb7456393f3ab4279c4512fcb21ec7bccfa4"}
RULES = {name: json.loads(path.read_text(encoding="utf-8")) for name, path in rules.FIXED_PATHS.items()}
SURFACE, LIMIT, WIND = (RULES[name] for name in (rules.SURFACE, rules.LIMIT, rules.WIND))
NAMES = USTAR, OLI, WSTAR, HEIGHT = SURFACE["order"]
U, V, W = (*rules.HORIZONTAL, rules.VERTICAL)
ORIGINAL_WIND, READBACKS = (rules.FIXTURE / f"{name}.json" for name in ("original-wind-samples", "readbacks-831"))
ADAPTERS = ("mx150", "warp")
# Hash of the code without comments, with single spaces: the whole wind sampler, and the remap with its end levels.
COUNTED_SHADERS = {"wind_sample": "d0e1a5ecb64a7708eaaf3f6915913352d7d40ae89041cc0ea4631397746db755", "uv": "435fb098df21c0e22754520bac63543c8b59eeadb14ebdf0b0e538fb838ad48a"}
WEATHER = {"sp": 134, "2t": 167, "2d": 168, "ewss": 180, "nsss": 181, "sshf": 146, "10u": 165, "10v": 166}
PROFILES = {"t": 130, "q": 133, "u": 131, "v": 132}
LEVELS = 37
f32 = inputs.pbl.f32
device.Bounded.rule = json.loads(device.DOCUMENT.read_text(encoding="utf-8"))["epsilons"]


class Refused(Exception):
    pass


def show(condition, message):
    if not condition:
        raise Refused(message)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def step(value, words):
    """The binary32 value that lies ``words`` further from zero."""
    return struct.unpack("<f", struct.pack("<I", struct.unpack("<I", struct.pack("<f", value))[0] + words))[0]


def original(case):
    return load(ROOT / f"fixtures/corpus/{FOLDER}/{case}.json")


# ---------------------------------------------------------------- the path table

def column(case):
    """Column and hybrid coefficients that the original read, in the form of the replay of #667."""
    words = load(inputs.FIXTURE / "observation.json")["cases"][case]["weather"]
    dataset = load(ROOT / f"fixtures/corpus/regional-weather-520-v1/{case}/dataset.json")
    fields = {(name, 0): [[words[f"{code}/0"]]] for name, code in WEATHER.items()}
    fields |= {(name, level): [[words[f"{code}/{level}"]]] for name, code in PROFILES.items() for level in range(1, LEVELS + 1)}
    single = calcpar.pbl.Single
    levels = calcpar.coefficients([single(v) for v in dataset["hybrid_a_interface_pa"] + dataset["hybrid_b_interface"]], LEVELS)
    return calcpar.column(fields, LEVELS, 0, 0), levels


def possible_heights(case):
    """All heights that ``richardson`` can take in a column, by level and sublevel, without its limits."""
    (pressure, t2, td2, _, _, _, t, q, *_), (a, b) = column(case)
    exact = lambda value: device.Bounded(float(value))  # noqa: E731
    pressures = [exact(pressure), *(exact(float(x) + float(y) * float(pressure)) for x, y in zip(a[1:], b[1:]))]
    ground = float(t2) * (1 + 0.378 * device.vapour_pressure(exact(td2)).v / float(pressure))
    virtual = [exact(ground), *(exact(float(x) * (1 + 0.608 * float(y))) for x, y in zip(t[1:], q[1:]))]
    nodes = [2.0]
    for k in range(1, len(t)):
        thickness = device.logarithm_of_quotient(pressures[k - 1], pressures[k]).v * device.mean_temperature(virtual[k], virtual[k - 1]).v
        nodes.append(nodes[-1] + device.R_AIR / device.GA * thickness)
    return {(k, i): nodes[k - 1] + i / 20 * (nodes[k] - nodes[k - 1]) for k in range(1, len(t)) for i in range(1, 21)}


def length_before_limit(case, flux_factor=1.0):
    """L and its error [m] in the replay of #667, before ``calcpar`` limits it to 9999 m."""
    values, levels = column(case)
    values = [[float(x) for x in item] if isinstance(item, list) else float(item) for item in values]
    values[4] *= flux_factor
    seen, smaller = [], device.smaller

    def spy(a, b):
        if not isinstance(b, device.Bounded) and b == LIMIT["limit_m"]:
            seen.append((a.v, a.e))
        return smaller(a, b)

    with unittest.mock.patch.object(device, "smaller", spy):
        device.derivation(values, [[float(x) for x in item] for item in levels])
    return seen[0]


def logarithm_forms():
    """ln(a/b) in binary32: as in the original, as in native_column.wgsl, and two forms that keep the rounded quotient."""
    single, log = calcpar.pbl.Single, calcpar.pbl.log

    def series(s):
        square = s * s
        return 2.0 * s * (1.0 + square * (single(1 / 3) + square * (single(1 / 5) + square * (single(1 / 7) + square / 9.0))))

    return {"original": lambda a, b: log(a / b),
            "device_series": lambda a, b: series((a - b) / (a + b)),
            "series_of_rounded_quotient": lambda a, b: series((a / b - 1.0) / (a / b + 1.0)),
            "wgsl_log_low": lambda a, b: log(a / b) - 2.0**-21, "wgsl_log_high": lambda a, b: log(a / b) + 2.0**-21}


def height_by_logarithm(case, logarithm):
    """Mixing height at the registered level and sublevel, with the thickness formula of ``richardson`` (1601-1605)."""
    (pressure, t2, td2, _, _, _, t, q, *_), (a, b) = column(case)
    level, sublevel = SURFACE["paths"]["cases"][case][0][:2]
    single, pbl = calcpar.pbl.Single, calcpar.pbl
    below, virtual, z = pressure, t2 * (1.0 + single(0.378) * pbl.vapour_pressure(td2) / pressure), single(2.0)
    for k in range(1, level + 1):
        above, upper, base = a[k] + b[k] * pressure, t[k] * (1.0 + single(0.608) * q[k]), z
        thickness = pbl.R_AIR / pbl.GA * logarithm(below, above)
        if abs(upper - virtual) > single(0.2):
            thickness = thickness * (upper - virtual) / logarithm(upper, virtual)
        else:
            thickness = thickness * upper
        z, below, virtual = base + thickness, above, upper
    return float(base + single(sublevel) / 20.0 * (z - base))


def down(value, digits=4):
    scale = 10 ** (digits - 1 - math.floor(math.log10(value)))
    return math.floor(value * scale) / scale


def path_table(case):
    heights, table = possible_heights(case), []
    for path in calcpar.admissible(*column(case)):
        others = [abs(z - heights[path[0], path[1]]) for place, z in heights.items() if place != (path[0], path[1])]
        table.append([*path, down(min(others))])
    return table


# ---------------------------------------------------------------- the extracts

def original_wind(archive):
    """The wind samples of the original for all positions and times of the archived observer traces."""
    receipt, cases = load(ROOT / f"fixtures/corpus/{FOLDER}/observation.json")["receipt"]["cases"], {}
    for case in CASES:
        path = Path(archive) / case / "observer/trace.txt"
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        exports.require(digest == receipt[case]["trace_sha256"], f"{case}: other trace")
        rows = [line.split()[1:7] for line in path.read_text(encoding="ascii").splitlines() if line.startswith("630:X")]
        values = {(exports.single(z), int(position), int(time)): [exports.single(x) for x in wind]
                  for position, time, z, *wind in rows}
        heights, positions, times = (sorted({key[i] for key in values}) for i in range(3))
        exports.require(len(rows) == len(values) == len(heights) * len(positions) * len(times), f"{case}: incomplete trace")
        cases[case] = {"trace_sha256": digest, "positions": positions, "times_s": times, "heights_m": heights} | {
            name: [[values[z, position, time][i] for position in positions for time in times] for z in heights]
            for i, name in enumerate((U, V, W))}
    return {"schema": "flexpart-gpu.original-wind-samples.v1", "issue": 151,
            "source": f"Observer traces of fixtures/corpus/{FOLDER}. One row for each height: for each position all times. "
                      "Position 1 is the release, 2 to 5 are the corners of the horizontal particle extent.",
            "cases": cases}


def readback(path):
    """What the two rules read. A sample is kept once for each distinct number at its height."""
    document, samples = load(path), {}
    for sample in document["samples"]:
        for name in (U, V, W):
            samples.setdefault(sample["height_m"], {n: set() for n in (U, V, W)})[name].add(sample[name] + 0.0)
    return {"file": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "revision": document["revision"],
            "adapter": f"{document['adapter']['name']}, {document['adapter']['backend']}", "lanes": len(document["samples"]),
            "surface": {name: [document["surface"][name][key][0] for key in ("min", "max")] for name in NAMES},
            "levels": {name: {key: document["levels"][name][key] for key in ("min", "max")} for name in (U, V, W)},
            "model_heights_m": document["model_heights_m"],
            "samples": [[z, *(sorted(values[name]) for name in (U, V, W))] for z, values in sorted(samples.items())]}


def readbacks(folders):
    entries = {}
    for adapter, folder in zip(ADAPTERS, folders, strict=True):
        entries[adapter] = {case: readback(Path(folder) / f"{case}.json") for case in CASES}
    controls = {}
    for case in CASES:
        for control in ("wrong_flux_sign", "other_column", "changed_cell"):
            entry = readback(Path(folders[0]) / f"{case}.{control}.json")
            controls.setdefault(control, {})[case] = {key: entry[key] for key in ("file", "sha256", "surface")}
    return {"schema": "flexpart-gpu.readbacks-831.v1", "issue": 151,
            "source": "Device readbacks of tests/corpus_regional_weather_520.rs (PR #831). Known before the registration. "
                      "'surface' holds the smallest and largest value of all cells and both analyses.",
            "readbacks": entries, "controls": controls}


def candidate_of(case, entry, sample=lambda values: values[0]):
    """A resolved document with the surface values and the wind of a readback. The rest is a copy of the original."""
    document = synthetic_candidate(case, original(case), heights=entry["model_heights_m"])
    for name in NAMES:
        document["surface"][name].update(min=entry["surface"][name][:1], max=entry["surface"][name][1:])
    for name in (U, V, W):
        document["levels"][name].update(copy.deepcopy(entry["levels"][name]))
    measured = {z: dict(zip((U, V, W), map(sample, values), strict=True)) for z, *values in entry["samples"]}
    for item in document["samples"]:
        item.update(measured.get(item["height_m"], {}))
    return document


class RuleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stored = load(READBACKS)
        cls.originals = {case: original(case) for case in CASES}

    @staticmethod
    def judge_surface(case, first, second):
        return rules.check_surface(SURFACE, LIMIT, case, first, second, show)

    @staticmethod
    def judge_wind(first, second):
        samples = [{sample["height_m"]: sample for sample in document["samples"]} for document in (first, second)]
        return rules.check_wind(WIND, first, second, samples, show)

    def candidate(self, case, change=lambda document: None):
        """The original document as a candidate, with one change. Returns both."""
        second = copy.deepcopy(self.originals[case]) | {"side": "candidate"}
        change(second)
        return self.originals[case], second

    def with_surface(self, case, **values):
        def change(document):
            for name, value in values.items():
                document["surface"][name].update(min=[value], max=[value])
        return self.candidate(case, change)

    def surface_refused(self, case, reason, **values):
        with self.subTest(case=case, **values), self.assertRaisesRegex(Refused, reason):
            self.judge_surface(case, *self.with_surface(case, **values))

    def wind_refused(self, case, reason, change):
        with self.subTest(case=case, reason=reason), self.assertRaisesRegex(Refused, reason):
            self.judge_wind(*self.candidate(case, change))


class RegistrationTest(unittest.TestCase):
    def test_rules_are_the_registered_ones_and_their_basis_is_unchanged(self):
        for name, path in rules.FIXED_PATHS.items():
            self.assertEqual(gate.text_sha256(path), SHA256[name])
            for basis, expected in RULES[name]["basis"].items():
                self.assertEqual(gate.text_sha256(ROOT / basis), expected, basis)

    def test_path_table_follows_from_the_weather_of_the_original(self):
        for case in CASES:
            with self.subTest(case=case):
                table = path_table(case)
                self.assertEqual(len(table), len(SURFACE["paths"]["cases"][case]))
                for derived, registered in zip(table, SURFACE["paths"]["cases"][case], strict=True):
                    self.assertEqual(derived[:3], registered[:3])
                    for a, b in zip(derived[3:], registered[3:], strict=True):
                        self.assertLessEqual(abs(a - b), 2e-3 * abs(b))  # Rounded digits of a binary64 replay.
                    self.assertGreater(registered[11], 20 * registered[10])
                    self.assertGreater(registered[6], 100 + registered[10])
                    self.assertLess(registered[6], 4500 - registered[10])

    def test_a_height_shows_one_level_and_sublevel(self):
        """No two places of a column are closer than twice the largest bound, so two of them never fit one height."""
        for case in CASES:
            heights = sorted(possible_heights(case).values())
            self.assertEqual(len(heights), 20 * LEVELS)
            near = SURFACE["paths"]["cases"][case][0]
            gaps = [b - a for a, b in zip(heights, heights[1:]) if abs(a - near[6]) < 100]
            self.assertGreater(min(gaps), 2 * near[10])

    def test_operation_counts_are_those_of_the_basis(self):
        operations = json.dumps(load(ROOT / "fixtures/turbulence/density-gradient-625-v1/device-registration.json"))
        self.assertRegex(operations, r'"remap_device": "[^"]* = 7\.5"')
        self.assertIn('"remap_original": 3.5', operations)
        self.assertEqual(WIND["levels"]["operations"], {"candidate": 7.5, "original": 3.5})
        pair = load(density_pair.FIXED_PATHS[density_pair.RULE])
        self.assertEqual(WIND["samples"]["operations"], pair["samples"]["operations"])

    def test_wind_and_density_kernels_have_the_same_operations(self):
        """The premise of the wind rule, as far as the text of the kernels shows it."""
        def source(name):
            text = (ROOT / f"src/shaders/shared_height_{name}.wgsl").read_text(encoding="utf-8")
            return re.sub(r"\s+", " ", re.sub(r"//.*", "", text))

        def function(text, name):
            return re.search(rf"\bfn {name}\(.*?(?= fn | @compute|$)", text)[0].strip()

        wind, density = source("wind_sample"), source("density_sample")
        for name in ("first_level_above", "stencil", "horizontal", "spatial"):
            self.assertEqual(function(wind, name), function(density, name), name)
        self.assertIn("(lower.value * params.dt2 + upper.value * params.dt1) * params.dtt", function(wind, "sample_component"))
        self.assertIn("(lower * params.dt2 + upper * params.dt1) * params.dtt", function(density, "temporal"))
        # The registered counts belong to these texts. If one changes, count its operations again before renewing the hash.
        # The sampler shader serves both transport stages, the index order and the start wind of #757.
        for name, counted in COUNTED_SHADERS.items():
            self.assertEqual(hashlib.sha256(source(name).strip().encode()).hexdigest(), counted, name)
        remap = re.compile(r"\((\S+) ?\* ?dz2 ?\+ ?(\S+) ?\* ?dz1\) ?/ ?\(dz1 ?\+ ?dz2\)")
        self.assertEqual([match.groups() for match in remap.finditer(source("uv"))], [("lower_lane.yz", "upper_lane.yz")])
        self.assertEqual([match.groups() for match in remap.finditer(source("density"))], [("lower_density", "upper_density")])


class LogarithmTest(unittest.TestCase):
    """Diagnosis for docs/research/convective-pbl-63.md. It is no criterion."""

    def test_rounded_quotient_explains_the_difference_of_the_device(self):
        for case in CASES:
            stored, exact = original(case)["surface"][HEIGHT]["min"][0], SURFACE["paths"]["cases"][case][0][6]
            heights = {name: height_by_logarithm(case, form) for name, form in logarithm_forms().items()}
            values, levels = column(case)
            self.assertEqual(heights["original"], calcpar.pbl.column(values, levels, False)[3])
            for name in ("original", "series_of_rounded_quotient"):  # One word: the last digit of the library logarithm.
                self.assertLessEqual(abs(heights[name] - stored), step(stored, 1) - stored)
            self.assertLess(abs(heights["device_series"] - exact), abs(stored - exact) / 3)
            for name in ("wgsl_log_low", "wgsl_log_high"):
                self.assertGreater(abs(heights[name] - exact), 0.13)


class SurfaceTest(RuleTest):
    def test_original_is_on_exactly_one_path_in_every_case(self):
        for case, place in zip(CASES, ("level 9, sublevel 4, passes 1, stable", "level 18, sublevel 3, passes 1, neutral",
                                       "level 20, sublevel 17, passes 3, unstable")):
            detail = self.judge_surface(case, *self.candidate(case))
            self.assertIn(place, detail)
            self.assertIn("NOT by equal bits", detail)

    def test_stored_readbacks_pass(self):
        """Known before the registration. Equal words fail in every one of them, so the rule is needed."""
        for adapter, case in itertools.product(ADAPTERS, CASES):
            with self.subTest(adapter=adapter, case=case):
                second = candidate_of(case, self.stored["readbacks"][adapter][case])
                self.judge_surface(case, self.originals[case], second)
                self.assertNotEqual(second["surface"], self.originals[case]["surface"])

    def test_wrong_inputs_on_the_device_are_refused(self):
        """Real readbacks of PR #831 with a wrong flux sign, the column of another case, and one changed cell."""
        for control, reason in (("wrong_flux_sign", "fit 0 paths"), ("other_column", "fit 0 paths"),
                                ("changed_cell", "no single finite value")):
            for case in CASES:
                entry = dict(self.stored["readbacks"]["mx150"][case], surface=self.stored["controls"][control][case]["surface"])
                with self.subTest(control=control, case=case), self.assertRaisesRegex(Refused, reason):
                    self.judge_surface(case, self.originals[case], candidate_of(case, entry))

    def test_other_sublevels_and_heights_between_them_are_refused(self):
        for case in CASES:
            level, sublevel = SURFACE["paths"]["cases"][case][0][:2]
            heights = possible_heights(case)
            here = heights[level, sublevel]
            for i in range(1, 21):
                if i == sublevel:
                    continue
                other_path = case == STABLE and i == sublevel - 1
                self.surface_refused(case, "the candidate at level 9, sublevel 3" if other_path else "fit 0 paths",
                                     **{HEIGHT: f32(heights[level, i])})
                if (i - sublevel) % 2:  # Halfway between two sublevels.
                    self.surface_refused(case, "fit 0 paths", **{HEIGHT: f32((heights[level, i] + here) / 2)})
            for k in (level - 1, level + 1):
                self.surface_refused(case, "fit 0 paths", **{HEIGHT: f32(heights[k, sublevel])})
            for limit in (100.0, 4500.0):
                self.surface_refused(case, "fit 0 paths", **{HEIGHT: limit})

    def test_original_on_another_path_is_refused_too(self):
        first = copy.deepcopy(self.originals[STABLE])
        lower = f32(SURFACE["paths"]["cases"][STABLE][1][6])
        first["surface"][HEIGHT].update(min=[lower], max=[lower])
        with self.assertRaisesRegex(Refused, "the original has the mixing height at level 9, sublevel 3, the candidate at level 9, sublevel 4"):
            self.judge_surface(STABLE, first, self.candidate(STABLE)[1])
        self.judge_surface(STABLE, first, first | {"side": "candidate"})

    def test_ambiguous_path_is_refused(self):
        rule = copy.deepcopy(SURFACE)
        for path in rule["paths"]["cases"][STABLE]:
            path[10] = 5.0  # A bound beyond the distance of the sublevels, which no registered case has.
        with self.assertRaisesRegex(Refused, "original: the surface values .* fit 2 paths"):
            rules.check_surface(rule, LIMIT, STABLE, *self.candidate(STABLE), show)

    def test_wrong_flux_sign_and_wrong_rules_of_63(self):
        """The binary32 replay of calcpar. It is a Python replay, not a value of the original."""
        separated = {"no_friction_in_shear": CASES, "no_excess_temperature": (UNSTABLE,), "wstar_with_density": (UNSTABLE,),
                     "layer_may_be_unstable": (), "wstar_from_limited_height": ()}
        for case in CASES:
            values, levels = column(case)
            replay = lambda wrong=None, sign=1: dict(zip((USTAR, OLI, WSTAR, HEIGHT), map(float, calcpar.pbl.column(  # noqa: E731
                (*values[:4], calcpar.pbl.Single(sign * values[4]), *values[5:]), levels, False, wrong))))
            self.judge_surface(case, *self.with_surface(case, **replay()))
            self.surface_refused(case, "fit 0 paths", **replay(sign=-1))
            self.surface_refused(case, "fit 0 paths", **{OLI: -self.originals[case]["surface"][OLI]["min"][0]})
            for wrong, cases in separated.items():
                if case in cases:
                    self.surface_refused(case, "fit 0 paths", **replay(wrong))
                else:
                    self.judge_surface(case, *self.with_surface(case, **replay(wrong)))

    def test_limit_of_the_length_is_not_rounding(self):
        """The bound of #667 alone accepts these limits, because it is the error of the length before the limit."""
        for case, registered in LIMIT["length_before_the_limit"]["cases"].items():
            length, error = length_before_limit(case)
            self.assertLess(abs(length - registered[0]), 1e-6 * abs(length))
            self.assertLessEqual(error, registered[1])
            self.assertLess(registered[1], 1.001 * error)
        self.assertIn("L at its limit", self.judge_surface(NEUTRAL, *self.candidate(NEUTRAL)))
        for case in (STABLE, UNSTABLE):
            self.assertNotIn("L at its limit", self.judge_surface(case, *self.candidate(case)))
        inside = lambda value: self.with_surface(NEUTRAL, **{OLI: value})  # noqa: E731
        for limit in (9994, 9998, 9999.01, 10000, 10004):
            value = f32(1 / limit)
            self.surface_refused(NEUTRAL, "candidate: 1/L is .* the limit of L gives", **{OLI: value})
            self.assertEqual(rules.surface_path(SURFACE, NEUTRAL, "candidate", rules.surface_values(SURFACE, inside(value)[1], show), show)[0], 18)
        self.surface_refused(NEUTRAL, "fit 0 paths", **{OLI: f32(-1 / 9999)})
        # 2.5 epsilon of the candidate are 4.1 steps of binary32 here. The stored number lies 0.1 steps above 1/9999.
        near = f32(1 / 9999)
        for words, passes in ((3, True), (-4, True), (4, False), (-5, False)):
            if passes:
                self.judge_surface(NEUTRAL, *inside(step(near, words)))
            else:
                self.surface_refused(NEUTRAL, "the limit of L gives", **{OLI: step(near, words)})
        with self.assertRaisesRegex(Refused, "original: 1/L"):
            rules.check_length_limit(LIMIT, NEUTRAL, "original", step(near, 1), show)

    def test_length_near_the_limit_keeps_the_first_bound(self):
        """With the flux for L = 9999 m, rounding decides whether a program is at the limit."""
        length, _ = length_before_limit(NEUTRAL)
        for target, certain in ((9999.0, False), (9999.05, False), (9998.0, False), (10001.0, True)):
            value, error = length_before_limit(NEUTRAL, length / target)
            self.assertAlmostEqual(value, target, delta=1e-3)
            self.assertGreater(error, 0.05)
            rule = copy.deepcopy(LIMIT)
            rule["length_before_the_limit"]["cases"][NEUTRAL] = [value, error]
            with self.subTest(target=target):
                candidate = self.with_surface(NEUTRAL, **{OLI: f32(1 / 10000)})
                if certain:
                    with self.assertRaisesRegex(Refused, "the limit of L gives"):
                        rules.check_surface(SURFACE, rule, NEUTRAL, *candidate, show)
                else:
                    self.assertNotIn("L at its limit", rules.check_surface(SURFACE, rule, NEUTRAL, *candidate, show))

    def test_values_of_another_case_and_scale_errors_are_refused(self):
        for case, name in itertools.product(CASES, NAMES):
            own = self.originals[case]["surface"][name]["min"][0]
            for other in CASES:
                value = self.originals[other]["surface"][name]["min"][0]
                if other != case and not (name == WSTAR and value == own == 0):
                    self.surface_refused(case, "fit 0 paths", **{name: value})
            if own:
                self.surface_refused(case, "fit 0 paths", **{name: f32(own * 1.001)})
            elif name == WSTAR:
                self.surface_refused(case, "fit 0 paths", **{name: f32(1e-6)})
        regimes = {case: inputs.regime(*(self.originals[case]["surface"][HEIGHT]["min"][0],
                                         1 / self.originals[case]["surface"][OLI]["min"][0])) for case in CASES}
        self.assertEqual(sorted(regimes.values()), ["neutral", "stable", "unstable"])

    def test_both_sides_of_each_bound(self):
        """The smallest difference that fails lies directly above the bound around the path or between the programs."""
        for case in CASES:
            path = SURFACE["paths"]["cases"][case][0]
            for name, expected, bound in zip(NAMES, path[3:7], path[7:11]):
                own = self.originals[case]["surface"][name]["min"][0]
                if bound:
                    inside = f32(expected + 0.9 * bound * (1 if own >= expected else -1))
                    if (case, name) != (NEUTRAL, OLI):  # There the rule for the limit is narrower.
                        self.judge_surface(case, *self.with_surface(case, **{name: inside}))
                    self.surface_refused(case, "fit 0 paths", **{name: f32(expected + 1.2 * bound)})
                    self.surface_refused(case, "fit 0 paths", **{name: f32(expected - 1.2 * bound)})
        # Both programs on the path, but further from each other than one bound.
        path = SURFACE["paths"]["cases"][UNSTABLE][0]
        first, second = (copy.deepcopy(self.originals[UNSTABLE]) | {"side": side} for side in ("original", "candidate"))
        for document, sign in ((first, -1), (second, 1)):
            value = f32(path[6] + sign * 0.8 * path[10])
            document["surface"][HEIGHT].update(min=[value], max=[value])
        with self.assertRaisesRegex(Refused, "mixing_height_m: original .* registered rounding"):
            self.judge_surface(UNSTABLE, first, second)

    def test_incomplete_values_are_refused(self):
        for case, name in itertools.product(CASES, NAMES):
            for value in (math.nan, math.inf, -math.inf):
                self.surface_refused(case, "no single finite value", **{name: value})
            with self.subTest(case=case, name=name), self.assertRaisesRegex(Refused, "no single finite value"):
                self.judge_surface(case, *self.candidate(case, lambda d: d["surface"][name].update(
                    max=[step(d["surface"][name]["max"][0], 1)])))
            rounded = round(self.originals[case]["surface"][name]["min"][0], 3)
            if f32(rounded) != rounded:
                self.surface_refused(case, "not binary32", **{name: rounded})
        self.surface_refused(STABLE, "not binary32", **{HEIGHT: 484.12})
        with self.assertRaisesRegex(Refused, "no path for PBL-OTHER"):
            self.judge_surface("PBL-OTHER", *self.candidate(STABLE))


class WindTest(RuleTest):
    def test_original_passes_against_itself_over_position_and_time(self):
        observation, stored = load(ROOT / f"fixtures/corpus/{FOLDER}/observation.json"), load(ORIGINAL_WIND)["cases"]
        self.assertEqual(tuple(stored), CASES)
        judged = 0
        for case, entry in stored.items():
            self.assertEqual(entry["trace_sha256"], observation["receipt"]["cases"][case]["trace_sha256"])
            self.assertEqual((entry["positions"], entry["times_s"]), ([1, 2, 3, 4, 5], [0, 1800, 3600]))
            document = copy.deepcopy(self.originals[case])
            exported = {sample["height_m"]: sample for sample in document["samples"]}
            self.assertEqual(entry["heights_m"], sorted(exported))
            for k, z in enumerate(entry["heights_m"]):  # Position 1 at time 0 is the export itself.
                self.assertEqual([entry[name][k][0] for name in (U, V, W)], [exported[z][name] for name in (U, V, W)])
            for place in range(15):
                for k, z in enumerate(entry["heights_m"]):
                    exported[z].update({name: entry[name][k][place] for name in (U, V, W)})
                    judged += 1
                self.assertIn("NOT by equal bits", self.judge_wind(document, copy.deepcopy(document) | {"side": "candidate"}))
        self.assertEqual(judged, 15 * (24 + 48 + 55))

    def test_stored_readbacks_pass(self):
        """Known before the registration. Every distinct number of the 15 lanes at a height is judged."""
        for adapter, case in itertools.product(ADAPTERS, CASES):
            entry = self.stored["readbacks"][adapter][case]
            heights = {z for z, *_ in entry["samples"]}
            self.assertEqual(entry["lanes"], 15 * len(heights))
            lacking = {sample["height_m"] for sample in self.originals[case]["samples"]} - heights
            self.assertEqual(len(lacking), {STABLE: 1, NEUTRAL: 3, UNSTABLE: 4}[case])
            for sample in (min, max):
                second = candidate_of(case, entry, sample)
                second["samples"] = [item for item in second["samples"] if item["height_m"] in heights]
                with self.subTest(adapter=adapter, case=case):
                    self.judge_wind(self.originals[case], second)

    def test_wrong_wind_is_refused_in_every_case(self):
        def levels(change):
            def apply(document):
                fields = document["levels"]
                values = {name: change(name, fields)[:] for name in (U, V, W)}
                for name, row in values.items():
                    fields[name].update(min=row, max=row[:])
            return apply

        def samples(change):
            return lambda document: [sample.update(change(dict(sample))) for sample in document["samples"]]

        def both(*changes):
            return lambda document: [change(document) for change in changes]

        def one(place, name, value):
            """One inner level or one sample."""
            def apply(document):
                if place == "level":
                    for key in ("min", "max"):
                        document["levels"][name][key][5] = value(document["levels"][name][key][5])
                elif place == "end":
                    for key in ("min", "max"):
                        document["levels"][name][key][-1] = value(document["levels"][name][key][-1])
                else:
                    document["samples"][3][name] = value(document["samples"][3][name])
            return apply

        swap = {U: V, V: U, W: W}
        swapped = levels(lambda name, fields: fields[swap[name]]["min"]), samples(lambda s: {U: s[V], V: s[U]})
        scaled = lambda name, factor: (levels(lambda n, fields: [f32(v * factor) if n == name else v for v in fields[n]["min"]]),  # noqa: E731
                                       samples(lambda s: {name: f32(s[name] * factor)}))
        level, own = "of the stored level", "its own levels give"
        for case in CASES:
            self.wind_refused(case, level, both(*swapped))
            self.wind_refused(case, level, swapped[0])
            self.wind_refused(case, own, swapped[1])
            for name in (U, V):
                self.wind_refused(case, level, both(*scaled(name, -1)))
                self.wind_refused(case, own, scaled(name, -1)[1])
                self.wind_refused(case, level, both(*scaled(name, 1 + 2e-6)))
                self.wind_refused(case, own, scaled(name, 1 + 3e-6)[1])
                self.wind_refused(case, level, one("end", name, lambda v: step(v, 1)))
                self.wind_refused(case, level, one("level", name, lambda v: step(v, 20)))
                self.wind_refused(case, "is not uniform", lambda d, n=name: d["levels"][n]["max"].__setitem__(5, step(d["levels"][n]["max"][5], 1)))
            tiny = step(0.0, 1)
            self.wind_refused(case, "w_m_s is not zero", one("level", W, lambda _: tiny))
            self.wind_refused(case, "w_m_s is not zero", one("sample", W, lambda _: -tiny))
            for name in (U, V, W):
                for value in (math.nan, math.inf):
                    self.wind_refused(case, "not finite", one("level", name, lambda _, x=value: x))
                    self.wind_refused(case, "not finite|w_m_s is not zero", one("sample", name, lambda _, x=value: x))
            self.wind_refused(case, "same stored heights", lambda d: d["model_heights_m"].__setitem__(4, step(d["model_heights_m"][4], 1)))
            self.wind_refused(case, "same stored heights", lambda d: d["model_heights_m"].pop())
            for place in ("level", "sample"):
                self.wind_refused(case, "not binary32", one(place, U, lambda _: 5.0000001))
            for change in (lambda d: d["samples"].clear(), lambda d: d["samples"][3].update(height_m=-1.0),
                           lambda d: d["samples"][3].update(height_m=30000.0)):
                self.wind_refused(case, "no sample, or one outside", change)
            self.wind_refused(case, "a sample height holds a number that is not binary32", lambda d: d["samples"][3].update(height_m=35.36))

    def test_what_the_constant_wind_cannot_show(self):
        """These wrong inputs pass. The registration names them under 'not_separated'."""
        for case, other in itertools.permutations(CASES, 2):
            wind = self.originals[other]["levels"]

            def foreign(document):
                for name in (U, V):
                    row = [wind[name]["min"][1]] * len(document["model_heights_m"])
                    row[0] = row[-1] = document["levels"][name]["min"][0]
                    document["levels"][name].update(min=row, max=row[:])
            self.judge_wind(*self.candidate(case, foreign))

        def reversed_samples(document):  # The wind of the lowest height at the highest, and so on.
            winds = [{name: sample[name] for name in (U, V, W)} for sample in document["samples"]]
            for sample, wind in zip(document["samples"], reversed(winds)):
                sample.update(wind)
        for case in CASES:
            self.judge_wind(*self.candidate(case, reversed_samples))

    def test_rounding_passes_up_to_the_bound(self):
        """11 epsilon of 5 m/s are 13.75 steps of binary32, 18 epsilon are 22.5."""
        for case in CASES:
            def edit(words, place):
                def change(document):
                    if place == "level":
                        for key in ("min", "max"):
                            document["levels"][U][key][5] = step(5.0, words)
                        document["samples"] = [s for s in document["samples"] if s["height_m"] == 0.0]
                    else:
                        document["levels"][U].update(min=[5.0] * len(document["model_heights_m"]), max=[5.0] * len(document["model_heights_m"]))
                        document["samples"][3][U] = step(5.0, words)
                return change
            for place, inside in (("level", 13), ("sample", 22)):
                first = copy.deepcopy(self.originals[case])
                first["levels"][U].update(min=[5.0] * 38, max=[5.0] * 38)
                for words, passes in ((inside, True), (inside + 1, False)):
                    second = copy.deepcopy(first) | {"side": "candidate"}
                    edit(words, place)(second)
                    with self.subTest(case=case, place=place, words=words):
                        if passes:
                            self.judge_wind(first, second)
                        else:
                            with self.assertRaisesRegex(Refused, "registered rounding"):
                                self.judge_wind(first, second)


class GateTest(RuleTest):
    """Both rules in the real gate for the real cases. The candidate documents are constructed and exist only here."""

    ALL = (density_pair.RULE, density_pair.RELEASE, *rules.FIXED_PATHS)

    def results(self, case, candidate, named=ALL, fields=(gate.CANDIDATE, gate.VERTICAL), change=lambda record: None):
        def prepare(record):
            record["fields"] = list(fields)
            if gate.CANDIDATE in fields:
                for name, path in (("observation", inputs.FIXTURE / "observation.json"), ("registration", gate.FIXED_PATHS["registration"])):
                    record["artifacts"][name] = {"path": path.relative_to(ROOT).as_posix(), "sha256": gate.text_sha256(path)}
            change(record)
        return evaluate(case, candidate, FOLDER, named, prepare)

    def test_stored_readbacks_need_both_rules_and_pass_with_them(self):
        """Surface and wind are the readbacks. Density, grid and execution are copies or invented."""
        for adapter, case in itertools.product(ADAPTERS, CASES):
            candidate = candidate_of(case, self.stored["readbacks"][adapter][case])
            with self.subTest(adapter=adapter, case=case):
                results = self.results(case, candidate)
                for field, (status, detail) in results.items():
                    self.assertEqual(status, "equivalent", f"{field}: {detail}")
                    self.assertIn("registered rounding only, NOT by equal bits", detail)
                self.assertNotRegex(results[gate.CANDIDATE][1], "the device resolves")
                without_surface = self.results(case, candidate, self.ALL[:2] + (rules.WIND,))
                self.assertRegex(without_surface[gate.CANDIDATE][1], "not sufficient: the candidate resolves .*, the original")
                without_wind = self.results(case, candidate, self.ALL[:2] + (rules.SURFACE, rules.LIMIT), (gate.CANDIDATE,))
                measured = candidate["levels"][U]["min"] + candidate["levels"][V]["min"]
                expected = "equivalent" if set(measured) == {5.0, -3.0} else "not_demonstrated"
                self.assertEqual(without_wind[gate.CANDIDATE][0], expected)

    def test_surface_rule_needs_the_rule_for_the_limit(self):
        for case in CASES:
            candidate = candidate_of(case, self.stored["readbacks"]["mx150"][case])
            status, detail = self.results(case, candidate, self.ALL[:2] + rules.RULES)[gate.CANDIDATE]
            self.assertEqual(status, "not_demonstrated")
            self.assertIn("the record has no surface_limit_rule", detail)

    def test_gate_refuses_wrong_values_with_all_rules_named(self):
        def extra(document):
            """A wrong sample at a height that the gate does not require."""
            document["samples"].append(dict(document["samples"][0], height_m=0.75, u_m_s=99.0, w_m_s=9.0))

        for case in CASES:
            entry = self.stored["readbacks"]["mx150"][case]
            for field, reason, change in (
                (gate.CANDIDATE, "fit 0 paths", lambda d: d["surface"][HEIGHT].update(min=[1000.0], max=[1000.0])),
                (gate.CANDIDATE, "no single finite value", lambda d: d["surface"][USTAR].update(max=[1.0])),
                (gate.CANDIDATE, "v_m_s of the stored level", lambda d: d["levels"][V].update(min=[3.0] * 38, max=[3.0] * 38)),
                (gate.VERTICAL, "v_m_s of the stored level", lambda d: d["levels"][V].update(min=[3.0] * 38, max=[3.0] * 38)),
                (gate.VERTICAL, "w_m_s is not zero", lambda d: d["samples"][4].update(w_m_s=f32(1e-30))),
                (gate.VERTICAL, "candidate: no sample at 1 of", lambda d: d["samples"].pop(1)),
                (gate.CANDIDATE, "1/L is .* the limit of L" if case == NEUTRAL else "fit 0 paths", lambda d: d["surface"][OLI].update(min=[f32(1 / 10000)], max=[f32(1 / 10000)])),
                (gate.CANDIDATE, "u_m_s at .* its own levels", extra),
                (gate.VERTICAL, "u_m_s at .* its own levels", extra),
                (gate.CANDIDATE, "no sample at the release height",
                 lambda d: d.update(samples=[s for s in d["samples"] if s["height_m"] != 50.0])),
            ):
                candidate = candidate_of(case, entry)
                change(candidate)
                with self.subTest(case=case, reason=reason):
                    status, detail = self.results(case, candidate)[field]
                    self.assertEqual(status, "not_demonstrated")
                    self.assertRegex(detail, reason)

    def test_rules_need_their_field_their_file_and_their_hash(self):
        candidate = candidate_of(STABLE, self.stored["readbacks"]["mx150"][STABLE])
        for status, detail in self.results(STABLE, candidate, (rules.SURFACE,), (gate.VERTICAL,)).values():
            self.assertEqual(status, "integrity_error")
            self.assertIn("no named field uses", detail)

        def wrong_hash(name):
            return lambda record: record["artifacts"][name].update(sha256="0" * 64)

        def other_file(name):
            other = rules.WIND if name == rules.SURFACE else rules.SURFACE
            return lambda record: record["artifacts"][name].update(
                path=rules.FIXED_PATHS[other].relative_to(ROOT).as_posix(), sha256=gate.text_sha256(rules.FIXED_PATHS[other]))

        for name in rules.FIXED_PATHS:
            for change, reason in ((wrong_hash(name), "another hash"), (other_file(name), "not the registered file")):
                with self.subTest(name=name, reason=reason):
                    status, detail = self.results(STABLE, candidate, change=change)[gate.CANDIDATE]
                    self.assertEqual(status, "integrity_error")
                    self.assertRegex(detail, reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("paths", help="derive the registered table from the weather of the original")
    commands.add_parser("logarithm", help="mixing height with other forms of the logarithm")
    commands.add_parser("original-wind", help="print the wind samples of the archived traces").add_argument("archive", type=Path)
    commands.add_parser("readbacks", help="print the readbacks: folder of the MX150, folder of WARP").add_argument("folders", type=Path, nargs=2)
    args, _ = parser.parse_known_args()
    if args.command is None:
        return unittest.main()
    if args.command == "paths":
        document = {case: path_table(case) for case in CASES}
    elif args.command == "logarithm":
        document = {case: {name: height_by_logarithm(case, form) for name, form in logarithm_forms().items()} for case in CASES}
    else:
        document = original_wind(args.archive) if args.command == "original-wind" else readbacks(args.folders)
    # One line for each innermost list, as in the registrations.
    text = json.dumps(document, indent=1)
    sys.stdout.write(re.sub(r"\[\s+([^\[\]{}]*?)\s+\]", lambda match: "[" + re.sub(r"\s+", " ", match[1]) + "]", text) + "\n")


if __name__ == "__main__":
    main()
