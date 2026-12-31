#!/usr/bin/env python3
"""Rounding rule for the density pair (#760). Offline: stored values of FLEXPART 11.2 only, no candidate value.

The candidates of these tests are copies of the original document with a change. They show what the rule accepts
and refuses, and nothing about the candidate program.
"""

import copy
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / name) for name in ("corpus", "")]

import density_pair as pair  # noqa: E402
import generate_pbl_grib as weather  # noqa: E402
import original_resolved_inputs as exports  # noqa: E402
import pbl_case_inputs as inputs  # noqa: E402

FIXTURE = ROOT / "fixtures/corpus/original-resolved-151-v1"
RULE = json.loads(pair.FIXED_PATHS[pair.RULE].read_text(encoding="utf-8"))
RULE_SHA256 = "d14decf74515720e1257c561795b00ba8f8a034e630f9b66d49e4676c387e94d"
RELEASE_RULE = json.loads(pair.FIXED_PATHS[pair.RELEASE].read_text(encoding="utf-8"))
RELEASE_RULE_SHA256 = "28cc6ac5701b3f20acc050b3282a037db3c4b9073a7c35518948805712cfbe94"
RELEASE_SAMPLES = pair.FIXED_PATHS[pair.RELEASE].with_name("release-samples.json")
DENSITY, GRADIENT = pair.QUANTITIES
f32 = inputs.pbl.f32


class Refused(Exception):
    pass


def show(condition, message):
    if not condition:
        raise Refused(message)


def step(value, words):
    """The binary32 value that lies ``words`` further from zero."""
    return struct.unpack("<f", struct.pack("<I", struct.unpack("<I", struct.pack("<f", value))[0] + words))[0]


def original(case):
    return json.loads((FIXTURE / f"{case}.json").read_text(encoding="utf-8"))


def stored(document, name):
    return document["levels"][name]["min"]


def store(document, name, values):
    document["levels"][name].update(min=list(values), max=list(values))


def quotient(heights, density, one_sided=False):
    """The difference quotient of 11.2 (verttransform_mod.f90:661-670), or the wrong one to the level above."""
    lower = [k if one_sided else max(k, 1) - 1 for k in range(len(heights) - 1)]
    values = [f32((density[k + 1] - density[j]) / (heights[k + 1] - heights[j])) for k, j in enumerate(lower)]
    return [*values, values[-1]]


def bracket(heights, z):
    upper = next(k for k in range(1, len(heights)) if heights[k] >= z)
    return upper, (z - heights[upper - 1]) / (heights[upper] - heights[upper - 1])


def interpolate(heights, values, z):
    upper, weight = bracket(heights, z)
    return (1 - weight) * values[upper - 1] + weight * values[upper]


def resample(document):
    """Samples of both quantities that follow from the stored levels."""
    for sample in document["samples"]:
        for name in pair.QUANTITIES:
            sample[name] = f32(interpolate(document["model_heights_m"], stored(document, name), sample["height_m"]))


def moisture(case):
    """Dry density over moist density at each stored level: 1 + 0.378 e/ps at the ground, 1 + 0.608 q above."""
    document = inputs.case_document(case)
    surface = document["surface"]
    pressure, dewpoint = surface["surface_pressure_pa"], surface["dewpoint_2m_k"]
    profile = weather.load_profile(document["oracle_meteorology_profile"]["manifest_path"])
    _, humidity = weather.column(profile, case, pressure, surface["temperature_2m_k"], dewpoint)
    return [1 + 0.378 * weather.saturation_pressure_pa(dewpoint) / pressure, *(1 + 0.608 * q for q in reversed(humidity))]


def dry_density(case, document):
    density = [f32(rho * factor) for rho, factor in zip(stored(document, DENSITY), moisture(case), strict=True)]
    store(document, DENSITY, density)
    store(document, GRADIENT, quotient(document["model_heights_m"], density))
    resample(document)


def quotient_on_the_grid(case, document):
    heights = document["model_heights_m"]
    ratio = [g / rho for g, rho in zip(stored(document, GRADIENT), stored(document, DENSITY))]
    for sample in document["samples"]:
        sample[GRADIENT] = f32(interpolate(heights, ratio, sample["height_m"]) * sample[DENSITY])


