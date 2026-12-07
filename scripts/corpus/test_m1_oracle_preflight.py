#!/usr/bin/env python3
"""Check the frozen #277 preregistration and its fail-closed #52 audit."""

import json
import struct
import tempfile
import unittest
from pathlib import Path

import input_equivalence as audit

ROOT = audit.REPO
RECEIPT = ROOT / "fixtures/etex/m1-oracle-preflight-v1.json"
STAGED_OPTIONS = {
    "COMMAND": "COMMAND",
    "RELEASES": "RELEASES",
    "OUTGRID": "OUTGRID",
    "AGECLASSES": "AGECLASSES",
    "RECEPTORS": "RECEPTORS",
    "SPECIES/SPECIES_024": "SPECIES",
}


class OraclePreflightTests(unittest.TestCase):
    def setUp(self):
        self.receipt = json.loads(RECEIPT.read_bytes())
        self.case_path = ROOT / self.receipt["case_path"]
        self.case = audit.load_case(self.case_path)

    def test_receipt_binds_existing_evidence(self):
        self.assertEqual(self.receipt["state"], "BLOCKED")
        self.assertEqual(self.receipt["full_original_execution"]["status"], "NOT_RUN")
        self.assertEqual(self.receipt["case_sha256"], audit.GEN.sha256_file(self.case_path))
        for path, digest in self.receipt["prior_evidence_sha256"].items():
            with self.subTest(path=path):
                self.assertEqual(audit.GEN.sha256_file(ROOT / path), digest)

        pin = json.loads((ROOT / "reference/flexpart-11.1.json").read_bytes())
        self.assertEqual(self.receipt["pinned_reference"]["commit"], pin["pinned_commit"])
        evidence = ROOT / "fixtures/etex/reader-envelope-v1"
        reader = json.loads((evidence / "comparison.json").read_bytes())
        self.assertEqual(list(self.receipt["original_reader_members"]), [
            "1994102321", "1994102400", "1994102403",
        ])
        for stamp, files in self.receipt["original_reader_members"].items():
            member = reader["cases"][stamp]
            self.assertEqual((member["positive_exit_code"], member["negative_exit_code"]), (0, 1))
            self.assertEqual(files, {name: member["sha256"][name] for name in files})

        height_report = ROOT / "fixtures/interpolation/shared-height-initializer-v1/hardware-report.json"
        heights = json.loads(height_report.read_bytes())["cases"]["era5"]["heights"]
        declared = self.case["domain"]["wind_heights_m"]
        self.assertEqual(len(declared), len(heights))
        self.assertEqual(
            struct.pack(f"<{len(declared)}f", *declared),
            struct.pack(f"<{len(heights)}f", *(row["oracle_m_agl"] for row in heights)),
        )

    def test_staged_inputs_stay_blocked_and_mass_and_switch_mutations_fail(self):
        case_id = self.case["case_id"]
        tracer = ROOT / "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024"
        files = audit.GEN.validate_and_normalize_case_for_generation(
            case_id, self.case, self.case_path, tracer, None
        )["files"]
        files["COMMAND"], _ = audit.GEN.set_namelist_key(files["COMMAND"], "IPOUT", "1")
        with tempfile.TemporaryDirectory() as directory:
            options = Path(directory)
            for name, key in STAGED_OPTIONS.items():
                target = options / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(files[key].encode("utf-8"))
                self.assertEqual(audit.GEN.sha256_file(target), self.receipt["staged_options_sha256"][name])

            report = audit.evaluate_case_file(self.case_path, options)
            self.assertEqual(report["verdict"], audit.VERDICT_NOT_DEMONSTRATED)
            self.assertEqual(report["verdict"], self.receipt["input_equivalence"]["verdict"])
            self.assertEqual(
                [f["field_id"] for f in report["fields"] if f["status"] == "not_demonstrated"],
                self.receipt["input_equivalence"]["not_demonstrated_fields"],
            )
            with self.assertRaises(audit.InputEquivalenceError):
                audit.require_input_equivalent(report, case_id)

            for name, key, value, field_id in (
                ("RELEASES", "MASS", "1.6E4", audit.FIELD_RELEASE_SPECIES_INVENTORY),
                ("COMMAND", "LTURBULENCE", "1", audit.FIELD_PHYSICS_SWITCHES),
            ):
                with self.subTest(key=key):
                    target = options / name
                    original = target.read_bytes()
                    text, _ = audit.GEN.set_namelist_key(original.decode("utf-8"), key, value)
                    target.write_bytes(text.encode("utf-8"))
                    report = audit.evaluate_case_file(self.case_path, options)
                    self.assertEqual(report["verdict"], audit.VERDICT_MISMATCH)
                    field = next(f for f in report["fields"] if f["field_id"] == field_id)
                    self.assertEqual(field["status"], "mismatch")
                    target.write_bytes(original)


if __name__ == "__main__":
    unittest.main()
