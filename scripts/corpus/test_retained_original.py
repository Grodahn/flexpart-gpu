#!/usr/bin/env python3
"""Fail-closed controls for the retained 11.2 original and its paired binding (#379)."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


if __name__ == "__main__":
    unittest.main()