def quotient_on_the_grid_binary32(case, document):
    """The same wrong rule as a candidate program calculates it: every operation of 11.2 rounded to binary32."""
    heights, density = document["model_heights_m"], stored(document, DENSITY)
    ratio = [f32(g / rho) for g, rho in zip(stored(document, GRADIENT), density)]
    for sample in document["samples"]:
        upper, _ = bracket(heights, sample["height_m"])
        lower, inverse = upper - 1, f32(1 / f32(heights[upper] - heights[upper - 1]))
        above = f32(f32(sample["height_m"] - heights[lower]) * inverse)
        below = f32(f32(heights[upper] - sample["height_m"]) * inverse)
        sampled = [f32(f32(values[lower] * below) + f32(values[upper] * above)) for values in (density, ratio)]
        sample.update({DENSITY: sampled[0], GRADIENT: f32(sampled[1] * sampled[0])})


def nearest_level(case, document):
    for sample in document["samples"]:
        upper, weight = bracket(document["model_heights_m"], sample["height_m"])
        for name in pair.QUANTITIES:
            sample[name] = stored(document, name)[upper if weight >= 0.5 else upper - 1]


def gradient_on_other_levels(case, document):
    store(document, GRADIENT, quotient(document["model_heights_m"], stored(document, DENSITY), one_sided=True))
    resample(document)


def zero_gradient(case, document):
    store(document, GRADIENT, [0.0] * len(document["model_heights_m"]))
    resample(document)


CONTROLS = {rule.__name__: rule for rule in (dry_density, quotient_on_the_grid, nearest_level, gradient_on_other_levels,
                                             zero_gradient)}


def release_height(case):
    return f32(inputs.case_document(case)["release"]["geometry"]["z_m"])


def release_samples(archive):
    """The pair at the release height for all positions and times of the archived observer traces of #151."""
    receipt = json.loads((FIXTURE / "observation.json").read_text(encoding="utf-8"))["receipt"]["cases"]
    cases = {}
    for case in inputs.CASES:
        path, height = Path(archive) / case / "observer/trace.txt", release_height(case)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        exports.require(digest == receipt[case]["trace_sha256"], f"{case}: other trace")
        rows = [line.split() for line in path.read_text(encoding="ascii").splitlines() if line.startswith("630:X")]
        rows = [(int(point), int(time), *map(exports.single, values)) for _, point, time, z, _, _, _, *values in rows
                if exports.single(z) == height]
        cases[case] = {"trace_sha256": digest, "height_m": height,
                       "samples": [dict(zip(("position", "time_s", *pair.QUANTITIES), row, strict=True)) for row in rows]}
    return {"schema": "flexpart-gpu.density-pair-release-samples.v1", "issue": 760,
            "source": "Observer traces of fixtures/corpus/original-resolved-151-v1. Position 1 is the release, 2 to 5 are the "
                      "corners of the horizontal particle extent.",
            "cases": cases}


class PairTest(unittest.TestCase):
    @staticmethod
    def judge(first, second):
        """All heights up to the highest particle, as in the vertical check."""
        samples = [{sample["height_m"]: sample for sample in document["samples"]} for document in (first, second)]
        return pair.check(RULE, first, second, samples, first["particles"]["height_m"][1], show)

    def candidate(self, case, change=lambda case, document: None):
        """The original document as a candidate, with one change. Returns both."""
        first = original(case)
        second = copy.deepcopy(first) | {"side": "candidate"}
        change(case, second)
        return first, second

    def refused(self, case, change, reason):
        with self.assertRaisesRegex(Refused, reason):
            self.judge(*self.candidate(case, change))


