"""Deterministic controls for the #739 comparator, without a sampling campaign."""

import math
import unittest

from normal_distribution_739 import LEVEL, SAMPLE_SIZE, atom_p, expected_pair, forced_pass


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


if __name__ == "__main__":
    unittest.main()
