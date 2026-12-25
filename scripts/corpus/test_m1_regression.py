#!/usr/bin/env python3
"""Controls of the M1 regression comparison: it must see every changed bit and refuse other reports."""
import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m1_registered_score as scoring  # noqa: E402
import m1_regression as regression  # noqa: E402
from m1_execution_permit import Blocked  # noqa: E402


def report(schema, **extra):
    step = {"device_status": [0, 2], "operators": ["transport", "audit"], "lanes": [{"final_grid_xyz": [26.5, 18.5, 0.0], "active": True}]}
    cases = {name: {"state": "COMPLETE", "steps": [copy.deepcopy(step)]} for name in "ABCDE"}
    return {"schema": schema, "state": "COMPLETE", "permit_sha256": None, "adapter": {}, "input": {}, "target": {}, "units": {},
            "observed_identity": {}, "shader_sha256": {"a": "1"}, "cases": cases, **extra}


class Regression(unittest.TestCase):
    def setUp(self):
        self.accepted = report(scoring.OBSERVATION_SCHEMA)
        self.observed = report(regression.SCHEMA, claim="NO_REGISTERED_RESULT")

    def test_equal_reports_are_bit_identical(self):
        result = regression.compare(self.accepted, self.observed)
        self.assertTrue(result["bit_identical"])
        self.assertEqual({row["compared_values"] for row in result["cases"].values()}, {9})

    def test_every_changed_value_is_named(self):
        def position(value):
            return lambda r: r["cases"]["C"]["steps"][0]["lanes"][0]["final_grid_xyz"].__setitem__(2, value)
        for change in (position(-0.0), position(5e-324), position(0), position(None),
                       lambda r: r["cases"]["C"]["steps"][0]["device_status"].append(2),
                       lambda r: r["cases"]["C"]["steps"][0]["lanes"][0].pop("active"),
                       lambda r: r["cases"]["C"].update(extra=1)):
            observed = copy.deepcopy(self.observed)
            change(observed)
            result = regression.compare(self.accepted, observed)
            self.assertFalse(result["bit_identical"])
            self.assertEqual([n for n, row in result["cases"].items() if row["differing_values"]], ["C"])

    def test_only_the_retired_operator_may_be_absent(self):
        for case in self.accepted["cases"].values():
            case["steps"][0]["operators"].append(regression.RETIRED_OPERATOR)
        self.assertTrue(regression.compare(self.accepted, self.observed)["bit_identical"])
        for operators in (["transport"], ["audit", "transport"], ["transport", "audit", regression.RETIRED_OPERATOR]):
            observed = copy.deepcopy(self.observed)
            observed["cases"]["C"]["steps"][0]["operators"] = operators
            self.assertFalse(regression.compare(self.accepted, observed)["bit_identical"])

    def test_other_and_incomplete_reports_are_rejected(self):
        self.assertNotEqual(regression.SCHEMA, scoring.OBSERVATION_SCHEMA)
        for change in ({"schema": scoring.OBSERVATION_SCHEMA}, {"state": "BLOCKED"}, {"claim": "PASS"}, {"permit_sha256": "0"}):
            with self.assertRaises(Blocked):
                regression.compare(self.accepted, {**self.observed, **change})
        observed = copy.deepcopy(self.observed)
        observed["cases"]["E"]["state"] = "BLOCKED"
        with self.assertRaises(Blocked):
            regression.compare(self.accepted, observed)
        del observed["cases"]["E"]
        self.assertFalse(regression.compare(self.accepted, observed)["bit_identical"])


if __name__ == "__main__":
    unittest.main()
