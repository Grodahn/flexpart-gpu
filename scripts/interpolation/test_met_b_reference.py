#!/usr/bin/env python3
"""Fail-closed checks of the explicit MET-B reference selection (#371)."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch

import met_b_reference as selection

ROOT = Path(__file__).resolve().parents[2]
FROZEN = {
    'MET-SHH-118-V2': ('fixtures/interpolation/shared-height-v1/report.json',
                       'fixtures/interpolation/shared-height-v2/report.json'),
    'MET-INTW-186-V2': ('fixtures/interpolation/interior-w-v1/report.json',
                        'fixtures/interpolation/interior-w-v2/report.json'),
    'MET-SFLUX-120-V2': ('fixtures/interpolation/surface-flux-temporal-v1/report.json',
                         'fixtures/interpolation/surface-flux-temporal-v2/report.json'),
}


def frozen(path):
    return json.loads((ROOT / path).read_text(encoding='utf-8'))


class SelectionTests(unittest.TestCase):
    def test_unset_selects_the_default_and_invalid_values_fail(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(selection.ENVIRONMENT, None)
            self.assertEqual(selection.selected(), '11.2')
        for value in ('', '11', '11.2 ', 'v11.2', '11.3'):
            with self.subTest(value=value), patch.dict(os.environ, {selection.ENVIRONMENT: value}):
                with self.assertRaises(ValueError):
                    selection.selected()

    def test_each_release_accepts_only_its_own_frozen_report(self):
        for family, (historical, target) in FROZEN.items():
            with self.subTest(family=family):
                selection.validate_report(frozen(historical), '11.1', family)
                selection.validate_report(frozen(target), '11.2', family)
                with self.assertRaises((ValueError, KeyError)):
                    selection.validate_report(frozen(historical), '11.2', family)
                with self.assertRaises(ValueError):
                    selection.validate_report(frozen(target), '11.1', family)

    def test_target_report_of_another_family_fails(self):
        with self.assertRaises(ValueError):
            selection.validate_report(frozen(FROZEN['MET-SHH-118-V2'][1]), '11.2', 'MET-INTW-186-V2')

    def test_target_and_historical_raw_inputs_are_identical(self):
        for historical, target in FROZEN.values():
            self.assertEqual((ROOT / historical).with_name('input.txt').read_bytes(),
                             (ROOT / target).with_name('input.txt').read_bytes())

    def test_executable_digest_follows_the_release_schema(self):
        historical, target = FROZEN['MET-SHH-118-V2']
        self.assertEqual(selection.executable_sha256(frozen(target), 'build/w-production-oracle', '11.2'),
                         frozen(target)['provenance']['executable_sha256'])
        self.assertEqual(selection.executable_sha256(frozen(historical), 'build/w-production-oracle', '11.1'),
                         frozen(historical)['provenance']['artifacts_sha256']['build/w-production-oracle'])


if __name__ == '__main__':
    unittest.main()
