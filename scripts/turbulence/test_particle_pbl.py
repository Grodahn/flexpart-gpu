#!/usr/bin/env python3
"""Offline checks of the original PBL values at a particle (#113 P6)."""

import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import particle_pbl as pbl  # noqa: E402


class ParticlePbl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = pbl.load(pbl.FIXTURE / "registration.json")

    def test_committed_files_reproduce(self):
        with contextlib.redirect_stdout(io.StringIO()):
            pbl.check(self.registration)

    def test_changed_original_word_is_rejected(self):
        original = pbl.read_output
        for position in range(4):
            def changed(registration, name, position=position):
                rows = original(registration, name)
                indices, values = rows[7]
                values = list(values)
                values[position] = pbl.f32(values[position] * 1.0000002)
                return [*rows[:7], (indices, tuple(values)), *rows[8:]]

            with self.subTest(position), mock.patch.object(pbl, "read_output", changed):
                with self.assertRaisesRegex(ValueError, "query 8 differs"):
                    pbl.evaluate(self.registration, "distinct")

    def test_device_rule_needs_the_bound_and_the_word_of_the_height(self):
        expected, bounds = (0.5, 1.0, -0.01, 1000.0), (1e-6, 1e-6, 1e-8)
        self.assertTrue(pbl.meets_device_rule(expected, expected, bounds))
        for changed in ((0.5000011, 1.0, -0.01, 1000.0), (0.5, 0.9999989, -0.01, 1000.0),
                        (0.5, 1.0, -0.010000011, 1000.0), (0.5, 1.0, -0.01, 1000.0001)):
            self.assertFalse(pbl.meets_device_rule(expected, changed, bounds))

    def test_wrong_rule_in_a_registered_case_is_found(self):
        rule = pbl.load(pbl.FIXTURE / "device-registration.json")["criteria"]["interpolated"]
        for control in self.registration["negative_controls"]:
            with self.subTest(control), mock.patch.dict(pbl.CONTROLS, {control: pbl.replay}):
                with self.assertRaisesRegex(ValueError, f"accepts {control}"):
                    pbl.device_cases(self.registration, rule)


if __name__ == "__main__":
    unittest.main()
