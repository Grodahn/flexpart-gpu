#!/usr/bin/env python3
"""Offline checks of the original values above the boundary layer (#643)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import above_pbl as above  # noqa: E402


class AbovePbl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = above.load(above.FIXTURE / "registration.json")
        cls.original = above.read_original(above.FIXTURE / "output.txt")

    def rejected(self, audit, change, reason):
        original = copy.deepcopy(self.original)
        change(original)
        with self.assertRaisesRegex(ValueError, reason):
            audit(self.registration, original)

    def test_committed_files_reproduce(self):
        above.check()

    def test_changed_velocity_or_number_count_fails(self):
        def velocity(original):
            original["R"][1][0] *= 1.001

        def count(original):
            original["R"][1][3] += 1
        self.rejected(above.audit_routine, velocity, "does not follow the documented rule")
        self.rejected(above.audit_routine, count, "number of random numbers")

    def test_a_lost_control_fails(self):
        registration = copy.deepcopy(self.registration)
        registration["controls"]["ids"] = ["not-a-wrong-rule"]
        with self.assertRaisesRegex(ValueError, "accept the wrong rule"):
            above.audit_routine(registration, self.original)

    def test_another_tropopause_fails(self):
        def height(original):
            original["S"][0][0] += 0.01
        self.rejected(above.audit_sampling, height, "another tropopause was read")

    def test_a_state_change_above_the_layer_fails(self):
        key = next(key for key, row in self.original["A"].items() if row["ordinal"] == 0)
        for name in above.STATE:
            def change(original, name=name):
                row = original["A"][key]
                row[name] = -row[name] if name == "icbt" else above.neighbour(abs(row[name]), 1)
            with self.subTest(name):
                self.rejected(above.audit_excursion, change, "changed the turbulent state")

    def test_a_wrong_height_proposal_or_missing_row_fails(self):
        key = next(key for key, row in self.original["A"].items() if row["ordinal"] == 0)

        def height(original):
            original["A"][key]["z"] += 1.0

        def proposal(original):
            original["A"][key]["idt"] -= 1

        def missing(original):
            del original["X"][next(iter(original["X"]))]
        self.rejected(above.audit_excursion, height, "displacement")
        self.rejected(above.audit_excursion, proposal, "proposal after the step above the layer")
        self.rejected(above.audit_excursion, missing, "missing exit state")


if __name__ == "__main__":
    unittest.main()
