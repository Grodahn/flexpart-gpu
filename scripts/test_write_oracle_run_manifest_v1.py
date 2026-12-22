"""Unit tests for the oracle run-manifest writer helpers (issue #53)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "provenance"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from write_oracle_run_manifest import (
    _partition_output_artifacts,
    synthetic_case_binding,
)


class SyntheticCaseBindingTest(unittest.TestCase):
    """The no---case-manifest fallback binds input content, not paths."""

    def test_same_paths_different_bytes_produce_different_bindings(self):
        first = synthetic_case_binding("DEMO-001", {"COMMAND": "a" * 64})
        second = synthetic_case_binding("DEMO-001", {"COMMAND": "b" * 64})
        self.assertNotEqual(first["case_manifest_sha256"],
                            second["case_manifest_sha256"])

    def test_same_content_produces_identical_binding(self):
        first = synthetic_case_binding("DEMO-001", {"COMMAND": "a" * 64})
        second = synthetic_case_binding("DEMO-001", {"COMMAND": "a" * 64})
        self.assertEqual(first["case_manifest_sha256"],
                         second["case_manifest_sha256"])


class PartitionOutputArtifactsTest(unittest.TestCase):
    def _artifacts(self):
        return {
            "target/etex/mini/fortran_run/output": "a" * 64,
            "target/etex/mini/gpu_output.json": "b" * 64,
            "results/evaluation/report.json": "c" * 64,
        }

    def test_explicit_lists_win_over_path_markers(self):
        candidate, oracle, validation = _partition_output_artifacts(
            self._artifacts(),
            candidate_artifacts=["target/etex/mini/fortran_run/output"],
            oracle_artifacts=["target/etex/mini/gpu_output.json"],
            validation_artifacts=["results/evaluation"],
        )
        self.assertIn("target/etex/mini/fortran_run/output", candidate)
        self.assertNotIn("target/etex/mini/fortran_run/output", oracle)
        self.assertIn("target/etex/mini/gpu_output.json", oracle)
        self.assertNotIn("target/etex/mini/gpu_output.json", candidate)
        self.assertIn("results/evaluation/report.json", validation)

    def test_explicit_directory_roots_classify_role_outputs(self):
        candidate, oracle, validation = _partition_output_artifacts(
            self._artifacts(),
            ["target/etex/mini/gpu_output.json"],
            ["target/etex/mini/fortran_run"],
            ["results/evaluation"])
        self.assertIn("target/etex/mini/gpu_output.json", candidate)
        self.assertIn("target/etex/mini/fortran_run/output", oracle)
        self.assertIn("results/evaluation/report.json", validation)

    def test_specific_role_root_wins_over_broad_validation_root(self):
        candidate, oracle, validation = _partition_output_artifacts(
            self._artifacts(),
            ["target/etex/mini/gpu_output.json"],
            ["target/etex/mini/fortran_run"],
            ["target", "results"])
        self.assertIn("target/etex/mini/gpu_output.json", candidate)
        self.assertIn("target/etex/mini/fortran_run/output", oracle)
        self.assertNotIn("target/etex/mini/gpu_output.json", validation)

    def test_unclassifiable_artifact_rejected(self):
        with self.assertRaisesRegex(ValueError, "no explicit producer"):
            _partition_output_artifacts(
                self._artifacts(),
                ["target/etex/mini/gpu_output.json"],
                ["target/etex/mini/fortran_run"],
                [])

    def test_same_artifact_in_both_lists_rejected(self):
        with self.assertRaisesRegex(ValueError, "multiple producer roles"):
            _partition_output_artifacts(
                self._artifacts(),
                candidate_artifacts=["target/etex/mini/gpu_output.json"],
                oracle_artifacts=["target/etex/mini/gpu_output.json",
                                  "target/etex/mini/fortran_run"],
                validation_artifacts=["results/evaluation"],
            )

    def test_empty_partition_yields_empty_maps(self):
        candidate, oracle, validation = _partition_output_artifacts(
            {}, [], [], [])
        self.assertEqual(candidate, {})
        self.assertEqual(oracle, {})
        self.assertEqual(validation, {})


if __name__ == "__main__":
    unittest.main()