class DensityPairTest(PairTest):
    def test_rule_is_the_registered_one_and_agrees_with_its_basis(self):
        sha = lambda path: hashlib.sha256(path.read_text(encoding="utf-8").encode()).hexdigest()  # noqa: E731
        self.assertEqual(sha(pair.FIXED_PATHS[pair.RULE]), RULE_SHA256)
        basis = {}
        for path, expected in RULE["basis"].items():
            self.assertEqual(sha(ROOT / path), expected)
            basis[Path(path).name] = json.loads((ROOT / path).read_text(encoding="utf-8"))["criteria"]
        device, sampling = basis["device-registration.json"], basis["sampling-registration.json"]
        self.assertEqual(RULE["levels"]["density"]["relative"], device["density"]["relative"])
        self.assertEqual(RULE["levels"]["gradient"]["own_relative"], device["gradient"]["own_relative"])
        # 3.34e-6 is 28 epsilon, rounded up in the basis.
        total = sum(RULE["samples"]["operations"].values()) * float(pair.EPSILON)
        self.assertLessEqual(total, sampling["sample"]["rounding_relative"])
        self.assertAlmostEqual(total, sampling["sample"]["rounding_relative"], delta=1e-8)

    def test_original_passes_against_itself_over_position_and_time(self):
        observation = json.loads((FIXTURE / "observation.json").read_text(encoding="utf-8"))
        limit = 2 * RULE["samples"]["operations"]["original"] * float(pair.EPSILON)
        for case in inputs.CASES:
            with self.subTest(case=case):
                self.assertRegex(self.judge(*self.candidate(case)), "NOT by equal bits")
                spread = observation["cases"][case]["sample_spread"]
                self.assertEqual((spread["positions"], len(spread["times_s"])), (5, 3))
                for name in pair.QUANTITIES:
                    self.assertLessEqual(spread["values"][name]["largest_relative"], limit)

    def test_wrong_rules_are_refused_in_every_case(self):
        self.assertEqual(set(CONTROLS), set(RULE["proof"]["negative_controls"]) - {"how", "expected"})
        for case in inputs.CASES:
            for name, change in CONTROLS.items():
                with self.subTest(case=case, control=name):
                    self.refused(case, change, "registered rounding")

    def test_rounding_passes_and_more_than_the_bound_fails(self):
        """One level and one sample at a time, on both sides of the bound."""
        case = "PBL-STABLE-004-R2"

        def level(name, k, words):
            def change(_, document):
                values = stored(document, name)[:]
                values[k] = step(values[k], words)
                store(document, name, values)
            return change

        def sample(name, words):
            return lambda _, document: document["samples"][3].update({name: step(document["samples"][3][name], words)})

        self.judge(*self.candidate(case, sample(DENSITY, 5)))
        self.refused(case, sample(DENSITY, 40), "candidate: air_density_kg_m3 at .* its own levels")
        self.refused(case, sample(GRADIENT, 60), "candidate: density_gradient_kg_m4 at .* its own levels")
        self.refused(case, level(DENSITY, 1, 60), "air_density_kg_m3 of the stored level 20")
        first, _ = self.candidate(case)
        heights, density, gradient = first["model_heights_m"], stored(first, DENSITY), stored(first, GRADIENT)
        for k, (lower, upper) in {0: (0, 1), 1: (0, 2)}.items():
            bound = 2.86e-6 * (density[lower] + density[upper]) / (heights[upper] - heights[lower])
            for share, passes in ((0.9, True), (1.1, False)):
                def change(_, document):
                    values = stored(document, GRADIENT)[:]
                    values[k] = f32(gradient[k] + share * bound)
                    store(document, GRADIENT, values)
                    resample(document)
                with self.subTest(level=k, share=share):
                    if passes:
                        self.judge(*self.candidate(case, change))
                    else:
                        self.refused(case, change, "density_gradient_kg_m4 of the stored level")

    def test_incomplete_or_foreign_levels_are_refused(self):
        def edit(name, value):
            return lambda _, document: document["levels"][name]["max"].__setitem__(1, value)

        def both(name, value):
            return lambda _, document: [document["levels"][name][key].__setitem__(1, value) for key in ("min", "max")]

        for reason, change in (
            ("same stored heights", lambda _, d: d["model_heights_m"].__setitem__(2, step(d["model_heights_m"][2], 1))),
            ("same stored heights", lambda _, d: d["model_heights_m"].pop()),
            ("is not uniform", edit(DENSITY, 1.2)),
            ("not finite", both(DENSITY, float("nan"))),
            ("not finite", both(GRADIENT, float("inf"))),
            ("not positive", both(DENSITY, 0.0)),
            ("at .* m is not finite", lambda _, d: d["samples"][2].update({GRADIENT: float("nan")})),
        ):
            with self.subTest(reason=reason):
                self.refused("PBL-STABLE-004-R2", change, reason)

    def test_top_level_takes_the_bound_of_the_level_below(self):
        first, second = self.candidate("PBL-STABLE-004-R2")
        last = len(first["model_heights_m"]) - 1
        pair.compare_levels(RULE, first, second, last, show)
        values = stored(second, GRADIENT)[:]
        values[last] = 0.0
        store(second, GRADIENT, values)
        with self.assertRaisesRegex(Refused, "density_gradient_kg_m4 of the stored level"):
            pair.compare_levels(RULE, first, second, last, show)


