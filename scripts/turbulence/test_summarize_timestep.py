#!/usr/bin/env python3
"""Positive and negative controls for the observed timestep ledger."""

import unittest

from summarize_timestep import Ledger, distribution, selector


class TimestepLedger(unittest.TestCase):
    def test_selects_initial_cap_and_local_time_scale(self):
        profile = [4500.0, 1000.0, 0.0, 1.0, 0.0001]
        self.assertEqual(selector(profile, True), (120, "initial_600_s", False))
        self.assertEqual(selector(profile, False), (200, "tlw", False))
        self.assertEqual(selector([30, 30, 5, 1, 0.001], False),
                         (1, "height_velocity", True))

    def completed_trace(self):
        ledger = Ledger()
        ledger.accept("I", "1 0 6 4500 30 0 1 0.001 9999 0.3 0 50".split())
        ledger.accept("S", "1 0 0 1 6".split())
        ledger.accept("T", "1 4 1.5 30 50 12".split())
        ledger.accept("R", "1 3 1".split())
        ledger.accept("N", "1 0 6 6 4500 30 0 1 0.001 9999 0.3 0 51 0 1 0 17".split())
        return ledger

    def test_clips_next_step_and_tallies_above_pbl_remainder(self):
        ledger = self.completed_trace()
        ledger.accept("A", "1 0 6 294".split())
        ledger.accept("S", "1 300 300 1 294".split())
        ledger.accept("T", "1 4 73.5 30 55 18".split())
        ledger.accept("N", "1 300 594 8 4500 40 0 1 0.001 9999 0.3 0 60 0 1 0 23".split())
        ledger.accept("S", "1 300 594 1 8".split())
        self.assertEqual(ledger.clocks, {(0, 1): 300, (300, 1): 600})
        self.assertEqual(ledger.used["remaining_time"], 1)
        self.assertEqual(ledger.substeps[0, 1], 4)
        self.assertEqual(ledger.above_seconds, 294)
        self.assertEqual(ledger.reflections["ground"], 1)

    def test_refuses_a_gap_or_wrong_gaussian_cursor(self):
        ledger = self.completed_trace()
        with self.assertRaisesRegex(ValueError, "overlapping or overlong"):
            ledger.accept("S", "1 0 7 1 6".split())
        ledger.accept("S", "1 0 6 1 6".split())
        ledger.accept("T", "1 4 1.5 30 51 17".split())
        with self.assertRaisesRegex(ValueError, "index changed"):
            ledger.accept("N", "1 0 12 6 4500 30 0 1 0.001 9999 0.3 0 52 0 1 0 21".split())

    def test_refuses_incomplete_particle_time_coverage(self):
        with self.assertRaisesRegex(ValueError, "Incomplete particle/time coverage"):
            self.completed_trace().report(1)

    def test_nearest_rank_for_small_samples(self):
        result = distribution([40, 10, 30, 20])
        self.assertEqual((result["p5"], result["p50"], result["p95"]), (10, 20, 40))


if __name__ == "__main__":
    unittest.main()
