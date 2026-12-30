#!/usr/bin/env python3
"""Offline checks of the device rule for the derivation of u*, 1/L, mixing height and w* (#667)."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import calcpar_device as device  # noqa: E402


class CalcparDevice(unittest.TestCase):
    def test_committed_numbers_reproduce(self):
        self.assertEqual(device.DOCUMENT.read_text(encoding="utf-8"), device.document())

    def test_each_wrong_rule_of_the_original_study_is_rejected(self):
        cases = device.registered_cases(device.pbl.load(device.DOCUMENT)["epsilons"])
        self.assertEqual(len(cases), 10)
        self.assertEqual(device.accepted_controls(cases), [])

    def test_a_changed_word_leaves_the_rule(self):
        cases = device.registered_cases(device.pbl.load(device.DOCUMENT)["epsilons"])
        for name, case in cases.items():
            words = device.CONTROL_INPUTS[name][2]
            for index, bound in enumerate(case["bounds"]):
                changed = list(words)
                changed[index] += 2 * bound + 1e-6 * max(abs(changed[index]), 1)
                self.assertFalse(device.meets_rule(words, changed, case["bounds"]), (name, index))


if __name__ == "__main__":
    unittest.main()
