"""Negative controls for the #361 qualification record."""
import copy
import unittest

import check_environment_qualification as qualification

ROOT = qualification.ROOT


class EnvironmentQualificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.committed = qualification.read(ROOT / qualification.RECORD)

    def setUp(self):
        self.record = copy.deepcopy(self.committed)

    def rejects(self, message):
        with self.assertRaisesRegex(ValueError, message):
            qualification.check_record(ROOT, self.record)
        self.record = copy.deepcopy(self.committed)

    def test_committed_record_is_consistent(self):
        qualification.check_record(ROOT, self.record)

    def test_changed_or_missing_receipt_is_rejected(self):
        self.record["receipts"]["impact_matrix"]["sha256"] = "0" * 64
        self.rejects("receipt impact_matrix")
        self.record["receipts"]["seed_runs_413"]["path"] = "missing.json"
        self.rejects("receipt seed_runs_413")
        del self.record["receipts"]["seed_runs_413"]
        self.rejects("missing or unknown")

    def test_foreign_identity_is_rejected(self):
        self.record["environment"]["id"] = "jammy-eccodes-2.24.2"
        self.rejects("different environments")
        self.record["environment"]["images"]["fortran"]["config_id"] = "sha256:" + "0" * 64
        self.rejects("wrong image")
        self.record["environment"]["seed_instrument_executable_sha256"] = "0" * 64
        self.rejects("wrong executable")

    def test_open_family_or_verdict_cannot_be_hidden(self):
        self.record["successor_coverage"]["not_admitted"].pop()
        self.rejects("open families differ")
        self.record["regression_handoff"]["verdicts"]["FAIL"] = 0
        self.rejects("verdicts differ")
        self.record["regression_handoff"]["scientific_status"] = "PASS"
        self.rejects("verdicts differ")
        self.record["regression_handoff"]["owner_updates"][0]["recorded_owner"] = 32
        self.rejects("unfounded owner update")
        self.record["regression_handoff"]["owner_updates"] = []
        self.rejects("no open owner")

    def test_input_classes_cannot_be_widened(self):
        rejected = self.record["input_classes"]["rejected"]
        self.record["input_classes"]["accepted"].append(
            {"id": rejected[0]["id"], "producer_eccodes": "2.24.2", "reader_eccodes": "2.34.1"})
        self.rejects("accepted classes differ")
        for index in range(len(rejected)):
            self.record["input_classes"]["rejected"].pop(index)
            self.rejects("rejected class is missing")

    def test_ci_and_selector_evidence_is_required(self):
        self.record["ci"]["execution"]["conclusion"] = "failure"
        self.rejects("did not reproduce")
        self.record["ci"]["execution"]["run_id"] = 1
        self.rejects("wrong CI run identity")
        self.record["ci"]["negative_controls"][0]["conclusion"] = "success"
        self.rejects("negative control")
        self.record["selector_controls"]["wrong_definitions"] = []
        self.rejects("control class is missing")
        self.record["selector_controls"]["wrong_definitions"] = [["scripts/test_oracle_environment.py", "test_absent"]]
        self.rejects("does not exist")

    def test_claims_beyond_the_qualification_are_rejected(self):
        for claim in self.committed["scientific_statement"]:
            self.record["scientific_statement"][claim] = True
            self.rejects("exceeds its claim")
            del self.record["scientific_statement"][claim]
            self.rejects("exceeds its claim")


if __name__ == "__main__":
    unittest.main()
