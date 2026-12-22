#!/usr/bin/env python3
"""Focused tests of the #334 (321-C) FLEXPART 11.2 precipitation references and their negative controls.

Exercised artifacts: fixtures/accumulation/precipitation-member-mapping-11.2-confirmation.json,
fixtures/interpolation/precipitation-temporal-v2.json and
fixtures/accumulation/grib2-cp-units-v2.json, with their decoded evidence and
probe directories.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "precipitation"))

import check_met_c_11_2 as check  # noqa: E402
import freeze_met_c_11_2 as freeze  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402
from oracle_reference import ReferenceSelectionError, require_run_reference, resolve_reference  # noqa: E402

GRIB2_CLASS = "fe712-grib2-eccodes-2.24.2"


def cp_class(decision: dict, cid: str) -> dict:
    return [c for c in decision["input_classes"] if c["id"] == cid][0]


class MetC112References(unittest.TestCase):
    def test_met_c_references_pass_the_complete_check(self):
        check.check_all()

    def test_met_c_numpf1_outputs_are_unchanged_from_11_1(self):
        v1, v2 = check.load(check.V1["temporal"]), check.load(check.V2["temporal"])
        self.assertEqual([c["rows"] for c in v1["cases"]], [c["rows"] for c in v2["cases"]])
        self.assertNotEqual(v1["flexpart_revision"], v2["flexpart_revision"])
        confirmation = check.load(check.V2["member_confirmation"])
        self.assertEqual(confirmation["status"], "CONFIRMED_UNCHANGED")
        self.assertEqual(confirmation["decision"]["verdict"], "INCOMPATIBLE")

    def test_met_c_grib2_cp_is_stored_1000_times_the_prepared_rate(self):
        evidence = check.load(check.V2["cp_evidence"])
        summary = evidence["conversions"]["GRIB2"]["summary"]
        self.assertEqual(summary["cp"]["reader_grib2_powers_of_1000"], [1])
        self.assertEqual(summary["lsp"]["reader_grib2_powers_of_1000"], [0])
        decision = check.load(check.V2["cp_decision"])
        self.assertEqual(cp_class(decision, GRIB2_CLASS)["verdict_11_1"], "CORRECT_AS_PREPARED")
        self.assertEqual(cp_class(decision, GRIB2_CLASS)["verdict"], "INCORRECT_AS_PREPARED")
        self.assertEqual(cp_class(decision, GRIB2_CLASS)["admission_11_2"], "BLOCKED")


class MetC112NegativeControls(unittest.TestCase):
    def setUp(self):
        self.temporary = Path(tempfile.mkdtemp(dir=ROOT / "target")) if (ROOT / "target").is_dir() \
            else Path(tempfile.mkdtemp())
        self.recipes = {d: check.load(d / "recipe.json") for d in check.FAMILY_DIRS}

    def tearDown(self):
        shutil.rmtree(self.temporary, ignore_errors=True)

    def _copy_family(self, directory: Path) -> Path:
        destination = self.temporary / directory.name
        shutil.copytree(directory, destination)
        return destination

    def _check_cp(self, decision=None, evidence=None):
        check.check_cp(decision or check.load(check.V2["cp_decision"]),
                       evidence or check.load(check.V2["cp_evidence"]), check.V2["cp_dir"],
                       self.recipes[check.V2["cp_dir"]])

    def _check_temporal(self, document):
        check.check_temporal(document, check.V2["temporal_dir"], self.recipes[check.V2["temporal_dir"]],
                             check.load(check.V2["temporal_dir"] / "run_manifest.json"))

    def _check_member(self, confirmation=None, evidence=None):
        check.check_member(confirmation or check.load(check.V2["member_confirmation"]),
                           evidence or check.load(check.V2["member_evidence"]), check.V2["member_dir"],
                           self.recipes[check.V2["member_dir"]])

    # Wrong revisions.
    def test_met_c_wrong_revision_in_recipe_or_manifest_is_rejected(self):
        legacy = resolve_reference("historical", version="11.1", root=ROOT)
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(legacy, check.load(check.V2["cp_dir"] / "run_manifest.json"))
        family = self._copy_family(check.V2["cp_dir"])
        recipe = check.load(family / "recipe.json")
        recipe["reference"]["version"] = "11.1"
        (family / "recipe.json").write_text(json.dumps(recipe), encoding="utf-8")
        with self.assertRaises(probe.ProbeError):
            probe.verify_family(family)

    def test_met_c_relabelled_11_1_replay_is_rejected(self):
        with self.assertRaises(probe.ProbeError):
            self._check_temporal(check.load(check.V1["temporal"]))
        document = check.load(check.V2["temporal"])
        document["flexpart_revision"] = check.pins()[1]
        with self.assertRaises(probe.ProbeError):
            self._check_temporal(document)

    def test_met_c_cp_decision_for_another_reference_is_rejected(self):
        decision = check.load(check.V2["cp_decision"])
        decision["normative_references"]["flexpart"]["pinned_commit"] = check.pins()[1]
        with self.assertRaises(probe.ProbeError):
            self._check_cp(decision=decision)

    # Wrong units.
    def test_met_c_cp_verdict_not_derived_from_evidence_is_rejected(self):
        decision = check.load(check.V2["cp_decision"])
        cp_class(decision, GRIB2_CLASS)["verdict"] = "CORRECT_AS_PREPARED"
        with self.assertRaises(probe.ProbeError):
            self._check_cp(decision=decision)

    def test_met_c_admitting_an_incorrectly_stored_cp_class_is_rejected(self):
        for cid, field in ((GRIB2_CLASS, "admission_11_2"),
                           ("fe712-grib2-eccodes-2.50.0-reader-eccodes-2.24.2", "admission_11_2")):
            decision = check.load(check.V2["cp_decision"])
            cp_class(decision, cid)[field] = "ACCEPT"
            with self.assertRaises(probe.ProbeError, msg=cid):
                self._check_cp(decision=decision)
        decision = check.load(check.V2["cp_decision"])
        decision["handoff_32_11_2"]["accepted_provider_identities"].append(GRIB2_CLASS + " (GRIB2)")
        with self.assertRaises(probe.ProbeError):
            self._check_cp(decision=decision)

    def test_met_c_cp_rows_rescaled_to_mm_per_hour_are_rejected(self):
        evidence = check.load(check.V2["cp_evidence"])
        conversion = evidence["conversions"]["GRIB2"]
        for row in conversion["rows"]:
            if row["field"] == "cp":
                row["reader_grib2_mm_per_h"] /= 1000.0
        conversion["summary"]["cp"]["reader_grib2_powers_of_1000"] = [0]
        conversion["summary"]["cp"]["grib2_reader_matches_declared"] = True
        with self.assertRaises(probe.ProbeError):
            self._check_cp(evidence=evidence)

    # Wrong member identities.
    def test_met_c_swapped_member_planes_or_times_are_rejected(self):
        document = check.load(check.V2["temporal"])
        case = document["cases"][3]
        case["planes"]["lsp"].reverse()
        with self.assertRaises(probe.ProbeError):
            self._check_temporal(document)
        document = check.load(check.V2["temporal"])
        document["cases"][3]["slots"] = [4, 5]
        with self.assertRaises(probe.ProbeError):
            self._check_temporal(document)
        document = check.load(check.V2["temporal"])
        document["darain_oracle_sha256"] = "0" * 64
        with self.assertRaises(probe.ProbeError):
            self._check_temporal(document)

    def test_met_c_member_mapping_case_exchange_is_rejected(self):
        evidence = check.load(check.V2["member_evidence"])
        cases = evidence["interpol_rain_cases"]
        cases["interior"]["rows"], cases["interior_left"]["rows"] = \
            cases["interior_left"]["rows"], cases["interior"]["rows"]
        with self.assertRaises(probe.ProbeError):
            self._check_member(evidence=evidence)

    def test_met_c_confirmation_of_changed_semantics_is_rejected(self):
        confirmation = check.load(check.V2["member_confirmation"])
        confirmation["status"] = "SEMANTICS_CHANGED"
        with self.assertRaises(probe.ProbeError):
            self._check_member(confirmation=confirmation)
        confirmation = check.load(check.V2["member_confirmation"])
        confirmation["decision"]["verdict"] = "COMPATIBLE"
        with self.assertRaises(probe.ProbeError):
            self._check_member(confirmation=confirmation)

    # Stale artifacts.
    def test_met_c_stale_raw_output_fails_manifest_verification(self):
        for directory, decoded in ((check.V2["member_dir"], [check.V2["member_evidence"], check.V2["member_confirmation"]]),
                                   (check.V2["cp_dir"], [check.V2["cp_evidence"]])):
            relative = directory.relative_to(ROOT)
            mirror = self.temporary / relative
            shutil.copytree(directory, mirror)
            for path in decoded:
                target = self.temporary / path.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)
            manifest = mirror / "run_manifest.json"
            self.assertEqual(probe.verify_manifest(manifest, self.temporary)["state"], "PARTIAL")
            output = sorted((mirror / "runs").glob("*-output.txt"))[0]
            output.write_bytes(output.read_bytes() + b"\n")
            with self.assertRaises(ValueError):
                probe.verify_manifest(manifest, self.temporary)

    def test_met_c_decision_bound_to_stale_evidence_is_rejected(self):
        decision = check.load(check.V2["cp_decision"])
        decision["evidence_sha256"] = check.load(check.V1["cp_decision"])["evidence_sha256"]
        with self.assertRaises(probe.ProbeError):
            self._check_cp(decision=decision)
        confirmation = check.load(check.V2["member_confirmation"])
        confirmation["evidence"]["decoded_sha256"] = check.sha256(check.V1["member_evidence"])
        with self.assertRaises(probe.ProbeError):
            self._check_member(confirmation=confirmation)

    def test_met_c_changed_producer_bytes_are_rejected(self):
        recipe = copy.deepcopy(check.load(check.V2["cp_dir"] / "recipe.json"))
        recipe["sources"]["scripts/precipitation/grib2_cp_reader_oracle.f90"] = "0" * 40
        with self.assertRaises(probe.ProbeError):
            check.check_bound_sources(recipe)

    def test_met_c_changed_historical_artifact_is_rejected(self):
        pinned = dict(check.HISTORICAL)
        pinned[freeze.V1["temporal"]] = "0" * 40
        with self.assertRaises(probe.ProbeError):
            check.check_historical(pinned)

    def test_met_c_producer_trace_relocation_is_exact(self):
        name = "issue-211"
        trace_dir = self.temporary / name
        trace_dir.mkdir()
        log = trace_dir / "deacc.log"
        log.write_bytes(f"Inputfile: {freeze.CONTAINER_INPUTS}/{name}/input/FCOG\n".encode())
        trace = {"deacc_log_sha256": hashlib.sha256(log.read_bytes()).hexdigest(), "value": 1}
        (trace_dir / freeze.TRACE_FILES[name]).write_text(json.dumps(trace), encoding="utf-8")
        relocated = hashlib.sha256(f"Inputfile: {freeze.V1_TRACE_DIRS[name]}/input/FCOG\n".encode()).hexdigest()
        expected = hashlib.sha256(json.dumps({"deacc_log_sha256": relocated, "value": 1},
                                             indent=1, sort_keys=True).encode()).hexdigest()
        self.assertEqual(freeze.relocated_trace_sha256(trace_dir, name), expected)
        log.write_bytes(log.read_bytes() + b"changed\n")
        self.assertNotEqual(freeze.relocated_trace_sha256(trace_dir, name), expected)


if __name__ == "__main__":
    unittest.main()
