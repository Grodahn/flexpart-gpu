#!/usr/bin/env python3
"""Offline checks of the Europe campaign (#613): the frozen file and the evaluation with synthetic receipts."""
import copy
import hashlib
import json
import unittest
import zipfile

import europe_scale as europe

CAMPAIGN = json.loads(europe.CAMPAIGN.read_bytes())
TOTAL, STEPS = 50_000_000, 192
LEFT_PER_STEP = 1000
DATASET = "d" * 64
MASS = europe.binary32(0.1)


def ledger():
    steps = []
    for index in range(STEPS + 1):
        before = TOTAL - LEFT_PER_STEP * index
        left = LEFT_PER_STEP if index < STEPS else 0
        rows = [("release", TOTAL if index == 0 else 0, before), ("sample", 0, before),
                ("horizontal_exit", left, before - left), ("close", 0, before - left)]
        steps.append({"time_seconds": 900 * index, "species": [[
            {"phase": phase, "transfer_kg": moved * MASS, "airborne_kg": live * MASS} for phase, moved, live in rows]]})
    return steps


def run_of(arm="uncached", model_ms=1000.0):
    """Receipt and ledger of one process."""
    declared = europe.workload(CAMPAIGN, arm, DATASET)
    batches = [{"cohorts": [{"start": a, "end": a + 25_000_000}], "step_ms": [1.0] * (STEPS + 1)} for a in (0, 25_000_000)]
    live = [TOTAL - LEFT_PER_STEP * i for i in range(STEPS)]
    steps = ledger()
    raw = {"state": "COMPLETE", "workload": declared, "adapter": "a", "executable_sha256": "e", "batches": batches,
           "plan": {"batch_count": 2, "cohort_capacity": 25_000_000}, "process_wall_ms": model_ms + 100,
           "timing": {"model_wall_ms": model_ms, "startup": {}, "weather_parts_ms": {"geometry": 5.0},
                      "stages_ms": {"weather": 600.0, "transport_with_ledger_readback": 80.0}},
           "weather": {"preparations": 34, "cache": {}}, "ledger": {"state": "PASS"},
           "population": {"active_by_interval": live, "exits_by_interval": [LEFT_PER_STEP] * STEPS},
           "particle_steps": {"active": sum(live), "dispatched": TOTAL * STEPS}, "memory": {},
           "cohort_execution": {"ledger_readbacks": 2 * (STEPS + 1)}, "unmeasured": {"wind_sampling_ms": "why"}}
    return copy.deepcopy(raw), steps


def evaluate(raw, steps):
    data = json.dumps({"steps": steps}).encode()
    raw["ledger"].setdefault("sha256", hashlib.sha256(data).hexdigest())
    return europe.evaluate(CAMPAIGN, DATASET, raw, data)


class CampaignTest(unittest.TestCase):
    def test_retained_runs_give_the_retained_report(self):
        folder = europe.CAMPAIGN.with_suffix("")
        report = json.loads((folder / "report.json").read_bytes())
        with zipfile.ZipFile(folder / "runs.zip") as runs:
            files = [(runs.read(f"{name}/receipt.json"), runs.read(f"{name}/ledger.json")) for name in ("uncached-1", "uncached-2")]
        processes = [europe.evaluate(CAMPAIGN, report["dataset_sha256"], json.loads(receipt), book) for receipt, book in files]
        self.assertEqual(report["receipt_sha256"], [hashlib.sha256(receipt).hexdigest() for receipt, _ in files])
        self.assertEqual(report["campaign_sha256"], hashlib.sha256(europe.CAMPAIGN.read_bytes()).hexdigest())
        self.assertEqual(report["processes"], json.loads(json.dumps(processes)))
        self.assertEqual(report["comparison"], europe.compare(CAMPAIGN, processes))

    def test_frozen_file_is_the_target_workload(self):
        facts = europe.check(CAMPAIGN)
        self.assertEqual((facts["intervals"], facts["analyses_per_pass"], facts["grid"]), (192, 17, [281, 169]))
        self.assertEqual(CAMPAIGN["simulation"]["particles"], TOTAL)
        # No particle can leave in the first step.
        self.assertGreater(facts["wind_to_leave_in_first_step_m_s"], 200)

    def test_changed_campaign_is_refused(self):
        for path, value in ((("dataset", "request_sha256"), "0"), (("simulation", "end_utc"), "2019-01-11T00:00:00Z"),
                            (("simulation", "dt_seconds"), 1000), (("simulation", "species", "sha256"), "0"),
                            (("simulation", "release", "geometry", "spread", "lon_deg"), [-25.0, 25.0])):
            changed = copy.deepcopy(CAMPAIGN)
            target = changed
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path), self.assertRaises(ValueError):
                europe.check(changed)


    def test_arms_differ_only_in_the_cache(self):
        plain, cached = (europe.workload(CAMPAIGN, arm, DATASET) for arm in ("uncached", "cached"))
        self.assertEqual(plain["simulation"], cached["simulation"])
        self.assertIsNone(plain["resources"].pop("weather_cache"))
        self.assertIsNotNone(cached["resources"].pop("weather_cache"))
        self.assertEqual(plain["resources"], cached["resources"])
        with self.assertRaises(ValueError):
            europe.workload(CAMPAIGN, "cached", "unknown")


