"""Controls of the #739 judge with synthetic readbacks, without a device."""

import math
from pathlib import Path
import random
import struct
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from normal_distribution_739 import (  # noqa: E402
    ATOMS, FORCED_WORDS, LEVEL, SAMPLE_SIZE, atom_p, control_rejected, expected_pair, forced_pass, judge,
)


def synthetic(transform, seed=739):
    """A readback of independent words under a transform of one word pair."""
    words = random.Random(seed)
    pairs = [transform((words.getrandbits(32), words.getrandbits(32))) for _ in range(3 * SAMPLE_SIZE)]
    pairs += [transform(pair) for pair in FORCED_WORDS]
    return struct.pack(f"<{2 * len(pairs)}f", *(value for pair in pairs for value in pair))


def polar(words, smallest=2**-24):
    radius = math.sqrt(-2 * math.log(max((words[0] >> 8) / 2**24, smallest)))
    return radius, math.tau * (words[1] >> 8) / 2**24


def limit(values):
    return tuple(max(-3, min(3, value)) for value in values)


class NormalDistributionControls(unittest.TestCase):
    def test_registered_transform_passes_and_each_wrong_one_is_rejected(self):
        self.assertTrue(judge(synthetic(expected_pair))["passed"])

        def unlimited(words):
            radius, angle = polar(words)
            return radius * math.cos(angle), radius * math.sin(angle)

        def former_zero(words):
            radius, angle = polar(words, 2**-126)
            return limit((radius * math.cos(angle), radius * math.sin(angle)))

        def radius_limit(words):
            radius, angle = polar(words)
            return min(radius, 3) * math.cos(angle), min(radius, 3) * math.sin(angle)

        for name, transform in (("unlimited", unlimited), ("former_zero", former_zero),
                                ("radius_limit", radius_limit)):
            with self.subTest(name):
                row = judge(synthetic(transform))
                self.assertFalse(row["passed"])
                self.assertTrue(control_rejected(name, row))
                accepted = judge(synthetic(expected_pair))
                self.assertFalse(control_rejected(name, accepted))

    def test_truncated_law_fails_the_endpoint_tests(self):
        def truncated(words):
            return tuple(value * (1 - 1e-6) if abs(value) == 3 else value for value in expected_pair(words))

        row = judge(synthetic(truncated))
        self.assertTrue(row["range_pass"])
        self.assertLessEqual(ATOMS, set(row["failed_tests"]))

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

    def test_incomplete_or_nonfinite_readback_is_no_verdict(self):
        data = synthetic(expected_pair)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            judge(data[:-8])
        with self.assertRaisesRegex(ValueError, "non-finite"):
            judge(struct.pack("<f", math.nan) + data[4:])


if __name__ == "__main__":
    unittest.main()
