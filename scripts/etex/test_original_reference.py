#!/usr/bin/env python3
"""The original-only ETEX reference verifies offline, and wrong or incomplete evidence fails (#363)."""

import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

import original_reference as reference  # noqa: E402
import seed_qualification as seeds  # noqa: E402
import oracle_seedable_release as seedable  # noqa: E402



def rewrite(path, change):
    """Change one JSON file in the temporary evidence."""
    data = json.loads(path.read_bytes())
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


class OriginalReference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.archive = Path(folder.name)
        with zipfile.ZipFile(reference.PROOF / "evidence.zip") as source:
            source.extractall(cls.archive)
        cls.report = json.loads((reference.PROOF / "report.json").read_bytes())
        cls.record = json.loads(seeds.CAMPAIGNS[2][1].read_bytes())
        cls.bindings = reference.successor_bindings(cls.report)
        cls.contract, _ = seedable.contract(reference.ROOT, cls.bindings["selection"], 2)

    def evidence(self):
        """A private copy of run 1; the negative controls change one run only."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        evidence = Path(folder.name)
        shutil.copytree(self.archive / "1", evidence / "1")
        shutil.copyfile(self.archive / "1.netcdf.json", evidence / "1.netcdf.json")
        return evidence

    def load(self, evidence, weather=None):
        return reference.load_reference_run(evidence, "1", self.record, self.bindings, self.contract,
                                            weather or self.report["weather_sha256"][reference.PREDECESSOR])

    def rejects(self, message, evidence):
        with self.assertRaisesRegex((ValueError, KeyError, OSError), message):
            self.load(evidence)

    def test_committed_reference_verifies(self):
        observed = reference.verify()["observed"]
        self.assertEqual(observed["release"]["native_header"],
                         {"start_s": 0, "end_s": 42300, "particles": 10000, "mass_kg": 340.0})
        self.assertEqual((observed["release"]["resolved_start"], observed["release"]["resolved_end"]),
                         ("19941023160000", "19941024034500"))
        self.assertEqual(observed["native_units"]["grid_conc"], "ng/m3")
        self.assertEqual(set(observed["runs"]), {"pristine", "default", *map(str, range(1, 11)),
                                                 "3-2", "3-3", "3-4", "3-5"})
        for label, run in observed["runs"].items():
            identity = run["requested_identity"]
            expected = None if label == "pristine" else -(7 + int(identity or 0))
            self.assertEqual(run["applied_release_seed"], expected, label)
        self.assertEqual(self.report["statistical_independence"], "NOT_DEMONSTRATED")

    def test_wrong_reference_revision_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "another reference"):
            reference.successor_bindings(dict(self.report, pinned_commit="0" * 40))
        evidence = self.evidence()
        rewrite(evidence / "1/run_manifest.json", lambda data: data["oracle"].update(pinned_commit="0" * 40))
        self.rejects("", evidence)

    def test_instrument_version_1_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "instrument version"):
            reference.successor_bindings(dict(self.report, instrument_version=1))
        with mock.patch.object(reference, "INSTRUMENT", 1), \
                self.assertRaisesRegex(ValueError, "not admitted for seed instrument version 1"):
            reference.require_admission("1")
        evidence = self.evidence()
        rewrite(evidence / "1/stochastic_identity.json", lambda data: data.update(version=1))
        self.rejects("missing, stale or changed", evidence)

    def test_unadmitted_identities_are_rejected(self):
        for identity in ("0", "81", "01", "abc"):
            with self.subTest(identity), self.assertRaisesRegex(ValueError, "is not admitted"):
                reference.require_admission(identity)

    def test_missing_or_foreign_admission_is_rejected(self):
        for change in (lambda receipt: receipt.pop("seed_admission"),
                       lambda receipt: receipt["seed_admission"].update(record_sha256="0" * 64),
                       lambda receipt: receipt.update(seed_admission=reference.admission_receipt("2"))):
            evidence = self.evidence()
            rewrite(evidence / "1/run_manifest.json", lambda data: change(data["execution_receipt"]))
            self.rejects("lacks its admission", evidence)

    def test_wrong_release_mass_is_rejected(self):
        case = seeds.case_manifest(reference.CASE)
        original, read = json.loads(case.read_bytes()), Path.read_bytes
        for change in (lambda data: data["release"]["inventory"].update(quantity_kg=340000),
                       lambda data: data["stochastic"]["oracle_seed"]["strategy"].update(version=1),
                       lambda data: data["stochastic"]["oracle_seed"].update(seed=81),
                       lambda data: data["release"]["timing"].update(end="19941024034500")):
            changed = copy.deepcopy(original)
            change(changed)
            with mock.patch.object(Path, "read_bytes", autospec=True, side_effect=lambda path: (
                    json.dumps(changed).encode() if path == case else read(path))), \
                    self.assertRaisesRegex(ValueError, "successor physical input changed"):
                reference.require_reference_case()
        evidence = self.evidence()
        run = self.load(evidence)
        header = evidence / "1/raw/header_txt_releases"
        text = header.read_text(encoding="utf-8")
        with mock.patch.object(seeds.io_fortran, "read_release_header", return_value={
                **self.report["observed"]["release"]["native_header"], "mass_kg": 340000.0}), \
                self.assertRaisesRegex(ValueError, "unexpected native release"):
            seeds.observe_release(run, True)
        header.write_text(text + "\n", encoding="utf-8")
        self.rejects("missing, stale or changed", evidence)

    def test_historical_mass_breaks_the_unit_closure(self):
        run = self.load(self.archive)
        windows = copy.deepcopy(reference.mass.observe(run["folder"], "raw"))
        for window in windows["windows"]:
            window["grid_mass_over_1e12"] *= 1000
        with mock.patch.object(reference.mass, "observe", return_value=windows), \
                self.assertRaisesRegex(ValueError, "1e12 times"):
            reference.observe_windows(run)

    def test_changed_weather_is_rejected(self):
        weather = dict(self.report["weather_sha256"][reference.PREDECESSOR])
        weather[next(iter(weather))] = "0" * 64
        with self.assertRaisesRegex(ValueError, "prepared weather differs"):
            self.load(self.archive, weather)
        run = self.load(self.archive)
        name = next(name for name in run["inputs"] if name.startswith("weather-source/"))
        run["inputs"][name] = "0" * 64
        with self.assertRaisesRegex(ValueError, "consumed inputs differ"):
            seeds.audit_inputs("1", run, self.record)

    def test_missing_native_output_is_rejected(self):
        for name in ("grid_conc_19941024040000_001", "dates", "header"):
            evidence = self.evidence()
            (evidence / "1/raw" / name).unlink()
            self.rejects("missing, stale or changed", evidence)

    def test_stale_or_substituted_output_is_rejected(self):
        name = "raw/grid_conc_19941024040000_001"
        evidence = self.evidence()
        shutil.copyfile(self.archive / "2" / name, evidence / "1" / name)
        self.rejects("missing, stale or changed", evidence)
        evidence = self.evidence()
        shutil.rmtree(evidence / "1")
        shutil.copytree(self.archive / "2", evidence / "1")
        self.rejects("another case, realization or build", evidence)

    def test_incomplete_run_set_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "missing or unregistered run"):
            reference.load_runs(self.evidence(), self.record, self.bindings, self.contract, {})

    def test_admission_campaign_run_is_no_reference_run(self):
        evidence = self.evidence()
        with tempfile.TemporaryDirectory() as folder:
            with zipfile.ZipFile(seeds.CAMPAIGNS[2][2] / "evidence.zip") as source:
                source.extractall(folder)
            shutil.rmtree(evidence / "1")
            shutil.copytree(Path(folder) / "1", evidence / "1")
        self.rejects("another case, realization or build", evidence)

    def test_incomplete_metadata_is_rejected(self):
        for key in ("exit_code", "runtime", "build_receipt_sha256", "reference_manifest_sha256"):
            evidence = self.evidence()
            rewrite(evidence / "1/run_manifest.json", lambda data: data["execution_receipt"].pop(key))
            with self.subTest(key):
                self.rejects("", evidence)
        evidence = self.evidence()
        (evidence / "1/run_manifest.json").unlink()
        self.rejects("run_manifest.json", evidence)
        with self.assertRaisesRegex(ValueError, "no clean repository revision"):
            reference.successor_bindings(dict(self.report, repository={"commit": "0" * 40, "worktree_dirty": True}))

    def test_altered_proof_is_rejected(self):
        for change, message in ((lambda data: data["observed"]["runs"]["1"].update(applied_release_seed=-7), "differs"),
                                (lambda data: data.update(evidence_sha256="0" * 64), "archive changed"),
                                (lambda data: data.update(admission="0" * 64), "another admission")):
            with tempfile.TemporaryDirectory() as folder:
                proof = Path(shutil.copytree(reference.PROOF, Path(folder) / "proof"))
                rewrite(proof / "report.json", change)
                with mock.patch.object(seeds, "require_admitted", return_value=self.admitted()), \
                        self.assertRaisesRegex(ValueError, message):
                    reference.verify(proof)

    @staticmethod
    def admitted():
        return json.loads((seeds.CAMPAIGNS[2][2] / "report.json").read_bytes())

    def test_incomplete_shared_output_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            campaign = Path(folder) / self.report["shared_directory"]
            shutil.copytree(self.archive, campaign / "evidence")
            (campaign / "meteo").mkdir()
            with self.assertRaisesRegex(ValueError, "prepared weather is missing"):
                reference.verify_shared(folder, self.report, self.archive)
            # The archive omits the particle files, so it cannot stand in for the native output.
            report = dict(self.report, weather_sha256={reference.PREDECESSOR: {}})
            with self.assertRaisesRegex(ValueError, "retained native output is missing"):
                reference.verify_shared(folder, report, self.archive)


if __name__ == "__main__":
    unittest.main()
