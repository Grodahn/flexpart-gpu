#!/usr/bin/env python3
"""Focused tests of the #332 (321-A) FLEXPART 11.2 references and their negative controls."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "interpolation"))

import check_met_a_11_2 as check  # noqa: E402
import relabel_met_a_11_2 as relabel  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402
from oracle_reference import ReferenceSelectionError, require_run_reference, resolve_reference  # noqa: E402


class FrozenReferences(unittest.TestCase):
    def test_met_a_references_pass_the_complete_check(self):
        check.check_all()

    def test_met_a_goldens_are_unchanged_from_11_1(self):
        v1 = check.load(check.INTERP / "contract-v1.json")
        v2 = check.load(check.CONTRACT)
        self.assertEqual([c["golden"] for c in v1["cases"]], [c["golden"] for c in v2["cases"]])
        self.assertEqual([c["input"] for c in v1["cases"]], [c["input"] for c in v2["cases"]])
        self.assertNotEqual(v1["pinned_flexpart"]["pinned_commit"], v2["pinned_flexpart"]["pinned_commit"])


class NegativeControls(unittest.TestCase):
    def setUp(self):
        self.temporary = Path(tempfile.mkdtemp(dir=ROOT / "target")) if (ROOT / "target").is_dir() \
            else Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.temporary, ignore_errors=True)

    def _copy_family(self, directory: Path) -> Path:
        destination = self.temporary / directory.name
        shutil.copytree(directory, destination)
        return destination

    def test_met_a_stale_output_fails_manifest_verification(self):
        relative = Path("fixtures/interpolation")
        mirror = self.temporary / relative
        mirror.mkdir(parents=True)
        shutil.copytree(check.INTERP / "w-production-oracle-v2", mirror / "w-production-oracle-v2")
        shutil.copyfile(check.W_REPORT, mirror / check.W_REPORT.name)
        manifest = mirror / "w-production-oracle-v2/run_manifest.json"
        self.assertEqual(probe.verify_manifest(manifest, self.temporary)["state"], "PARTIAL")
        output = mirror / "w-production-oracle-v2/oracle-output.txt"
        output.write_bytes(output.read_bytes() + b"\n")
        with self.assertRaises(ValueError):
            probe.verify_manifest(manifest, self.temporary)

    def test_met_a_wrong_version_is_rejected(self):
        legacy = resolve_reference("historical", version="11.1", root=ROOT)
        manifest = check.load(check.INTERP / "contract-v2/run_manifest.json")
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(legacy, manifest)
        family = self._copy_family(check.INTERP / "w-production-oracle-v2")
        recipe = check.load(family / "recipe.json")
        recipe["reference"]["version"] = "11.1"
        (family / "recipe.json").write_text(json.dumps(recipe), encoding="utf-8")
        with self.assertRaises(probe.ProbeError):
            probe.verify_family(family)

    def test_met_a_unqualified_object_is_rejected(self):
        family = self._copy_family(check.INTERP / "w-production-oracle-v2")
        view = check.load(family / "view.json")
        view["objects_sha256"]["interpol_mod.o"] = "0" * 64
        (family / "view.json").write_text(json.dumps(view), encoding="utf-8")
        with self.assertRaises(probe.ProbeError):
            probe.verify_family(family)

    def test_met_a_golden_not_matching_raw_output_is_rejected(self):
        contract = copy.deepcopy(check.load(check.CONTRACT))
        contract["cases"][0]["golden"]["queries"][0]["VALUE"][0] += 1.0e-6
        with self.assertRaises(probe.ProbeError):
            check.check_contract(contract, check.load(check.CONTRACT_PROVENANCE),
                                 check.INTERP / "contract-v2")

    def test_met_a_wrong_input_index_is_rejected(self):
        contract = copy.deepcopy(check.load(check.CONTRACT))
        contract["cases"][1]["input"], contract["cases"][2]["input"] = \
            contract["cases"][2]["input"], contract["cases"][1]["input"]
        with self.assertRaises(probe.ProbeError):
            check.check_contract(contract, check.load(check.CONTRACT_PROVENANCE),
                                 check.INTERP / "contract-v2")

    def test_met_a_derived_unit_or_value_drift_is_rejected(self):
        derived = check.derive.derive()
        template, accumulation = derived[check.derive.ACCUMULATION_V2]
        accumulation = copy.deepcopy(accumulation)
        accumulation["cases"][0]["golden"]["convective_precipitation_mm_per_hour"] *= 1000.0
        with self.assertRaises(probe.ProbeError):
            check.check_derived({check.derive.ACCUMULATION_V2: (template, accumulation)})

    def test_met_a_derivation_follows_the_11_2_golden(self):
        contract = copy.deepcopy(check.load(check.CONTRACT))
        rain = [c for c in contract["cases"] if c["id"] == "rain-layer-fields"][0]
        rain["golden"]["queries"][0]["CP"][0] = 3000.0
        derived = check.derive.derive_accumulation(
            contract, check.load(ROOT / check.derive.ACCUMULATION_V1))
        self.assertEqual(derived["cases"][0]["golden"]["convective_precipitation_mm_per_hour"], 3000.0)
        self.assertEqual(derived["oracle_source"]["fixture"], check.derive.CONTRACT)
        contract["pinned_flexpart"]["version"] = "11.1"
        with self.assertRaises(probe.ProbeError):
            check.derive.derive_scenario(contract, check.load(ROOT / check.derive.SCENARIO_V1))

    def test_met_a_relabel_requires_the_historical_labels(self):
        contract = copy.deepcopy(check.load(check.CONTRACT))
        provenance = copy.deepcopy(check.load(check.CONTRACT_PROVENANCE))
        with self.assertRaises(relabel.RelabelError):
            relabel.relabel(contract, provenance, "11.2")
        with self.assertRaises(relabel.RelabelError):
            relabel.relabel(contract, provenance, "11.1")

    def test_met_a_relabel_changes_only_labels(self):
        contract = copy.deepcopy(check.load(check.INTERP / "contract-v1.json"))
        provenance = copy.deepcopy(check.load(check.INTERP / "contract-v1.provenance.json"))
        contract["pinned_flexpart"]["version"] = "11.2"
        before = copy.deepcopy(contract)
        relabel.relabel(contract, provenance, "11.2")
        self.assertEqual([c["golden"] for c in before["cases"]], [c["golden"] for c in contract["cases"]])
        self.assertEqual(provenance["fixture_artifact"]["path"], "fixtures/interpolation/contract-v2.json")
        self.assertEqual(provenance["reference_manifest"]["path"], "reference/flexpart-11.2.json")
        self.assertNotIn("FLEXPART 11.1", provenance["scope"] + contract["real_data_samples"][0]["scope"])

    def test_met_a_dispatch_admission_change_is_rejected(self):
        decision = copy.deepcopy(check.load(check.OMEGA))
        decision["executed_dispatch"]["observations"]["era5_native_omega"]["is6"] = 135
        with self.assertRaises(probe.ProbeError):
            check.check_omega(decision, ROOT / "fixtures/meteorology/era5-etex-native-omega-v2")

    def test_met_a_wrong_receipt_is_rejected(self):
        receipt = check.load(probe.QUALIFIED_RECEIPT)
        receipt["identity"]["oracle_commit"] = resolve_reference("historical", version="11.1", root=ROOT).pinned_commit
        path = self.temporary / "build.json"
        path.write_text(json.dumps(receipt), encoding="utf-8")
        with self.assertRaises(probe.ProbeError):
            probe.verify_family(check.INTERP / "w-production-oracle-v2", path)


if __name__ == "__main__":
    unittest.main()