class EvaluationTest(unittest.TestCase):
    def test_counts_follow_from_the_ledger(self):
        run = evaluate(*run_of())
        self.assertEqual(run["dispatched_steps"], TOTAL * STEPS)
        self.assertEqual(run["active_steps"], sum(TOTAL - LEFT_PER_STEP * i for i in range(STEPS)))
        self.assertEqual(run["exited"], LEFT_PER_STEP * STEPS)
        self.assertAlmostEqual(run["parts_s"]["other"], 0.32)

    def test_incomplete_or_foreign_receipts_are_refused(self):
        def drop_batch(r, _): r["batches"].pop()
        def drop_step(r, _): r["batches"][1]["step_ms"].pop()
        def drop_boundary(_, s): s.pop()
        def overlap(r, _): r["batches"][1]["cohorts"][0]["start"] -= 1
        def smaller(r, _): r["workload"]["simulation"]["particles"] = 1_000_000
        def failed(r, _): r["state"] = "FAILED"
        def dataset(r, _): r["workload"]["simulation"]["dataset"]["dataset_sha256"] = "x"
        def budget(r, _): r["workload"]["resources"]["gpu_budget_bytes"] += 1
        def cache(r, _): r["workload"]["resources"]["weather_cache"] = {"host_bytes": 1, "gpu_bytes": 1}
        def other_ledger(r, _): r["ledger"]["sha256"] = "x"
        def other_count(r, _): r["population"]["active_by_interval"][7] -= 1
        def nonfinite(_, s): s[3]["species"][0][1]["airborne_kg"] = float("nan")
        def lost(_, s): s[3]["species"][0][3]["airborne_kg"] -= MASS
        def other_sink(_, s): s[3]["species"][0].append({"phase": "dry", "transfer_kg": MASS, "airborne_kg": 0.0})
        for change in (drop_batch, drop_step, drop_boundary, overlap, smaller, failed, dataset, budget, cache,
                       other_ledger, other_count, nonfinite, lost, other_sink):
            raw, steps = run_of()
            change(raw, steps)
            with self.subTest(change.__name__), self.assertRaises(ValueError):
                evaluate(raw, steps)

    def test_cache_finding_needs_separate_repeated_times(self):
        runs = [evaluate(*run_of(arm, ms)) for arm, ms in
                (("uncached", 2000.0), ("uncached", 2100.0), ("cached", 1000.0), ("cached", 1100.0))]
        result = europe.compare(CAMPAIGN, runs)
        self.assertTrue(result["cache"]["finding"] and result["sustained_load"])
        self.assertEqual((result["fastest_arm"], result["bottlenecks"]), ("cached", ["other", "weather"]))
        self.assertFalse(europe.compare(CAMPAIGN, runs[1:3])["cache"]["finding"])
        with self.assertRaises(ValueError):
            europe.compare(CAMPAIGN, runs[2:])
        runs[2]["ledger_sha256"] = "other"
        with self.assertRaises(ValueError):
            europe.compare(CAMPAIGN, runs)


if __name__ == "__main__":
    unittest.main()