class ReleaseHeightTest(PairTest):
    """The same rule for the release height alone, as in the check of the candidate fields."""

    # The quotient formed on the grid gives nearly the right gradient at this height. The vertical check refuses it.
    NOT_SEPARATED = ("PBL-STABLE-004-R2", "PBL-NEUTRAL-005-R2")

    @staticmethod
    def judge(first, second):
        height = release_height(first["case_id"])
        samples = [{height: sample for sample in document["samples"] if sample["height_m"] == height} for document in (first, second)]
        return pair.check(RULE, first, second, samples, height, show)

    def test_registration_extends_the_rule_and_holds_no_bound(self):
        sha = lambda path: hashlib.sha256(path.read_text(encoding="utf-8").encode()).hexdigest()  # noqa: E731
        self.assertEqual(sha(pair.FIXED_PATHS[pair.RELEASE]), RELEASE_RULE_SHA256)
        for path, expected in RELEASE_RULE["basis"].items():
            self.assertEqual(sha(ROOT / path), expected)
        self.assertEqual(RELEASE_RULE["basis"][pair.FIXED_PATHS[pair.RULE].relative_to(ROOT).as_posix()], RULE_SHA256)
        self.assertEqual(set(RELEASE_RULE["rule"]), {"levels", "samples", "implementation"})
        self.assertEqual(set(RELEASE_RULE["proof"]["negative_controls"]["names"]), set(CONTROLS))
        for case in inputs.CASES:  # The premise of 'not_this_pair': no other density at the release.
            command = (ROOT / f"fixtures/corpus/fortran/{case}/COMMAND").read_text(encoding="utf-8")
            self.assertRegex(command, r"IND_SOURCE= +1,")
            self.assertRegex(command, r"LDIRECT= +1,")
            self.assertNotIn("LOGVERTINTERP", command.upper())

    def test_original_passes_against_itself_over_position_and_time(self):
        stored_samples = json.loads(RELEASE_SAMPLES.read_text(encoding="utf-8"))["cases"]
        observation = json.loads((FIXTURE / "observation.json").read_text(encoding="utf-8"))
        limit = 2 * RULE["samples"]["operations"]["original"] * float(pair.EPSILON)
        self.assertEqual(tuple(stored_samples), inputs.CASES)
        for case, entry in stored_samples.items():
            with self.subTest(case=case):
                document, height, samples = original(case), release_height(case), entry["samples"]
                self.assertEqual(entry["trace_sha256"], observation["receipt"]["cases"][case]["trace_sha256"])
                self.assertEqual(entry["height_m"], height)
                self.assertEqual([(s["position"], s["time_s"]) for s in samples],
                                 [(position, time) for position in range(1, 6) for time in (0, 1800, 3600)])
                exported = next(sample for sample in document["samples"] if sample["height_m"] == height)
                self.assertEqual([samples[0][name] for name in pair.QUANTITIES], [exported[name] for name in pair.QUANTITIES])
                for sample in samples:
                    exported.update({name: sample[name] for name in pair.QUANTITIES})
                    self.assertRegex(self.judge(document, document), "NOT by equal bits")
                for name in pair.QUANTITIES:
                    values = [abs(sample[name]) for sample in samples]
                    spread = (max(values) - min(values)) / max(values)
                    self.assertLessEqual(spread, limit)
                    self.assertLessEqual(spread, observation["cases"][case]["sample_spread"]["values"][name]["largest_relative"])

    def test_wrong_rules_are_refused_except_one_in_two_cases(self):
        for case in inputs.CASES:
            for name, change in CONTROLS.items():
                with self.subTest(case=case, control=name):
                    if name != "quotient_on_the_grid" or case not in self.NOT_SEPARATED:
                        self.refused(case, change, "registered rounding")

    def test_binary32_form_of_the_exception(self):
        """The rounding of the candidate itself decides a case near the bound. The other heights refuse every case."""
        for case in inputs.CASES:
            with self.subTest(case=case):
                first, second = self.candidate(case, quotient_on_the_grid_binary32)
                if case in self.NOT_SEPARATED:
                    self.judge(first, second)
                else:
                    self.refused(case, quotient_on_the_grid_binary32, "candidate: density_gradient_kg_m4 at 50.0 m")
                with self.assertRaisesRegex(Refused, "candidate: density_gradient_kg_m4 at .* its own levels"):
                    PairTest.judge(first, second)

    def test_wrong_rule_at_the_release_only_stays_inside_the_rounding_of_two_cases(self):
        """Why the export has to show that the candidate reads the release pair by the path of all other heights."""
        def only_here(case, document):
            wrong = copy.deepcopy(document)
            quotient_on_the_grid_binary32(case, wrong)
            for sample, other in zip(document["samples"], wrong["samples"], strict=True):
                if sample["height_m"] == release_height(case):
                    sample.update(other)

        for case in inputs.CASES:
            with self.subTest(case=case):
                for judge in (self.judge, PairTest.judge):
                    if case in self.NOT_SEPARATED:
                        judge(*self.candidate(case, only_here))
                    else:
                        with self.assertRaisesRegex(Refused, "candidate: density_gradient_kg_m4 at 50.0 m"):
                            judge(*self.candidate(case, only_here))

    def test_only_what_the_release_reads_is_judged(self):
        """Rounding passes, more than the bound fails, and a missing or damaged value never passes."""
        def sample(name, value):
            def change(case, document):
                for item in document["samples"]:
                    if item["height_m"] == release_height(case):
                        item[name] = value(item[name])
            return change

        def level(k, value):
            def change(_, document):
                values = stored(document, DENSITY)[:]
                values[k] = value(values[k])
                store(document, DENSITY, values)
            return change

        for case in inputs.CASES:
            with self.subTest(case=case):
                self.judge(*self.candidate(case, sample(DENSITY, lambda rho: step(rho, 5))))
                self.refused(case, sample(DENSITY, lambda rho: step(rho, 40)), "candidate: air_density_kg_m3 at 50.0 m")
                self.refused(case, sample(GRADIENT, lambda g: step(g, 60)), "candidate: density_gradient_kg_m4 at 50.0 m")
                self.refused(case, level(2, lambda rho: step(rho, 60)), "air_density_kg_m3 of the stored level 6")
                self.judge(*self.candidate(case, level(3, lambda rho: step(rho, 60))))  # The vertical check judges it.
                for name in pair.QUANTITIES:
                    self.refused(case, sample(name, lambda _: float("nan")), "at 50.0 m is not finite")
                self.refused(case, level(1, lambda _: float("inf")), "not finite")
                self.refused(case, lambda _, d: d["model_heights_m"].__setitem__(-1, d["model_heights_m"][-1] + 1),
                             "same stored heights")


