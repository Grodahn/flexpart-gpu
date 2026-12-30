#!/usr/bin/env python3
"""Offline checks of the original Hanna profiles for small u* (#746)."""

import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ustar_floor as floor  # noqa: E402


class UstarFloor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = floor.load(floor.FIXTURE / "registration.json")
        cls.original = floor.read_output(floor.FIXTURE / "output.txt", cls.registration)
        cls.states = floor.states(cls.registration)

    def changed(self, key, column, value):
        rows = {name: list(row) for name, row in self.original.items()}
        rows[key][column] = floor.Single(value)
        return rows

    def test_committed_files_reproduce_and_every_value_is_finite(self):
        self.assertEqual(floor.check(self.registration)["nonfinite_profiles"], [])

    def test_original_limits_ust_only_in_the_neutral_branch(self):
        for (_, index, _), row in self.original.items():
            column, ustar, *_ = self.states[index]
            neutral = column["branch"] == "neutral"
            self.assertEqual(row[2], max(floor.FLOOR, ustar) if neutral else ustar)

    def test_changed_floor_or_value_fails(self):
        with self.assertRaisesRegex(ValueError, "other floor of ust"):
            floor.report(self.registration, self.changed(("H", 0, 0), 2, 1.0e-4))
        for key, value in ((("H", 0, 0), 0.0102), (("S", 0, 0), 0.0102)):
            with self.subTest(key), self.assertRaisesRegex(ValueError, "outside the rule"):
                floor.report(self.registration, self.changed(key, 3, value))

    def test_nonfinite_value_is_reported_and_never_accepted(self):
        fresh = floor.report(self.registration, self.changed(("H", 0, 0), 3, math.nan))
        self.assertEqual(fresh["nonfinite_profiles"], ["hanna stable-flux ust=1e-08 zeta=0.01"])
        rule = self.registration["comparison"]
        for value in (math.nan, math.inf):
            self.assertTrue(floor.outside(rule, value, 1.0))
            self.assertTrue(floor.outside(rule, 1.0, value))

    def test_floor_multiplies_the_horizontal_sigma_with_an_upward_heat_flux(self):
        index = next(i for i, (column, *_) in enumerate(self.states) if column["id"] == "unstable-flux")
        z, zeta, _, sigu, *_ = self.original["H", index, 0]
        floored = floor.replay("H", self.states[index][1:], z, zeta, "floor_everywhere")[0]
        self.assertLess(sigu, 0.4)
        self.assertGreater(floored, 3000)


if __name__ == "__main__":
    unittest.main()
