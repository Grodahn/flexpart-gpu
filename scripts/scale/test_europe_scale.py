#!/usr/bin/env python3
"""Offline checks of the Europe campaigns (#613, #614): the frozen files and the evaluation with synthetic receipts."""
import contextlib
import copy
import hashlib
import io
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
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


# ---------------------------------------------------------------- 21 days (#614)

LONG = json.loads(europe.CAMPAIGN_21D.read_bytes())
TEMPLATE = json.loads((europe.ROOT / "fixtures/scale/europe-21d-50m-614-execution-template.json").read_bytes())
LONG_STEPS, WINDOW, ANALYSES = 2016, 192, 169
# Cost of a living and of an empty slot in one step [ns], about that of #613.
LIVING_NS, EMPTY_NS = 128.0, 18.0
ADAPTER = {"name": "Synthetic adapter", "driver_info": "1.0"}


def execution():
    """A complete execution. All values are synthetic and qualify nothing."""
    value = copy.deepcopy(TEMPLATE)
    value["id"] = "synthetic"
    value["program"] = {"executable_sha256": "e" * 64, "source_revision": "a" * 40}
    value["adapter"] = dict(ADAPTER)
    value["resources"] |= {"host_budget_bytes": 12_000_000_000, "host_reserve_bytes": 1_200_000_000,
                           "gpu_budget_bytes": 2 ** 31, "gpu_reserve_bytes": 429_496_730}
    value["stop"]["available_host_bytes_at_start"] = 14_000_000_000
    value["decisions"] = {name: "synthetic" for name in value["decisions"]}
    value["schema"] = europe.EXECUTION_SCHEMA
    value["admission"] = {"receipt": {"file": "admission.json", "sha256": "f" * 64}, "identity": {
        "executable_sha256": "e" * 64, "dataset_sha256": LONG["dataset"]["dataset_sha256"]}}
    value["plan"] = {"batches": 5, "cohort_capacity": 1, "device_peak_bytes": 1, "host_peak_bytes": 1}
    return value


def bound():
    return europe.bind_execution(LONG, execution())


