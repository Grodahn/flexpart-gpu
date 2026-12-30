#!/usr/bin/env python3
"""Offline checks of the original horizontal displacement with turbulence (#743)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import turbulent_x as turbulent  # noqa: E402


class TurbulentX(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = turbulent.load(turbulent.FIXTURE / "registration.json")
        cls.original = turbulent.read_original(turbulent.FIXTURE / "output.txt")
        cls.rows = turbulent.rows(cls.registration)

    def rejected(self, change, reason):
        original = copy.deepcopy(self.original)
        change(original)
        with self.assertRaisesRegex(ValueError, reason):
            turbulent.audit(self.registration, original)

    def number(self, section, accept=lambda row: True):
        return next(n for n, row in enumerate(self.rows, 1) if row["section"] == section and accept(row))

    def test_committed_files_reproduce(self):
        turbulent.check()

    def test_prescribed_latitudes_are_the_registered_ones(self):
        metric, main = turbulent.Metric(self.registration), self.registration["sections"]["main"]
        for (_, y), latitude in zip(main["positions"], main["latitudes_deg"], strict=True):
            self.assertAlmostEqual(metric.latitude(y), latitude, places=9)

    def test_a_position_outside_the_bound_fails(self):
        row = self.number("main")
        for stage in "12":
            for name in "xy":
                with self.subTest(stage=stage, name=name):
                    def move(original, stage=stage, name=name):
                        original[stage][row][name] += 3e-6
                    self.rejected(move, "does not follow the registered rule")

    def test_a_wrong_wind_stop_or_proposal_fails(self):
        def wind(original):
            original["1"][self.number("main")]["u"] += 1e-4

        def stop(original):
            original["2"][self.number("edge", lambda row: row["stops"])]["nstop"] = False

        def proposal(original):
            original["2"][self.number("local_steps")]["idt"] = 512
        self.rejected(wind, "instead of")
        self.rejected(stop, "half difference|unexpected stop")
        self.rejected(proposal, "unexpected proposal")

    def test_missing_rows_fail(self):
        for kind in ("1", "2", "V"):
            with self.subTest(kind=kind):
                self.rejected(lambda original, kind=kind: original[kind].popitem(), "missing or additional rows")

    def test_device_rows_are_the_registered_sections_with_limits(self):
        rows = turbulent.device_rows(self.registration, self.original)["rows"]
        self.assertEqual([row["row"] for row in rows],
                         [n for n, row in enumerate(self.rows, 1) if row["section"] in ("main", "edge")])
        self.assertEqual((len(rows), sum(row["stops"] for row in rows)), (197, 4))
        for row in rows:
            self.assertEqual(row["winds_m_s"][1] is None, row["stops"])
            self.assertTrue(all(0 < bound <= 3e-6 for bound in row["bound"]))

    def test_rows_that_accept_a_wrong_rule_fail(self):
        """Without a displacement in Y both latitudes are equal, so the rows prove nothing about the stage."""
        registration = copy.deepcopy(self.registration)
        registration["audit"]["wrong_rules"]["edge"] = ["correction at the start latitude"]
        with self.assertRaisesRegex(ValueError, "accept the wrong rule"):
            turbulent.audit(registration, self.original)

    def test_a_bound_above_the_ceiling_fails(self):
        registration = copy.deepcopy(self.registration)
        registration["bound"]["ceiling"] = 2e-6
        with self.assertRaisesRegex(ValueError, "above the ceiling"):
            turbulent.audit(registration, self.original)


if __name__ == "__main__":
    unittest.main()
