#!/usr/bin/env python3
"""Offline checks of the #212 decision: it follows from the evidence and could have failed."""
import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rrint1_timing as timing  # noqa: E402

STEP = 10800


class TestRrint1Timing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.decision, cls.receipt = timing.verify()
        producer = json.loads((timing.EVIDENCE / "producer.json").read_bytes())
        cls.unit_mm = producer["unit_m"] * 1000
        cls.case = producer["cases"][timing.MODEL_CASE]
        cls.runs = {direction: timing.parse_run(timing.read_text(
            timing.EVIDENCE / f"{timing.MODEL_CASE}-{direction}.txt.gz"), 7 * STEP) for direction in timing.DIRECTIONS}

    def test_committed_decision_is_misaligned_by_one_interval(self):
        self.assertEqual(self.decision["verdict"], "MISALIGNED")
        self.assertEqual(self.decision["measured"]["use_minus_physical_in_intervals"],
                         {"forward": [1.0, 1.0, 1.0], "backward": [1.0, 0.333333, -0.333333]})

    def test_forward_consumer_without_the_lag_is_aligned(self):
        run = copy.deepcopy(self.runs["forward"])
        run["rates"] = {time - STEP: rates for time, rates in run["rates"].items()}
        result = timing.analyse_case(self.case, {"forward": run}, self.unit_mm)["forward"]
        self.assertEqual(result["use_minus_physical_s"], {"0": [0], "1": [0], "2": [0]})
        self.assertEqual(result["conserving_shifts"], [0])

    def test_constant_rain_cannot_fix_a_time(self):
        case = copy.deepcopy(self.case)
        for param in timing.PARAMETERS:
            case["raw_units"][param] = [[4] * 36 for _ in range(8)]
        for messages in case["files"].values():
            for message in messages:
                message["values"] = [4 * self.unit_mm / 3] * 36
        with self.assertRaisesRegex(ValueError, "do not fix one physical time"):
            timing.analyse_case(case, {}, self.unit_mm)

    def test_verdict_needs_the_control_and_single_offsets(self):
        measured = self.decision["measured"]
        cases, control = measured["cases"], measured["control_rrint0_numpf1"]
        self.assertEqual(timing.verdict(cases, control)[0], "MISALIGNED")
        aligned = copy.deepcopy(cases)
        for case in aligned.values():
            for direction in timing.DIRECTIONS:
                case[direction]["use_minus_physical_s"] = {"0": [0], "1": [0], "2": [0]}
        self.assertEqual(timing.verdict(aligned, control)[0], "ALIGNED")
        broken = copy.deepcopy(control)
        broken["forward"]["impulse_lag"]["max_s"] = 3600.0
        self.assertEqual(timing.verdict(cases, broken)[0], "UNRESOLVED")
        ambiguous = copy.deepcopy(cases)
        ambiguous[timing.MODEL_CASE]["forward"]["use_minus_physical_s"]["1"] = [0, STEP]
        self.assertEqual(timing.verdict(ambiguous, control)[0], "UNRESOLVED")

    def test_wrong_label_or_stored_member_is_rejected(self):
        case = copy.deepcopy(self.case)
        case["files"]["EA18120103"][2]["step"] = "2"
        with self.assertRaisesRegex(ValueError, "unexpected precipitation labels"):
            timing.analyse_case(case, {}, self.unit_mm)
        run = copy.deepcopy(self.runs["forward"])
        run["members"][STEP, 1][14] += 0.01
        with self.assertRaisesRegex(ValueError, "stored members differ"):
            timing.analyse_case(self.case, {"forward": run}, self.unit_mm)

    def test_model_with_a_shifted_sample_time_is_rejected(self):
        text = timing.read_text(timing.EVIDENCE / "model-forward.txt.gz")
        run = self.runs["forward"]
        timing.analyse_model(text, run, 7 * STEP, 1e-5)
        lines = [line.split(" ") for line in text.splitlines()]
        shifted = "\n".join(" ".join([w[0], str(max(0, int(w[1]) - 900)), *w[2:]]) if w[0] == "CALL" else " ".join(w)
                            for w in lines)
        with self.assertRaisesRegex(ValueError, "does not sample at its own time"):
            timing.analyse_model(shifted, run, 7 * STEP, 1e-5)

    def test_changed_evidence_is_rejected(self):
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch) / "evidence"
            shutil.copytree(timing.EVIDENCE, directory)
            path = directory / "model-forward.txt.gz"
            path.write_bytes(path.read_bytes() + b"\0")
            with self.assertRaisesRegex(ValueError, "evidence differs"):
                timing.verify_receipt(directory)

    def test_variant_with_a_second_change_is_rejected(self):
        variant = self.receipt["numpf3_variant"]
        with tempfile.TemporaryDirectory() as scratch:
            directory = Path(scratch)
            (directory / "source-before.sha256").write_text("a  src/par_mod.f90\nb  src/interpol_mod.f90\n")
            (directory / "source-after.sha256").write_text("c  src/par_mod.f90\nd  src/interpol_mod.f90\n")
            (directory / "par_mod.diff").write_text("\n".join(variant["diff"]) + "\n")
            with self.assertRaisesRegex(ValueError, "unexpected source change"):
                timing.instrument_record(directory, {}, {})


if __name__ == "__main__":
    unittest.main()
