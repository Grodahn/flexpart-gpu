#!/usr/bin/env python3
"""Offline checks of the comparison of two weather sources (#579)."""
import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare_weather_sources import EQUAL, SAME, compare  # noqa: E402


def reports():
    bundle = {key: key for key in SAME}
    bundle |= {'heights_m_agl': [10.0], 'mass_ledgers': {'r': {'terminal': {'airborne_kg': 1.0}}},
               'last_checkpoint': {'sha256': 'a'}, 'checkpoint_files': [{'sha256': 'a'}],
               'analyses': [{'analysis': '1'}, {'analysis': '2'}]}
    native = copy.deepcopy(bundle)
    row = {'epoch_s': 0, 'snapshot_sha256': 's', 'native_motion_sha256': 'm', 'snapshot_value_bytes': 4}
    native['native_weather'] = {'loaded_and_prepared': 2, 'records': [row, row], 'provenance': {'0': {}, '1': {}}}
    return bundle, native


class CompareTest(unittest.TestCase):
    def test_equal_runs_pass(self):
        record = compare(*reports())
        self.assertEqual((record['state'], record['prepared_brackets']), ('PASS', 1))

    def test_every_difference_fails(self):
        for key in SAME + EQUAL + ('analyses',):
            bundle, native = reports()
            native[key] = [{'analysis': 'other'}] if key == 'analyses' else 'other'
            with self.subTest(key), self.assertRaises(SystemExit):
                compare(bundle, native)

    def test_wrong_reader_or_missing_lineage_fails(self):
        bundle, native = reports()
        for pair in ((bundle, bundle), (native, native)):
            with self.assertRaises(SystemExit):
                compare(*pair)
        native['native_weather']['provenance'].popitem()
        with self.assertRaises(SystemExit):
            compare(bundle, native)


if __name__ == '__main__':
    unittest.main()
