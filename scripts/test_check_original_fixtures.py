#!/usr/bin/env python3
"""Negative controls for the offline check of the committed original fixtures."""

import copy
from pathlib import Path
import shutil
import tempfile
import unittest
import unittest.mock

import check_original_fixtures as check


def tamper(value):
    """Return a value of the same kind that differs from the committed one."""
    return value + 1.0 if isinstance(value, float) else value + 1


class OriginalFixtureTests(unittest.TestCase):
    def rejects(self, message, function, *arguments):
        with self.assertRaisesRegex(ValueError, message):
            function(*arguments)

    def copy_of(self, directory):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return Path(shutil.copytree(directory, Path(temporary.name) / directory.name))

    def test_every_committed_fixture_is_bound_to_its_originals(self):
        self.assertEqual(check.check_all(), 12)

    def test_changed_raw_output_and_changed_driver_are_rejected(self):
        relative = Path("fixtures/interpolation/interior-w-v2")
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = Path(shutil.copytree(check.ROOT / relative, Path(temporary.name) / relative))
        output = directory / "output.txt"
        manifest = directory / "run_manifest.json"
        check.probe.verify_manifest(manifest, Path(temporary.name))
        output.write_bytes(output.read_bytes() + b"\n")
        self.rejects("changed after the manifest", check.probe.verify_manifest, manifest, Path(temporary.name))
        output.unlink()
        self.rejects("missing output artifact", check.probe.verify_manifest, manifest, Path(temporary.name))
        with unittest.mock.patch.object(check.subprocess, "run") as run:
            run.return_value.stdout = "0" * 40
            with unittest.mock.patch.object(check.probe, "verify_family",
                                            return_value={"sources": {"scripts/x.f90": "1" * 40}}):
                self.rejects("stale original", check.check_probe, directory)

    def test_report_must_equal_a_fresh_decode(self):
        for kind in check.REPORT_FAMILIES:
            directory = self.copy_of(check.INTERPOLATION / f"{kind}-v2")
            changed = check.load(directory / "report.json")
            changed["comparison_policy"]["relative"] = 0.5
            with self.subTest(kind=kind), unittest.mock.patch.object(check, "check_probe", return_value={
                    "family": check.REPORT_FAMILIES[kind]}), unittest.mock.patch.object(
                        check, "load", side_effect=lambda path, load=check.load:
                        changed if path.name == "report.json" else load(path)):
                self.rejects("differs from the raw evidence", check.verified_report, kind, directory)

    def test_device_record_must_name_the_verified_original(self):
        report = check.verified_report("interior-w")
        identity = {"implementation_id": f"{check.IMPLEMENTATION} text",
                    "revision": report["provenance"]["pinned_commit"],
                    "executable_sha256": report["provenance"]["executable_sha256"],
                    "output_sha256": report["provenance"]["artifacts_sha256"]["output.txt"]}
        check.require_oracle_identity(report["provenance"], identity, report, "text")
        for key in identity:
            self.rejects("identity mismatch", check.require_oracle_identity, report["provenance"],
                         {**identity, key: "other"}, report, "text")
        self.rejects("provenance mismatch", check.require_oracle_identity, {}, identity, report, "text")

    def test_reproducibility_needs_two_independent_builds(self):
        directory = check.INTERPOLATION / "interior-w-v2"
        committed = check.load(directory / "reproducibility.json")
        load = check.load
        for message, change in (
                ("missing interior-W", lambda r: r.update(state="FAIL")),
                ("two independent builds", lambda r: r["builds"].pop()),
                ("share an object origin", lambda r: r["builds"][1].update(
                    object_origin=r["builds"][2]["object_origin"])),
                ("not an independent build", lambda r: r["builds"][1].update(object_origin="/build/upstream")),
                ("another raw output", lambda r: r.update(raw_output_sha256="0" * 64))):
            receipt = copy.deepcopy(committed)
            change(receipt)
            with self.subTest(message=message), unittest.mock.patch.object(
                    check, "load", side_effect=lambda path, value=receipt:
                    value if path.name == "reproducibility.json" else load(path)):
                self.rejects(message, check.check_reproducibility)

    def test_contract_carries_the_raw_goldens(self):
        raw = check.INTERPOLATION / "contract-v2"
        contract = check.load(check.CONTRACT)
        provenance = check.load(check.CONTRACT.with_name("contract-v2.provenance.json"))
        changed = copy.deepcopy(contract)
        changed["cases"][0]["golden"] = {}
        self.rejects("golden differs", check.check_contract, changed, provenance, raw)
        changed = copy.deepcopy(contract)
        changed["cases"][0]["input"].append("0")
        self.rejects("input differs", check.check_contract, changed, provenance, raw)
        changed = copy.deepcopy(contract)
        changed["cases"].pop()
        self.rejects("case set", check.check_contract, changed, provenance, raw)
        changed = copy.deepcopy(provenance)
        changed["interface_vertical_source"]["oracle_output_sha256"] = "0" * 64
        self.rejects("another #30", check.check_contract, contract, changed, raw)

    def test_derived_fixtures_carry_the_contract_values(self):
        contract, scenario, rates = (check.load(path) for path in (check.CONTRACT, check.SCENARIO, check.RATES))
        changed = copy.deepcopy(scenario)
        changed["queries"][0]["oracle_value"] = tamper(changed["queries"][0]["oracle_value"])
        self.rejects("temporal scenario differs", check.check_derived, contract, changed, rates)
        changed = copy.deepcopy(rates)
        [case] = [case for case in changed["cases"] if case["id"] == "rain-layer-fields-bilinear-rates"]
        case["golden"]["convective_precipitation_mm_per_hour"] += 1.0
        self.rejects("accumulation contract differs", check.check_derived, contract, scenario, changed)

    def test_w_and_omega_records_equal_their_executions(self):
        raw = check.INTERPOLATION / "w-production-oracle-v2"
        report = check.load(raw.with_name(raw.name + ".json"))
        key = next(iter(check.parse_oracle_output(raw / "oracle-output.txt")))
        report["synthetic_case"][key] = None
        self.rejects(key, check.check_w, report, raw)
        decision = check.load(check.OMEGA.with_name(check.OMEGA.name + ".decision.json"))
        decision["status"] = "SUPPORTED"
        self.rejects("status disagree", check.check_omega, decision, check.OMEGA)
        decision["executed_dispatch"]["observations"]["era5_native_omega"]["is6"] = 1
        self.rejects("differs from the dispatch", check.check_omega, decision, check.OMEGA)

    def test_precipitation_records_equal_their_executions(self):
        base = check.ACCUMULATION
        decision = base / "precipitation-member-mapping-v1.json"
        confirmation = check.load(base / "precipitation-member-mapping-11.2-confirmation.json")
        evidence = check.load(base / "precipitation-member-mapping-evidence-v2.json")
        directory = base / "precipitation-member-mapping-v2"
        recipe = check.check_probe(directory)
        changed = copy.deepcopy(confirmation)
        changed["decision"]["remains_in_force"] = False
        self.rejects("decision binding", check.check_member, changed, evidence, decision, directory, recipe)
        changed = copy.deepcopy(evidence)
        next(iter(changed["interpol_rain_cases"].values()))["rows"][0]["cp"] += 1.0
        self.rejects("decoded rows differ", check.check_member, confirmation, changed, decision, directory, recipe)

        directory = check.INTERPOLATION / "precipitation-temporal-v2"
        fixture, recipe = check.load(directory.with_name(directory.name + ".json")), check.check_probe(directory)
        changed = copy.deepcopy(fixture)
        changed["cases"][0]["raw_output"] += "\n"
        self.rejects("output differs", check.check_temporal, changed, directory, recipe)
        changed = copy.deepcopy(fixture)
        changed["executable_sha256"] = "0" * 64
        self.rejects("another executable", check.check_temporal, changed, directory, recipe)

    def test_grib2_cp_admission_follows_the_executed_reader(self):
        base = check.ACCUMULATION
        directory = base / "grib2-cp-units-v2"
        decision = check.load(base / "grib2-cp-units-v2.json")
        evidence = check.load(base / "grib2-cp-units-evidence-v2.json")
        changed = copy.deepcopy(decision)
        next(item for item in changed["input_classes"] if item["admission_11_2"] != "ACCEPT")["admission_11_2"] = "ACCEPT"
        self.rejects("not stored correctly", check.check_cp, changed, evidence, directory)
        changed = copy.deepcopy(decision)
        changed["input_classes"][-1]["verdict"] = "CORRECT_AS_PREPARED"
        self.rejects("verdict differs", check.check_cp, changed, evidence, directory)
        changed = copy.deepcopy(evidence)
        changed["conversions"]["GRIB2"]["rows"][0]["reader_grib2_mm_per_h"] += 1.0
        self.rejects("stored value differs", check.check_cp, decision, changed, directory)


if __name__ == "__main__":
    unittest.main()
