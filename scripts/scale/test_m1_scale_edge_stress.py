#!/usr/bin/env python3
"""Controls of the seed series: a refusal, an inexact balance and changed particles must show."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m1_scale_edge_stress as stress  # noqa: E402


def finished(*states):
    return {"accepted": True, "balance_is_exact": True, "ledger_equals_population_every_step": True, "states": list(states)}


REFUSED = {"accepted": False, "states": None}


class EdgeStress(unittest.TestCase):
    def setUp(self):
        self.runs = {1: {"candidate": finished("a", "b"), "before": REFUSED}, 3: {"candidate": finished("c"), "before": finished("c")}}

    def verdict(self, change=lambda runs: None):
        runs = copy.deepcopy(self.runs)
        change(runs)
        summary = stress.summarize(runs)
        return summary["candidate_finishes_every_seed_with_an_exact_balance"], summary["compared_seeds_are_bit_identical"]

    def test_all_seeds_finish_and_the_common_ones_agree(self):
        self.assertEqual(self.verdict(), (True, True))
        self.assertEqual(stress.summarize(self.runs)["finished_seeds"], {"candidate": [1, 3], "before": [3]})
        self.assertEqual(stress.summarize(self.runs)["seeds_compared_with_the_earlier_program"], [3])

    def test_every_failure_shows(self):
        self.assertEqual(self.verdict(lambda r: r[1].update(candidate=REFUSED)), (False, True))
        for key in ("balance_is_exact", "ledger_equals_population_every_step"):
            self.assertEqual(self.verdict(lambda r: r[1]["candidate"].update({key: False})), (False, True))
        self.assertEqual(self.verdict(lambda r: r[3]["candidate"].update(states=["d"])), (True, False))

    def test_the_seeds_are_predeclared(self):
        self.assertEqual(list(stress.SEEDS), list(range(1, 11)))


if __name__ == "__main__":
    unittest.main()
