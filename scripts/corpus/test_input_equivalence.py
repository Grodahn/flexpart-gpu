#!/usr/bin/env python3
"""Focused tests for the canonical #52 input-equivalence verdict.

Parser/unit-level only: no GPU, no model execution, no broad oracle workflow.
Covers the required #52 proof surface:

- fully equivalent synthetic case;
- timestep mismatch;
- output-window mismatch;
- vertical-reference mismatch;
- meteorology-identity mismatch;
- physics-switch/formulation mismatch;
- declared representation difference with insufficient evidence;
- malformed/missing prerequisite producing INTEGRITY_ERROR;
- ETEX mini through the same contract remains NOT_DEMONSTRATED;
- downstream paired scoring refuses every state except INPUT_EQUIVALENT.
"""

import copy
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "corpus"))

import input_equivalence as IE


def load_case(case_id):
    path = REPO / "fixtures" / "corpus" / "cases" / f"{case_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def oracle_dir_for(case_id):
    if case_id == "ETEX-MINI-013":
        return REPO / "fixtures" / "etex" / "mini" / "config"
    return REPO / "fixtures" / "corpus" / "fortran" / case_id


def field_status(report, field_id):
    for field in report["fields"]:
        if field["field_id"] == field_id:
            return field["status"]
    raise AssertionError(f"field {field_id} missing from report")


def verified_fixture(root, case_path, oracle_dir, candidate_outputs, oracle_outputs, *,
                     revision="abc123", adapter="test-adapter", oracle_revision=None,
                     oracle_executable="b" * 64, field_evidence=None, candidate_executable="a" * 64,
                     seed_index=0, candidate_route=None):
    """Synthetic #53 execution pair with actual #52 input bytes, no model runs."""
    provenance = IE.provenance
    case_doc = IE.load_case(case_path)
    case = provenance.case_manifest_identity(case_path)
    files = IE.equivalence_input_paths(case_path, case_doc, oracle_dir, field_evidence=field_evidence)
    def key(path):
        path = Path(path).resolve()
        for base in (Path(root).resolve(), REPO.resolve()):
            if path.is_relative_to(base):
                return path.relative_to(base).as_posix()
        raise ValueError(f"fixture artifact outside roots: {path}")
    build = provenance.candidate_build_identity(revision, candidate_executable)
    common = dict(candidate_revision=revision, candidate_build=build,
                  candidate_executable_sha256=candidate_executable, oracle_kind="pristine-oracle",
                  oracle_revision=oracle_revision or "b" * 40, oracle_executable_sha256=oracle_executable,
                  oracle_profile={"id": provenance.ORACLE_PROFILE_ID, "version": 1})
    executions = []
    selection = {}
    for role, outputs in (("candidate", candidate_outputs), ("oracle", oracle_outputs)):
        runtime = {"runtime_adapter": adapter, "candidate_route": candidate_route} if role == "candidate" else {"cpu_runtime": "fixture"}
        selection[f"{role}_keys"] = {label: key(path) for label, path in files[role].items()}
        execution = provenance.build_execution_record(
            role=role, case=case, realization={"seed_index": seed_index} if role == "candidate" else {},
            inputs_sha256={key(path): provenance.digest(path) for path in files[role].values()},
            outputs_sha256={key(path): provenance.digest(path) for path in outputs}, **common, **runtime)
        executions.append(execution)
        selection[f"{role}_execution_id"] = execution["execution_id"]
    manifest = provenance.create_run_manifest(
        cases=[case], executions=executions, runtime={"adapter": adapter},
        candidate={"revision": revision, "worktree_dirty": False, "build": build, "executable_sha256": candidate_executable},
        oracle={"kind": "pristine-oracle", "pinned_commit": common["oracle_revision"], "worktree_dirty": False,
                "executable_sha256": oracle_executable, "execution_profile": common["oracle_profile"]})
    selection["run_id"] = manifest["run_id"]
    if field_evidence is not None:
        selection["field_evidence"] = str(field_evidence)
    path = root / "run_manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path, selection


class VerifiedInputEquivalenceTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "cases").mkdir()
        self.case = self.root / "cases/ADV-ANA-001.json"
        (self.root / "corpus.json").write_text(json.dumps({"cases": [{"id": "ADV-ANA-001", "status": "implemented"}]}))
        shutil.copyfile(REPO / "fixtures/corpus/cases/ADV-ANA-001.json", self.case)
        self.oracle_dir = self.root / "options"
        shutil.copytree(oracle_dir_for("ADV-ANA-001"), self.oracle_dir)
        self.candidate_output = self.root / "seed.json"
        self.oracle_output = self.root / "header"
        self.candidate_output.write_bytes(b"candidate")
        self.oracle_output.write_bytes(b"original")
        self.manifest, self.selection = verified_fixture(
            self.root, self.case, self.oracle_dir, [self.candidate_output], [self.oracle_output])

    def evaluate(self, selection=None):
        return IE.evaluate_verified_case_file(self.case, self.oracle_dir, self.manifest,
                                              self.selection if selection is None else selection,
                                              search_roots=[self.root, REPO])

    def require(self, report, **overrides):
        context = dict(case_path=self.case, oracle_dir=self.oracle_dir, selection=self.selection,
                       expected_run_id=self.selection["run_id"],
                       candidate_execution_id=self.selection["candidate_execution_id"],
                       oracle_execution_id=self.selection["oracle_execution_id"], search_roots=[self.root, REPO])
        return IE.require_input_equivalent(report, manifest_path=self.manifest, **dict(context, **overrides))

    def test_verified_report_preserves_semantics_and_rechecks_binding(self):
        report = self.evaluate()
        self.assertEqual(report["verdict"], IE.VERDICT_EQUIVALENT, report["fields"][0])
        legacy = IE.evaluate_case_file(self.case, self.oracle_dir)
        self.assertEqual(report["fields"], legacy["fields"])
        self.assertEqual(self.require(report), report)
        with self.assertRaises(IE.InputEquivalenceError):
            self.require(legacy)
        with self.assertRaises(IE.InputEquivalenceError):
            IE.require_input_equivalent(report)
        wrong = copy.deepcopy(report)
        wrong["provenance_binding"]["candidate"]["execution_id"] = "c" * 64
        with self.assertRaises(IE.InputEquivalenceError):
            self.require(wrong)
        with self.assertRaises(IE.InputEquivalenceError):
            self.require(report, expected_run_id="c" * 64)
        changed_selection = copy.deepcopy(self.selection)
        changed_selection["oracle_keys"]["COMMAND"] = changed_selection["oracle_keys"]["RELEASES"]
        with self.assertRaises(IE.InputEquivalenceError):
            self.require(report, selection=changed_selection)
        relocated = dict(report, case_file="old/case.json", oracle_dir="old/options")
        self.assertEqual(self.require(relocated), relocated)

    def test_registered_successor_preserves_verified_predecessor_input_semantics(self):
        successor = self.root / "cases/ADV-ANA-001-FP112.json"
        shutil.copyfile(REPO / "fixtures/corpus/cases/ADV-ANA-001-FP112.json", successor)
        manifest, selection = verified_fixture(self.root, successor, self.oracle_dir,
                                               [self.candidate_output], [self.oracle_output])
        bound = IE.evaluate_verified_case_file(successor, self.oracle_dir, manifest, selection,
                                               search_roots=[self.root, REPO])
        legacy = IE.evaluate_reference_successor("ADV-ANA-001-FP112")
        self.assertEqual(bound["verdict"], IE.VERDICT_EQUIVALENT, bound["fields"][0])
        self.assertEqual(bound["fields"], legacy["fields"])
        self.assertIn("predecessor_case", bound["provenance_binding"]["oracle"]["artifacts"])

    def test_verified_cli_and_corpus_audit_emit_bound_report(self):
        selection_path = self.root / "selection.json"
        selection_path.write_text(json.dumps(self.selection), encoding="utf-8")
        output = self.root / "report.json"
        common = ["--case", "ADV-ANA-001", "--run-manifest", str(self.manifest),
                  "--selection", str(selection_path), "--search-root", str(self.root)]
        for command in (
                [str(REPO / "scripts/corpus/input_equivalence.py"), *common, "--case-file", str(self.case),
                 "--oracle-dir", str(self.oracle_dir), "--output", str(output)],
                [str(REPO / "scripts/corpus/audit_corpus_inputs.py"), *common, "--fixtures", str(self.root),
                 "--oracle-input-dir", str(self.oracle_dir), "--equivalence-output", str(output)]):
            result = subprocess.run([sys.executable, *command], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads(output.read_text())
            self.assertEqual(self.require(report), report)
            selection_path.write_text(json.dumps(dict(self.selection, run_id="c" * 64)))
            failed = subprocess.run([sys.executable, *command], capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(json.loads(output.read_text())["verdict"], IE.VERDICT_INTEGRITY_ERROR)
            selection_path.write_text(json.dumps(self.selection))

    def test_verified_mismatch_preserves_scientific_verdict(self):
        target = self.oracle_dir / "RELEASES"
        changed, _ = IE.GEN.set_namelist_key(target.read_text(), "MASS", "2048.0")
        target.write_text(changed, encoding="utf-8")
        self.manifest, self.selection = verified_fixture(
            self.root, self.case, self.oracle_dir, [self.candidate_output], [self.oracle_output])
        result = self.evaluate()
        self.assertEqual(result["verdict"], IE.VERDICT_MISMATCH)
        self.assertEqual(result["fields"], IE.evaluate_case_file(self.case, self.oracle_dir)["fields"])
        self.assertIn("provenance_binding", result)

    def test_wrong_run_candidate_oracle_swap_and_missing_artifact_fail_closed(self):
        controls = [dict(self.selection, run_id="c" * 64),
                    dict(self.selection, candidate_execution_id=self.selection["oracle_execution_id"],
                         oracle_execution_id=self.selection["candidate_execution_id"]),
                    dict(self.selection, oracle_keys={"case": self.selection["oracle_keys"]["case"]})]
        for selection in controls:
            with self.subTest(selection=selection):
                report = self.evaluate(selection)
                self.assertEqual(report["verdict"], IE.VERDICT_INTEGRITY_ERROR)
                self.assertNotIn("provenance_binding", report)

    def test_byte_mutation_stale_manifest_and_internally_valid_substitution(self):
        report = self.evaluate()
        self.assertEqual(report["verdict"], IE.VERDICT_EQUIVALENT)
        target = self.oracle_dir / "RELEASES"
        original = target.read_bytes()
        target.write_bytes(original + b" ")
        self.assertEqual(self.evaluate()["verdict"], IE.VERDICT_INTEGRITY_ERROR)
        with self.assertRaises(IE.InputEquivalenceError):
            self.require(report)
        # A new, internally consistent manifest for the changed file cannot authorize the old report.
        self.manifest, self.selection = verified_fixture(
            self.root, self.case, self.oracle_dir, [self.candidate_output], [self.oracle_output])
        self.assertEqual(self.evaluate()["verdict"], IE.VERDICT_EQUIVALENT)
        with self.assertRaises(IE.InputEquivalenceError):
            self.require(report)
        doc = json.loads(self.manifest.read_text())
        doc["run_id"] = "c" * 64
        self.manifest.write_text(json.dumps(doc))
        self.assertEqual(self.evaluate()["verdict"], IE.VERDICT_INTEGRITY_ERROR)


class EquivalentSyntheticTest(unittest.TestCase):
    def test_adv_ana_001_is_input_equivalent(self):
        case = load_case("ADV-ANA-001")
        report = IE.build_report("ADV-ANA-001", case, oracle_dir_for("ADV-ANA-001"))
        self.assertEqual(report["verdict"], IE.VERDICT_EQUIVALENT)
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["schema_id"], IE.REPORT_SCHEMA_ID)
        # Every required field contributes explicit evidence.
        ids = [f["field_id"] for f in report["fields"]]
        for required in IE.REQUIRED_FIELD_IDS:
            self.assertIn(required, ids)
        for field in report["fields"]:
            self.assertEqual(field["status"], "equivalent", field)
            self.assertTrue(field["detail"])
        # Conversions are named and recorded; #53 is referenced, not implemented.
        self.assertTrue(report["conversions"])
        self.assertEqual(report["provenance_dependency"]["owner"], "#53")
        inventory = next(field for field in report["fields"]
                         if field["field_id"] == IE.FIELD_RELEASE_SPECIES_INVENTORY)
        self.assertEqual(inventory["candidate"]["quantity_kg"], 1024.0)
        self.assertEqual(inventory["oracle"]["MASS_kg"], 1024.0)
        self.assertEqual(inventory["conversion"], "forward_mass_kg_identity:v1")
        # Downstream gate allows this report.
        IE.require_input_equivalent(report)

    def test_legacy_thousandfold_mass_fails_in_kg(self):
        case_id = "ADV-ANA-001"
        case = load_case(case_id)
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / case_id
            shutil.copytree(oracle_dir_for(case_id), folder)
            releases = folder / "RELEASES"
            text = releases.read_text(encoding="utf-8")
            mass = float(IE.GEN.namelist_value(text, "MASS"))
            updated, _ = IE.GEN.set_namelist_key(text, "MASS", f"{mass * 1000:.4E}")
            releases.write_text(updated, encoding="utf-8")
            report = IE.build_report(case_id, case, folder)
        self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
        inventory = next(field for field in report["fields"]
                         if field["field_id"] == IE.FIELD_RELEASE_SPECIES_INVENTORY)
        self.assertEqual(inventory["status"], "mismatch")
        self.assertEqual(inventory["candidate"]["quantity_kg"], 1024.0)
        self.assertEqual(inventory["oracle"]["MASS_kg"], 1024000.0)
        self.assertIn("candidate 1024 kg, oracle 1024000 kg", inventory["detail"])
        with self.assertRaises(IE.InputEquivalenceError):
            IE.require_input_equivalent(report)

    def test_duplicate_native_mass_fails_closed(self):
        case_id = "ADV-ANA-001"
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / case_id
            shutil.copytree(oracle_dir_for(case_id), folder)
            releases = folder / "RELEASES"
            text = releases.read_text(encoding="utf-8")
            releases.write_text(text.replace(" PARTS ", " MASS = 1.0240E+06,\n PARTS "),
                                encoding="utf-8")
            report = IE.build_report(case_id, load_case(case_id), folder)
        self.assertEqual(report["verdict"], IE.VERDICT_INTEGRITY_ERROR)
        self.assertEqual(field_status(report, IE.FIELD_RELEASE_SPECIES_INVENTORY), "integrity_error")

    def test_mass_mixing_ratio_cannot_use_forward_mass_mapping(self):
        case_id = "ADV-ANA-001"
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / case_id
            shutil.copytree(oracle_dir_for(case_id), folder)
            command = folder / "COMMAND"
            text = command.read_text(encoding="utf-8")
            updated, _ = IE.GEN.set_namelist_key(text, "IND_SOURCE", "2")
            command.write_text(updated, encoding="utf-8")
            report = IE.build_report(case_id, load_case(case_id), folder)
        self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
        self.assertEqual(field_status(report, IE.FIELD_RELEASE_SPECIES_INVENTORY), "mismatch")

    def test_historical_gram_report_cannot_authorize_scoring(self):
        case_id = "ADV-ANA-001"
        report = IE.build_report(case_id, load_case(case_id), oracle_dir_for(case_id))
        inventory = next(field for field in report["fields"]
                         if field["field_id"] == IE.FIELD_RELEASE_SPECIES_INVENTORY)
        inventory["conversion"] = "mass_kg_to_g:v1"
        with self.assertRaisesRegex(IE.InputEquivalenceError, "obsolete forward release mass conversion"):
            IE.require_input_equivalent(report)

    def test_wind_uni_002_is_not_demonstrated_for_turbulence_inputs(self):
        case = load_case("WIND-UNI-002")
        report = IE.build_report("WIND-UNI-002", case, oracle_dir_for("WIND-UNI-002"))
        self.assertEqual(report["verdict"], IE.VERDICT_NOT_DEMONSTRATED)
        self.assertEqual(
            field_status(report, IE.FIELD_METEOROLOGY_CANDIDATE_TRANSFORMATION),
            "not_demonstrated",
        )


class TimestepMismatchTest(unittest.TestCase):
    def test_lsynctime_mismatch_yields_mismatch(self):
        case = copy.deepcopy(load_case("WIND-UNI-002"))
        # Keep the case internally valid (multiples still hold) but contradict
        # the resolved COMMAND LSYNCTIME=300.
        case["oracle_command_overrides"]["lsynctime_s"] = 600
        case["output"]["sampling_interval_s"] = 600
        report = IE.build_report("WIND-UNI-002", case, oracle_dir_for("WIND-UNI-002"))
        self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
        self.assertEqual(field_status(report, IE.FIELD_TIMESTEP), "mismatch")


class OutputWindowMismatchTest(unittest.TestCase):
    def test_interval_mismatch_yields_mismatch(self):
        case = copy.deepcopy(load_case("WIND-UNI-002"))
        # 3600 stays a multiple of LSYNCTIME=300 and keeps averaging<=interval.
        case["output"]["interval_s"] = 3600
        report = IE.build_report("WIND-UNI-002", case, oracle_dir_for("WIND-UNI-002"))
        self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
        self.assertEqual(field_status(report, IE.FIELD_OUTPUT_WINDOWS), "mismatch")


class VerticalReferenceMismatchTest(unittest.TestCase):
    def test_release_height_mismatch_yields_mismatch(self):
        case = copy.deepcopy(load_case("ADV-ANA-001"))
        case["release"]["geometry"]["z_m"] = 200.0
        report = IE.build_report("ADV-ANA-001", case, oracle_dir_for("ADV-ANA-001"))
        self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
        self.assertEqual(field_status(report, IE.FIELD_RELEASE_VERTICAL_REF), "mismatch")


class MeteorologyIdentityMismatchTest(unittest.TestCase):
    def test_wind_component_mismatch_yields_mismatch(self):
        case = copy.deepcopy(load_case("ADV-ANA-001"))
        case["wind"]["u_m_s"] = 20.0
        report = IE.build_report("ADV-ANA-001", case, oracle_dir_for("ADV-ANA-001"))
        self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
        self.assertEqual(field_status(report, IE.FIELD_METEOROLOGY_IDENTITY), "mismatch")


class PhysicsSwitchMismatchTest(unittest.TestCase):
    def test_switch_mismatch_yields_mismatch(self):
        case = copy.deepcopy(load_case("WIND-UNI-002"))
        # Keep the case internally consistent (switches agree) but contradict
        # the resolved COMMAND LTURBULENCE=1.
        case["physics_switches"]["turbulence"] = False
        case["oracle_command_overrides"]["lturbulence"] = 0
        report = IE.build_report("WIND-UNI-002", case, oracle_dir_for("WIND-UNI-002"))
        self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
        self.assertEqual(field_status(report, IE.FIELD_PHYSICS_SWITCHES), "mismatch")

    def test_formulation_mismatch_yields_mismatch(self):
        case = copy.deepcopy(load_case("WIND-UNI-002"))
        case["oracle_command_overrides"]["ctl"] = 10.0
        report = IE.build_report("WIND-UNI-002", case, oracle_dir_for("WIND-UNI-002"))
        self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
        self.assertEqual(field_status(report, IE.FIELD_PHYSICS_FORMULATION), "mismatch")


class RepresentationDifferenceTest(unittest.TestCase):
    def test_declared_limitation_without_evidence_is_not_demonstrated(self):
        case = copy.deepcopy(load_case("ADV-ANA-001"))
        case["representation_differences"]["known_input_equivalence_limitations"] = [
            {
                "code": "INPUT_EQUIVALENCE_NOT_DEMONSTRATED",
                "description": "Synthetic test limitation without independent evidence.",
            }
        ]
        report = IE.build_report("ADV-ANA-001", case, oracle_dir_for("ADV-ANA-001"))
        self.assertEqual(report["verdict"], IE.VERDICT_NOT_DEMONSTRATED)
        self.assertEqual(
            field_status(report, IE.FIELD_REPRESENTATION_DIFFERENCES), "not_demonstrated"
        )

    def test_declared_species_physics_difference_is_not_demonstrated(self):
        case = load_case("WET-008")
        report = IE.build_report("WET-008", case, oracle_dir_for("WET-008"))
        self.assertEqual(report["verdict"], IE.VERDICT_NOT_DEMONSTRATED)
        self.assertEqual(
            field_status(report, IE.FIELD_SPECIES_PHYSICS_CONTRACT),
            "not_demonstrated",
        )


class IntegrityErrorTest(unittest.TestCase):
    def test_missing_oracle_dir_yields_integrity_error(self):
        case = load_case("ADV-ANA-001")
        with tempfile.TemporaryDirectory() as tmp:
            report = IE.build_report("ADV-ANA-001", case, Path(tmp) / "missing")
        self.assertEqual(report["verdict"], IE.VERDICT_INTEGRITY_ERROR)

    def test_missing_command_yields_integrity_error(self):
        case = load_case("ADV-ANA-001")
        with tempfile.TemporaryDirectory() as tmp:
            oracle = Path(tmp)
            (oracle / "RELEASES").write_text(
                (oracle_dir_for("ADV-ANA-001") / "RELEASES").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            (oracle / "OUTGRID").write_text(
                (oracle_dir_for("ADV-ANA-001") / "OUTGRID").read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            report = IE.build_report("ADV-ANA-001", case, oracle)
        self.assertEqual(report["verdict"], IE.VERDICT_INTEGRITY_ERROR)

    def test_malformed_manifest_yields_integrity_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "BAD-001.json"
            bad.write_text(json.dumps({"case_id": "BAD-001"}), encoding="utf-8")
            report = IE.evaluate_case_file(bad, oracle_dir_for("ADV-ANA-001"))
        self.assertEqual(report["verdict"], IE.VERDICT_INTEGRITY_ERROR)

    def test_case_id_mismatch_yields_integrity_error(self):
        case = load_case("ADV-ANA-001")
        report = IE.build_report("WIND-UNI-002", case, oracle_dir_for("WIND-UNI-002"))
        # Geometry/timing/etc. come from ADV-ANA-001 but are evaluated as
        # WIND-UNI-002: resolved inputs contradict the declared case.
        # Either MISMATCH or INTEGRITY_ERROR is fail-closed here; the
        # manifest-identity path via evaluate_case_file must be INTEGRITY_ERROR.
        self.assertIn(report["verdict"], (IE.VERDICT_MISMATCH, IE.VERDICT_INTEGRITY_ERROR))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "WIND-UNI-002.json"
            path.write_text(json.dumps(case), encoding="utf-8")
            ident = IE.evaluate_case_file(path, oracle_dir_for("WIND-UNI-002"))
        self.assertEqual(ident["verdict"], IE.VERDICT_INTEGRITY_ERROR)

    def test_malformed_oracle_number_yields_integrity_error(self):
        case = load_case("ADV-ANA-001")
        with tempfile.TemporaryDirectory() as tmp:
            oracle = Path(tmp) / "oracle"
            shutil.copytree(oracle_dir_for("ADV-ANA-001"), oracle)
            releases = oracle / "RELEASES"
            text = releases.read_text(encoding="utf-8")
            text = re.sub(r"(?m)^(\s*LON1\s*=\s*)[^,\n]+", r"\1not-a-number", text)
            releases.write_text(text, encoding="utf-8")
            report = IE.build_report("ADV-ANA-001", case, oracle)
        self.assertEqual(report["verdict"], IE.VERDICT_INTEGRITY_ERROR)
        self.assertEqual(
            field_status(report, IE.FIELD_RELEASE_GEOMETRY), "integrity_error"
        )

    def test_stale_input_derivation_yields_mismatch(self):
        case = load_case("ADV-ANA-001")
        with tempfile.TemporaryDirectory() as tmp:
            oracle = Path(tmp) / "oracle"
            shutil.copytree(oracle_dir_for("ADV-ANA-001"), oracle)
            derivation_path = oracle / "INPUT_DERIVATION.json"
            derivation = json.loads(derivation_path.read_text(encoding="utf-8"))
            derivation["particle_count"] += 1
            derivation_path.write_text(json.dumps(derivation), encoding="utf-8")
            report = IE.build_report("ADV-ANA-001", case, oracle)
        self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
        self.assertEqual(
            field_status(report, IE.FIELD_RELEASE_PARTICLE_COUNT), "mismatch"
        )

    def test_tampered_species_file_yields_mismatch(self):
        case = load_case("ADV-ANA-001")
        with tempfile.TemporaryDirectory() as tmp:
            oracle = Path(tmp) / "oracle"
            shutil.copytree(oracle_dir_for("ADV-ANA-001"), oracle)
            species = oracle / "SPECIES" / "SPECIES_024"
            species.write_text(
                species.read_text(encoding="utf-8") + "\n! tampered\n",
                encoding="utf-8",
            )
            report = IE.build_report("ADV-ANA-001", case, oracle)
        self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
        self.assertEqual(
            field_status(report, IE.FIELD_SPECIES_PHYSICS_CONTRACT), "mismatch"
        )


class EtexMiniTest(unittest.TestCase):
    def test_etex_mini_stays_not_demonstrated(self):
        case_path = REPO / "fixtures" / "corpus" / "cases" / "ETEX-MINI-013.json"
        report = IE.evaluate_case_file(case_path, oracle_dir_for("ETEX-MINI-013"))
        self.assertEqual(report["verdict"], IE.VERDICT_NOT_DEMONSTRATED)
        # Same canonical field surface as synthetic cases.
        ids = [f["field_id"] for f in report["fields"]]
        for required in IE.REQUIRED_FIELD_IDS:
            self.assertIn(required, ids)
        # The native release equals the declared 340 kg (#392).
        self.assertEqual(field_status(report, IE.FIELD_RELEASE_SPECIES_INVENTORY), "equivalent")
        # Known blockers are explicit, not silently normalized.
        self.assertEqual(
            field_status(report, IE.FIELD_REPRESENTATION_DIFFERENCES), "not_demonstrated"
        )
        self.assertEqual(
            field_status(report, IE.FIELD_VERTICAL_COORDINATE), "not_demonstrated"
        )
        # Downstream scoring must refuse this report.
        with self.assertRaises(IE.InputEquivalenceError):
            IE.require_input_equivalent(report)


    def test_thousandfold_etex_mass_is_a_mismatch(self):
        case_id = "ETEX-MINI-013"
        for factor in (1000, 0.001):
            with self.subTest(factor=factor), tempfile.TemporaryDirectory() as temp:
                folder = Path(temp) / case_id
                shutil.copytree(oracle_dir_for(case_id), folder)
                releases = folder / "RELEASES"
                updated, _ = IE.GEN.set_namelist_key(
                    releases.read_text(encoding="utf-8"), "MASS", f"{340 * factor:.4E}")
                releases.write_text(updated, encoding="utf-8")
                report = IE.build_report(case_id, load_case(case_id), folder)
                self.assertEqual(report["verdict"], IE.VERDICT_MISMATCH)
                self.assertEqual(field_status(report, IE.FIELD_RELEASE_SPECIES_INVENTORY), "mismatch")
                with self.assertRaises(IE.InputEquivalenceError):
                    IE.require_input_equivalent(report)


class DownstreamGateTest(unittest.TestCase):
    def test_gate_refuses_every_non_equivalent_state(self):
        base = IE.build_report(
            "ADV-ANA-001",
            load_case("ADV-ANA-001"),
            oracle_dir_for("ADV-ANA-001"),
        )
        states = (
            (IE.VERDICT_NOT_DEMONSTRATED, "not_demonstrated"),
            (IE.VERDICT_MISMATCH, "mismatch"),
            (IE.VERDICT_INTEGRITY_ERROR, "integrity_error"),
        )
        for verdict, field_status_value in states:
            with self.subTest(verdict=verdict):
                report = copy.deepcopy(base)
                report["verdict"] = verdict
                report["fields"][0]["status"] = field_status_value
                with self.assertRaises(IE.InputEquivalenceError) as ctx:
                    IE.require_input_equivalent(report)
                self.assertIn(verdict, str(ctx.exception))
        IE.require_input_equivalent(base, expected_case_id="ADV-ANA-001")

    def test_gate_rejects_malformed_report(self):
        with self.assertRaises(IE.InputEquivalenceError):
            IE.require_input_equivalent({"verdict": "PASS"})
        with self.assertRaises(IE.InputEquivalenceError):
            IE.require_input_equivalent({})

    def test_gate_rejects_forged_equivalent_verdict(self):
        with self.assertRaises(IE.InputEquivalenceError):
            IE.require_input_equivalent({"verdict": IE.VERDICT_EQUIVALENT})

    def test_gate_rejects_wrong_case(self):
        report = IE.build_report(
            "ADV-ANA-001",
            load_case("ADV-ANA-001"),
            oracle_dir_for("ADV-ANA-001"),
        )
        with self.assertRaises(IE.InputEquivalenceError):
            IE.require_input_equivalent(report, expected_case_id="WIND-UNI-002")


if __name__ == "__main__":
    unittest.main()
