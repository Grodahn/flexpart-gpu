#!/usr/bin/env python3
"""Offline controls for the #327 cutover record and its default routes."""

import copy
import json
import unittest

import check_reference_cutover_327 as cutover


class CutoverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = json.loads((cutover.ROOT / cutover.RECORD).read_bytes())

    def setUp(self):
        self.changed = copy.deepcopy(self.record)

    def rejects(self, message, check, *arguments):
        with self.assertRaisesRegex(ValueError, message):
            check(cutover.ROOT, *arguments)

    def test_record_and_defaults_pass(self):
        cutover.check()

    def test_another_default_is_rejected(self):
        self.changed["default_reference"]["environment"] = "jammy-eccodes-2.24.2"
        self.rejects("not the qualified", cutover.check_receipts, self.changed)

    def test_changed_receipt_is_rejected(self):
        self.changed["unchanged_receipts"]["reference/flexpart-11.2.json"] = "0" * 64
        self.rejects("receipt changed", cutover.check_receipts, self.changed)

    def test_hidden_open_family_is_rejected(self):
        self.changed["open_families"].pop()
        self.rejects("open obligation", cutover.check_receipts, self.changed)

    def test_ledger_rows_need_exactly_one_disposition(self):
        self.changed["ledger"].pop()
        self.rejects("exactly once", cutover.check_ledger, self.changed)
        self.changed["ledger"].append(self.changed["ledger"][0])
        self.rejects("exactly once", cutover.check_ledger, self.changed)

    def test_ledger_row_cannot_stay_with_327(self):
        row = next(row for row in self.changed["ledger"] if row["disposition"] == "REASSIGNED")
        row["owner_issue"] = 327
        self.rejects("without a new owner", cutover.check_ledger, self.changed)

    def test_unlisted_legacy_mention_is_rejected(self):
        found = cutover.scan(cutover.ROOT) | {"scripts/new_default.py"}
        self.rejects("unlisted", cutover.check_legacy_mentions, self.changed, found)

    def test_stale_or_double_listing_is_rejected(self):
        replay = self.changed["legacy_references"]["historical_replay"]["files"]
        replay.append("scripts/gone.py")
        self.rejects("stale", cutover.check_legacy_mentions, self.changed)
        replay[-1] = self.changed["legacy_references"]["selector"]["files"][0]
        self.rejects("two reasons", cutover.check_legacy_mentions, self.changed)

    def test_legacy_pattern(self):
        for text in ("reference/flexpart-11.1.json", "--checkout ../flexpart", "flex-extract:latest",
                     "docker/oracle-ci-images.json", "jammy-eccodes-2.24.2"):
            self.assertTrue(cutover.LEGACY.search(text), text)
        for text in ("reference/flexpart-11.2.json", "../flexpart-gpu", "../flexpart-11.2",
                     "docker/oracle-ci-images.resolute-eccodes-2.34.1.json"):
            self.assertFalse(cutover.LEGACY.search(text), text)

    def test_workflow_selection_must_be_recorded(self):
        self.changed["historical_ci_steps"].clear()
        self.rejects("legacy selection", cutover.check_workflows, self.changed)
        for line in ("run: scripts/run-corpus.sh all --reference historical", "ORACLE_REFERENCE: historical"):
            self.assertTrue(cutover.HISTORICAL_STEP.search(line), line)


if __name__ == "__main__":
    unittest.main()
