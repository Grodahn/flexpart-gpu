#!/usr/bin/env python3
"""Offline checks of the vertical boundary classification (#62)."""

import copy
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vertical_boundaries as boundaries  # noqa: E402


class VerticalBoundaries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = boundaries.load(boundaries.FIXTURE / "registration.json")
        cls.original = boundaries.read_original(boundaries.FIXTURE / "output.txt")
        cls.device_path = sorted(boundaries.FIXTURE.glob("device-*.json"))[0]
        cls.device = boundaries.load(cls.device_path)

    def test_committed_files_reproduce(self):
        boundaries.check()

    def test_philox_known_answer(self):
        # Random123 known-answer test for philox4x32-10.
        self.assertEqual(boundaries.philox([0] * 4, [0] * 2),
                         [0x6627E8D5, 0xE169C58D, 0xBC57AC4C, 0x9B00DBD8])

    def test_every_lane_class_and_regime_is_covered(self):
        rows = boundaries.lanes(self.registration)
        self.assertEqual(len(rows), 66)
        classes = {lane["id"] for lane in self.registration["lane_classes"]}
        self.assertEqual({row["class"] for row in rows}, classes)
        for name in classes:
            self.assertEqual({row["regime"] for row in rows if row["class"] == name}, {0, 1, 2})

    def test_original_exercises_every_boundary_operation(self):
        counts = boundaries.coverage(self.registration, self.original)
        total = {key: sum(group[key] for group in counts.values()) for key in next(iter(counts.values()))}
        self.assertEqual(total["rows"], 792)
        for key in ("ground", "pbl_top", "mod_applied", "icbt_minus_one"):
            self.assertGreater(total[key], 0, key)

    def test_original_height_follows_its_own_displacement(self):
        """Every T row is the reflection rule applied to delz, recomputed from the stored values."""
        for group in self.registration["groups"]:
            for step in range(group["steps"]):
                for index, lane in enumerate(boundaries.lanes(self.registration)):
                    h = self.registration["regimes"][lane["regime"]]["h"]
                    for substep in range(group["substeps"]):
                        row = boundaries.original_operation(group, self.original, index, step,
                                                            substep, lane["z"], h)
                        before, delz = row["z_before_m"], row["delz_m"]
                        if row["mod_applied"]:
                            delz = math.fmod(delz, h)
                        if row["operation"] == "ground":
                            expected = -before - delz
                        elif row["operation"] == "pbl_top":
                            expected = -before - delz + 2.0 * h
                        else:
                            expected = before + delz
                        self.assertAlmostEqual(row["z_after_m"], expected, delta=1e-3 * max(1.0, h))
                        self.assertEqual(row["icbt"], -1 if row["operation"] != "none" else 1)

    def test_pbl_top_is_permeable_for_the_mean_wind(self):
        chain = boundaries.chain(self.registration, self.original)
        for case in ("escape", "escape-slow"):
            self.assertTrue(chain[case]["calls"][0]["above_pbl_after_call"], case)
        self.assertFalse(chain["reentry"]["calls"][0]["above_pbl_after_call"])

    def test_model_top_routes(self):
        chain = boundaries.chain(self.registration, self.original)
        top = chain["grid"]["height_nz_m"]
        self.assertFalse(chain["model-top"]["calls"][0]["nstop"])
        self.assertLess(chain["model-top"]["calls"][0]["z_m"], top)
        self.assertTrue(chain["model-top-backward-settling"]["calls"][0]["nstop"])

    def test_changed_variant_breaks_the_closure(self):
        device = copy.deepcopy(self.device)
        device["trace"]["v7"]["fine1"][0][0][0][0] += 1.0
        report = boundaries.compare_device(self.registration, self.original, device)
        self.assertFalse(report["points"]["closure"])

    def test_missing_variant_fails(self):
        device = copy.deepcopy(self.device)
        del device["trace"]["v7"]
        with self.assertRaises(KeyError):
            boundaries.compare_device(self.registration, self.original, device)


if __name__ == "__main__":
    unittest.main()
