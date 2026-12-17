"""Successor controls for the #38 mass-ledger source crosswalk (#322)."""

import copy
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_mass_ledger_reference as ledger  # noqa: E402


def load(version):
    return json.loads((ledger.FIXTURES / f"reference-{version}.json").read_text(encoding="utf-8"))


class MassLedgerSuccessorTests(unittest.TestCase):
    def setUp(self):
        self.v1, self.v2 = load("v1"), load("v2")

    def assert_rejected(self, change, message):
        successor = copy.deepcopy(self.v2)
        change(successor)
        with self.assertRaisesRegex(ValueError, message):
            ledger.check_successor(successor, self.v1)

    def test_committed_successor_keeps_the_v1_contract(self):
        ledger.check_successor(self.v2, self.v1)
        self.assertEqual(self.v2["revision"], ledger.expected_revision("v2"))
        self.assertEqual(self.v1["revision"], ledger.expected_revision("v1"))
        self.assertNotEqual(ledger.expected_revision("v1"), ledger.expected_revision("v2"))

    def test_successor_cannot_change_tolerances(self):
        self.assert_rejected(lambda d: d.update(absolute_tolerance_kg=d["absolute_tolerance_kg"] + 1),
                             "absolute_tolerance_kg")
        self.assert_rejected(lambda d: d.update(relative_tolerance=d["relative_tolerance"] * 2),
                             "relative_tolerance")

    def test_successor_must_name_the_immutable_v1(self):
        self.assert_rejected(lambda d: d.pop("supersedes"), "immutable v1")

    def test_successor_cannot_change_cited_statements(self):
        self.assert_rejected(lambda d: d["reference_anchors"][0].__setitem__(3, "changed"),
                             "cited files or statements")
        self.assert_rejected(lambda d: d["reference_anchors"].pop(), "cited files or statements")

    def test_successor_bound_to_the_legacy_revision_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unexpected FLEXPART revision"):
            ledger.check(self.v1, Path("."), ledger.expected_revision("v2"))


if __name__ == "__main__":
    unittest.main()
