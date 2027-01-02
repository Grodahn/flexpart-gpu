#!/usr/bin/env python3
"""Offline checks of the original values of a fixed local step (#630)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import timestep_local as local  # noqa: E402


class TimestepLocal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = local.load(local.FIXTURE / "registration.json")
        cls.rows = local.read_original(local.FIXTURE / "output.txt")

    def rejected(self, key, name, change, reason):
        rows = copy.deepcopy(self.rows)
        rows[key][name] = change(rows[key][name])
        with self.assertRaisesRegex(ValueError, reason):
            local.report(self.registration, rows)

    def test_committed_files_reproduce(self):
        local.check()

    def test_arms_are_those_of_the_registered_comparison(self):
        plan = (local.ROOT / "docs/research/turbulence-timestep-630-registration.md").read_text(encoding="utf-8")
        for arm in self.registration["arms"]:
            self.assertIn(arm["id"], plan)
            self.assertEqual(self.registration["interval_s"] % arm["local_step_s"], 0)

    def test_every_case_class_has_rows(self):
        total = {}
        for case in local.current_report()["cases"].values():
            for name, count in case.items():
                total[name] = total.get(name, 0) + count
        for name in ("exits_with_rest", "exits_at_end", "starts_above", "corrected"):
            self.assertGreater(total[name], 0, name)

    def test_changed_rows_fail(self):
        key = ("stable", "C", 1, 1)
        self.rejected(("I", *key), "idt", lambda value: value + 1, "length of the last step")
        self.rejected(("I", *key), "w_over_sigw", lambda value: value * 1.001, "state of the layer")
        self.rejected(("L", *key, 2), "elapsed", lambda value: value + 60, "elapsed time")
        self.rejected(("L", *key, 2), "z", lambda value: 401.0, "follows the exit")
        self.rejected(("L", *key, 2), "z", lambda value: 399.999, "from the mixing height")

    def test_an_additional_row_fails(self):
        rows = copy.deepcopy(self.rows)
        rows[("I", "stable", "C", 9, 1)] = rows[("I", "stable", "C", 1, 1)]
        with self.assertRaisesRegex(ValueError, "outside of the registration"):
            local.report(self.registration, rows)


if __name__ == "__main__":
    unittest.main()
