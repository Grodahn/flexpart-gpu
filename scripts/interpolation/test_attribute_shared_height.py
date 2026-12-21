#!/usr/bin/env python3
"""Exercise the #311 evidence gates against coherent and corrupted profiles."""
import copy
from pathlib import Path
import struct
import sys
import unittest

import attribute_shared_height as attribution

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "corpus"))
import m1_selection

REFERENCE_11_2 = attribution.FIXTURES / "etex/m1-reference-11.2-v1"
REBASELINE_11_2 = attribution.FIXTURES / "etex/m1-rebaseline-11.2-v1"


def original_words(reference=None):
    """Target and full-level pressure words of the original attribution probe of one release."""
    if m1_selection.selected(reference) == m1_selection.TARGET:
        m1_selection.admit_reference(REFERENCE_11_2)
        directory = REFERENCE_11_2 / "attribution"
        raw = (directory / "original.f32").read_bytes()
        identity = attribution.read(directory / "identity.json")
        attribution.require(identity["outputs_identical"] is True
                            and identity["pristine_output_sha256"] == identity["instrumented_output_sha256"]
                            == attribution.digest(raw), "trace changes the 11.2 original output bits")
        _, source, trace = attribution.decode_original(raw, (directory / "trace.txt").read_text())
        return source["target"], source["pressure"], trace
    report = attribution.read(attribution.FIXTURES / "interpolation/shared-height-attribution-v1/report.json")
    attribution.require(report["original_revision"] == m1_selection.pinned_commit("11.1"), "#311 original pin")
    rows = report["heights"]
    return (tuple(r["original_native_bits"]["target"] for r in rows),
            tuple(r["original_native_bits"]["pressure"] for r in rows), [r["original_operands_bits"] for r in rows])


class SelectedReferenceTests(unittest.TestCase):
    """The attribution gates run on the originals of one explicit release (#374)."""

    def check(self, reference=None):
        target, pressure, trace = original_words(reference)
        self.assertEqual((len(target), len(pressure), len(trace)), (attribution.LEVELS,) * 3)
        self.assertEqual(target[0], 0)
        self.assertEqual([row["pressure"] for row in trace[1:]], list(pressure[1:]))
        return target, pressure, trace

    def target_candidate(self):
        m1_selection.admit_rebaseline(REBASELINE_11_2, REFERENCE_11_2)
        return [attribution.read(REBASELINE_11_2 / "candidate" / name) for name in (
            "initializer-272-observation.json", "initializer-272.json", "wind-294-candidate.json")]

    def test_selected_reference_has_a_complete_original_profile(self):
        self.check()

    def test_each_reference_has_the_same_original_words(self):
        self.assertEqual(*(self.check(reference) for reference in m1_selection.RELEASES))

    def test_11_2_candidate_passes_the_gates_with_the_314_pressure_words(self):
        target, pressure, _ = self.check("11.2")
        observation, baseline, wind = self.target_candidate()
        rows, _ = attribution.candidate_observation(
            observation, baseline, baseline, {"candidate": wind}, refreshed=True,
            pin=m1_selection.pinned_commit("11.2"))
        self.assertEqual([row["level"][3] for row in rows[1:]], list(pressure[1:]))
        residuals = [attribution.value(row["device_height_bits"]) - attribution.value(word)
                     for row, word in zip(rows, target, strict=True)]
        recorded = attribution.read(REBASELINE_11_2 / "comparison/initializer-325.json")
        self.assertEqual(sum(r != 0 for r in residuals), recorded["differing_height_words"])
        self.assertEqual(max(map(abs, residuals)), recorded["max_abs_error"])

    def test_mixed_release_and_changed_words_fail_closed(self):
        observation, baseline, wind = self.target_candidate()
        with self.assertRaisesRegex(ValueError, "invalid GPU or oracle status"):
            attribution.candidate_observation(observation, baseline, baseline, {"candidate": wind}, refreshed=True)
        raw = bytearray((REFERENCE_11_2 / "attribution/original.f32").read_bytes())
        raw[-4:] = struct.pack("<f", 1.0)
        trace = (REFERENCE_11_2 / "attribution/trace.txt").read_text()
        with self.assertRaisesRegex(ValueError, "original target or datum"):
            attribution.decode_original(bytes(raw), trace)
        with self.assertRaisesRegex(ValueError, "incomplete original trace"):
            attribution.decode_original(bytes((REFERENCE_11_2 / "attribution/original.f32").read_bytes()),
                                        "\n".join(trace.splitlines()[:-1]))
        with self.assertRaisesRegex(ValueError, "unsupported"):
            original_words("11.0")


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
