#!/usr/bin/env python3
"""Offline checks of the original density and density gradient fixtures (#625)."""

import contextlib
import copy
import io
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import density_gradient as density  # noqa: E402


class DensityGradient(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = density.load(density.FIXTURE / "registration.json")

    def evaluate_with(self, name, **replacements):
        with mock.patch.multiple(density, **replacements):
            return density.evaluate(self.registration, name)

    def test_committed_files_reproduce(self):
        with contextlib.redirect_stdout(io.StringIO()):
            density.check(self.registration)

    def test_gradient_ends(self):
        # One-sided at the ground, centred inside, copied at the top.
        self.assertEqual(density.gradient([0.0, 1.0, 3.0, 4.0], [4.0, 3.0, 1.0, 5.0]), [-1.0, -1.0, *[density.f32(2 / 3)] * 2])

    def test_gradient_of_native_columns_is_rejected(self):
        original = density.on_common_heights
        with self.assertRaisesRegex(ValueError, "gradient differs"):
            self.evaluate_with("relief", on_common_heights=lambda _h, uv, native: original(uv, uv, native))

    def test_reversed_sign_is_rejected(self):
        original = density.gradient
        with self.assertRaisesRegex(ValueError, "gradient differs"):
            self.evaluate_with("dry", gradient=lambda h, rho: [-value for value in original(h, rho)])

    def test_dry_density_is_rejected(self):
        original = density.native_density
        with self.assertRaisesRegex(ValueError, "density differs"):
            self.evaluate_with("moist", native_density=lambda case, key, humid=True: original(case, key, False))

    def test_changed_sample_is_rejected(self):
        original = density.read_output

        def changed(path):
            nodes, samples, control = original(path)
            samples[1, 2]["rho"] += 1e-3
            return nodes, samples, control

        with self.assertRaisesRegex(ValueError, "sample 1/2 differs"):
            self.evaluate_with("order", read_output=changed)

    def test_missing_level_is_rejected(self):
        original = density.read_output

        def shorter(path):
            nodes, samples, control = original(path)
            del nodes[1, 0, 0, 5]
            return nodes, samples, control

        with self.assertRaisesRegex(ValueError, "incomplete original columns"):
            self.evaluate_with("dry", read_output=shorter)

    def test_report_comparison_sees_changes(self):
        report = density.load(density.FIXTURE / "report.json")
        self.assertTrue(density.matches(report, copy.deepcopy(report)))
        changed = copy.deepcopy(report)
        changed["cases"]["order"]["quotient_first"]["rejected_samples"] += 1
        self.assertFalse(density.matches(report, changed))


if __name__ == "__main__":
    unittest.main()
