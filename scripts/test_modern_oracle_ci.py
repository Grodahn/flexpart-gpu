#!/usr/bin/env python3
"""Offline controls of the modern-environment CI comparison (#414)."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest

import modern_oracle_ci as ci
from oracle_environment import ROOT, write_json
from oracle_reference import resolve_reference

SELECTION = resolve_reference("target", environment="resolute-eccodes-2.34.1", root=ROOT)


class ComparisonTests(unittest.TestCase):
    """The committed #358/#359 receipts stand in for a run that reproduces them."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.evidence = Path(directory.name)
        proof = ci.fortran_proof(SELECTION)
        shutil.copytree(proof, self.evidence / ci.CASE)
        for name in ("build.json", "environment.json"):
            shutil.copyfile(proof / name, self.evidence / name)
        write_json(self.evidence / "build-status.json", {"status": "REBUILT"})
        stage = ci.load(ci.flex_extract_proof(SELECTION) / "run.json")["stages"]["precipitation"]
        del stage["precipitation"]["era5_rain"]
        (self.evidence / "flex-extract/precipitation").mkdir(parents=True)
        write_json(self.evidence / "flex-extract/precipitation/result.json", stage)

    def change(self, name, edit):
        path = self.evidence / name
        document = json.loads(path.read_bytes())
        edit(document)
        write_json(path, document)

    def rejected(self, section, difference):
        result = ci.compare(SELECTION, self.evidence)
        self.assertEqual(result["status"], "DIFFERENT")
        self.assertIn(difference, result[section]["differences"])

    def test_reproduced_evidence_is_equal(self):
        result = ci.compare(SELECTION, self.evidence)
        self.assertEqual(result["status"], "EQUAL", result)
        self.assertEqual(result["build"]["expected_products"], 87)
        self.assertEqual(len(result["execution"]["native_sha256"]), 12)
        self.assertGreater(result["flex_extract"]["darain_calls"], 0)

    def test_changed_product_is_named(self):
        self.change("build.json", lambda build: build["artifacts_sha256"].update({"advance_mod.o": "0" * 64}))
        self.rejected("build", "artifacts_sha256/advance_mod.o")

    def test_reused_build_is_rejected(self):
        self.change("build-status.json", lambda status: status.update(status="REUSED"))
        self.rejected("build", "disposition")

    def test_changed_native_byte_is_named(self):
        path = self.evidence / ci.CASE / "raw/grid_conc_20240101010000_001"
        path.write_bytes(path.read_bytes()[:-1] + b"\x01")
        self.rejected("execution", "native/grid_conc_20240101010000_001")

    def test_missing_outputs_are_named(self):
        (self.evidence / ci.CASE / "raw/header").unlink()
        (self.evidence / ci.CASE / "raw/totals.nc").unlink()
        self.rejected("execution", "native/header")
        self.rejected("execution", "netcdf_files")

    def test_receipt_of_another_run_is_rejected(self):
        self.change(f"{ci.CASE}/run_manifest.json", lambda run: run["execution_receipt"].update(exit_code=1))
        result = ci.compare(SELECTION, self.evidence)
        self.assertEqual(result["status"], "DIFFERENT")
        self.assertTrue(result["receipts"]["differences"])

    def test_changed_darain_value_is_rejected(self):
        def edit(stage):
            stage["precipitation"]["genuine"]["darain_members"]["lsp"][0]["result_mm_per_h"][0] += 1e-12
        self.change("flex-extract/precipitation/result.json", edit)
        self.rejected("flex_extract", "oracle-207/genuine/darain_members/lsp")

    def test_only_the_directory_order_trace_is_exempt(self):
        def change(section, variant, value):
            self.change("flex-extract/precipitation/result.json",
                        lambda stage: stage["precipitation"][section].update({variant: value}))
        change("variants_sha256", "rrint1", "0" * 64)
        self.assertEqual(ci.compare(SELECTION, self.evidence)["status"], "EQUAL")
        change("flux_sha256", "rrint1", {})
        change("variants_sha256", "rrint0", "0" * 64)
        self.rejected("flex_extract", "receipt-359/precipitation/variants_sha256/rrint0")
        result = ci.compare(SELECTION, self.evidence)["flex_extract"]["differences"]
        self.assertTrue(any("flux_sha256/rrint1" in item for item in result))


if __name__ == "__main__":
    unittest.main()
