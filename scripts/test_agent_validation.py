"""Regression tests for the compact validation interface."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_validation


class AgentValidationTest(unittest.TestCase):
    def test_default_check_runs_the_active_original_without_a_selection(self):
        [(name, command)] = agent_validation.oracle_commands_for("ADV-ANA-001")
        self.assertEqual(name, "oracle")
        self.assertEqual(command[-2:], ["oracle", "ADV-ANA-001"])
        root = agent_validation.oracle_run_root("x\n[INFO]  Oracle execution evidence: /a/run.1\ny\n")
        self.assertEqual(root, Path("/a/run.1"))
        for output in ("", "Oracle execution evidence: /a\nOracle execution evidence: /b\n"):
            with self.assertRaisesRegex(ValueError, "no unambiguous"):
                agent_validation.oracle_run_root(output)

    def test_unselected_comparison_is_paired_with_the_11_2_original(self):
        failed = mock.Mock(returncode=1, stdout="stopped", stderr="")
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(sys, "argv", ["x", "--output-dir", str(Path(directory) / "run")]), \
                mock.patch.object(agent_validation, "git_value", return_value=""), \
                mock.patch.object(agent_validation.subprocess, "run", return_value=failed) as launched, \
                contextlib.redirect_stdout(io.StringIO()) as output, \
                self.assertRaises(SystemExit) as raised:
            agent_validation.main()
        self.assertEqual(raised.exception.code, 1)
        summary = json.loads(output.getvalue())
        self.assertEqual((summary["case_id"], summary["predecessor_case_id"], summary["oracle"]["kind"]),
                         ("ADV-ANA-001-FP112", "ADV-ANA-001", "FLEXPART-11.2-pristine"))
        self.assertIn("retained_original.py", launched.call_args.args[0][1])

    def test_selects_only_the_registered_deterministic_successor(self):
        self.assertEqual(agent_validation.paired_successor("ADV-ANA-001"), "ADV-ANA-001-FP112")
        for case_id in ("WIND-UNI-002", "ADV-ANA-001-FP112", "UNKNOWN"):
            self.assertIsNone(agent_validation.paired_successor(case_id), case_id)

    def test_comparison_is_run_scoped_and_never_runs_the_original(self):
        run = Path("run").resolve()
        commands = agent_validation.comparison_commands_for(
            "ADV-ANA-001-FP112", run / "comparison-report.json")
        self.assertEqual([name for name, _ in commands], [
            "retained-original", "retained-producer", "candidate", "input-audit",
            "manifest", "input-equivalence", "evaluation", "input-equivalence-diagnostic", "comparison"])
        text = json.dumps(commands)
        for forbidden in ("run-corpus.sh", "docker", "WIND-UNI"):
            self.assertNotIn(forbidden, text)
        by_name = dict(commands)
        self.assertIn("--require-input-equivalence", by_name["comparison"])
        self.assertIn("--require-input-equivalence", by_name["evaluation"])
        self.assertIn("--input-equivalence-selection", by_name["evaluation"])
        self.assertNotIn("--consumed", by_name["manifest"])
        for name, command in commands:
            for flag in ("--oracle-dir", "--candidate-dir", "--out-dir", "--output"):
                if flag in command:
                    self.assertTrue(
                        Path(command[command.index(flag) + 1]).is_relative_to(run), (name, flag))

    def test_default_comparison_rejects_builds_and_unsupported_cases(self):
        for arguments in (["--clean"], ["--case", "WIND-UNI-002"], ["--case", "DRY-007"],
                          ["--reference", "historical"]):
            with self.subTest(arguments=arguments), \
                    mock.patch.object(sys, "argv", ["x", *arguments]), \
                    mock.patch.object(agent_validation.subprocess, "run") as launched, \
                    contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as raised:
                agent_validation.main()
            self.assertEqual(raised.exception.code, 2)
            launched.assert_not_called()

    def test_paired_evaluation_requires_an_eligible_bound_pair(self):
        def report(case_id="ADV-ANA-001-FP112", status="ELIGIBLE"):
            return {"case_id": case_id, "overall_status": "DIAGNOSTIC",
                    "oracle": {"attribution": "run-manifest-v1"},
                    "deterministic_invariants": {"verdict": "BLOCKED", "counts": {},
                                                 "paired_scoring": {"status": status}}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "evaluation.json"
            path.write_text(json.dumps(report()))
            result = agent_validation.paired_evaluation(path.parent, "ADV-ANA-001-FP112")
            self.assertEqual(result["paired_scoring"], "ELIGIBLE")
            for changed in (report(case_id="ADV-ANA-001"), report(status="BLOCKED")):
                path.write_text(json.dumps(changed))
                with self.assertRaisesRegex(ValueError, "not eligible"):
                    agent_validation.paired_evaluation(path.parent, "ADV-ANA-001-FP112")

    def test_failure_tail_is_bounded(self):
        output = "\n".join(f"line {number}" for number in range(100))
        tail = agent_validation.bounded_tail(output)
        self.assertEqual(len(tail), 30)
        self.assertEqual(tail[-1], "line 99")

    def test_failure_tail_truncates_single_huge_line(self):
        tail = agent_validation.bounded_tail("x" * 10_000)
        self.assertEqual(len(tail), 1)
        self.assertEqual(len(tail[0]), agent_validation.MAX_DIAGNOSTIC_LINE_CHARS)
        self.assertTrue(tail[0].startswith("..."))

    def test_supported_cases_exclude_non_corpus_and_unpaired_cases(self):
        cases = agent_validation.focused_oracle_cases()
        self.assertIn("ADV-ANA-001", cases)
        self.assertNotIn("REPEAT-009", cases)
        self.assertNotIn("RESTART-010", cases)
        self.assertNotIn("ETEX-MINI-013", cases)

    def test_default_output_directory_is_run_scoped(self):
        output = agent_validation.default_output_dir("ADV-ANA-001")
        self.assertEqual(output.parent.name, "ADV-ANA-001")
        self.assertRegex(output.name, r"^\d{8}T\d{6}\.\d{6}Z-\d+$")

    def test_explicit_output_directory_cannot_overwrite_logs(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "run"
            self.assertEqual(agent_validation.create_output_dir(output), output.resolve())
            (output / "oracle.log").write_text("retained\n")
            with self.assertRaisesRegex(ValueError, "not empty"):
                agent_validation.create_output_dir(output)

    def test_missing_docker_is_blocked(self):
        self.assertEqual(
            agent_validation.classify_failure("Docker is required for the oracle build"),
            "BLOCKED",
        )


if __name__ == "__main__":
    unittest.main()
