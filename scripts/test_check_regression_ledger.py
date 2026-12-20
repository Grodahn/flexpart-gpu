"""Negative controls for campaign ledger coverage and identity admission."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

import check_regression_ledger as ledger


class RegressionLedgerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / "docs/regression-326"
        self.directory.mkdir(parents=True)
        evidence = self.root / "evidence.json"
        evidence.write_text("{}")
        self.artifact = {"path": "evidence.json", "sha256": ledger.digest(evidence)}
        self.family = {"id": "ANALYTICAL", "classification": "ANALYTICAL_UNCHANGED",
                       "reference": {"flexpart": "none"}, "artifacts": ["evidence.json"],
                       "consumers": [{"path": "test.rs", "role": "active"}]}
        self.write(self.root / "docs/reference-inventory-v1.json", {"families": [self.family]})
        self.obligation = {"family": "ANALYTICAL", "consumer": "test.rs", "check": "budget",
                           "level": "analytical", "policy": "exact budget"}
        self.plan = {"schema": ledger.PLAN_SCHEMA, "campaign": 326, "issue": 344,
                     "obligations": [self.obligation]}
        self.write(self.directory / "plan-344.json", self.plan)
        self.row = {**self.obligation, "candidate_revision": "a" * 40, "verdict": "PASS",
                    "original": {"version": "none", "revision": None, "receipt": None,
                                 "artifacts": [self.artifact]},
                    "metrics": {"residual": 0}, "evidence": [self.artifact],
                    "reproduce": "cargo test", "triage": None}
        self.result = {"schema": ledger.SCHEMA, "campaign": 326, "issue": 344,
                       "plan_sha256": ledger.digest(self.directory / "plan-344.json"), "candidate_revision": "a" * 40,
                       "rows": [self.row]}
        self.store_result()

    @staticmethod
    def write(path, data):
        path.write_text(json.dumps(data))

    def store_result(self):
        self.write(self.directory / "result-344.json", self.result)

    def test_complete_plan_and_campaign(self):
        self.assertEqual(ledger.check(self.root)["scientific_status"], "PASS")
        self.assertEqual(ledger.check(self.root, package=344)["coverage"], "PASS")

    def fails(self, message):
        self.store_result()
        with self.assertRaisesRegex(ValueError, message):
            ledger.check(self.root, package=344)

    def test_mixed_candidate_rejected(self):
        self.row['candidate_revision'] = 'b' * 40
        self.fails('mixes candidate')

    def test_missing_result_rejected(self):
        self.result["rows"] = []
        self.fails("missing results")

    def test_duplicate_result_rejected(self):
        self.result["rows"].append(copy.deepcopy(self.row))
        self.fails("duplicate result")

    def test_wrong_version_rejected(self):
        self.row["original"]["version"] = "11.1"
        self.fails("wrong original version")

    def test_stale_evidence_rejected(self):
        self.row["evidence"] = [{"path": "evidence.json", "sha256": "0"*64}]
        self.fails("changed evidence")

    def test_missing_plan_consumer_rejected(self):
        self.family["consumers"].append({"path": "other.rs", "role": "active"})
        self.write(self.root / "docs/reference-inventory-v1.json", {"families": [self.family]})
        self.fails("misses inventory consumers")

    def test_blocked_is_covered_but_not_green(self):
        self.row.update(verdict="BLOCKED", metrics={}, triage={"classification": "missing_capability",
                        "first_stage": "production", "reason": "unimplemented", "owner_issue": 37})
        self.store_result()
        self.assertEqual(ledger.check(self.root)["scientific_status"], "NONPASSING")
        with self.assertRaisesRegex(ValueError, "nonpassing scientific"):
            ledger.check(self.root, require_pass=True)

    def test_missing_owner_rejected(self):
        self.row.update(verdict="FAIL", triage={"classification": "technical_test",
                        "first_stage": "test", "reason": "error", "owner_issue": 0})
        self.fails("lacks attribution")

    def test_other_package_is_required_for_campaign(self):
        second = copy.deepcopy(self.family)
        second["id"] = "OTHER"
        self.write(self.root / "docs/reference-inventory-v1.json", {"families": [self.family, second]})
        self.assertEqual(ledger.check(self.root, package=344)["coverage"], "PASS")
        with self.assertRaisesRegex(ValueError, "campaign coverage incomplete"):
            ledger.check(self.root)


if __name__ == "__main__":
    unittest.main()

