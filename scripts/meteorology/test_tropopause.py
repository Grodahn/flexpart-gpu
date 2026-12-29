#!/usr/bin/env python3
"""Offline checks of the original tropopause heights (#651)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tropopause  # noqa: E402


class Tropopause(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = tropopause.load(tropopause.FIXTURE / "registration.json")
        cls.groups = [group for name in tropopause.INPUTS for group in tropopause.read_groups(tropopause.FIXTURE / name)]
        cls.output = tropopause.read_original(tropopause.FIXTURE / "output.txt")

    def rejected(self, change, reason, registration=None):
        output = copy.deepcopy(self.output)
        change(*output)
        with self.assertRaisesRegex(ValueError, reason):
            tropopause.audit(registration or self.registration, self.groups, output)

    def test_committed_files_reproduce(self):
        tropopause.check()

    def test_logarithm_has_the_pinned_table(self):
        self.assertEqual(len(tropopause.LOGF_TABLE), 16)
        self.assertEqual(tropopause.log(tropopause.Single(1.0)), 0.0)

    def test_another_level_height_or_missing_row_fails(self):
        key = ("europe", 2, 7)

        def level(heights, _):
            heights[key] = (heights[key][0], heights[key][1] + 1)

        def height(heights, _):
            heights[key] = (tropopause.step(heights[key][0], 1), heights[key][1])

        def missing(heights, _):
            del heights[key]
        self.rejected(level, "level")
        self.rejected(height, "height")
        self.rejected(missing, "missing or unexpected original rows")

    def test_a_number_for_a_missing_tropopause_fails(self):
        def zero(heights, _):
            heights["missing", 0, 0] = (tropopause.Single(0.0), 0)

        def reset(heights, _):
            heights["stale-after", 3, 0] = (tropopause.Single(self.registration["prefill_m"]), 0)
        self.rejected(zero, "must keep the old value")
        self.rejected(reset, "must keep the old value")

    def test_a_void_edge_or_a_lost_control_fails(self):
        traces = copy.deepcopy(self.output[1])
        traces["edge-lapse", 0, 0][5] = tropopause.step(traces["edge-lapse", 0, 0][5], 4)
        with self.assertRaisesRegex(ValueError, "edge-lapse is void"):
            tropopause.audit_edges(traces, self.groups)
        registration = copy.deepcopy(self.registration)
        registration["controls"]["ids"] = ["not-a-wrong-rule"]
        self.rejected(lambda *_: None, "accept the wrong rules", registration)


if __name__ == "__main__":
    unittest.main()
