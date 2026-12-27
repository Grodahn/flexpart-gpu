#!/usr/bin/env python3
"""Offline checks of the original unstable and convective PBL fixtures (#63)."""

import contextlib
import io
import math
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import convective_pbl as pbl  # noqa: E402


class ConvectivePbl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = pbl.load(pbl.FIXTURE / "registration.json")
        cls.output = pbl.read_output(pbl.FIXTURE / "output.txt")

    def test_committed_files_reproduce(self):
        with contextlib.redirect_stdout(io.StringIO()):
            pbl.check(self.registration)

    def test_states_lie_on_the_registered_side_of_each_bound(self):
        ratio = {}
        for name in self.registration["regimes"]["states"]:
            _, _, length, h = pbl.regime(self.registration, name)
            ratio[name] = float(h / length)
        self.assertEqual((ratio["stable-at-1"], ratio["unstable-at-1"], ratio["gaussian-at-5"], ratio["skewed-at-15"]),
                         (1.0, -1.0, -5.0, -15.0))
        self.assertTrue(0.999999 < ratio["neutral-below-1"] < 1 and -1 < ratio["neutral-above-minus-1"] < -0.999999)
        self.assertTrue(-5.000001 < ratio["skewed-above-5"] < -5)

    def test_changed_original_word_is_rejected(self):
        for section, field in (("P", 4), ("C", 7), ("T", 5)):
            changed = {**self.output, section: [list(row) for row in self.output[section]]}
            word = int(changed[section][0][field], 16)
            changed[section][0][field] = f"{word + 0x2000:08X}"       # about 1e-3 of the value
            with self.subTest(section):
                self.assertTrue(pbl.compare_section(self.registration, changed, section).failures)

    def test_changed_random_number_count_is_rejected(self):
        changed = {**self.output, "T": [list(row) for row in self.output["T"]]}
        changed["T"][0][7] = str(int(changed["T"][0][7]) + 1)
        self.assertTrue(pbl.compare_section(self.registration, changed, "T").failures)

    def test_a_lost_control_is_an_error(self):
        weaker = {**self.registration, "negative_controls": {"not_a_rule": "T"}}
        with self.assertRaisesRegex(ValueError, "is not rejected"):
            pbl.report(weaker)

    def test_zero_skewness_has_no_new_and_no_release_velocity(self):
        for section, cases, field in (("R", pbl.reinit_cases, 1), ("I", pbl.release_cases, 3)):
            for case, row in zip(cases(self.registration), self.output[section], strict=True):
                value = pbl.words([row[field]])[0]
                self.assertEqual(math.isnan(value), case[0] == "skewed-above-5", (section, row[0]))

    def test_binary64_diagnosis_leaves_binary32_on(self):
        pbl.drift_rounding(self.registration, self.output)
        self.assertTrue(pbl.ROUNDING)
        with mock.patch.object(pbl, "closure", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            pbl.drift_rounding(self.registration, self.output)
        self.assertTrue(pbl.ROUNDING)


if __name__ == "__main__":
    unittest.main()