def shrinking():
    """Living particles at the start of each interval: the population of #613, then almost all leave."""
    with zipfile.ZipFile(europe.CAMPAIGN.with_suffix("") / "runs.zip") as runs:
        living = json.loads(runs.read("uncached-1/receipt.json"))["population"]
    counts = [*living["active_by_interval"], living["final_active"]]
    while len(counts) <= LONG_STEPS:
        counts.append(counts[-1] * 997 // 1000)
    return counts


def long_run(living=None, slot_ns=(LIVING_NS, EMPTY_NS), batches=5, campaign=None):
    """Receipt, ledger and samples of a synthetic process over 21 days."""
    living, campaign = living or shrinking(), campaign or bound()
    ledger_steps = []
    for index, live in enumerate(living):
        after = living[index + 1] if index < LONG_STEPS else live
        rows = [("release", TOTAL if index == 0 else 0, live), ("sample", 0, live), ("horizontal_exit", live - after, after),
                ("close", 0, after)]
        ledger_steps.append({"time_seconds": 900 * index, "species": [[
            {"phase": phase, "transfer_kg": moved * MASS, "airborne_kg": left * MASS} for phase, moved, left in rows]]})
    ledger = json.dumps({"steps": ledger_steps}).encode()
    size = TOTAL // batches
    step_ms = [(live * slot_ns[0] + TOTAL * slot_ns[1]) / 1e6 / batches for live in living[:-1]] + [4.0]
    rows = [{"cohorts": [{"start": size * i, "end": size * (i + 1)}], "step_ms": step_ms, "weather_ms": 2300.0 * ANALYSES,
             "adoption_ms": 6000.0, "transport_with_ledger_readback_ms": sum(step_ms), "allocation_ms": 150.0,
             "confirmation_and_particle_readback_ms": 10.0, "horizon_ms": 2300.0 * ANALYSES + 6000.0 + sum(step_ms),
             "weather_cache": {"hits": 0, "misses": ANALYSES, "prepared": ANALYSES, "evictions": 0}} for i in range(batches)]
    stages = {"weather": sum(r["weather_ms"] for r in rows), "bracket_adoption": sum(r["adoption_ms"] for r in rows),
              "transport_with_ledger_readback": sum(r["transport_with_ledger_readback_ms"] for r in rows)}
    model, start = sum(stages.values()) + 1000, europe.seconds(LONG["simulation"]["start_utc"])
    raw = {"state": "COMPLETE", "adapter": ADAPTER | {"backend": "vulkan"}, "executable_sha256": "e" * 64, "batches": rows,
           "workload": europe.workload(campaign, "synthetic", LONG["dataset"]["dataset_sha256"]),
           "plan": {"batch_count": batches, "cohort_capacity": size}, "process_wall_ms": model + 700,
           "timing": {"model_wall_ms": model, "startup": {}, "stages_ms": stages, "weather_parts_ms": {"geometry": 5.0}},
           "weather": {"preparations": batches * ANALYSES,
                       "cache": {"total": {"hits": 0, "misses": batches * ANALYSES, "prepared": batches * ANALYSES, "evictions": 0}},
                       "records": [{"epoch_s": start + 10_800 * i} for _ in range(batches) for i in range(ANALYSES)]},
           "ledger": {"state": "PASS", "sha256": europe.sha256(ledger)},
           "population": {"active_by_interval": living[:-1],
                          "exits_by_interval": [a - b for a, b in zip(living, living[1:])]},
           "particle_steps": {"active": sum(living[:-1]), "dispatched": TOTAL * LONG_STEPS},
           "memory": {"host_peak_resident_bytes": 1_600_000_000},
           "cohort_execution": {"ledger_readbacks": batches * 2017, "adopted_brackets": batches * (ANALYSES - 1)}, "unmeasured": {}}
    return copy.deepcopy(raw), ledger, samples(raw["process_wall_ms"] / 1000)


def samples(end, growth=1.0, gap=16, builds=0):
    """One sample every 16 s. ``growth`` is the working set at the end over that at the start."""
    lines = [",".join(europe.SAMPLES)]
    for i in range(1, int(end / 16)):
        if i == 50 and gap > 16:
            continue
        time = i * 16 + (gap - 16 if i > 50 else 0)
        if time < end:
            working = int(1.0e9 * (1 + (growth - 1) * time / end)) + i % 7 * 3_000_000
            lines.append(f"{time}.0,{i},{969_000_000 + (400_000_000 if i == 3 else 0)},84000000,{working},16000000000,"
                         f"{builds if i == 9 else 0},1695,68,50")
    return "\n".join(lines) + "\n"


def judged(*runs):
    """The complete additional report of synthetic processes."""
    campaign = bound()
    return europe.long_report(campaign, [
        (raw, europe.evaluate(campaign, LONG["dataset"]["dataset_sha256"], raw, ledger), rows) for raw, ledger, rows in runs])


class LongCampaignTest(unittest.TestCase):
    def test_workload_is_that_of_613_over_21_days(self):
        facts = europe.check(LONG)
        self.assertEqual((facts["intervals"], facts["boundaries"], facts["analyses_per_pass"]), (LONG_STEPS, 2017, ANALYSES))
        s = LONG["simulation"]
        self.assertEqual((s["particles"], s["mass_kg"], s["dt_seconds"], LONG["output"]), (TOTAL, 5e6, 900, "ledger_only"))
        self.assertEqual((s["start_utc"], s["end_utc"]), ("2018-12-20T00:00:00Z", "2019-01-10T00:00:00Z"))
        self.assertEqual((s["release"]["id"], s["release"]["geometry"]["spread"]["sampling_seed"]), ("EUROPE-BOX", 3))
        self.assertEqual({k for k in s if s[k] != CAMPAIGN["simulation"][k]}, {"end_utc"})
        retained = json.loads((europe.CAMPAIGN.with_suffix("") / "report.json").read_bytes())
        self.assertEqual(LONG["dataset"]["dataset_sha256"], retained["dataset_sha256"])

    def test_changed_workload_is_refused(self):
        for path, value in ((("simulation", "particles"), 1_000_000), (("simulation", "mass_kg"), 1.0),
                            (("simulation", "release", "geometry", "spread", "sampling_seed"), 4),
                            (("simulation", "dt_seconds"), 450), (("simulation", "end_utc"), "2019-01-10T06:00:00Z"),
                            (("output",), "final_particles"), (("dataset", "request_sha256"), "0" * 64),
                            (("baseline", "campaign_sha256"), "0" * 64), (("budget",), {})):
            changed = copy.deepcopy(LONG)
            target = changed
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path), self.assertRaises(ValueError):
                europe.check(changed)

    def test_nothing_runs_before_the_execution_is_decided(self):
        with self.assertRaisesRegex(ValueError, "open until the hardware qualification"):
            europe.workload(LONG, "synthetic", LONG["dataset"]["dataset_sha256"])
        self.assertEqual(TEMPLATE["campaign"]["sha256"], europe.sha256(europe.CAMPAIGN_21D.read_bytes()))
        with self.assertRaises(ValueError):
            europe.bind_execution(LONG, TEMPLATE)
        with self.assertRaises(ValueError):
            europe.bind_execution(CAMPAIGN, execution())
        self.assertEqual(europe.arms(bound()), {"synthetic": execution()["resources"]})
        changes = [(("decisions", name), None) for name in TEMPLATE["decisions"]]
        changes += [(("stop", name), None) for name in TEMPLATE["stop"]]
        changes += [(("resources", f"{place}_{part}_bytes"), None) for place in ("host", "gpu") for part in ("budget", "reserve")]
        changes += [(("program", "executable_sha256"), None), (("program", "source_revision"), "main"), (("adapter", "name"), None),
                    (("adapter", "driver_info"), None), (("id",), None), (("resources", "gpu_reserve_bytes"), 2 ** 31),
                    (("resources", "transport_order"), "cell_index"), (("retry",), True), (("plan", "batches"), None),
                    (("plan", "seconds"), 1)]
        changes += [(("resources", name), value) for name in europe.AUTOMATIC_RESOURCES for value in (None, {"host_bytes": 290_000_000})]
        for path, value in changes:
            changed = execution()
            target = changed
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path), self.assertRaises(ValueError):
                europe.bind_execution(LONG, changed)

    def test_execution_of_run_1_stays_readable(self):
        old = execution()
        with self.assertRaises(ValueError):
            europe.bind_execution(LONG, old | {"schema": europe.EXECUTION_SCHEMA_V1})
        del old["admission"], old["plan"]
        with self.assertRaises(ValueError):
            europe.bind_execution(LONG, old)
        self.assertNotIn("admission", europe.bind_execution(LONG, old | {"schema": europe.EXECUTION_SCHEMA_V1})["execution"])

    def test_admission_of_another_program_or_dataset_is_refused(self):
        for name in ("executable_sha256", "dataset_sha256"):
            changed = execution()
            changed["admission"]["identity"][name] = "0" * 64
            with self.subTest(name), self.assertRaisesRegex(ValueError, "the admission is for another"):
                europe.bind_execution(LONG, changed)

    def test_another_dataset_is_refused(self):
        with self.assertRaises(ValueError):
            europe.workload(bound(), "synthetic", DATASET)

    def test_estimate_needs_more_than_the_limit_of_613(self):
        expected = europe.estimate(LONG, 29)
        low, high = expected["model_s"]
        self.assertGreater(low, CAMPAIGN["stop"]["process_seconds"])
        self.assertLess(high, TEMPLATE["stop"]["process_seconds"])
        self.assertAlmostEqual(expected["weather_s"], 29 * ANALYSES * 2.32, delta=60)


