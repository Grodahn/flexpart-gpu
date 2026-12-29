#!/usr/bin/env python3
"""Check active PBL admission and the identities of retained producer inputs (#684)."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from corpus_selection import load_index, oracle_fixture_case, synthetic_cases
from pbl_history import ROOT, historical_index, registration, retired_input, verify, verify_receipt_inputs

REGIMES = {"PBL-STABLE-004", "PBL-NEUTRAL-005", "PBL-UNSTABLE-006"}
REVISED = {f"{case}-R2" for case in REGIMES}
RETIRED = REGIMES | {f"{case}-FP112" for case in REGIMES}


class PblCorpusRetirement(unittest.TestCase):
    def test_one_active_case_per_regime_and_no_registered_alias(self):
        index = load_index()
        revision_registry = json.loads((ROOT / "fixtures/corpus/case-revisions.json").read_bytes())
        revisions = revision_registry["case_revisions"]
        self.assertEqual({row["revises"]: row["id"] for row in revisions},
                         {case: f"{case}-R2" for case in REGIMES})
        self.assertEqual(len(revisions), len(REGIMES))
        for selection in (synthetic_cases(index), synthetic_cases(index, oracle=True)):
            self.assertCountEqual([case for case in selection if case.startswith("PBL-")], REVISED)
        for case in RETIRED:
            self.assertIn(case, index["superseded_cases"])
            self.assertFalse((ROOT / f"fixtures/corpus/cases/{case}.json").exists())
            self.assertFalse((ROOT / f"fixtures/corpus/fortran/{case}").exists())
            with self.assertRaisesRegex(ValueError, "superseded PBL case"):
                oracle_fixture_case(index, case)
        for case in REVISED:
            self.assertEqual(oracle_fixture_case(index, case), case)
        self.assertFalse(RETIRED & {entry["id"] for entry in index["reference_successors"]})

    def test_focused_and_scientific_selectors_refuse_predecessors(self):
        def run(script, *args):
            return subprocess.run([sys.executable, str(ROOT / script), *args],
                                  cwd=ROOT, capture_output=True, text=True, check=False)

        focused = run("scripts/agent_validation.py", "--list")
        self.assertEqual(focused.returncode, 0, focused.stderr)
        self.assertEqual(focused.stdout.split(), synthetic_cases(load_index(), oracle=True))
        with tempfile.TemporaryDirectory() as temporary:
            output = str(Path(temporary) / "comparison.json")
            for case in RETIRED:
                with self.subTest(case=case):
                    for command, args in (
                        ("scripts/agent_validation.py", ["--check", "comparison"]),
                        ("scripts/corpus/compare_corpus.py", ["--candidate-dir", temporary, "--output", output]),
                        ("scripts/corpus/audit_corpus_inputs.py", []),
                    ):
                        result = run(command, *args, "--case", case)
                        self.assertNotEqual(result.returncode, 0)
                        self.assertIn("superseded PBL case", result.stderr)
            for case in REVISED:
                for command, args in (
                    ("scripts/agent_validation.py", []),
                    ("scripts/corpus/compare_corpus.py", ["--candidate-dir", temporary, "--output", output,
                                                         "--require-input-equivalence", "unread.json"]),
                ):
                    result = run(command, *args, "--case", case)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("INPUT_EQUIVALENCE_NOT_DEMONSTRATED", result.stderr)
            self.assertFalse(Path(output).exists())

    def test_historical_git_bytes_and_campaign_bindings(self):
        self.assertGreater(verify(), 0)
        proof = ROOT / "fixtures/corpus/proofs/corpus-stochastic-11.2-v1"
        report = json.loads((proof / "report.json").read_bytes())
        executions = []
        for case in REGIMES:
            runs = report["cases"][case]["runs"]
            self.assertEqual(len(runs), 16)
            for label, record in runs.items():
                with self.subTest(case=case, label=label):
                    content = (proof / case / label / "run_manifest.json").read_bytes()
                    self.assertEqual(hashlib.sha256(content).hexdigest(), record["manifest_sha256"])
                    execution, = json.loads(content)["executions"]
                    self.assertEqual(execution["case_id"], case if label == "pristine" else f"{case}-FP112")
                    executions.append(execution)
        verify_receipt_inputs(ROOT, executions)

    def test_missing_or_changed_git_source_is_rejected(self):
        path = "fixtures/corpus/corpus.json"
        for code, content, error in ((128, b"", "missing historical Git source"),
                                     (0, b"wrong bytes", "historical SHA-256 mismatch")):
            with self.subTest(error=error), patch("pbl_history.subprocess.run",
                                                return_value=subprocess.CompletedProcess([], code, content)):
                with self.assertRaisesRegex(ValueError, error):
                    retired_input(ROOT, path)
        with self.assertRaisesRegex(ValueError, "unrecognized historical binding"):
            historical_index(ROOT, "0" * 64)
        self.assertNotEqual(registration()["retirement_base"], "")


if __name__ == "__main__":
    unittest.main()
