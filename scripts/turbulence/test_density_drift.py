#!/usr/bin/env python3
"""Offline checks of the original density term in the Gaussian drift (#625 D)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import density_drift as drift  # noqa: E402
import density_drift_effect as effect  # noqa: E402


class DensityDrift(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = drift.load(drift.FIXTURE / "registration.json")
        drift.Bounded.rule = cls.registration["epsilons"]
        cls.original = drift.read_output(drift.FIXTURE / "output/order.txt", cls.registration, "order")

    def rejected(self, change, reason):
        original = copy.deepcopy(self.original)
        change(original)
        with self.assertRaisesRegex(ValueError, reason):
            drift.evaluate(self.registration, "order", original)

    def test_committed_files_reproduce(self):
        drift.check(self.registration)

    def test_the_effect_summary_follows_from_its_columns(self):
        effect.check()

    def test_a_changed_result_fails(self):
        def velocity(original):
            original["full", 3, 0]["w_end"] += 1e-4

        def height(original):
            original["short", 3, 0]["z_end"] += 0.01

        def sign(original):
            original["short", 3, 0]["sign_end"] *= -1
        self.rejected(velocity, "outside the rule")
        self.rejected(height, "outside the rule")
        self.rejected(sign, "another branch")

    def test_a_pair_of_another_height_fails(self):
        def exchange(original):
            for field in ("rho", "drhodz"):
                original["passes", 3, 1][field] = original["passes", 3, 0][field]
        self.rejected(exchange, "another density pair")

    def test_missing_rows_fail(self):
        path = drift.FIXTURE / "output/order.txt"
        lines = path.read_text(encoding="ascii").splitlines()
        with self.subTest("missing"), self.assertRaisesRegex(ValueError, "not complete"):
            drift.read_output(self.file(lines[:-1]), self.registration, "order")
        with self.subTest("repeated"), self.assertRaisesRegex(ValueError, "bad original row"):
            drift.read_output(self.file([*lines, lines[0]]), self.registration, "order")

    def file(self, lines):
        import tempfile
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        path = Path(folder.name) / "output.txt"
        path.write_text("\n".join(lines) + "\n", encoding="ascii")
        return path

    def test_a_rule_that_accepts_a_wrong_formula_fails(self):
        result, _ = drift.evaluate(self.registration, "order", self.original)
        for control in drift.CONTROLS:
            changed = copy.deepcopy(result)
            changed["rejected"][control] = {place: [0, n] for place, (_, n) in result["rejected"][control].items()}
            with self.subTest(control=control), self.assertRaisesRegex(ValueError, f"accepts {control}"):
                drift.require_controls(self.registration, {"order": changed})


if __name__ == "__main__":
    unittest.main()