class LongEvaluationTest(unittest.TestCase):
    def test_course_and_balance_follow_from_the_ledger(self):
        living = shrinking()
        report = judged(long_run(living))
        days = report["details"][0]["course"]["days"]
        self.assertEqual((report["state"], len(days)), ("PASS", 21))
        self.assertEqual(sum(day["active_steps"] for day in days), sum(living[:-1]))
        self.assertEqual(sum(day["dispatched_steps"] for day in days), TOTAL * LONG_STEPS)
        self.assertEqual(sum(day["exits"] for day in days) + days[-1]["living_at_end"], TOTAL)
        self.assertEqual([day["living_at_end"] for day in days], living[96::96])
        first = next(i for i, live in enumerate(living) if live < TOTAL / 2)
        self.assertEqual(report["details"][0]["course"]["hours_above_the_load_limit"], first / 4)

    def test_empty_domain_has_no_cost_for_a_living_particle(self):
        living = [TOTAL if i < 96 else 0 for i in range(LONG_STEPS + 1)]
        report = judged(long_run(living))
        self.assertIsNone(report["details"][0]["course"]["days"][-1]["ns_per_active_step"])
        self.assertEqual(report["against_baseline"]["common_period"]["finding"], "none")

    def test_fewer_living_particles_are_no_better_performance(self):
        report = judged(long_run(), long_run())
        days, compared = report["details"][0]["course"]["days"], report["against_baseline"]
        # The dispatched cost falls to less than half, although the code costs the same.
        self.assertLess(days[-1]["ns_per_dispatched_step"], days[0]["ns_per_dispatched_step"] / 2)
        self.assertLess(compared["whole_run"]["relative_to_baseline"]["transport_ns_per_dispatched_step"], 0.7)
        self.assertGreater(days[-1]["ns_per_active_step"], days[0]["ns_per_active_step"])
        self.assertTrue(compared["common_period"]["equal_population"])
        self.assertEqual(compared["common_period"]["finding"], "none")
        self.assertFalse(compared["whole_run"]["comparable_load"])
        self.assertTrue(any("load was not sustained" in text for text in report["limitations"]))

    def test_only_the_common_period_gives_a_time_finding(self):
        faster, slower = (100.0, 10.0), (170.0, 25.0)
        self.assertEqual(judged(long_run(slot_ns=faster), long_run(slot_ns=faster))["against_baseline"]["common_period"]["finding"],
                         "faster")
        self.assertEqual(judged(long_run(slot_ns=slower), long_run(slot_ns=slower))["against_baseline"]["common_period"]["finding"],
                         "slower")
        single = judged(long_run(slot_ns=faster))["against_baseline"]["common_period"]
        self.assertEqual((single["finding"], single["equal_population"]), ("none", True))
        other = [TOTAL - 1 if i else TOTAL for i in range(LONG_STEPS + 1)]
        foreign = judged(long_run(other, faster), long_run(other, faster))["against_baseline"]["common_period"]
        self.assertEqual((foreign["finding"], foreign["equal_population"], foreign["transport_time_saved_share"]), ("none", False, None))

    def test_batches_show_a_drift(self):
        raw, _, _ = long_run()
        self.assertEqual(europe.batch_costs(raw)["last_to_first_full_batch"], 1)
        raw["batches"][-1]["horizon_ms"] *= 1.5
        self.assertAlmostEqual(europe.batch_costs(raw)["last_to_first_full_batch"], 1.5)

    def test_weather_counters_explain_every_analysis(self):
        raw, _, _ = long_run()
        costs = europe.weather_costs(bound(), raw)
        self.assertEqual((costs["requested"], costs["repeated_device_preparations"]), (845, 676))
        self.assertAlmostEqual(costs["stood_still_s_per_requested_analysis"], 2.3)
        hosted = copy.deepcopy(raw)
        hosted["weather_host_cache"] = {"statistics": {"total": {"hits": 120, "misses": 725}}, "avoided_host_preparations": 120}
        hosted["weather_lookahead"] = {"overlapped_ms": 1.0}
        costs = europe.weather_costs(bound(), hosted)
        self.assertEqual((costs["device_preparations"], costs["host_preparations"]), (845, 725))
        self.assertTrue(costs["parts_overlap_the_transport"])
        cached = copy.deepcopy(raw)
        for batch in cached["batches"][1:]:
            batch["weather_cache"] |= {"hits": 30, "misses": 139, "prepared": 139}
        cached["weather"] |= {"preparations": 725, "records": cached["weather"]["records"][:725],
                              "cache": {"total": {"hits": 120, "misses": 725, "prepared": 725}}}
        self.assertEqual(europe.weather_costs(bound(), cached)["repeated_device_preparations"], 556)

        def lost(r): r["weather"]["records"].pop()
        def missing_time(r): r["weather"]["records"] = [x for x in r["weather"]["records"] if x["epoch_s"] % 86_400]
        def pass_short(r): r["batches"][2]["weather_cache"]["misses"] -= 1
        def total_wrong(r): r["weather"]["cache"]["total"]["hits"] += 1
        def host_wrong(r): r["weather_host_cache"] = {"statistics": {"total": {"hits": 1, "misses": 1}}, "avoided_host_preparations": 1}
        for change in (lost, missing_time, pass_short, total_wrong, host_wrong):
            changed = copy.deepcopy(raw)
            change(changed)
            with self.subTest(change.__name__), self.assertRaises(ValueError):
                europe.weather_costs(bound(), changed)

    def test_memory_must_be_seen_and_steady(self):
        raw, ledger, _ = long_run()
        end = raw["process_wall_ms"] / 1000
        for rows, state, memory in ((samples(end), "PASS", "STEADY"), (samples(end, growth=1.4), "FAIL", "GROWING"),
                                    (samples(end, gap=900), "INCOMPLETE", "UNMEASURED"),
                                    (samples(end / 2), "INCOMPLETE", "UNMEASURED"), (samples(0), "INCOMPLETE", "UNMEASURED"),
                                    (samples(end, builds=1), "INCOMPLETE", "STEADY")):
            report = judged((raw, ledger, rows))
            with self.subTest(state=state, memory=memory):
                self.assertEqual((report["state"], report["details"][0]["memory"]["state"]), (state, memory))
        with self.assertRaises(ValueError):
            europe.read_samples("seconds\n1\n")

    def test_incomplete_or_foreign_runs_are_refused(self):
        def program(r): r["executable_sha256"] = "f" * 64
        def adapter(r): r["adapter"]["driver_info"] = "2.0"
        def software(r): r["adapter"]["name"] = "WARP"
        def short(r): r["batches"][0]["step_ms"].pop()
        def lost_batch(r): r["batches"].pop()
        def option(r): r["workload"]["resources"]["preparation_between_steps"] = True
        def budget(r): r["workload"]["resources"]["gpu_budget_bytes"] += 1
        def horizon(r): r["workload"]["simulation"]["end_utc"] = "2018-12-22T00:00:00Z"
        def dispatched(r): r["particle_steps"]["dispatched"] = r["particle_steps"]["active"]
        for change in (program, adapter, software, short, lost_batch, option, budget, horizon, dispatched):
            raw, ledger, rows = long_run()
            change(raw)
            with self.subTest(change.__name__), self.assertRaises(ValueError):
                judged((raw, ledger, rows))

    def test_report_needs_accepted_processes(self):
        raw, ledger, rows = long_run()
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "run").mkdir()
            receipt = json.dumps(raw).encode()
            outcome = {"state": "ACCEPTED", "exit_code": 0, "receipt_sha256": europe.sha256(receipt),
                       "samples_sha256": europe.sha256(rows.encode())}
            for name, data in (("run/receipt.json", receipt), ("run/ledger.json", ledger), ("samples.csv", rows.encode()),
                               ("execution.json", json.dumps(execution()).encode())):
                (folder / name).write_bytes(data)

            def report(name, **changes):
                (folder / "outcome.json").write_text(json.dumps(outcome | changes), encoding="utf-8")
                command = ["europe_scale.py", "--execution", str(folder / "execution.json"), "report", str(folder / name), str(folder)]
                with mock.patch.object(sys, "argv", command), contextlib.redirect_stdout(io.StringIO()):
                    europe.main()
                return json.loads((folder / name).read_bytes())
            written = report("report.json")
            self.assertEqual((written["schema"], written["state"]), ("flexpart-gpu.europe-scale-report.v2", "PASS"))
            self.assertEqual(written["comparison"]["model_s"]["synthetic"]["processes"], 1)
            self.assertFalse(written["comparison"]["sustained_load"])
            for index, changes in enumerate(({"state": "FAILED"}, {"exit_code": 1}, {"receipt_sha256": "0"}, {"samples_sha256": "0"})):
                with self.subTest(changes), self.assertRaises(ValueError):
                    report(f"{index}.json", **changes)



