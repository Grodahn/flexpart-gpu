#!/usr/bin/env python3
"""Offline checks of the #312 attribution and its fail-closed admission."""

import copy
import hashlib
import unittest

import numpy as np

import attribute
import evidence as ev


class AttributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.blobs, cls.manifest = attribute.read_fixture()

    def rejected(self, message, **changed):
        """Substitute observations with matching hashes, so only the content can be rejected."""
        blobs, manifest = dict(self.blobs), copy.deepcopy(self.manifest)
        for name, data in changed.items():
            blobs[name] = data
            manifest["observations_sha256"][name] = hashlib.sha256(data).hexdigest()
        with self.assertRaisesRegex(ValueError, message):
            attribute.analyze(blobs, manifest)

    def test_fixture_report_matches_observations(self):
        report = attribute.verify()
        self.assertEqual(report["input_state"], "INPUT_MISMATCH")
        self.assertEqual(report["baseline"]["outside_policy"], {"u": 0, "v": 2})

    def test_unhashed_change_is_rejected(self):
        blobs = dict(self.blobs)
        blobs["device/heights.f32"] = bytes(len(blobs["device/heights.f32"]))
        with self.assertRaisesRegex(ValueError, "changed observation"):
            attribute.analyze(blobs, self.manifest)

    def test_missing_observation_is_rejected(self):
        blobs = dict(self.blobs)
        del blobs["device-warp/stages.u32"]
        with self.assertRaisesRegex(ValueError, "inventory"):
            attribute.analyze(blobs, self.manifest)

    def test_source_substitution_is_rejected(self):
        first, second = (f"original/{m}.original-matrix.f32" for m in ev.MEMBERS[:2])
        self.rejected("original geometry", **{first: self.blobs[second], second: self.blobs[first]})

    def test_role_substitution_is_rejected(self):
        heights = np.frombuffer(self.blobs["device/heights.f32"], ev.F32).reshape(3, 12, ev.LEVELS)
        self.rejected("target or level", **{"device/heights.f32": heights[[1, 0, 2]].tobytes()})

    def test_level_substitution_is_rejected(self):
        heights = np.frombuffer(self.blobs["device/heights.f32"], ev.F32).reshape(3, 12, ev.LEVELS).copy()
        heights[1, 9, [76, 77]] = heights[1, 9, [77, 76]]
        self.rejected("target or level", **{"device/heights.f32": heights.tobytes()})

    def test_target_substitution_is_rejected(self):
        targets = np.frombuffer(self.blobs["device/targets.f32"], ev.F32).reshape(3, ev.LEVELS)
        self.rejected("target or level", **{"device/targets.f32": targets[[1, 0, 2]].tobytes()})

    def test_candidate_operands_cannot_pass_as_original_operands(self):
        stages = np.frombuffer(self.blobs["device/stages.u32"], "<u4").reshape(2, -1)[::-1].tobytes()
        blobs, manifest = dict(self.blobs), copy.deepcopy(self.manifest)
        blobs["device/stages.u32"] = stages
        manifest["observations_sha256"]["device/stages.u32"] = hashlib.sha256(stages).hexdigest()
        report = attribute.analyze(blobs, manifest)
        first = report["operation_graph"]["hardware"]["original"]["components"]["v"]["first_differing_operation"]
        self.assertNotEqual(first, "quotient")
        self.assertNotEqual(report, ev.load(attribute.FIXTURE / "report.json"))

    def test_decimal_narrowing_differs_from_binary64_narrowing(self):
        # Just above the midpoint of 1 and its binary32 successor, but nearest to it in binary64.
        text = "1.00000005960464477540"
        self.assertEqual(float(np.float32(float(text))), 1.0)
        self.assertGreater(float(ev.nearest_f32(text)), 1.0)


if __name__ == "__main__":
    unittest.main()
