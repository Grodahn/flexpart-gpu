"""Fail-closed checks for the oracle run provenance writer."""

import json
import dataclasses
from unittest.mock import patch
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

# The existing technical gate invokes this module directly. Include the
# 11.2 original-receipt regressions without modifying its frozen workflow.
from test_oracle_seedable_release import StochasticReleaseTests

from write_oracle_run_manifest import (
    adapter_line,
    artifacts,
    digest,
    meteorology_contract_identity,
    meteorology_input_provenance,
    validate_runtime_profile,
    require_successor_case,
    require_instrument_environment,
    ENVIRONMENT_ADMISSION,
    resolve_reference,
)


class OracleRunManifestTest(unittest.TestCase):
    def test_registered_reference_successor_preserves_physical_case(self):
        project = Path(__file__).resolve().parents[1]
        selection = resolve_reference("target", root=project)
        require_successor_case(project, "ADV-ANA-001-FP112", "ADV-ANA-001", selection)

    def test_modern_environment_inherits_all_registered_case_bindings(self):
        project = Path(__file__).resolve().parents[1]
        modern = resolve_reference("target", root=project, environment="resolute-eccodes-2.34.1")
        cases = json.loads((project / "fixtures/corpus/corpus.json").read_bytes())["reference_successors"]
        self.assertEqual(len(cases), 8)
        for entry in cases:
            with self.subTest(case=entry["id"]):
                require_successor_case(project, entry["id"], entry["predecessor"], modern)

    def test_modern_successor_rejects_foreign_base_and_changed_physics(self):
        project = Path(__file__).resolve().parents[1]
        modern = resolve_reference("target", root=project, environment="resolute-eccodes-2.34.1")
        read_bytes = Path.read_bytes
        for path, key, value, message in (
                (modern.manifest_path, "base_manifest", {"path": "reference/flexpart-11.1.json", "sha256": "0" * 64},
                 "not derived from the selected pin"),
                (project / "fixtures/corpus/cases/ADV-ANA-001-FP112.json", "physics_switches", {}, "physical input changed")):
            document = json.loads(read_bytes(path))
            document[key] = value
            def changed_read(current):
                return json.dumps(document).encode() if current == path else read_bytes(current)
            with patch.object(Path, "read_bytes", changed_read), self.assertRaisesRegex(ValueError, message):
                require_successor_case(project, "ADV-ANA-001-FP112", "ADV-ANA-001", modern)

    def test_seed_instrument_environment_admission_rejects_cross_profile_builds(self):
        project = Path(__file__).resolve().parents[1]
        jammy = resolve_reference("target", root=project)
        modern = resolve_reference("target", root=project, environment="resolute-eccodes-2.34.1")
        matrix = json.loads((project / "docs/environment-impact-360/matrix.json").read_bytes())
        paths = {name: project / matrix["receipts"][name]["path"] for name in ("build-318", "build-358")}
        old, new = (json.loads(paths[key].read_bytes()) for key in ("build-318", "build-358"))
        instrument_old = json.loads((project / "fixtures/corpus/proofs/flexpart-11.2-stochastic-v1/report.json").read_bytes())["instrument_build"]
        admission = json.loads((project / ENVIRONMENT_ADMISSION).read_bytes())
        instrument_new = {"identity": {**instrument_old["identity"],
                          "pristine_build_sha256": admission["pristine_build_sha256"],
                          "pristine_executable_sha256": admission["pristine_executable_sha256"],
                          "docker_image_id": new["identity"]["docker_image_id"]},
                          "oracle_executable_sha256": admission["instrument_executable_sha256"]}
        require_instrument_environment(project, modern, paths["build-358"], new, instrument_new)
        require_instrument_environment(project, jammy, paths["build-318"], old, instrument_old)
        for selection, path, build, instrument in (
                (modern, paths["build-358"], new, instrument_old),
                (jammy, paths["build-318"], old, instrument_new),
                (modern, paths["build-318"], old, instrument_old),
                (jammy, paths["build-358"], new, instrument_new)):
            with self.subTest(environment=selection.environment), self.assertRaises(ValueError):
                require_instrument_environment(project, selection, path, build, instrument)
        with self.assertRaisesRegex(ValueError, "not qualified"):
            require_instrument_environment(project, dataclasses.replace(modern, environment="unlisted"))
        changed = {**instrument_new, "oracle_executable_sha256": "0" * 64}
        with self.assertRaisesRegex(ValueError, "not qualified"):
            require_instrument_environment(project, modern, paths["build-358"], new, changed)
        from oracle_seedable_release import release, contract
        _, patch_path = contract(project, modern)
        sha256 = release.sha256
        with patch.object(release, "sha256", side_effect=lambda path: "0" * 64 if path == patch_path else sha256(path)):
            with self.assertRaisesRegex(ValueError, "contract or patch"):
                require_instrument_environment(project, modern)

    def test_reference_successor_rejects_wrong_predecessor_and_revision(self):
        project = Path(__file__).resolve().parents[1]
        selection = resolve_reference("target", root=project)
        with self.assertRaises(ValueError):
            require_successor_case(project, "ADV-ANA-001-FP112", "WIND-UNI-002", selection)
        historical = resolve_reference("historical", version="11.1", root=project)
        with self.assertRaises(ValueError):
            require_successor_case(project, "ADV-ANA-001-FP112", "ADV-ANA-001", historical)

    def runtime_contract(self):
        path = Path(__file__).resolve().parents[1] / "reference/flexpart-11.1.json"
        profile = json.loads(path.read_text(encoding="utf-8"))["execution_profile"]
        return path, profile["runtime_environment"].copy()

    def test_runtime_profile_accepts_canonical_settings(self):
        path, environment = self.runtime_contract()
        report = validate_runtime_profile(path, environment)
        self.assertEqual(report["status"], "RUNTIME_SETTINGS_VERIFIED_ONLY")
        self.assertEqual(report["runtime_environment"], environment)
        self.assertEqual(report["reference_manifest_sha256"], digest(path))

    def test_selected_target_uses_its_own_profile_and_manifest_hash(self):
        path = Path(__file__).resolve().parents[1] / "reference/flexpart-11.2.json"
        pin = json.loads(path.read_bytes())
        environment = pin["execution_profile"]["runtime_environment"]
        report = validate_runtime_profile(path, environment)
        self.assertEqual(report["execution_profile"], {"id": "flexpart-11.2-single-thread", "version": 1})
        self.assertEqual(report["reference_manifest_sha256"], digest(path))
        with tempfile.TemporaryDirectory() as directory:
            wrong = Path(directory) / "wrong.json"
            pin["execution_profile"]["id"] = "flexpart-11.1-single-thread"
            wrong.write_text(json.dumps(pin))
            with self.assertRaisesRegex(ValueError, "unsupported"):
                validate_runtime_profile(wrong, environment)

    def test_runtime_profile_rejects_every_missing_or_changed_setting(self):
        path, canonical = self.runtime_contract()
        for key in canonical:
            for replacement in (None, "changed"):
                with self.subTest(setting=key, replacement=replacement):
                    environment = canonical.copy()
                    if replacement is None:
                        del environment[key]
                    else:
                        environment[key] = replacement
                    with self.assertRaisesRegex(ValueError, key):
                        validate_runtime_profile(path, environment)

    def test_runtime_profile_rejects_uncontracted_runtime_overrides(self):
        path, environment = self.runtime_contract()
        environment["GOMP_CPU_AFFINITY"] = "0"
        with self.assertRaisesRegex(ValueError, "uncontracted"):
            validate_runtime_profile(path, environment)

    def test_runtime_profile_cli_rejects_changed_threads(self):
        path, canonical = self.runtime_contract()
        environment = {
            key: value for key, value in os.environ.items()
            if not key.startswith(("OMP_", "GOMP_", "KMP_"))
        }
        environment.update(canonical)
        cli = [sys.executable, str(Path(__file__).with_name("write_oracle_run_manifest.py")),
               "check-runtime-profile", "--oracle-manifest", str(path)]
        accepted = subprocess.run(cli, env=environment, capture_output=True, text=True)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        environment["OMP_NUM_THREADS"] = "2"
        rejected = subprocess.run(cli, env=environment, capture_output=True, text=True)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("OMP_NUM_THREADS", rejected.stderr)
        self.assertEqual(rejected.stdout, "")

    def test_runtime_profile_rejects_incomplete_contract(self):
        path, _ = self.runtime_contract()
        reference = json.loads(path.read_text(encoding="utf-8"))
        del reference["execution_profile"]["runtime_environment"]["OMP_DYNAMIC"]
        with tempfile.TemporaryDirectory() as directory:
            incomplete = Path(directory) / "reference.json"
            incomplete.write_text(json.dumps(reference), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "incomplete"):
                validate_runtime_profile(incomplete, {})

    def test_meteorology_contract_identity_reads_checked_in_schema(self):
        checkout = Path(__file__).resolve().parents[1]
        identity = meteorology_contract_identity(checkout)
        self.assertEqual(identity["schema_id"], "flexpart-gpu.canonical-meteorology")
        self.assertEqual(identity["schema_version"], 1)
        source = checkout / "fixtures/meteorology/synthetic-v1.json"
        self.assertEqual(identity["identity_source_sha256"], digest(source))

    def test_meteorology_contract_identity_fails_closed_when_missing_or_malformed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / "fixtures/meteorology/synthetic-v1.json"
            with self.assertRaisesRegex(ValueError, "missing"):
                meteorology_contract_identity(root)

            fixture.parent.mkdir(parents=True)
            fixture.write_text("{not json", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "malformed"):
                meteorology_contract_identity(root)

            fixture.write_text(json.dumps({"schema": {"id": "", "version": 0}}),
                               encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "id"):
                meteorology_contract_identity(root)

    def test_meteorology_input_provenance_distinguishes_runtime_binding(self):
        checkout = Path(__file__).resolve().parents[1]
        contract = meteorology_contract_identity(checkout)

        unbound = meteorology_input_provenance([], contract)
        self.assertEqual(unbound["status"], "NOT_BOUND_TO_RUN")
        self.assertEqual(unbound["inputs"], {})

        source = checkout / "fixtures/meteorology/synthetic-v1.json"
        bound = meteorology_input_provenance([source], contract)
        self.assertEqual(bound["status"], "BOUND_TO_CANONICAL_INPUTS")
        record = bound["inputs"][str(source.resolve())]
        self.assertEqual(record["sha256"], digest(source))
        self.assertEqual(record["schema_id"], contract["schema_id"])
        self.assertEqual(record["schema_version"], contract["schema_version"])

    def test_meteorology_input_provenance_rejects_schema_mismatch(self):
        contract = {
            "schema_id": "flexpart-gpu.canonical-meteorology",
            "schema_version": 1,
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "snapshot.json"
            path.write_text(json.dumps({
                "schema": {
                    "id": "flexpart-gpu.canonical-meteorology",
                    "version": 2,
                }
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "schema mismatch"):
                meteorology_input_provenance([path], contract)

    def test_meteorology_input_provenance_rejects_missing_or_malformed_input(self):
        contract = {
            "schema_id": "flexpart-gpu.canonical-meteorology",
            "schema_version": 1,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            missing = root / "missing.json"
            with self.assertRaisesRegex(ValueError, "missing"):
                meteorology_input_provenance([missing], contract)

            malformed = root / "malformed.json"
            malformed.write_text("{broken", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "malformed"):
                meteorology_input_provenance([malformed], contract)

    def test_artifacts_hash_each_file_in_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "a").write_bytes(b"first")
            subdir = root / "sub"
            subdir.mkdir()
            (subdir / "b").write_bytes(b"second")
            result = artifacts([root])
            self.assertEqual(result[str((root / "a").resolve())], digest(root / "a"))
            self.assertEqual(len(result), 2)

    def test_missing_artifact_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "missing or empty"):
                artifacts([Path(directory) / "missing"])

    def test_adapter_record_must_be_unambiguous(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "candidate.log"
            path.write_text("[INFO] wgpu adapter: WARP (Dx12, Cpu)\n")
            self.assertIn("WARP", adapter_line(path))
            path.write_text("no adapter\n")
            with self.assertRaisesRegex(ValueError, "unambiguous"):
                adapter_line(path)


# Discover #324 retained-reference controls through the existing CI invocation.
from test_check_corpus_reference_11_2 import ReferenceIntegrityTests

# Discover the #322 physics-successor controls through the same invocation.
sys.path.append(str(Path(__file__).resolve().parent / "transport"))
from test_oracle_physics_index import PhysicsIndexTests  # noqa: E402
from test_oracle_release_probe import ProbeRunnerTests  # noqa: E402
from test_generate_settling_oracle_v2 import SettlingOracleV2Tests  # noqa: E402
from test_oracle_source_retrace import MapRangeTests, SuccessorAuditTests  # noqa: E402
from test_check_mass_ledger_reference import MassLedgerSuccessorTests  # noqa: E402
from test_regenerate_top_boundary_11_2 import TopBoundaryV3Tests  # noqa: E402

# Discover the #320 M1 11.2 handoff admission and negative controls the same way.
sys.path.append(str(Path(__file__).resolve().parent / "corpus"))
from test_m1_reference_11_2 import M1Reference112Tests  # noqa: E402

from test_check_regression_ledger import RegressionLedgerTests  # noqa: E402
from test_check_regression_consolidation import RegressionConsolidationTests  # noqa: E402
from test_check_environment_impact import EnvironmentImpactTests  # noqa: E402
from test_check_environment_qualification import EnvironmentQualificationTests  # noqa: E402
from test_modern_recipe_receipt import ModernRecipeReceiptTests  # noqa: E402

# Discover the #333 (321-B) 11.2 reference integrity and negative controls the same way.
sys.path.append(str(Path(__file__).resolve().parent / "interpolation"))
from test_met_b_11_2 import MetB112NegativeControls, MetB112References  # noqa: E402

# Discover the #334 precipitation 11.2 reference and negative controls the same way.
sys.path.append(str(Path(__file__).resolve().parent / "precipitation"))
from test_met_c_11_2 import MetC112NegativeControls, MetC112References  # noqa: E402

# Discover the #357 GRIB2 producer/reader matrix and its negative controls the same way.
from test_grib2_matrix_357 import Grib2MatrixNegativeControls, Grib2MatrixReferences  # noqa: E402

# Discover the #321 meteorology reference index lock and its negative controls the same way.
from test_check_meteorology_reference_11_2 import MeteorologyReferenceIndexTests  # noqa: E402

# Discover the #358 modern oracle environment evidence and negative controls the same way.
from test_oracle_environment import (  # noqa: E402
    EnvironmentBuildTests, EnvironmentEvidenceTests, EnvironmentImageLockTests, EnvironmentSelectionTests,
    EnvironmentWeatherTests,
)

# Discover the #359 modern flex_extract producer evidence and negative controls the same way.
from test_flex_extract_environment import FlexExtractControlTests, FlexExtractEvidenceTests  # noqa: E402

if __name__ == "__main__":
    unittest.main()
