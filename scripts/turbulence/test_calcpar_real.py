#!/usr/bin/env python3
"""Offline checks of the rule and the original values of calcpar on real columns (#667)."""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import calcpar_device as device  # noqa: E402
import calcpar_real as real  # noqa: E402
import convective_pbl as pbl  # noqa: E402


class CalcparReal(unittest.TestCase):
    def test_every_original_meets_the_committed_rule(self):
        self.assertIn("275 originals meet the rule", real.check())

    def test_a_changed_word_leaves_the_rule(self):
        cases = pbl.load(real.FIXTURE / "cases.json")["cases"]
        words = real.original_words(real.FIXTURE / "output.txt")
        for (name, rows), row in zip(cases.items(), words, strict=True):
            for index in range(4):
                changed = list(row)
                changed[index] += 1.0e4
                self.assertEqual(real.matching(changed, rows), [], (name, index))

    def test_the_paths_of_a_decided_case_are_its_one_result(self):
        device.registered_cases(pbl.load(device.DOCUMENT)["epsilons"])
        block, levels, words = device.CONTROL_INPUTS["unstable"]
        results = device.paths((*block[0], *block[1:]), levels)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0][0], {"level": 8, "sublevel": 1, "iterations": 3})
        self.assertTrue(all(abs(value - word) <= error for (value, error), word in zip(results[0][1], words, strict=True)))

    def test_an_undecided_comparison_gives_each_result(self):
        device.registered_cases(pbl.load(device.DOCUMENT)["epsilons"])
        block, levels, _ = device.CONTROL_INPUTS["neutral"]
        epsilons = device.Bounded.rule
        try:
            device.Bounded.rule = {name: 100 * value for name, value in epsilons.items()}
            results = device.paths((*block[0], *block[1:]), levels)
        finally:
            device.Bounded.rule = epsilons
        self.assertEqual({(r[0]["level"], r[0]["sublevel"]) for r in results}, {(6, 9), (6, 10), (6, 11)})


if __name__ == "__main__":
    unittest.main()
