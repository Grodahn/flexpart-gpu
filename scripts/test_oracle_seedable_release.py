"""Focused #323 stochastic identity, source-scope and provenance controls."""
import copy
import dataclasses
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import oracle_seedable_release as seedable
from oracle_reference import release_pin
from audit_oracle_stochastic_11_2 import native_view
from write_oracle_run_manifest import provenance, validate_runtime_profile
from oracle_build_cache import sha256

ROOT = Path(__file__).resolve().parents[1]


class StochasticReleaseTests(unittest.TestCase):
    def test_contract_and_distinct_initialization_domain(self):
        selection = release_pin(root=ROOT)
        contract, patch = seedable.contract(ROOT, selection)
        self.assertTrue(patch.is_file())
        self.assertEqual(contract["canonical_identity"]["maximum"], 80)
        proof = seedable.state_proof()
        self.assertEqual(len(proof), 3 * 81)
        self.assertEqual(len(set(proof.values())), len(proof))
        with self.assertRaises(ValueError):
            seedable.contract(ROOT, dataclasses.replace(selection, version="11.1"))
        with self.assertRaises(ValueError):
            seedable.contract(ROOT, dataclasses.replace(selection, pinned_commit="0" * 40))

    def test_invalid_spellings_and_state_marker(self):
        for value in ("", "0", "81", "-1", "+1", "01", " 1", "1 ", "abc", True, 1.0):
            with self.subTest(value=value), self.assertRaises(ValueError):
                seedable.requested_state(value)
        self.assertEqual(seedable.requested_state(None)["rannumb_table_idummy"], -320)
        self.assertEqual(seedable.requested_state("80")["iseed1"], [-87])
        log = "VALIDATION_RNG_INITIAL_STATE -10 -91 -323\n"
        self.assertEqual(seedable.verify_applied(log, "3")["requested_identity"], 3)
        for forged in ("", log + log, log.replace("-323", "-320")):
            with self.assertRaises(ValueError):
                seedable.verify_applied(forged, "3")
        with self.assertRaises(ValueError):
            seedable.verify_applied(log, "4")

    def test_first_version_is_unchanged(self):
        # The qualified #323 bytes: the second version is additive.
        self.assertEqual(sha256(ROOT / seedable.CONTRACT),
                         "61feeb3a1b764f3ac3ee79e721fcdeb44e6f6c69f626974ae7d9b13098a07fc4")
        self.assertEqual(sha256(ROOT / "reference/flexpart-11.2-seedable.patch"),
                         "681f093169a73481d0cd3401a9f90b9d06b13e33bd444550051d2958cde07a73")
        first = (ROOT / "reference/flexpart-11.2-seedable.patch").read_bytes()
        second = (ROOT / "reference/flexpart-11.2-seedable-v2.patch").read_bytes()
        self.assertTrue(second.startswith(first))
        self.assertEqual(second[len(first):].count(b"diff --git"), 1)

    def test_release_seed_is_injective_over_the_finite_domain(self):
        contract, _ = seedable.contract(ROOT, release_pin(root=ROOT), 2)
        self.assertEqual(contract["derivation_mapping"]["release_idummy"], "-(7+S)")
        states = [seedable.requested_state(value, 2) for value in [None, *range(1, 81)]]
        self.assertEqual([state["release_idummy"] for state in states], [-7 - offset for offset in range(81)])
        for value, state in zip([None, *range(1, 81)], states):
            del state["release_idummy"]
            self.assertEqual(state, seedable.requested_state(value))
        # ETEX draws x, y, class and z for each of its 10,000 particles.
        self.assertEqual(seedable.release_state_proof(40000), 81 * 40040)
        with self.assertRaises(ValueError):
            seedable.requested_state("81", 2)

    def test_release_seed_must_be_reported_by_the_second_version_only(self):
        initial, applied = "VALIDATION_RNG_INITIAL_STATE -10 -91 -323\n", "VALIDATION_RNG_RELEASE_STATE -10\n"
        self.assertEqual(seedable.verify_applied(initial + applied, "3", 2)["release_idummy"], -10)
        for log in (initial, initial + applied * 2, initial + applied.replace("-10", "-7")):
            with self.subTest(log), self.assertRaisesRegex(ValueError, "release seed"):
                seedable.verify_applied(log, "3", 2)
        with self.assertRaisesRegex(ValueError, "release seed"):
            seedable.verify_applied(initial + applied, "3")

    def test_each_version_may_change_only_its_own_build_products(self):
        original = dict.fromkeys(("random_mod.o", "FLEXPART.o", "initialise_mod.o", "advance_mod.o"), "a")
        first = {**original, "random_mod.o": "b", "FLEXPART.o": "b"}
        second = {**first, "initialise_mod.o": "b"}
        self.assertEqual(seedable.changed_products(first, original, 1), {"random_mod.o", "FLEXPART.o"})
        self.assertEqual(len(seedable.changed_products(second, original, 2)), 3)
        for artifacts, version in ((second, 1), (first, 2), ({**second, "advance_mod.o": "b"}, 2)):
            with self.subTest(version=version), self.assertRaises(ValueError):
                seedable.changed_products(artifacts, original, version)

    def test_source_diff_rejects_unexpected_file(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            before = "a src/FLEXPART.f90\nb src/random_mod.f90\nc src/advance_mod.f90\n"
            after = "d src/FLEXPART.f90\ne src/random_mod.f90\nc src/advance_mod.f90\n"
            (path / "source-before.sha256").write_text(before)
            (path / "source-after.sha256").write_text(after)
            self.assertEqual(set(seedable.verify_source_changes(path)), seedable.PATCH_FILES)
            (path / "source-after.sha256").write_text(after.replace("c src/", "f src/"))
            with self.assertRaises(ValueError):
                seedable.verify_source_changes(path)

    def test_runtime_profile_rejects_changed_thread_count(self):
        selection = release_pin(root=ROOT)
        env = json.loads(selection.manifest_path.read_bytes())["execution_profile"]["runtime_environment"]
        self.assertEqual(validate_runtime_profile(selection.manifest_path, env)["execution_profile"]["id"],
                         "flexpart-11.2-single-thread")
        env["OMP_NUM_THREADS"] = "2"
        with self.assertRaisesRegex(ValueError, "OMP_NUM_THREADS"):
            validate_runtime_profile(selection.manifest_path, env)

    def test_case_api_refuses_ambiguous_request_before_build(self):
        command = [sys.executable, str(ROOT / "scripts/write_oracle_run_manifest.py"),
                   "qualified-corpus", "--case", "WIND-UNI-002",
                   "--build-status", "missing.json", "--run-directory", "unused",
                   "--evidence", "unused"]
        for args, message in ((["--seed=3"], "seed is permitted"),
                              (["--seedable-mode", "identity"], "missing requested"),
                              (["--seedable-mode", "identity", "--seed=81"], "outside qualified range"),
                              (["--seedable-mode", "default", "--seed=1"], "seed is permitted")):
            result = subprocess.run(command + args, capture_output=True, text=True, cwd=ROOT)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(message, result.stderr)

    def test_versioned_original_execution_receipts(self):
        proof = ROOT / "fixtures/corpus/proofs/flexpart-11.2-stochastic-v1"
        report = json.loads((proof / "report.json").read_bytes())
        self.assertEqual(report["verdict"], "STOCHASTIC_EXECUTION_IDENTITY_QUALIFIED")
        self.assertEqual(report["contract_sha256"], sha256(ROOT / seedable.CONTRACT))
        # Recorded producer: the audit script as of revision 9634d1b0.
        self.assertEqual(report["audit_script_sha256"],
                         "df36e29ccb962106e3badbb78088830003b042959b996b8320fe29eb8f82eacb")
        self.assertEqual(report["netcdf_reader_sha256"], sha256(ROOT / "scripts/corpus/inspect_oracle_netcdf.py"))
        self.assertEqual(report["netcdf_inspection_sha256"], sha256(proof / "native-netcdf.json"))
        self.assertEqual(len(report["runs"]), 25)
        self.assertEqual(len(report["invalid_identity_rejections"]), 10)
        self.assertTrue(all(r["exit_code"] == 1 for r in report["invalid_identity_rejections"]))
        self.assertEqual(len({r["path"] for r in report["runs"]}), 25)
        self.assertEqual(report["distinct_initial_state_table_sha256"], seedable.state_proof())
        for run in report["runs"]:
            receipt = run["receipt"]
            provenance.verify_manifest_integrity(receipt)
            record, = receipt["executions"]
            self.assertEqual(record["oracle_revision"], report["reference"])
            self.assertEqual(record["oracle_profile"], {"id": "flexpart-11.2-single-thread", "version": 1})
            self.assertEqual(record["outputs_sha256"][f"{run['case']}/oracle_summary.json"],
                             run["summary_sha256"])
            for name, digest in run["raw"].items():
                self.assertEqual(record["outputs_sha256"][f"{run['case']}/raw/{name}"], digest)
            if record["oracle_kind"] == seedable.KIND:
                self.assertEqual(record["oracle_strategy"]["applied_state"],
                                 seedable.requested_state(run["seed"]))
                self.assertEqual(record["oracle_executable_sha256"],
                                 report["instrument_build"]["oracle_executable_sha256"])
            else:
                self.assertIsNone(record["oracle_strategy"])
                self.assertEqual(record["oracle_executable_sha256"],
                                 report["pristine_build"]["oracle_executable_sha256"])
        rejection = json.loads((proof / "revision-rejection.json").read_bytes())
        self.assertNotEqual(rejection["actual_revision"], rejection["expected_revision"])
        self.assertNotEqual(rejection["exit_code"], 0)

    def test_native_history_is_only_excluded_attribute(self):
        data = {"attributes": {
            "history": {"bytes": b"2026-12-17 01:02 +0000  created by root on abc".hex()},
            "scientific": {"bytes": "abcd"}}, "variables": {"x": {"values_sha256": "abc"}}}
        normalized, history = native_view(data)
        self.assertEqual(normalized["attributes"], {"scientific": {"bytes": "abcd"}})
        self.assertEqual(normalized["variables"], data["variables"])
        invalid = copy.deepcopy(data)
        invalid["attributes"]["history"]["bytes"] = b"unexpected history".hex()
        with self.assertRaises(ValueError):
            native_view(invalid)


if __name__ == "__main__":
    unittest.main()
