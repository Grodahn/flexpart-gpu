#!/usr/bin/env python3
"""The receipt of a dataset admission is valid for one dataset and one program only (#813)."""
from copy import deepcopy
import unittest

import dataset_admission as admission


def example():
    files = [(0, "a"), (10800, "b")]
    manifest = {"dataset_sha256": "d", "analyses": [{"valid_time_epoch_seconds": t, "sha256": s} for t, s in files]}
    receipt = {
        "schema": admission.SCHEMA, "state": "ADMITTED", "dataset": {"id": "x", "dataset_sha256": "d"},
        "program": {"executable_sha256": "e", "eccodes_api_version": 23401, "canonical_schema": {"id": "s", "version": 1}},
        "decoder_ids": ["v3"], "analysis_count": 2, "rejected_count": 0, "violation_count": 0, "rejected": [],
        "normalizations": {"negative_humidity_cells": 11},
        "analyses": [{"valid_time_epoch_seconds": t, "file_sha256": s, "snapshot_sha256": "i"} for t, s in files]}
    return receipt, manifest, admission.identity(receipt)


class Receipt(unittest.TestCase):
    def test_matching_receipt_is_accepted(self):
        receipt, manifest, expected = example()
        self.assertEqual(admission.check(receipt, manifest, expected), expected)

    def test_each_changed_identity_is_refused(self):
        for name in example()[2]:
            receipt, manifest, expected = example()
            expected[name] = "other"
            with self.subTest(name), self.assertRaisesRegex(ValueError, name):
                admission.check(receipt, manifest, expected)

    def test_incomplete_expectation_is_refused(self):
        receipt, manifest, expected = example()
        del expected["decoder_ids"]
        with self.assertRaises(ValueError):
            admission.check(receipt, manifest, expected)

    def test_other_or_incomplete_receipts_are_refused(self):
        def change(path, value):
            def apply(receipt):
                target = receipt
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
            return apply
        for case, apply in {
                "version": change(["schema"], "v0"), "state": change(["state"], "REJECTED"),
                "rejected": change(["rejected_count"], 1), "violations": change(["violation_count"], 1),
                "count": change(["analysis_count"], 3), "file": change(["analyses", 1, "file_sha256"], "c"),
                "time": change(["analyses", 1, "valid_time_epoch_seconds"], 1),
                "identity": change(["analyses", 1, "snapshot_sha256"], None),
                "missing": lambda receipt: receipt["analyses"].pop()}.items():
            receipt, manifest, expected = deepcopy(example())
            apply(receipt)
            with self.subTest(case), self.assertRaises(ValueError):
                admission.check(receipt, manifest, expected)

    def test_other_dataset_is_refused(self):
        receipt, manifest, expected = example()
        manifest["dataset_sha256"] = "other"
        with self.assertRaises(ValueError):
            admission.check(receipt, manifest, expected)


if __name__ == "__main__":
    unittest.main()
