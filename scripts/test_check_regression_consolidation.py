"""Negative controls for the #326 closing consolidation."""
import copy
import unittest

import check_regression_consolidation as consolidation
import check_regression_ledger as ledger


class RegressionConsolidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.committed = ledger.read(ledger.ROOT / consolidation.RECORD)
        cls.rows = consolidation.recorded_rows(ledger.ROOT, cls.committed["packages"])
        cls.runs = ledger.read(ledger.ROOT / cls.committed["run_summary"]["path"])["runs"]

    def setUp(self):
        self.record = copy.deepcopy(self.committed)

    def rechecks(self, runs=None):
        keyed = consolidation.unique(self.record["rechecks"], "recheck")
        consolidation.check_rechecks(keyed, self.rows, runs or self.runs,
                                     {fix["issue"] for fix in self.record["fixes"]})
        return {key for key, row in keyed.items() if row["recorded_verdict"] != row["current_verdict"]}

    def remaining(self):
        consolidation.check_remaining(self.record, self.rows, self.rechecks())

    def first(self, section, **match):
        return next(entry for entry in self.record[section]
                    if all(entry[name] == value for name, value in match.items()))

    def test_committed_consolidation_covers_the_campaign_and_stays_nonpassing(self):
        summary = consolidation.check()
        self.assertEqual((summary["coverage"], summary["scientific_status"]), ("PASS", "NONPASSING"))
        self.assertEqual(len(self.committed["packages"]), 10)
        self.assertEqual(len(summary["families"]), 3)
        self.assertEqual(sum(summary["families"].values()), 113)

    def test_historical_failures_stay_recorded(self):
        repaired = [row for row in self.record["rechecks"] if row["recorded_verdict"] == "FAIL"]
        self.assertEqual(len(repaired), 6)
        for row in repaired:
            self.assertEqual(self.rows[consolidation.row_key(row)]["verdict"], "FAIL")
        repaired[0]["recorded_verdict"] = "PASS"
        with self.assertRaisesRegex(ValueError, "recorded verdict altered"):
            self.rechecks()

    def test_pass_needs_a_passing_run_and_the_owning_fix(self):
        entry = self.first("rechecks", recorded_verdict="FAIL")
        runs = copy.deepcopy(self.runs)
        runs[entry["run_ids"][0]]["exit_code"] = 1
        with self.assertRaisesRegex(ValueError, "failed run"):
            self.rechecks(runs)
        entry["fixed_by"] = [403]
        with self.assertRaisesRegex(ValueError, "no merged fix"):
            self.rechecks()

    def test_blocked_row_cannot_be_promoted(self):
        self.first("rechecks", recorded_verdict="BLOCKED",
                   check="etex-case-contract")["current_verdict"] = "PASS"
        with self.assertRaisesRegex(ValueError, "unsupported verdict change"):
            self.rechecks()

    def test_every_remaining_row_is_classified_once(self):
        removed = self.record["triage"].pop()
        with self.assertRaisesRegex(ValueError, "classified exactly once"):
            self.remaining()
        self.record["triage"] += [removed, removed]
        with self.assertRaisesRegex(ValueError, "duplicate triage row"):
            self.remaining()

    def test_unknown_class_and_missing_basis_are_rejected(self):
        entry = self.record["triage"][0]
        entry["class"] = "ACCEPTED"
        with self.assertRaisesRegex(ValueError, "invalid class"):
            self.remaining()
        entry.update({"class": "UNQUALIFIED_SCOPE", "basis": ""})
        with self.assertRaisesRegex(ValueError, "missing basis"):
            self.remaining()

    def test_remaining_row_needs_an_open_owner(self):
        self.record["owners"]["409"]["state"] = "CLOSED"
        with self.assertRaisesRegex(ValueError, "no open owner"):
            self.remaining()
        self.record["owners"]["409"]["state"] = "OPEN"
        self.first("triage", owner_issue=409)["owner_issue"] = 321
        with self.assertRaisesRegex(ValueError, "no open owner"):
            self.remaining()

    def test_out_of_scope_row_needs_its_covering_row(self):
        self.first("out_of_scope", disposition="COVERED_BY")["covered_by"][0]["check"] = "missing"
        with self.assertRaisesRegex(ValueError, "unknown covering row"):
            self.remaining()

    def test_changed_or_missing_package_is_rejected(self):
        packages = self.record["packages"]
        packages[0]["result_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "changed after consolidation"):
            consolidation.recorded_rows(ledger.ROOT, packages)
        with self.assertRaisesRegex(ValueError, "does not name every package"):
            consolidation.recorded_rows(ledger.ROOT, packages[1:])

    def test_uncovered_consumer_is_rejected(self):
        rows = dict(self.rows)
        dropped = next(key for key, row in rows.items() if row["verdict"] == "BLOCKED")
        rows = {key: row for key, row in rows.items() if key[1:3] != dropped[1:3]}
        with self.assertRaisesRegex(ValueError, "differs from the inventory"):
            consolidation.derive(ledger.ROOT, self.record, rows)


if __name__ == "__main__":
    unittest.main()
