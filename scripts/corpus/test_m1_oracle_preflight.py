#!/usr/bin/env python3
"""Check the M1 preflight receipt and its fail-closed #52 audit."""

import json
import struct
import tempfile
import unittest
from pathlib import Path

import input_equivalence as audit

ROOT = audit.REPO
CASE = ROOT / "fixtures/corpus/cases/M1-ERA5-DET-320.json"
REFERENCE = ROOT / "fixtures/etex/m1-reference-11.2-v1"
ANALYSES = ("1994102321", "1994102400", "1994102403", "1994102406")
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
        self.receipt = json.loads((REFERENCE / "preflight-11.2.json").read_bytes())
        self.case_path = CASE
        self.case = audit.load_case(CASE)

    def test_receipt_binds_reader_and_shared_target(self):
        pin = json.loads((ROOT / "reference/flexpart-11.2.json").read_bytes())
        self.assertEqual(self.receipt["reference"]["commit"], pin["pinned_commit"])
        self.assertEqual(self.receipt["successor_case_id"], self.case["case_id"])
        self.assertEqual(self.receipt["state"], "ORIGINAL_EXECUTED")
        reader = json.loads((REFERENCE / "reader/comparison.json").read_bytes())
        self.assertEqual(reader["state"], "PASS")
        self.assertEqual(tuple(self.receipt["original_reader_members"]), ANALYSES)
        for stamp, files in self.receipt["original_reader_members"].items():
            member = reader["cases"][stamp]
            self.assertEqual((member["positive_exit_code"], member["negative_exit_code"]), (0, 1))
            self.assertLessEqual({"complete.grib", "complete.float32"}, set(files))
            self.assertEqual(files, {name: member["sha256"][name] for name in files})
        heights = json.loads((REFERENCE / "initializer/heights.json").read_bytes())["heights_agl_m"]
        declared = self.case["domain"]["wind_heights_m"]
        self.assertEqual(len(declared), len(heights))
        self.assertEqual(struct.pack(f"<{len(declared)}f", *declared), struct.pack(f"<{len(heights)}f", *heights))

    def test_staged_inputs_stay_blocked_and_mass_and_switch_mutations_fail(self):
        case_id = self.case["case_id"]
        tracer = ROOT / "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024"
        files = audit.GEN.validate_and_normalize_case_for_generation(
            case_id, self.case, self.case_path, tracer, None
        )["files"]
        files["COMMAND"], _ = audit.GEN.set_namelist_key(files["COMMAND"], "IPOUT", "1")
        # The executed file kept the release label of the case it superseded; no physical field reads it.
        files["RELEASES"] = files["RELEASES"].replace(case_id, self.receipt["release_comment"])
        with tempfile.TemporaryDirectory() as directory:
            options = Path(directory)
            for name, key in STAGED_OPTIONS.items():
                target = options / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(files[key].encode("utf-8"))
                self.assertEqual(audit.GEN.sha256_file(target), self.receipt["staged_options_sha256"][name])

            report = audit.evaluate_case_file(self.case_path, options)
            self.assertEqual(report["verdict"], audit.VERDICT_NOT_DEMONSTRATED)
            self.assertEqual(report["verdict"], self.receipt["input_equivalence_52"]["verdict"])
            self.assertEqual(
                [f["field_id"] for f in report["fields"] if f["status"] == "not_demonstrated"],
                self.receipt["input_equivalence_52"]["not_demonstrated_fields"],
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

            species = options / "SPECIES/SPECIES_024"
            species.write_bytes(species.read_bytes() + b"\n! changed species bytes\n")
            report = audit.evaluate_case_file(self.case_path, options)
            self.assertEqual(report["verdict"], audit.VERDICT_MISMATCH)
            field = next(f for f in report["fields"]
                         if f["field_id"] == audit.FIELD_SPECIES_PHYSICS_CONTRACT)
            self.assertEqual(field["status"], "mismatch")


if __name__ == "__main__":
    unittest.main()
