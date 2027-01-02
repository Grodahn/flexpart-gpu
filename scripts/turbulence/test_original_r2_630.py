"""Focused checks for the original R2 ledger and native restart decoder."""
from collections import Counter
import math
from pathlib import Path
import struct
import tempfile
import unittest

from observe_original_r2_630 import decode_restart
from summarize_original_r2_630 import count_distribution, spread


def record(payload):
    marker = struct.pack("<i", len(payload))
    return marker + payload + marker


class OriginalR2Test(unittest.TestCase):
    def test_original_r2_weighted_histogram_uses_nearest_rank(self):
        actual = count_distribution(Counter({0.25: 2, 1.5: 6, 12.0: 2}))
        self.assertEqual((actual["count"], actual["p5"], actual["p50"], actual["p95"]),
                         (10, 0.25, 1.5, 12.0))
        self.assertAlmostEqual(actual["mean"], 3.35)

    def test_original_r2_spread_uses_the_sample_standard_deviation(self):
        result = spread([{"z": 2.0}, {"z": 4.0}])["z"]
        self.assertEqual((result["mean"], result["min"], result["max"]), (3.0, 2.0, 4.0))
        self.assertAlmostEqual(result["sample_sd"], math.sqrt(2.0))

    def test_original_r2_restart_reads_native_position_and_mass_words(self):
        positions = (0.888888888888, 17.22222, 50.125)
        record_values = struct.pack("<3d6i8f", *positions, 1, 1, 6, 0, 0, 1, *([0.0] * 6), 0.125, 0.125)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "restart"
            path.write_bytes(b"".join(record(struct.pack("<i", value)) for value in (300, 1, 1, 0, 0, 0, 1))
                             + record(record_values))
            self.assertEqual(decode_restart(path, 1), (300, {1: (*positions, 0.125)}))
            with self.assertRaisesRegex(ValueError, "missing particles"):
                decode_restart(path, 2)


if __name__ == "__main__":
    unittest.main()