class RetainedRunsTest(unittest.TestCase):
    """The complete folders of both runs of #614."""

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.folder = Path(temporary.name)
        cls.retained = europe.ROOT / "fixtures/scale/europe-21d-50m-614-result-v1"
        with zipfile.ZipFile(cls.retained / "runs.zip") as runs:
            runs.extractall(cls.folder)
        cls.receipt = json.loads((cls.folder / "run-2/run/receipt.json").read_bytes())

    def report(self, execution, run):
        output = self.folder / f"{execution}-{run}.json"
        command = ["europe_scale.py", "--execution", str(europe.ROOT / f"fixtures/scale/europe-21d-50m-614-execution-{execution}.json"),
                   "report", str(output), str(self.folder / run)]
        with mock.patch.object(sys, "argv", command):
            europe.main()
        return json.loads(output.read_bytes())

    def assert_same(self, value, retained, place="report"):
        """Everything is exact except the last digits of floats: ``sum`` rounds differently before Python 3.12."""
        self.assertIs(type(value), type(retained), place)
        if isinstance(value, dict):
            self.assertEqual(value.keys(), retained.keys(), place)
            for name in value:
                self.assert_same(value[name], retained[name], f"{place}.{name}")
        elif isinstance(value, list):
            self.assertEqual(len(value), len(retained), place)
            for index, pair in enumerate(zip(value, retained)):
                self.assert_same(*pair, f"{place}[{index}]")
        elif isinstance(value, float):
            self.assertTrue(math.isclose(value, retained, rel_tol=1e-12, abs_tol=1e-9), f"{place}: {value} != {retained}")
        else:
            self.assertEqual(value, retained, place)

    def test_run_2_gives_the_retained_report(self):
        report = self.report("v2", "run-2")
        self.assert_same(report, json.loads((self.retained / "report.json").read_bytes()))
        self.assertEqual(report["state"], "PASS")
        self.assertFalse(report["comparison"]["sustained_load"])
        self.assertEqual(report["details"][0]["memory"]["state"], "STEADY")
        self.assertEqual(report["against_baseline"]["common_period"]["finding"], "none")

    def test_run_1_stays_refused(self):
        with self.assertRaisesRegex(ValueError, "no accepted process"):
            self.report("v1", "run-1")

    def test_run_2_read_the_admitted_analyses(self):
        admission = json.loads((europe.ROOT / "fixtures/scale/europe-21d-50m-614-run-2-v1/admission.json").read_bytes())
        admitted = {row["valid_time_epoch_seconds"]: row["snapshot_sha256"] for row in admission["analyses"]}
        records = self.receipt["weather"]["records"]
        self.assertEqual(len(records), 3887)
        self.assertTrue(all(admitted[row["epoch_s"]] == row["snapshot_sha256"] for row in records))

    def test_first_48_hours_have_the_ledger_of_the_baseline(self):
        steps = json.loads((self.folder / "run-2/run/ledger.json").read_bytes())["steps"]
        with zipfile.ZipFile(europe.CAMPAIGN.with_suffix("") / "runs.zip") as runs:
            baseline = json.loads(runs.read("uncached-1/ledger.json"))["steps"]
        # The baseline ends at boundary 192, so it moves nothing there.
        self.assertEqual(steps[:STEPS], baseline[:STEPS])


if __name__ == "__main__":
    unittest.main()
