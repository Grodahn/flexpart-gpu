#!/usr/bin/env python3
"""Offline checks of the original direction of the horizontal turbulent displacement (#757)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wind_frame as frame  # noqa: E402


class WindFrame(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = frame.load(frame.FIXTURE / "registration.json")
        cls.original = frame.scaling.read_original(frame.FIXTURE / "output.txt")
        cls.rows = frame.rows(cls.registration)

    def number(self, section, accept=lambda row: True):
        return next(n for n, row in enumerate(self.rows, 1) if row["section"] == section and accept(row))

    def rejected(self, change, reason, registration=None):
        original = copy.deepcopy(self.original)
        change(original)
        with self.assertRaisesRegex(ValueError, reason):
            frame.audit(registration or self.registration, original)

    def test_committed_files_reproduce(self):
        frame.check()

    def test_a_position_outside_the_bound_fails(self):
        for section in ("oblique", "turning", "weak", "backward", "passes"):
            with self.subTest(section=section):
                def move(original, row=self.number(section)):
                    original["2"][row]["y"] += 3e-6
                self.rejected(move, "does not follow the registered rule")

    def test_a_calm_row_must_keep_all_bits(self):
        def move(original):
            original["2"][self.number("backward", lambda row: not row["first"][0][0] and not row["first"][1][0])]["x"] += 2e-15
        self.rejected(move, "without a mean wind")

    def test_the_frame_rows_are_those_of_743(self):
        def change(original):
            original["1"][self.number("frame")]["x"] += 2e-15
        self.rejected(change, "stored rows of #743")

    def test_a_wind_of_another_pass_fails(self):
        def exchange(original):
            row = self.number("passes")
            original["V"][row, 1]["u"], original["V"][row, 2]["u"] = original["V"][row, 2]["u"], original["V"][row, 1]["u"]
        self.rejected(exchange, "of another height")

    def test_missing_rows_fail(self):
        for kind in ("1", "2", "V"):
            with self.subTest(kind=kind):
                self.rejected(lambda original, kind=kind: original[kind].popitem(), "missing or additional rows")

    def test_a_rule_that_the_rows_accept_fails(self):
        registration = copy.deepcopy(self.registration)
        # The wind of these rows does not change, so they cannot separate this rule.
        registration["audit"]["wrong_rules"]["oblique"].append("direction of the mean of both winds")
        self.rejected(lambda original: None, "accept the wrong rule", registration)

    def test_device_rows_are_the_registered_sections(self):
        table = frame.device_rows(self.registration, self.original)
        count = {name: sum(row["section"] == name for row in table["rows"]) for name in frame.DEVICE_SECTIONS}
        self.assertEqual(count, {"frame": 27, "oblique": 20, "turning": 9, "weak": 10, "backward": 39})
        self.assertFalse({"passes", "underflow"} & {row["section"] for row in table["rows"]})
        for row in table["rows"]:
            start = [cell + fraction for cell, fraction in zip(row["cell"], row["fraction"], strict=True)]
            self.assertLessEqual(max(row["bound"]), self.registration["bound"]["ceiling"])
            self.assertEqual(row["final"] == start, not any(row["analyses_m_s"][0]))


if __name__ == "__main__":
    unittest.main()
