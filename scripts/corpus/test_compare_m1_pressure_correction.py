#!/usr/bin/env python3
"""Release selection and fail-closed controls of the #314 pressure refresh on 11.2 (#374)."""

import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import compare_m1_pressure_correction as correction
import m1_selection


class TargetPressureCorrectionTest(unittest.TestCase):
    def test_11_2_recomputes_the_retained_decision_without_accepting_it(self):
        with (tempfile.TemporaryDirectory() as temp,
              mock.patch.dict(os.environ, {m1_selection.ENVIRONMENT: "11.2"}),
              mock.patch("sys.argv", ["compare", "--output", str(Path(temp) / "out")])):
            self.assertEqual(correction.main(), 3)
            handoff = correction.load(Path(temp) / "out/handoff.json")
        self.assertEqual((handoff["case_id"], handoff["reference"]["version"]), ("M1-ERA5-DET-320", "11.2"))
        self.assertEqual((handoff["prepared_wind_verdict"], handoff["input_equivalence_verdict"],
                          handoff["scientific_m1_verdict"]), ("INPUT_MISMATCH", "INPUT_MISMATCH", "NOT_ACCEPTED"))
        self.assertEqual(handoff["initializer"]["matched_full_level_pressure_words"], 137)
        self.assertEqual(sum(row["count"] for row in handoff["prepared_wind"].values()), 16512)

    def test_unset_selects_11_2_and_11_1_keeps_its_interface(self):
        with mock.patch.dict(os.environ), mock.patch("sys.argv", ["compare", "--output", "unused"]):
            os.environ.pop(m1_selection.ENVIRONMENT, None)
            with mock.patch.object(correction, "target_main", return_value=3) as target:
                self.assertEqual(correction.main(), 3)
                target.assert_called_once_with()
            os.environ[m1_selection.ENVIRONMENT] = "11.1"
            with mock.patch.object(correction, "target_main") as target, mock.patch("sys.stderr"):
                with self.assertRaises(SystemExit) as stopped:
                    correction.main()
                self.assertEqual(stopped.exception.code, 2)
                os.environ[m1_selection.ENVIRONMENT] = ""
                with self.assertRaisesRegex(ValueError, "unsupported"):
                    correction.main()
                target.assert_not_called()

    def test_11_2_rejects_changed_candidate_or_original_evidence(self):
        for source, name in ((correction.REBASELINE_11_2, "candidate/wind-294-candidate.json"),
                             (correction.REFERENCE_11_2, "attribution/original.f32")):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                fixture = Path(shutil.copytree(source, Path(temp) / source.name))
                (fixture / name).write_bytes((fixture / name).read_bytes() + b"\n")
                paths = {"reference_dir": correction.REFERENCE_11_2, "rebaseline_dir": correction.REBASELINE_11_2}
                paths["rebaseline_dir" if source == correction.REBASELINE_11_2 else "reference_dir"] = fixture
                with self.assertRaises(ValueError):
                    correction.run_target(Path(temp), **paths)
                self.assertFalse((Path(temp) / "handoff.json").exists())

    def test_11_2_word_and_point_recounts_detect_a_foreign_comparison(self):
        rebaseline, reference = correction.REBASELINE_11_2, correction.REFERENCE_11_2
        report = correction.load(rebaseline / "comparison/prepared-wind/comparison.json")
        report["statistics"]["shared_w"]["outside"] = 0
        with self.assertRaisesRegex(ValueError, "statistics differ"):
            correction.target_exceedances(rebaseline / "comparison/prepared-wind", report)
        load = correction.load

        def foreign(path):
            document = load(path)
            if Path(path).name == "initializer-325.json":
                document["points"][5]["original_word"] ^= 1
            return document
        with mock.patch.object(correction, "load", foreign), self.assertRaisesRegex(ValueError, "slot 5"):
            correction.target_initializer(reference, rebaseline,
                                          load(rebaseline / "candidate/wind-294-candidate.json"))


if __name__ == "__main__":
    unittest.main()
