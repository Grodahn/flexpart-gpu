"""Deterministic controls for the #739 comparator, without a sampling campaign."""

import math
import unittest

from normal_distribution_739 import (
    FORCED_WORDS, LEVEL, ROUTES, SAMPLE_SIZE, atom_p, expected_pair, forced_pass,
    observes_unbounded_baseline, paired_sample_changes, passes_stable_log_experiment,
    trace_row, unbounded_pair,
)


class NormalDistributionControls(unittest.TestCase):
    def test_exact_atoms_distinguish_clipping_from_truncation(self):
        self.assertGreaterEqual(atom_p(88, SAMPLE_SIZE), LEVEL)
        self.assertLess(atom_p(0, SAMPLE_SIZE), LEVEL)
        self.assertLess(atom_p(200, SAMPLE_SIZE), LEVEL)

    def test_diagonal_distinguishes_component_clipping_from_radial_cap(self):
        target = expected_pair((0, 1 << 29))
        self.assertEqual(target, (3, 3))
        self.assertTrue(forced_pass((3, 3), target))
        self.assertFalse(forced_pass((3 / math.sqrt(2),) * 2, target))
        self.assertFalse(forced_pass((3 - 1e-6, 3), target))

    def test_zero_radius_guard_controls_the_unclipped_component(self):
        target = expected_pair((0, 1 << 26))
        self.assertEqual(target, expected_pair((1 << 8, 1 << 26)))
        old_radius = math.sqrt(252 * math.log(2))
        self.assertFalse(forced_pass((3, old_radius * math.sin(math.tau / 64)), target))
        self.assertFalse(forced_pass((old_radius, 0), expected_pair((0, 0))))

    def test_baseline_requires_matching_readbacks_and_all_registered_failures(self):
        atom_failures = [f"{lane}/{sign}_atom" for lane in range(6) for sign in ("minus", "plus")]
        routes = {
            name: {
                "range_pass": False,
                "failed_tests": atom_failures.copy(),
                "lanes": [{"min": -4, "max": 4, "minus_atom": 0, "plus_atom": 0}] * 6,
                "forced": [
                    {"words": words, "actual": unbounded_pair(words), "passed": index >= 7}
                    for index, words in enumerate(FORCED_WORDS)
                ],
            }
            for name in ROUTES
        }
        report = {"passed": False, "routes_equal_bits": True, "routes": routes}
        self.assertTrue(observes_unbounded_baseline(report))
        self.assertTrue(passes_stable_log_experiment(report))
        routes["fused"]["forced"][7]["passed"] = False
        self.assertFalse(passes_stable_log_experiment(report))
        report["routes_equal_bits"] = False
        self.assertFalse(observes_unbounded_baseline(report))
        report["routes_equal_bits"] = True
        routes["separated"]["failed_tests"].pop()
        self.assertFalse(observes_unbounded_baseline(report))

    def test_trace_distinguishes_log_error_from_radius_arithmetic(self):
        uniform = 1 - 2**-24
        inaccurate_log = -2**-23
        radius = math.sqrt(-2 * inaccurate_log)
        row = trace_row((2**32 - 1, 0), (uniform, uniform, inaccurate_log, radius), (radius, 0))
        self.assertEqual(row["bits"][0:2], ["3f7fffff", "3f7fffff"])
        self.assertEqual(row["reference_clamped_uniform"], uniform)
        self.assertGreater(row["log_absolute_error"], 0)
        self.assertEqual(row["radius_error_given_observed_log"], 0)
        self.assertEqual(row["magnitude_difference_from_trace_radius"], 0)

    def test_paired_differences_keep_the_lane_order(self):
        baseline = [(0, 0, 0, 0, 0, 0), (1, 0, 0, 0, 0, 0)]
        variant = [(1, 0, 0, 0, 0, 2), (3, 0, 0, 0, 0, 0)]
        result = paired_sample_changes(variant, baseline)
        self.assertEqual(result["changed_by_lane"], [2, 0, 0, 0, 0, 1])
        self.assertEqual(result["max_absolute_change_by_lane"], [2, 0, 0, 0, 0, 2])


if __name__ == "__main__":
    unittest.main()
