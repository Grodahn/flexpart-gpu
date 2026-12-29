"""Fail-closed checks for the CI gate report writer (Issue #6 point 4).

Technical gate only. These checks enforce that unwired corpus cases are
never reported as passed and that no scientific parity verdict is claimed.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
REPORT_SCRIPT = REPO_ROOT / "scripts" / "ci-gate-report.py"


def run_report(output_dir, status="TECHNICAL_FAIL", failure="unit-test"):
    output = Path(output_dir) / "ci-gate-report.json"
    subprocess.run(
        [sys.executable, str(REPORT_SCRIPT),
         "--output", str(output),
         "--project-root", str(REPO_ROOT),
         "--output-dir", str(output_dir),
         "--oracle-checkout", str(REPO_ROOT / "target/oracle-cache/sources/flexpart-11.2"),
         "--status", status,
         "--particles", "1000",
         "--allowlist", "SW-WGPU-ADVECTION-001 SYNTHETIC-UNIFORM-WIND-SMOKE",
         "--failure", failure],
        check=True, capture_output=True, text=True,
    )
    return json.loads(output.read_text(encoding="utf-8"))


class CiGateReportTest(unittest.TestCase):
    def test_report_never_claims_scientific_parity(self):
        with tempfile.TemporaryDirectory() as directory:
            report = run_report(directory)
            self.assertEqual(report["schema_version"], "1.0")
            self.assertEqual(report["gate_id"], "ci-technical-gate")
            self.assertEqual(report["scientific_verdict"], "NOT_EVALUATED")
            self.assertIn(report["status"], ("TECHNICAL_PASS", "TECHNICAL_FAIL"))
            self.assertEqual(
                report["scientific_thresholds"]["status"], "NOT_APPLIED")

    def test_pending_corpus_cases_are_never_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            report = run_report(directory)
            self.assertGreater(len(report["pending_corpus_cases"]), 0)
            for entry in report["pending_corpus_cases"]:
                self.assertEqual(entry["status"], "NOT_WIRED")
                self.assertNotIn("PASS", entry["status"])
            # Known corpus IDs from the parallel track stay listed.
            ids = {entry["case_id"] for entry in report["pending_corpus_cases"]}
            for expected in ("PBL-STABLE-004-R2", "PBL-NEUTRAL-005-R2", "PBL-UNSTABLE-006-R2",
                             "REPEAT-009", "ETEX-MINI-013-FP112"):
                self.assertIn(expected, ids)
            # Every registered successor of the active release, and no 11.1 row it replaced.
            successors = json.loads((REPO_ROOT / "fixtures/corpus/corpus.json").read_text())["reference_successors"]
            active = [row for row in successors if row["reference"] == report["oracle"]["version"]]
            self.assertEqual(len(active), 6)
            self.assertFalse(any(case in ids or case + "-FP112" in ids
                                 for case in ("PBL-STABLE-004", "PBL-NEUTRAL-005", "PBL-UNSTABLE-006")))
            self.assertLessEqual({row["id"] for row in active}, ids)
            self.assertFalse({row["predecessor"] for row in active} & ids)

    def test_report_names_the_active_reference_and_only_a_verified_build(self):
        with tempfile.TemporaryDirectory() as directory:
            oracle = run_report(directory)["oracle"]
            self.assertEqual((oracle["version"], oracle["environment"]), ("11.2", "resolute-eccodes-2.34.1"))
            self.assertEqual(oracle["manifest"], "reference/environments/resolute-eccodes-2.34.1.json")
            self.assertIsNone(oracle["executable_sha256"])
            (Path(directory) / "oracle-build.json").write_text(json.dumps({"oracle_executable_sha256": "a" * 64}))
            self.assertEqual(run_report(directory)["oracle"]["executable_sha256"], "a" * 64)

    def test_allowlisted_cases_do_not_claim_science(self):
        with tempfile.TemporaryDirectory() as directory:
            report = run_report(directory, status="TECHNICAL_PASS",
                                failure="none")
            self.assertEqual(report["status"], "TECHNICAL_PASS")
            for case in report["cases"]:
                self.assertIn(case["status"], ("PASS", "FAIL"))
                self.assertIn("no scientific parity", case["note"].lower())


if __name__ == "__main__":
    unittest.main()
