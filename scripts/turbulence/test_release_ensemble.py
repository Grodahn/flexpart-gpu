#!/usr/bin/env python3
"""Offline checks of the original initial turbulent state and of its metrics (#650)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ensemble as release  # noqa: E402


class ReleaseEnsemble(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = release.load(release.FIXTURE / "registration.json")
        cls.original = release.read_original(release.FIXTURE / "output.txt")

    def verdict(self, change=None):
        records, first_step = copy.deepcopy(list(self.original["E"].values())), list(self.original["F"])
        if change:
            change(records, first_step)
        return release.judge(self.registration, records, first_step)

    def test_committed_files_reproduce(self):
        result = release.check()
        self.assertTrue(result["ensemble"]["passes"])
        self.assertEqual(result["profile"]["rows_that_differ_from_the_crosswalk"], [])

    def test_a_changed_report_is_stale(self):
        report = release.load(release.FIXTURE / "report.json")
        self.assertTrue(release.agree(report, copy.deepcopy(report)))
        for path, value in (("releases", 983041), ("passes", False), ("index_uniformity_p", 0.2245)):
            changed = copy.deepcopy(report)
            changed["ensemble"][path] = value
            self.assertFalse(release.agree(report, changed))

    def test_every_wrong_profile_rule_is_rejected(self):
        for rule in self.registration["negative_controls"]["profile"]:
            with self.subTest(rule):
                rows = [row for row in self.original["P"] if not release.follows(self.registration, row, rule)]
                self.assertTrue(rows)

    def test_changed_records_fail_the_named_test(self):
        def shift(records, _):
            records[4]["first"][1] += 0.03 * records[4]["n"]

        def scale(records, _):
            records[2]["second"][2] *= 1.05

        def move(records, _):
            records[0]["bins"][0][5] -= 300
            records[0]["bins"][0][6] += 300

        def reuse(_, first_step):
            first_step[0] = 983040.0
        for change, name in ((shift, "5/mean/v"), (scale, "3/variance/w"), (move, "1/shape/u"),
                             (reuse, "pooled/first_step/u-u")):
            with self.subTest(name):
                self.assertIn(name, self.verdict(change)["failed"])

    def test_a_number_above_the_limit_fails(self):
        def exceed(records, _):
            records[7]["largest"][0] = 3.01
        self.assertEqual(self.verdict(exceed)["cells_outside_range"], [8])

    def test_a_missing_cell_or_class_fails(self):
        with self.assertRaisesRegex(ValueError, "tests instead of"):
            self.verdict(lambda records, _: records.pop())
        with self.assertRaisesRegex(ValueError, "incomplete classes"):
            self.verdict(lambda records, _: records[0]["bins"][0].pop())

    def test_the_p_values_match_known_quantiles(self):
        self.assertAlmostEqual(release.normal_p(1.959964), 0.05, places=6)
        self.assertAlmostEqual(release.chi_square_p(3.841459, 1), 0.05, places=6)
        self.assertAlmostEqual(release.chi_square_p(47.399884, 33), 0.05, places=6)

    def test_free_addresses_do_not_touch_existing_domains(self):
        for population in (1, 983040, 2**31):
            with self.subTest(population):
                self.assertEqual(release.overlaps(release.address_ranges(population)), [])
        used = release.address_ranges(7) | {"second block of a release": (2**64 + 1, 2**64 + 2)}
        self.assertTrue(release.overlaps(used))

    def test_the_stored_device_results_follow_the_registrations(self):
        """The evaluator itself needs numpy and the raw files."""
        device = release.FIXTURE / "device-registration.json"
        addendum = release.load(release.FIXTURE / "device-registration-addendum-1.json")
        self.assertEqual(addendum["amends"]["sha256"], release.sha256(device))
        for adapter, retained in addendum["release_columns"]["retained_raw_sha256"].items():
            with self.subTest(adapter):
                first = release.load(release.FIXTURE / "device-results" / f"{adapter}.json")
                result = release.load(release.FIXTURE / "device-results/addendum-1" / f"{adapter}.json")
                self.assertEqual(first["raw_sha256"], retained)
                self.assertEqual(result["release_columns"]["retained_raw_sha256"], retained)
                self.assertEqual(result["device_registration_sha256"], release.sha256(device))
                self.assertEqual(result["addendum_sha256"],
                                 release.sha256(release.FIXTURE / "device-registration-addendum-1.json"))
                self.assertTrue(result["passed"])
                self.assertEqual(result["statistics"]["tests"], 285)
                self.assertEqual(result["cells"], first["cells"])
                for group in ("release", "transport"):
                    self.assertEqual(result["capture"][group]["key"], addendum["unchanged"]["run_key"])
                    address = result["addresses"][group]
                    self.assertEqual(address["agreeing_rows"], 983040)
                    self.assertLessEqual(address["largest_gap"], addendum["address_check"]["bound"])
                    self.assertEqual(set(address["rows_at_wrong_addresses"].values()), {0})


if __name__ == "__main__":
    unittest.main()
