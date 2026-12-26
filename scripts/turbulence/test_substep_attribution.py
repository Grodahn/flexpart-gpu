#!/usr/bin/env python3
"""Offline checks of the vertical substep attribution (#500)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import substep_attribution as attribution  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
