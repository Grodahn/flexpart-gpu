import tempfile
from pathlib import Path
import unittest

import numpy as np

from wind_sampling_order import CASES, HEADER, QUERY, Capture, address_proxies, compare, orders


def make_capture(path, change_wind=False):
    """32 valid and 32 inactive slots, with the live slots alternating between two cells."""
    capacity, nx, ny = 64, 18, 3
    q = np.zeros(capacity, dtype=QUERY)
    q["active"][::2] = 1
    q["x"][2::4] = 16
    q["height"][::4] = 50
    q["height"][2::4] = 350
    h = np.array([0, 100, 200, 300, 400], dtype="<f4")
    wind = np.zeros((3, capacity), dtype="<u4")
    if change_wind:
        wind[2, 4] = 0x80000000
    status = np.zeros((3, capacity + 1), dtype="<u4")
    status[:, 1::2] = 2
    path.write_bytes(HEADER.pack(capacity, capacity, nx, ny, len(h))
                     + q.tobytes() + h.tobytes() + wind.tobytes() + status.tobytes())


class WindSamplingOrderTests(unittest.TestCase):
    def test_orders_preserve_footprint_and_separate_inactive_lanes(self):
        with tempfile.TemporaryDirectory() as root:
            file = Path(root) / "query.bin"
            make_capture(file)
            capture = Capture(file)
            args = capture.stencil()
            active, cell, level, branch = args
            data = {}
            for name, permutation in orders(capture, active, cell, level).items():
                np.testing.assert_array_equal(np.sort(permutation), capture.indices())
                data[name] = address_proxies(capture, permutation, active, level, branch)
            self.assertEqual(len({value["wind_unique_32b_sectors_proxy"] for value in data.values()}), 1)
            self.assertEqual(data["identity"]["mixed_active_groups"], 2)
            self.assertEqual(data["packed"]["mixed_active_groups"], 0)
            self.assertLess(data["spatial"]["wind_sector_requests_before_cache_proxy"],
                            data["identity"]["wind_sector_requests_before_cache_proxy"])

    def test_comparison_rejects_signed_zero_and_truncation(self):
        with tempfile.TemporaryDirectory() as root:
            before, after = Path(root) / "before", Path(root) / "after"
            before.mkdir()
            after.mkdir()
            for case in CASES:
                make_capture(before / case)
                make_capture(after / case)
            compare(before, after)
            make_capture(after / CASES[-1], change_wind=True)
            with self.assertRaisesRegex(ValueError, "wind_bits has 1 changed words"):
                compare(before, after)
            path = after / CASES[0]
            path.write_bytes(path.read_bytes()[:-4])
            with self.assertRaisesRegex(ValueError, "capture length"):
                compare(before, after)


if __name__ == "__main__":
    unittest.main()
