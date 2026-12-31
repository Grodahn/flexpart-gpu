#!/usr/bin/env python3
"""Offline checks of the original substeps with limited normal numbers (#739)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import normal_limit as limit  # noqa: E402


class NormalLimit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.limited = limit.read_original(limit.FIXTURE / "output.txt")
        cls.former = limit.read_original(limit.substep.FIXTURE / "output.txt")

    def test_committed_files_reproduce(self):
        limit.check()

    def test_nine_lanes_have_a_limited_number(self):
        self.assertEqual(len(limit.limited_lanes()), 9)

    def test_change_without_a_limited_number_fails(self):
        changed = copy.deepcopy(self.limited)
        changed["T"]["short", "1", "1", "1"][0] += 1.0
        with self.assertRaisesRegex(ValueError, "without a limited number"):
            limit.changed_rows(changed, self.former)

    def test_former_output_is_not_accepted_as_limited(self):
        with self.assertRaisesRegex(ValueError, "no effect"):
            limit.changed_rows(self.former, self.former)


if __name__ == "__main__":
    unittest.main()
