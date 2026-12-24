#!/usr/bin/env python3
"""Offline checks of the joint transport baseline: its receipts and its small helper programs."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/benchmarks"), str(ROOT / "scripts/scale")]
import before_after  # noqa: E402
import pass_times  # noqa: E402
from process_memory import parse_sample  # noqa: E402

RECEIPTS = ROOT / "fixtures/benchmarks/integrated-transport-v1"


def load(name):
    return json.loads((RECEIPTS / name).read_text(encoding="utf-8"))


def run(arm, repetition, state="same", seconds=1.0):
    return {"arm": arm, "repetition": repetition, "warmup": repetition == 0, "final_state_sha256": state,
            "phases": dict.fromkeys(before_after.PHASES, seconds)}


class HelperTest(unittest.TestCase):
    def test_before_after_excludes_the_warmup_and_reports_the_ratio_of_medians(self):
        runs = [run(arm, i, seconds=100.0 if i == 0 else value) for arm, value in (("before", 6.0), ("after", 2.0)) for i in range(4)]
        self.assertEqual(before_after.summarize(runs)["before_over_after"]["model_wall_seconds"], 3.0)

    def test_before_after_rejects_different_final_particles(self):
        with self.assertRaises(ValueError):
            before_after.summarize([run("before", 1), run("after", 1, state="other")])

    def test_pass_times_accounts_for_the_complete_command_buffer(self):
        events = [("command_encoder", 0, 0, 0, pass_times.STEP_ENCODER), ("copy", 0, 0, 8, ""), ("pass_end", 0, 0, 0, "a"),
                  ("pass_end", 0, 0, 0, "b"), ("finish", 0, 0, 0, "")]
        ticks = [0, 10, 30, 31, 61, 65]
        cost = pass_times.pass_times({"events": events, "ticks": (1e6, ticks)})
        self.assertEqual((cost["copies and barriers before a"], cost["a"], cost["b"]), (10, 20, 30))
        self.assertEqual(sum(cost.values()), 65)
        with self.assertRaises(ValueError):
            pass_times.pass_times({"events": events, "ticks": (1e6, [*ticks, 70])})

    def test_memory_sample_ignores_incomplete_lines(self):
        self.assertEqual(parse_sample("1 2 3\n"), [1.0, 2.0, 3.0])
        self.assertIsNone(parse_sample("3\n"))


class ReceiptTest(unittest.TestCase):
    def test_all_gpu_results_come_from_one_revision_and_its_programs(self):
        campaign = load("campaign.json")
        revision, programs = campaign["candidate_revision"], campaign["programs"]
        scale = programs["m1-scale-run"]
        for name in ("scale/performance-ledger.json", "scale/performance-checkpoints.json", "scale/repeat.json", "scale/stage.json"):
            self.assertEqual((load(name)["candidate_revision"], load(name)["candidate_executable_sha256"]), (revision, scale), name)
        self.assertEqual(load("scale/capacity.json")["candidate_executable_sha256"], scale)
        for name in ("scale/step-cost.json", "scale/step-cost-10k-30k.json"):
            self.assertEqual((load(name)["revision"], load(name)["executable_sha256"]["plain"]), (revision, scale), name)
        self.assertEqual(load("scale/pass-times.json")["revision"], revision)
        self.assertEqual(load("paired/admission.json")["candidate_executable_sha256"], programs["bench-canonical"])
        self.assertEqual(load("paired/before-after.json")["programs"]["after"],
                         {"revision": revision, "executable_sha256": programs["bench-canonical"]})

    def test_timing_is_complete_and_the_regressions_are_bit_identical(self):
        for name in ("scale/performance-ledger.json", "scale/performance-checkpoints.json"):
            document = load(name)
            self.assertTrue(document["complete"])
            self.assertTrue(all(row["runs"] == 3 and row["failed"] == 0 for row in document["summary"].values()))
        aggregate = load("paired/aggregate.json")
        self.assertEqual(aggregate["sizes_not_measured"], [])
        self.assertTrue(all(row["repetitions"] == 3 for row in aggregate["series"].values()))
        self.assertEqual(load("paired/admission.json")["verdict"], "INPUT_EQUIVALENT")
        self.assertTrue(load("scale/repeat.json")["bit_identical"])
        regression = load("scale/m1-regression.json")
        self.assertEqual((regression["bit_identical"], regression["claim"]), (True, "NO_REGISTERED_RESULT"))


if __name__ == "__main__":
    unittest.main()