def main():
    """Largest difference of each control in units of the bound: up to the highest particle, and at the release alone."""
    for case in inputs.CASES:
        for name, change in {"original": lambda case, document: None, **CONTROLS,
                             "quotient_on_the_grid_binary32": quotient_on_the_grid_binary32}.items():
            first = original(case)
            second = copy.deepcopy(first) | {"side": "candidate" if name != "original" else "original"}
            change(case, second)
            height = release_height(case)
            print(case, name, shares(first, second, first["particles"]["height_m"][1]), "release",
                  shares(first, second, height, [height]))


def shares(first, second, top, heights=None):
    """Largest level and sample difference over its bound, by scaling the rule until the check refuses."""
    result = {}
    last = next(k for k, z in enumerate(first["model_heights_m"]) if z >= top)
    values = {sample["height_m"]: sample for sample in second["samples"] if heights is None or sample["height_m"] in heights}

    def scaled(factor):
        rule = copy.deepcopy(RULE)
        rule["levels"]["density"]["relative"] *= factor
        rule["levels"]["gradient"]["own_relative"] *= factor
        rule["samples"]["operations"] = {k: v * factor for k, v in rule["samples"]["operations"].items()}
        return rule

    for part, run in (("levels", lambda rule: pair.compare_levels(rule, first, second, last, show)),
                      ("samples", lambda rule: pair.compare_samples(rule, second, values, last, show))):
        low, high = 0.0, 1e7
        for _ in range(60):
            middle = (low + high) / 2
            try:
                run(scaled(middle))
                high = middle
            except Refused:
                low = middle
        result[part] = round(high, 3)
    return result


if __name__ == "__main__":
    if sys.argv[1:] == ["shares"]:
        main()
    elif sys.argv[1:2] == ["release-samples"]:
        print(json.dumps(release_samples(sys.argv[2]), indent=1))
    else:
        unittest.main()
