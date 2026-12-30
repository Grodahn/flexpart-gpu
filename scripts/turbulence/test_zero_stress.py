#!/usr/bin/env python3
"""Offline checks of the original zero surface-stress fixtures (#649)."""

import contextlib
import io
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import zero_stress as zero  # noqa: E402


def grid(rows):
    """Rows from south to north."""
    return {(i, j): float(value) for j, row in enumerate(rows) for i, value in enumerate(row)}


class ZeroStress(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = zero.load(zero.FIXTURE / "registration.json")

    def test_committed_files_reproduce(self):
        with contextlib.redirect_stdout(io.StringIO()):
            zero.check(self.registration)

    def test_neighbour_sets_are_all_existing_neighbours(self):
        for i, j in zero.scan(4, 3):
            expected = {(a, b) for a in range(i - 1, i + 2) for b in range(j - 1, j + 2)
                        if (a, b) != (i, j) and 0 <= a < 4 and 0 <= b < 3}
            cells = zero.neighbours((i, j), 4, 3)
            self.assertEqual((len(cells), set(cells)), (len(expected), expected))

    def test_scan_uses_filled_western_and_southern_neighbours(self):
        # (0,0) has only zero neighbours and stays zero. (0,1) is filled, then (1,0) and (1,1) use it.
        eastward = grid([[0, 0, 0], [0, 0, 0], [5, 0, 0]])
        filled, _ = zero.repair(eastward, dict.fromkeys(eastward, 0.0))
        self.assertEqual((filled[0, 0], filled[0, 1], filled[1, 0]), (0, 1, zero.f32(1 / 5)))
        self.assertEqual(eastward[0, 1], 0)

    def test_wavefronts_equal_the_scan_for_many_patterns(self):
        for pattern in range(1, 1 << 12):
            field = {cell: float((pattern >> k & 1) * (k + 1) * (-1) ** k) for k, cell in enumerate(zero.scan(4, 3))}
            other = dict.fromkeys(field, 0.0)
            self.assertEqual(zero.repair(field, other), zero.repair(field, other, groups=zero.wavefronts(4, 3)))

    def test_wrong_rules_are_rejected(self):
        for control, name in self.registration["negative_controls"].items():
            with self.subTest(control), mock.patch.object(
                    zero, "magnitude", side_effect=self.wrong_rule(control, name)):
                with self.assertRaisesRegex(ValueError, "replay differs"):
                    zero.evaluate(self.registration, name)

    def wrong_rule(self, control, name):
        """The first call of ``magnitude`` in ``evaluate`` returns the field of the wrong rule."""
        eastward, northward = zero.read_output(zero.FIXTURE / f"output/{name}.txt", self.registration)[0][:2]
        field = zero.CONTROLS[control](eastward, northward)
        return lambda _eastward, _northward: field

    def test_changed_original_word_is_rejected(self):
        original = zero.read_output

        def changed(path, registration):
            fields, profile = original(path, registration)
            fields[3][0, 0] = zero.f32(fields[3][0, 0] * 1.0000002)
            return fields, profile

        with mock.patch.object(zero, "read_output", changed), self.assertRaisesRegex(ValueError, "replay differs"):
            zero.evaluate(self.registration, "no-zero")

    def test_device_rule_rejects_a_changed_zero_and_a_changed_magnitude(self):
        rule = zero.load(zero.FIXTURE / "device-registration.json")["epsilons"]
        eastward, northward, _, stress, _ = zero.read_output(zero.FIXTURE / "output/corner-cluster.txt", self.registration)[0]
        bounds = zero.device_bounds(rule, eastward, northward)
        self.assertTrue(zero.meets_device_rule(stress, stress, bounds))
        self.assertEqual(stress[0, 0], 0)
        for cell, value in [((0, 0), 1e-30), ((1, 1), 0.0), ((1, 1), stress[1, 1] + 1.01 * bounds[1, 1])]:
            self.assertFalse(zero.meets_device_rule(stress, stress | {cell: value}, bounds))

    def test_missing_cell_is_not_a_zero(self):
        fields, _ = zero.read_output(zero.FIXTURE / "output/missing-cell.txt", self.registration)
        self.assertEqual(fields[0][2, 1], zero.MISSING)
        self.assertGreaterEqual(fields[3][2, 1], zero.MISSING)


if __name__ == "__main__":
    unittest.main()
