#!/usr/bin/env python3
"""Fail-closed controls for the retained 11.2 original and its paired binding (#379)."""

import json
import subprocess
import sys
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest import mock
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE))

import input_equivalence  # noqa: E402
import retained_original  # noqa: E402

CASE = "ADV-ANA-001-FP112"
REVISION = "a" * 40
STOCHASTIC = next(entry["id"] for entry in json.loads(
    (REPO / "fixtures/corpus/corpus.json").read_text(encoding="utf-8"))["reference_successors"]
    if entry["id"] != CASE)


class RetainedOriginalTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.run_dir = Path(directory.name)
        self.oracle = self.run_dir / "oracle"
        self.candidate = self.run_dir / "candidate"
        self.executable = self.run_dir / "corpus-run"
        self.executable.write_bytes(b"candidate executable")

    def write_seed(self, index=0, **changes):
        path = self.candidate / CASE / f"seed_{index:03d}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "case_id": CASE, "candidate_revision": REVISION, "seed_index": index,
            "adapter": "fixture-adapter", "philox_key": [0, 0],
            "philox_counter": [0, 0, 0, 0], **changes}))

    def build(self):
        with mock.patch.object(retained_original, "candidate_revision",
                               return_value=(REVISION, False)):
            return retained_original.build_manifest(
                REPO, CASE, self.oracle, self.candidate, self.executable, [])

    def compare(self, *extra):
        return subprocess.run(
            [sys.executable, str(HERE / "compare_corpus.py"), "--case", CASE,
             "--candidate-dir", str(self.candidate), "--oracle-dir", str(self.oracle),
             "--output", str(self.run_dir / "report.json"), *extra],
            capture_output=True, text=True, check=False)

    def test_stage_copies_the_verified_original_once(self):
        result = retained_original.stage(REPO, CASE, self.oracle)
        self.assertEqual(result["flexpart_version"], "11.2")
        retained_original.require_staged(REPO, CASE, self.oracle / CASE)
        with self.assertRaises(FileExistsError):
            retained_original.stage(REPO, CASE, self.oracle)

    def test_other_cases_have_no_retained_deterministic_original(self):
        for case_id in ("ADV-ANA-001", STOCHASTIC, "UNKNOWN"):
            with self.subTest(case_id=case_id), self.assertRaisesRegex(ValueError, "no retained"):
                retained_original.stage(REPO, case_id, self.oracle)

    def test_changed_missing_or_additional_staged_file_is_rejected(self):
        retained_original.stage(REPO, CASE, self.oracle)
        header = self.oracle / CASE / "raw" / "header"
        original = header.read_bytes()
        extra = self.oracle / CASE / "raw" / "extra"
        for change in (lambda: header.write_bytes(original + b"x"), header.unlink,
                       lambda: extra.write_bytes(b"x")):
            change()
            with self.assertRaisesRegex(ValueError, "differs"):
                retained_original.require_staged(REPO, CASE, self.oracle / CASE)
            header.write_bytes(original)
        extra.unlink()
        retained_original.require_staged(REPO, CASE, self.oracle / CASE)

    def test_manifest_keeps_the_original_execution_unchanged(self):
        retained_original.stage(REPO, CASE, self.oracle)
        self.write_seed()
        manifest = self.build()
        receipt = json.loads((self.oracle / CASE / "run_manifest.json").read_bytes())
        by_role = {record["role"]: record for record in manifest["executions"]}
        self.assertEqual(by_role["oracle"], receipt["executions"][0])
        self.assertEqual(manifest["oracle"], receipt["oracle"])
        self.assertEqual(by_role["candidate"]["case_id"], CASE)
        self.assertEqual(manifest["attribution"]["state"], "VERIFIED")

    def test_bound_report_verifies_the_actual_retained_pair(self):
        retained_original.stage(REPO, CASE, self.oracle)
        archive = self.run_dir / "archive"
        retained_original.materialize_archive(REPO, CASE, archive)
        self.write_seed()
        with mock.patch.object(retained_original, "candidate_revision", return_value=(REVISION, False)):
            manifest, selection = retained_original.build_bound_producer(
                REPO, CASE, self.oracle, self.candidate, self.executable, archive)
        manifest_path = self.run_dir / "producer.json"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        options = archive / CASE / "options"
        case = REPO / f"fixtures/corpus/cases/{CASE}.json"
        roots = [archive, self.candidate, REPO]
        report = input_equivalence.evaluate_verified_case_file(
            case, options, manifest_path, selection, search_roots=roots)
        failures = [field["detail"] for field in report["fields"] if field["status"] != "equivalent"]
        self.assertEqual(report["verdict"], "INPUT_EQUIVALENT", failures[:3])
        self.assertIn("candidate_profile", report["provenance_binding"]["candidate"]["artifacts"])
        context = report["provenance_binding"]["validator_context"]
        self.assertEqual(context["retained_execution_id"], selection["oracle_execution_id"])
        kwargs = dict(case_path=case, oracle_dir=options, selection=selection,
                      expected_run_id=manifest["run_id"], candidate_execution_id=selection["candidate_execution_id"],
                      oracle_execution_id=selection["oracle_execution_id"], search_roots=roots)
        input_equivalence.verify_report_binding(report, manifest_path, **kwargs)
        context["retained_receipt_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "does not match"):
            input_equivalence.verify_report_binding(report, manifest_path, **kwargs)

    def test_foreign_candidate_identity_is_rejected(self):
        retained_original.stage(REPO, CASE, self.oracle)
        for changes, message in (({"case_id": "ADV-ANA-001"}, "belongs to"),
                                 ({"candidate_revision": "b" * 40}, "was produced by")):
            self.write_seed(**changes)
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                self.build()
        self.write_seed()
        self.write_seed(1, adapter="other-adapter")
        with self.assertRaisesRegex(ValueError, "one adapter"):
            self.build()

    def test_absent_candidate_is_rejected(self):
        retained_original.stage(REPO, CASE, self.oracle)
        with self.assertRaisesRegex(ValueError, "expected candidate seeds"):
            self.build()

    def test_successor_input_equivalence_uses_the_predecessor_fixture(self):
        self.assertEqual(
            input_equivalence.evaluate_reference_successor(CASE)["verdict"], "INPUT_EQUIVALENT")
        self.assertNotEqual(
            input_equivalence.evaluate_reference_successor(STOCHASTIC)["verdict"],
            "INPUT_EQUIVALENT")
        for case_id in ("ADV-ANA-001", "UNKNOWN-FP112"):
            with self.assertRaises(input_equivalence.InputEquivalenceError):
                input_equivalence.evaluate_reference_successor(case_id)

    def test_comparison_refuses_ungated_changed_or_foreign_evidence(self):
        retained_original.stage(REPO, CASE, self.oracle)
        ungated = self.compare()
        self.assertNotEqual(ungated.returncode, 0)
        self.assertIn("--require-input-equivalence", ungated.stderr)
        equivalence = self.run_dir / "input-equivalence.json"
        equivalence.write_text(json.dumps(input_equivalence.evaluate_reference_successor(CASE)))
        gate = ("--require-input-equivalence", str(equivalence))
        self.write_seed(case_id="ADV-ANA-001")
        foreign = self.compare(*gate)
        self.assertNotEqual(foreign.returncode, 0)
        self.assertIn("candidate artifacts belong to", foreign.stderr)
        (self.oracle / CASE / "raw" / "header").write_bytes(b"11.1 output")
        changed = self.compare(*gate)
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn("retained original refused", changed.stderr)


class RetainedProducerArchiveTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "producer"
        self.reference = retained_original.archive_reference(REPO, CASE)

    def test_materialize_archive_verifies_every_artifact_and_preserves_receipt(self):
        actual = retained_original.materialize_archive(REPO, CASE, self.root)
        receipt = self.root / CASE / "run_manifest.json"
        original_bytes = self.reference["receipt"].read_bytes()
        self.assertEqual(receipt.read_bytes(), original_bytes)
        original = json.loads(original_bytes)
        checked = retained_original.provenance.verify_run_manifest(receipt, search_roots=[self.root])
        self.assertEqual(checked["state"], "PARTIAL")
        self.assertEqual(len(checked["verified"]), 47)
        self.assertEqual(actual["artifacts"], original["artifacts"])
        self.assertEqual(actual["run_id"], original["run_id"])
        self.assertEqual(actual["execution_id"], original["executions"][0]["execution_id"])
        with self.assertRaises(FileExistsError):
            retained_original.materialize_archive(REPO, CASE, self.root)

    def test_missing_and_wrong_scope_files_cannot_satisfy_an_exact_key(self):
        retained_original.materialize_archive(REPO, CASE, self.root)
        original = self.root / CASE / "options" / "RELEASES"
        payload = original.read_bytes()
        original.unlink()
        for wrong_scope in (None, self.root / CASE / "RELEASES",
                            self.root / "other-case" / "options" / "RELEASES"):
            with self.subTest(wrong_scope=wrong_scope):
                if wrong_scope is not None:
                    wrong_scope.parent.mkdir(parents=True, exist_ok=True)
                    wrong_scope.write_bytes(payload)
                with self.assertRaisesRegex(ValueError, "missing exact archive key.*options/RELEASES"):
                    retained_original.verify_archive(self.reference, self.root)
        original.write_bytes(payload)
        with self.assertRaisesRegex(ValueError, "unexpected path in retained producer archive"):
            retained_original.verify_archive(self.reference, self.root)

    def test_duplicate_archive_member_cannot_be_published(self):
        archive = self.root.with_suffix(".zip")
        with ZipFile(archive, "w") as bundle:
            key = f"{CASE}/options/COMMAND"
            bundle.writestr(key, "first")
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                bundle.writestr(key, "second")
        with mock.patch.object(retained_original, "ZipFile", return_value=ZipFile(archive)):
            with self.assertRaisesRegex(ValueError, "duplicate key"):
                retained_original.materialize_archive(REPO, CASE, self.root)
        self.assertFalse(self.root.exists())

    def test_changed_artifact_and_provenance_are_refused(self):
        retained_original.materialize_archive(REPO, CASE, self.root)
        artifact = self.root / CASE / "meteo" / "EN2024010100"
        payload = artifact.read_bytes()
        artifact.write_bytes(payload + b"x")
        with self.assertRaisesRegex(ValueError, "hash mismatch.*meteo/EN2024010100"):
            retained_original.verify_archive(self.reference, self.root)
        artifact.write_bytes(payload)
        receipt = self.root / CASE / "run_manifest.json"
        document = json.loads(receipt.read_bytes())
        document["run_id"] = "0" * 64
        receipt.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "receipt bytes changed"):
            retained_original.verify_archive(self.reference, self.root)

    def test_retained_context_binds_current_policy_and_historical_execution(self):
        retained_original.materialize_archive(REPO, CASE, self.root)
        execution = self.reference["run"]["executions"][0]
        context = retained_original.retained_validator_context(REPO, CASE, self.root, execution)
        self.assertEqual(context["active_reference"]["environment"], "resolute-eccodes-2.34.1")
        self.assertEqual(context["retained_execution_id"], execution["execution_id"])
        self.assertEqual(context["policy_sha256"][retained_original.REGISTRY],
                         retained_original.digest(REPO / retained_original.REGISTRY))
        for field, value in (("oracle_revision", "0" * 40),
                             ("oracle_executable_sha256", "0" * 64),
                             ("oracle_profile", {"id": "unqualified", "version": 1})):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "admitted retained receipt"):
                retained_original.retained_validator_context(REPO, CASE, self.root,
                                                            {**execution, field: value})
        with self.assertRaisesRegex(ValueError, "no retained"):
            retained_original.retained_validator_context(REPO, "ADV-ANA-001", self.root, execution)
        for name in ("repository/reference/flexpart-11.2.json", "build.json", "options/COMMAND"):
            path = self.root / CASE / name
            data = path.read_bytes()
            with self.subTest(name=name):
                path.write_bytes(data + b"\n")
                with self.assertRaisesRegex(ValueError, "hash mismatch"):
                    retained_original.retained_validator_context(REPO, CASE, self.root, execution)
            path.write_bytes(data)

    def test_retained_context_refuses_changed_active_selection(self):
        project = self.root.parent / "project"
        paths = (retained_original.REGISTRY, "docs/reference-qualification.json", retained_original.HANDOFF,
                 "fixtures/corpus/corpus.json", "reference/flexpart-11.2.json")
        for name in paths:
            destination = project / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((REPO / name).read_bytes())
        registry = project / retained_original.REGISTRY
        selected = json.loads(registry.read_bytes())
        for key, value in (("version", "11.1"), ("environment", "foreign")):
            registry.write_text(json.dumps({**selected, key: value}), encoding="utf-8")
            with self.subTest(key=key), self.assertRaises(ValueError):
                retained_original.retained_validator_context(
                    project, CASE, self.root, self.reference["run"]["executions"][0])


if __name__ == "__main__":
    unittest.main()
