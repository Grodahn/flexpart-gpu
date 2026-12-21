#!/usr/bin/env python3
"""Check archived #294 coverage, decisions and fail-closed controls."""

from copy import deepcopy
import csv
import io
import unittest
import zipfile

import numpy as np

import compare_m1_prepared_wind as wind
import m1_selection
from m1_geometry_support import FIXTURE, replay


REFERENCE_11_2 = replay.ETEX / "m1-reference-11.2-v1"
REBASELINE_11_2 = replay.ETEX / "m1-rebaseline-11.2-v1"


class PreparedWindTest(unittest.TestCase):
    """The shared checks of the frozen 11.1 #294 evidence."""

    REFERENCE = m1_selection.HISTORICAL

    @classmethod
    def setUpClass(cls):
        cls.reference = m1_selection.selected(cls.REFERENCE)
        if cls.reference == m1_selection.TARGET:
            m1_selection.admit_rebaseline(REBASELINE_11_2, REFERENCE_11_2)
            cls.directory, cls.audit_key = REBASELINE_11_2 / "comparison/prepared-wind", "prepared_wind_sha256"
            cls.audit = replay.load(REBASELINE_11_2 / "input-equivalence.json")
            geometry = REBASELINE_11_2 / "comparison/native-geometry"
            cls.geometry_artifacts = {name: replay.provenance.digest(geometry / name)
                                      for name in ("comparison.json", "points.zip")}
            cls.support = replay.load(REFERENCE_11_2 / "geometry/support.json")
        else:
            cls.directory, cls.audit_key = replay.ETEX / "m1-prepared-wind-v1", "prepared_wind_comparison_sha256"
            cls.audit = replay.load(cls.directory / "input-equivalence.json")
            cls.geometry_artifacts = replay.load(FIXTURE / "handoff.json")["artifacts"]
            for filename, sha256 in cls.geometry_artifacts.items():
                replay.check_hash(FIXTURE / filename, sha256)
            cls.support = replay.load(FIXTURE / "support.json")
        cls.report = replay.load(cls.directory / "comparison.json")
        cls.archive = cls.directory / "observations.zip"
        replay.check_hash(cls.archive, cls.report["observations_sha256"])

    def test_evidence_identity_matches_the_selected_release(self):
        for document in (self.report, self.audit, self.support):
            self.assertEqual(document["case_id"], m1_selection.case_id(self.reference))
        oracle = self.report["gpu_execution_evidence"]["oracle"]
        self.assertEqual(oracle["revision"], m1_selection.pinned_commit(self.reference))
        self.assertIn(f"FLEXPART-{self.reference} ", oracle["implementation_id"])

    def test_recorded_winds_cover_every_preregistered_point(self):
        report = self.report
        self.assertEqual(report["native_geometry_artifacts_sha256"], self.geometry_artifacts)
        self.assertEqual(report["geometry_brackets"], {"center": 3264, "interface": 3264})
        self.assertEqual(report["unsupported_stencils"], [])
        self.assertTrue(report["reproduced_raw_observations"])
        self.assertEqual(report["state"], "INPUT_MISMATCH")
        self.assertEqual(self.audit["verdict"], "INPUT_MISMATCH")
        self.assertEqual(replay.provenance.digest(self.directory / "comparison.json"),
                         next(field["candidate"][self.audit_key] for field in self.audit["fields"]
                              if field["field_id"] == wind.FIELDS[0]))
        counts = {
            "u10": 1, "v10": 1, "native_u": 137, "native_v": 137, "omega": 138, "geometric_w": 138,
            "shared_u": 138, "shared_v": 138, "shared_w": 138, "zero_slope_w": 138,
            "x_slope_w": 136, "y_slope_w": 136,
        }
        expected = {
            (member, x, y, quantity, slot)
            for member, spec in self.support["members"].items()
            for x, y in spec["bilinear_cells"] for quantity, count in counts.items()
            for slot in (range(1, count + 1) if quantity.endswith("_slope_w") and count == 136 else range(count))
        }
        outside = dict.fromkeys(counts, 0)
        with zipfile.ZipFile(self.archive) as archive:
            for filename, sha256 in report["raw_sha256"].items():
                self.assertEqual(replay.provenance.hash_bytes(archive.read(filename)), sha256)
            with archive.open("points.csv") as file:
                for row in csv.DictReader(io.TextIOWrapper(file, encoding="utf-8", newline="")):
                    quantity = row["quantity"]
                    expected.remove((row["member"], int(row["x"]), int(row["y"]), quantity, int(row["slot"])))
                    error = float(row["candidate"]) - float(row["original"])
                    self.assertEqual(error, float(row["signed_error"]))
                    self.assertEqual(abs(error), float(row["absolute_error"]))
                    self.assertEqual(abs(error) <= float(row["limit"]), row["within_policy"] == "True")
                    outside[quantity] += abs(error) > float(row["limit"])
        self.assertFalse(expected)
        self.assertEqual(outside, {name: result["outside"] for name, result in report["statistics"].items()})
        self.assertEqual({field["field_id"]: field["status"] for field in self.audit["fields"]
                          if field["field_id"] in wind.FIELDS},
                         dict(zip(wind.FIELDS, ("mismatch", "mismatch", "not_demonstrated"), strict=True)))
        device = report["gpu_execution_evidence"]
        self.assertEqual((device["execution"]["calculation_path"], device["comparison"]["verdict"]),
                         ("wgsl_device", "failed"))

    def candidate_target(self):
        if self.reference == m1_selection.TARGET:
            return replay.load(REBASELINE_11_2 / "candidate/wind-294-candidate.json")["target"]["heights_m_agl"]
        return self.report["candidate"]["target"]["heights_m_agl"]

    def test_omitted_w_slope_neighbor_is_rejected(self):
        support = deepcopy(self.support)
        member = replay.MEMBERS[0]
        support["members"][member]["geometry_cells"].remove([23, 20])
        with zipfile.ZipFile(self.archive) as archive:
            targets = {
                name: np.frombuffer(archive.read(f"{name}.original.f32"), dtype="<f4", count=wind.LEVELS)
                for name in replay.MEMBERS
            }
        target = self.candidate_target()
        with self.assertRaisesRegex(ValueError, "omitted slope column"):
            wind.geometry_brackets(support, target, targets)

    def test_wrong_sign_wrong_source_and_omitted_wind_stencil_are_rejected(self):
        member = replay.MEMBERS[0]
        columns = self.support["members"][member]["bilinear_cells"]
        levels = wind.LEVELS
        with zipfile.ZipFile(self.archive) as archive:
            raw = np.frombuffer(archive.read(f"{member}.original.f32"), dtype="<f4")
            original = np.concatenate((raw[levels:25 * levels].reshape(4, 6, levels),
                                       raw[25 * levels:].reshape(4, 4, levels)), axis=1)
            candidate = np.frombuffer(archive.read(f"{member}.candidate.f32"), dtype="<f4").reshape(4, 7, levels)
        native = original[:, :3].copy()

        reversed_omega = original.copy()
        reversed_omega[0, 2] *= -1
        with self.assertRaisesRegex(ValueError, "signed omega differ"):
            list(wind.compare_rows(member, columns, reversed_omega, candidate, native))
        wrong_source = native.copy()
        wrong_source[0] = wrong_source[1]
        with self.assertRaisesRegex(ValueError, "differ from verified source"):
            list(wind.compare_rows(member, columns, original, candidate, wrong_source))
        with self.assertRaisesRegex(ValueError, "shorter"):
            list(wind.compare_rows(member, columns, original, candidate[:-1], native))


class PreparedWind112Test(PreparedWindTest):
    """The same checks on the #325 comparison against the #320 originals."""

    REFERENCE = m1_selection.TARGET


class PreparedWindSelectedTest(PreparedWindTest):
    """The same checks on the release named by FLEXPART_270_REFERENCE."""

    REFERENCE = None


class PreparedWindSelectionControls(unittest.TestCase):
    def test_invalid_selection_fails_closed(self):
        class Invalid(PreparedWindTest):
            REFERENCE = "11.3"
        with self.assertRaisesRegex(ValueError, "unsupported"):
            Invalid.setUpClass()


if __name__ == "__main__":
    unittest.main()
