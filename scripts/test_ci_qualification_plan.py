#!/usr/bin/env python3
"""Verify shadow qualification plans against real temporary commit graphs."""

import copy
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from ci_qualification_plan import BASELINE, CHECKS, plan, verify_plan


class QualificationPlanTest(unittest.TestCase):
    """Exercise complete PR diffs, mixed changes and fail-closed paths."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.git("init", "--initial-branch=main", "--quiet")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Qualification tests")
        self.git("config", "core.autocrlf", "false")
        self.write("src/lib.rs")
        self.write("docs/agent/test-map.md")
        self.base = self.commit("Base")
        self.git("switch", "--quiet", "-c", "candidate")

    def git(self, *args, input_text=None):
        return subprocess.run(
            ["git", "-C", str(self.root), *args],
            input=input_text, text=True, capture_output=True, check=True,
        ).stdout.strip()

    def write(self, name, content="new content\n"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def commit(self, message):
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def assert_full(self, result):
        self.assertEqual(result["mode"], "shadow")
        self.assertEqual(result["plan_scope"], "full")
        checks = result["proposed_checks"]
        self.assertTrue(set(CHECKS) <= checks.keys())
        self.assertEqual({checks[check]["disposition"] for check in CHECKS}, {"run"})
        self.assertTrue(all(checks[check]["reason"] for check in CHECKS))

    def test_documentation_keeps_baseline_and_explains_every_omission(self):
        self.write("docs/agent/test-map.md", "revised navigation\n")
        head = self.commit("Update navigation")
        result = plan(self.root, self.base, head)
        self.assertEqual(result["plan_scope"], "isolated")
        self.assertEqual(result["classes"], ["documentation"])
        checks = result["proposed_checks"]
        self.assertEqual(set(checks), set(CHECKS))
        for check in CHECKS:
            expected = "run" if check in BASELINE else "proposed_not_applicable"
            self.assertEqual(checks[check]["disposition"], expected)
            self.assertTrue(checks[check]["reason"])

    def test_isolated_research_requires_its_own_diagnostic(self):
        self.write("docs/agent/test-map.md", "add diagnostic command\n")
        self.write("docs/research/stochastic-integrators-826/diagnose.py")
        result = plan(self.root, self.base, self.commit("Add diagnostic"))
        self.assertEqual(result["plan_scope"], "isolated")
        self.assertEqual(result["classes"], ["documentation", "isolated-research"])
        self.assertEqual(
            result["proposed_checks"]["stochastic-integrator-diagnostic-826"]["disposition"], "run"
        )

    def test_production_change_in_an_earlier_commit_requires_full_plan(self):
        self.write("src/shaders/hanna.wgsl")
        self.commit("Change a kernel")
        self.write("docs/agent/test-map.md", "revised navigation\n")
        result = plan(self.root, self.base, self.commit("Update navigation"))
        self.assert_full(result)
        self.assertIn("turbulence", result["classes"])
        self.assertIn("documentation", result["classes"])

    def test_rename_checks_both_old_and_new_paths(self):
        target = self.root / "docs/research/ci-performance-724.md"
        target.parent.mkdir(parents=True)
        (self.root / "src/lib.rs").rename(target)
        result = plan(self.root, self.base, self.commit("Rename a production source"))
        self.assert_full(result)
        self.assertEqual(
            {(row["path"], row["status"]) for row in result["changes"]},
            {("src/lib.rs", "D"), ("docs/research/ci-performance-724.md", "A")},
        )

    def test_documentation_suffix_does_not_override_a_consumer_or_unknown_path(self):
        self.write("docs/meteorology.md")
        self.write("docs/research/stochastic-integrators-826/registration.md.wgsl")
        self.write("fixtures/notes.md")
        result = plan(self.root, self.base, self.commit("Add a mixed set of files"))
        self.assert_full(result)
        self.assertEqual(result["classes"], ["fixtures-and-registrations", "unknown"])

    def test_planner_workflow_and_build_changes_require_full_plan(self):
        self.write("scripts/ci_qualification_plan.py")
        self.write(".github/workflows/software-wgpu.yml")
        self.write("Cargo.lock")
        result = plan(self.root, self.base, self.commit("Change the qualification infrastructure"))
        self.assert_full(result)
        self.assertEqual(result["classes"], ["build-and-toolchain", "ci-and-evidence"])

    def test_symlink_cannot_use_an_allowlisted_path(self):
        blob = self.git("rev-parse", "HEAD:src/lib.rs")
        self.git("update-index", "--add", "--cacheinfo", f"120000,{blob},docs/agent/repo-map.md")
        self.git("commit", "--quiet", "-m", "Add a symlink")
        result = plan(self.root, self.base, self.git("rev-parse", "HEAD"))
        self.assert_full(result)
        self.assertEqual(result["classes"], ["unknown-file-mode"])

    def test_bad_or_missing_revisions_cannot_produce_a_reduced_plan(self):
        for base, head in [(self.base, "HEAD"), ("0" * 40, self.base)]:
            with self.subTest(base=base, head=head):
                result = plan(self.root, base, head)
                self.assert_full(result)
                self.assertIn("input_error", result)

    def test_diverged_target_requires_matching_integration_context(self):
        self.write("docs/agent/test-map.md", "revised navigation\n")
        head = self.commit("Update navigation")
        self.git("switch", "--quiet", "main")
        self.write("src/lib.rs", "target change\n")
        target = self.commit("Advance actual target")
        self.assert_full(plan(self.root, target, head))
        self.git("merge", "--no-ff", "--quiet", "--no-edit", head)
        merge = self.git("rev-parse", "HEAD")
        self.assert_full(plan(self.root, self.base, head, merge))
        self.assertEqual(plan(self.root, target, head, merge)["plan_scope"], "isolated")

    def test_explicit_empty_merge_cannot_produce_a_reduced_plan(self):
        self.write("docs/agent/test-map.md", "revised navigation\n")
        head = self.commit("Update navigation")
        result = plan(self.root, self.base, head, "")
        self.assert_full(result)
        self.assertIn("input_error", result)

    def test_integration_delta_catches_changes_absent_from_candidate_diff(self):
        self.write("docs/agent/test-map.md", "revised navigation\n")
        head = self.commit("Update navigation")
        self.git("switch", "--quiet", "main")
        self.git("merge", "--no-ff", "--no-commit", head)
        self.write("src/lib.rs", "integration change\n")
        merge = self.commit("Integrate with another change")
        self.assert_full(plan(self.root, self.base, head, merge))

    def test_saved_plan_refuses_missing_checks_and_stale_revisions(self):
        self.write("docs/agent/test-map.md", "revised navigation\n")
        expected = plan(self.root, self.base, self.commit("Update navigation"))
        path = self.root / "plan.json"
        with self.assertRaises(FileNotFoundError):
            verify_plan(expected, path)
        path.write_text(json.dumps(expected), encoding="utf-8")
        verify_plan(expected, path)

        missing = copy.deepcopy(expected)
        del missing["proposed_checks"]["software-preflight"]
        forged = copy.deepcopy(expected)
        forged["proposed_checks"]["software-preflight"]["disposition"] = "proposed_not_applicable"
        for mutation in (missing, forged, {**expected, "base": "0" * 40}, {**expected, "head": self.base}):
            with self.subTest(mutation=mutation):
                path.write_text(json.dumps(mutation), encoding="utf-8")
                with self.assertRaises(ValueError):
                    verify_plan(expected, path)


if __name__ == "__main__":
    unittest.main()
