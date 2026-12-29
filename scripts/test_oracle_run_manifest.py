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

from corpus.corpus_selection import load_index, oracle_fixture_case
from oracle_environment import committed_build
from oracle_reference import release_pin, resolve_reference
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
)

PROJECT = Path(__file__).resolve().parents[1]


class OracleRunManifestTest(unittest.TestCase):
    def setUp(self):
        self.selection = resolve_reference(root=PROJECT)

    def test_environment_inherits_all_registered_case_bindings(self):
        cases = load_index(PROJECT)["reference_successors"]
        self.assertEqual(len(cases), 6)
        for entry in cases:
            for selection in (self.selection, release_pin(root=PROJECT)):
                with self.subTest(case=entry["id"], environment=selection.environment):
                    require_successor_case(PROJECT, entry["id"], entry["predecessor"], selection)

    def test_corrected_pbl_cases_bind_directly_to_the_release_and_retired_ids_are_refused(self):
        index = load_index(PROJECT)
        release = release_pin(root=PROJECT)
        reference = json.loads(release.manifest_path.read_bytes())
        self.assertEqual(release.pinned_commit, self.selection.pinned_commit)
        for predecessor in ("PBL-STABLE-004", "PBL-NEUTRAL-005", "PBL-UNSTABLE-006"):
            current = f"{predecessor}-R2"
            with self.subTest(case=current):
                self.assertEqual(oracle_fixture_case(index, current), current)
                case = json.loads((PROJECT / f"fixtures/corpus/cases/{current}.json").read_bytes())
                profile = reference["execution_profile"]
                self.assertEqual(case["execution_profile"], {
                    "id": profile["id"], "version": profile["version"],
                    "manifest_path": release.manifest_path.relative_to(PROJECT).as_posix(),
                })
                with self.assertRaisesRegex(ValueError, "unregistered or ambiguous reference successor"):
                    require_successor_case(PROJECT, f"{predecessor}-FP112", current, self.selection)

    def test_successor_rejects_foreign_base_and_changed_physics(self):
        read_bytes = Path.read_bytes
        for path, key, value, message in (
                (self.selection.manifest_path, "base_manifest",
                 {"path": "reference/flexpart-11.1.json", "sha256": "0" * 64}, "foreign base manifest"),
                (PROJECT / "fixtures/corpus/cases/ADV-ANA-001-FP112.json", "physics_switches", {}, "physical input changed")):
            document = json.loads(read_bytes(path))
            document[key] = value

            def changed_read(current):
                return json.dumps(document).encode() if current == path else read_bytes(current)
            with patch.object(Path, "read_bytes", changed_read), self.assertRaisesRegex(ValueError, message):
                require_successor_case(PROJECT, "ADV-ANA-001-FP112", "ADV-ANA-001", self.selection)

    def test_seed_instrument_requires_the_admitted_build(self):
        committed = committed_build(self.selection.environment)
        build = json.loads(committed.read_bytes())
        admission = json.loads((PROJECT / ENVIRONMENT_ADMISSION).read_bytes())
        self.assertEqual(admission["pristine_build_sha256"], digest(committed))
        proof = PROJECT / "fixtures/corpus/proofs/flexpart-11.2-stochastic-v1/report.json"
        earlier = json.loads(proof.read_bytes())["instrument_build"]
        with tempfile.TemporaryDirectory() as directory:
            # A rebuild differs from the committed receipt in its log and script hashes only.
            metadata = Path(directory) / "build.json"
            metadata.write_text(json.dumps(dict(build, build_log_sha256="0" * 64)))
            instrument = {"identity": {**earlier["identity"],
                                       "pristine_build_sha256": digest(metadata),
                                       "pristine_executable_sha256": build["oracle_executable_sha256"],
                                       "docker_image_id": build["identity"]["docker_image_id"]},
                          "oracle_executable_sha256": admission["instrument_executable_sha256"]}
            require_instrument_environment(PROJECT, self.selection)
            require_instrument_environment(PROJECT, self.selection, metadata, build)
            require_instrument_environment(PROJECT, self.selection, metadata, build, instrument)
            with self.assertRaisesRegex(ValueError, "another parent build"):
                require_instrument_environment(PROJECT, self.selection, metadata, build, earlier)
            changed = {**instrument, "oracle_executable_sha256": "0" * 64}
            with self.assertRaisesRegex(ValueError, "not qualified"):
                require_instrument_environment(PROJECT, self.selection, metadata, build, changed)
            other = dict(build, artifacts_sha256=dict(build["artifacts_sha256"], **{"advance_mod.o": "0" * 64}))
            with self.assertRaisesRegex(ValueError, "qualified artifacts_sha256"):
                require_instrument_environment(PROJECT, self.selection, metadata, other)
        for selection in (dataclasses.replace(self.selection, environment="unlisted"), release_pin(root=PROJECT)):
            with self.assertRaisesRegex(ValueError, "not qualified"):
                require_instrument_environment(PROJECT, selection)
        from oracle_seedable_release import release, contract
        _, patch_path = contract(PROJECT, self.selection)
        sha256 = release.sha256
        with patch.object(release, "sha256", side_effect=lambda path: "0" * 64 if path == patch_path else sha256(path)):
            with self.assertRaisesRegex(ValueError, "contract or patch"):
                require_instrument_environment(PROJECT, self.selection)

    def test_reference_successor_rejects_wrong_predecessor_and_revision(self):
        for predecessor, selection in (("WIND-UNI-002", self.selection),
                                       ("ADV-ANA-001", dataclasses.replace(self.selection, version="11.1"))):
            with self.assertRaises(ValueError):
                require_successor_case(PROJECT, "ADV-ANA-001-FP112", predecessor, selection)

    def runtime_contract(self):
        path = Path(__file__).resolve().parents[1] / "reference/flexpart-11.2.json"
        profile = json.loads(path.read_text(encoding="utf-8"))["execution_profile"]
        return path, profile["runtime_environment"].copy()

    def test_runtime_profile_accepts_canonical_settings(self):
        path, environment = self.runtime_contract()
        report = validate_runtime_profile(path, environment)
        self.assertEqual(report["status"], "RUNTIME_SETTINGS_VERIFIED_ONLY")
        self.assertEqual(report["runtime_environment"], environment)
        self.assertEqual(report["reference_manifest_sha256"], digest(path))

    def test_profile_id_and_manifest_hash_are_recorded_and_manifest_hash(self):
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


if __name__ == "__main__":
    unittest.main()
