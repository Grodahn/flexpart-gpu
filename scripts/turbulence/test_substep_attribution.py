#!/usr/bin/env python3
"""Offline checks of the vertical substep attribution (#500) and of the Hanna gradient (#648)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import substep_attribution as attribution  # noqa: E402

GRADIENT = attribution.ROOT / "fixtures/turbulence/hanna-gradient-648-v1"


class SubstepAttribution(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = attribution.load(attribution.FIXTURE / "registration.json")
        cls.original = attribution.read_original(attribution.FIXTURE / "output.txt")
        cls.device = attribution.load(sorted(attribution.FIXTURE.glob("device-*.json"))[0])

    def test_committed_files_reproduce(self):
        attribution.check()

    def test_philox_known_answer(self):
        # Random123 known-answer test for philox4x32-10.
        self.assertEqual(attribution.philox([0] * 4, [0] * 2), [0x6627E8D5, 0xE169C58D, 0xBC57AC4C, 0x9B00DBD8])

    def test_two_level_design_has_exact_second_moments(self):
        group, lanes, noise = attribution.cases(self.registration)[-1]
        self.assertEqual(group["noise"], "two_level")
        rows = [(lane[2], *values) for lane, values in zip(lanes[:16], noise[0][:16])]
        for i in range(5):
            self.assertEqual(sum(row[i] for row in rows), 0)
            for j in range(5):
                self.assertEqual(sum(row[i] * row[j] for row in rows), 16 * (i == j))

    def test_original_profile_equals_the_formula_of_the_properties(self):
        for (regime, _), row in self.original["S"].items():
            expected = attribution.sigma_w(self.registration["regimes"][int(regime) - 1], row[0])
            self.assertAlmostEqual(row[2] / expected, 1, delta=1e-6)

    def test_changed_variant_breaks_the_closure(self):
        device = copy.deepcopy(self.device)
        device["groups"]["short"]["v15"][0][0][0] += 1.0
        self.assertFalse(attribution.report(self.registration, self.original, device)["closure"])

    def test_missing_variant_fails(self):
        device = copy.deepcopy(self.device)
        del device["groups"]["short"]["v15"]
        with self.assertRaises(KeyError):
            attribution.report(self.registration, self.original, device)


class HannaGradient(unittest.TestCase):
    """Stored device residuals of the unstable slope with the original exponents (#648)."""

    @classmethod
    def setUpClass(cls):
        cls.registration = attribution.load(GRADIENT / "registration.json")
        cls.original = attribution.read_original(attribution.FIXTURE / "output.txt")
        cls.profiles = [attribution.load(path) for path in sorted(GRADIENT.glob("profile-*.json"))]
        cls.velocities = [attribution.load(path) for path in sorted(GRADIENT.glob("velocity-*.json"))]

    def outside(self, candidate, original):
        rule, error = self.registration["comparison"]["profile"], abs(candidate - original)
        return error > rule["absolute"] and error > rule["relative"] * max(abs(candidate), abs(original))

    def original_slopes(self):
        """Every slope of the original by function, regime and height, as registered in `rows`."""
        slopes = {}
        for function, kind, column in (("hanna", "H", 5), ("hanna_short", "S", 3)):
            for (regime, _), row in self.original[kind].items():
                slopes[function, int(regime) - 1, attribution.f32(row[0])] = row[column]
        for group, lanes, _ in attribution.cases(attribution.load(attribution.FIXTURE / "registration.json")):
            for lane, (regime, start, _) in enumerate(lanes):
                for step in range(group["steps"]):
                    trace = [self.original["T"][group["id"], str(step + 1), str(lane + 1), str(sub + 1)]
                             for sub in range(group["substeps"])]
                    for sub, row in enumerate(trace):
                        height = start if sub < 2 else trace[sub - 2][0]
                        function = "hanna" if sub == 0 else "hanna_short"
                        slopes.setdefault((function, regime, attribution.f32(height)), row[4])
                    start = trace[-1][0]
        return slopes

    def test_one_hardware_and_one_software_adapter(self):
        for reports in (self.profiles, self.velocities):
            self.assertEqual({report["adapter"]["adapter_class"] for report in reports},
                             {"hardware_gpu", "software_wgsl"})
            for report in reports:
                self.assertEqual(report["original_sha256"], self.registration["reference"]["original_sha256"])
        self.assertEqual(attribution.sha256(attribution.FIXTURE / "output.txt"),
                         self.registration["reference"]["original_sha256"])

    def test_stored_slopes_follow_the_registered_rule(self):
        slopes = self.original_slopes()
        near_zero = {key for key, value in slopes.items() if abs(value) < 1e-5}
        self.assertEqual(len(near_zero), 8)
        for report in self.profiles:
            stored = {(row["function"], row["regime"], attribution.f32(row["height_m"])): row
                      for row in report["slopes"]}
            self.assertLessEqual(near_zero, stored.keys())
            for key, row in stored.items():
                self.assertEqual(row["original"], slopes[key])
                self.assertFalse(self.outside(row["production"], row["original"]), key)
            # The two historical rows of the height grid, once for each function.
            self.assertEqual(sorted((row["function"], row["regime"]) for row in stored.values()
                                    if row["grid"] and self.outside(row["former"], row["original"])),
                             [("hanna", 4), ("hanna", 5), ("hanna_short", 4), ("hanna_short", 5)])

    def test_only_the_former_exponents_leave_the_rule(self):
        for report in self.profiles:
            for name, result in report["comparisons"].items():
                former = name.endswith("_former")
                self.assertEqual(result["outside_grid"], [["dsigwdz", 4, 5], ["dsigwdz", 5, 4]] if former else [])
                self.assertEqual(result["outside_substeps"] > 0, former)
        for report in self.velocities:
            for result in report["comparisons"].values():
                self.assertEqual(result["displacement velocity"]["outside"], 0)
                self.assertEqual(result["velocity memory"]["outside"], 0)


if __name__ == "__main__":
    unittest.main()
