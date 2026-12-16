#!/usr/bin/env python3
"""Exercise the #311 evidence gates against coherent and corrupted profiles."""
import copy
import unittest

import attribute_shared_height as attribution


class SharedHeightAttributionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        initializer, cls.geometry, cls.wind_dir, cls.wind = attribution.frozen_evidence()
        cls.baseline = attribution.read(initializer)
        cls.report = attribution.read(
            attribution.FIXTURES / "interpolation/shared-height-attribution-v1/report.json"
        )
        report = cls.report
        cls.candidate = {
            "selected_xy_zero_based": report["selected_xy_zero_based"],
            "device_status": report["device_status"],
            "upload_sha256": report["upload_sha256"],
            "datum": report["datum"],
            "ordering": "surface_to_top",
            "downstream_same_target_buffer": True,
            "surface_bits": report["surface_thermodynamics"]["candidate_bits"],
            "rows": [r["candidate_native_bits"] for r in report["heights"]],
        }

    def check(self, candidate, baseline=None):
        return attribution.candidate_observation(
            candidate, baseline or self.baseline, self.baseline, self.wind
        )

    def test_complete_replays_and_selected_pressure_effect(self):
        rows, _ = self.check(self.candidate)
        self.assertEqual(len(rows), 138)
        observed = self.report["heights"]
        self.assertEqual(max(r["absolute_error_m"] for r in observed), 0.00244140625)
        self.assertEqual(observed[2]["first_differing_layer_operand"], "pressure")
        self.assertEqual(observed[2]["candidate_replay_operands_bits"]["pressure"] + 1,
                         observed[2]["original_operands_bits"]["pressure"])
        for slot in (2, 4, 39):
            self.assertEqual(observed[slot]["diagnostic_variants"]["coefficients_first"]
                             ["residual_vs_original_m"], 0)
        self.assertEqual(self.report["summary"]["original_operands_and_logged_values"]
                         ["nonzero_residual_slots"], 0)
        self.assertEqual(attribution.summarize(observed), self.report["summary"])

    def test_wind_target_only_effect_reproduces_on_frozen_support(self):
        wind = attribution.wind_sensitivity(
            self.geometry, self.wind_dir, self.wind, self.report["heights"]
        )
        self.assertEqual(wind, self.report["wind_counterfactuals"])
        self.assertEqual(len(wind), 5)
        self.assertTrue(all(0.97 < row["observed_error_fraction_removed"] < 1 for row in wind))

    def test_wrong_upload_even_with_matching_mutated_fresh_receipt_fails_closed(self):
        observation = copy.deepcopy(self.candidate)
        baseline = copy.deepcopy(self.baseline)
        observation["upload_sha256"] = "0" * 64
        baseline["cases"]["era5"]["target"]["initial_source"]["input_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "wrong source upload"):
            self.check(observation, baseline)

    def test_wrong_column_and_datum_fail_closed(self):
        for field, altered, expected in (
            ("selected_xy_zero_based", [43, 0], "wrong candidate column"),
            ("datum", "asl", "wrong candidate datum"),
            ("ordering", "top_to_surface", "wrong candidate datum or ordering"),
        ):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, expected):
                self.check(dict(self.candidate, **{field: altered}))

    def test_wrong_native_level_and_unobserved_device_copy_fail_closed(self):
        observation = copy.deepcopy(self.candidate)
        observation["rows"][2]["level"][0] -= 1
        with self.assertRaisesRegex(ValueError, "wrong model level"):
            self.check(observation)
        observation = copy.deepcopy(self.candidate)
        observation["rows"][2]["device_height_bits"] ^= 1
        with self.assertRaisesRegex(ValueError, "upload/device target bits differ"):
            self.check(observation)

    def test_asl_lane_substitution_fails_even_with_honest_datum_label(self):
        observation = copy.deepcopy(self.candidate)
        level = observation["rows"][2]["level"]
        level[4] = level[5]
        with self.assertRaisesRegex(ValueError, "wrong native AGL input"):
            self.check(observation)


if __name__ == "__main__":
    unittest.main()
