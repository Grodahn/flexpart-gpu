#!/usr/bin/env python3
"""Offline checks of the joint transport baseline: its receipts and its small helper programs."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/benchmarks"), str(ROOT / "scripts/scale")]
import before_after  # noqa: E402
import integrated_transport_v3 as v3  # noqa: E402
from buffer_allocations import allocations  # noqa: E402
import pass_times  # noqa: E402
from m1_scale_exits import MASS_KG, PARTICLE_KG, RELEASE, shares  # noqa: E402
from m1_step_cost import READBACK_ENCODER, STEP_ENCODER  # noqa: E402
from process_memory import parse_sample  # noqa: E402

RECEIPTS = ROOT / "fixtures/benchmarks/integrated-transport-v1"
RECEIPTS_V2 = ROOT / "fixtures/benchmarks/integrated-transport-v2"
REPORT_V2 = ROOT / "docs/benchmarks/integrated-transport-v2.md"
REPORT_V3 = ROOT / "docs/benchmarks/integrated-transport-v3.md"


def load(name, folder=RECEIPTS):
    return json.loads((folder / name).read_text(encoding="utf-8"))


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

    def test_buffer_list_tells_the_buffers_of_a_step_from_the_others(self):
        step = [("buffer", 0, 0, 32.0, "lanes"), ("finish", 0, 0, 0, STEP_ENCODER), ("finish", 0, 0, 0, READBACK_ENCODER), ("poll", 0, 0, 1, "")]
        listed = allocations([("buffer", 0, 0, 96.0, "particles"), *step * 13])
        self.assertEqual(listed["every_warm_step"], [{"name": "lanes", "bytes": 32, "count": 1}])
        self.assertEqual(listed["once_or_per_bracket"], [{"name": "particles", "bytes": 96, "count": 1}])
        with self.assertRaises(ValueError):
            allocations(step * 12)

    def test_living_shares_are_compared_in_standard_errors(self):
        self.assertEqual(shares([10, 0], [10, 0], 10), [0.0, 0.0])
        self.assertAlmostEqual(shares([60], [50], 100)[0], 0.1 / (2 * 0.55 * 0.45 / 100) ** 0.5)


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


class SecondReceiptTest(unittest.TestCase):
    """Receipts and reported numbers of the campaign after #511."""

    def setUp(self):
        self.campaign = self.load("campaign.json")
        self.report = REPORT_V2.read_text(encoding="utf-8")
        self.performance = {name: self.load(f"scale/performance-{name}.json") for name in ("ledger", "checkpoints", "small", "two-million")}

    def load(self, name):
        return load(name, RECEIPTS_V2)

    def median(self, campaign, key, quantity="model_wall_s"):
        return self.performance[campaign]["summary"][key][quantity]["median"]

    def device_ms(self, engine, particles, *names):
        passes = self.load(f"scale/pass-times-{engine}.json")["particles"][str(particles)]
        return sum(row["median"] for name, row in passes.items() if isinstance(row, dict) and (not names or name in names))

    def test_all_results_come_from_the_two_revisions_and_their_programs(self):
        for engine in ("before", "candidate"):
            revision, programs = self.campaign[f"{engine}_revision"], self.campaign["programs"][engine]
            for name, document in self.performance.items():
                self.assertEqual((document[f"{engine}_revision"], document[f"{engine}_executable_sha256"]), (revision, programs["m1-scale-run"]), name)
            step = self.load(f"scale/step-cost-{engine}.json")
            self.assertEqual((step["revision"], step["executable_sha256"]),
                             (revision, {"plain": programs["m1-scale-run"], "probe": programs["m1-scale-run with wgpu probe"]}))
            for name in ("pass-times", "buffers"):
                self.assertEqual(self.load(f"scale/{name}-{engine}.json")["revision"], revision)
            self.assertEqual({call["candidate_executable_sha256"] for call in self.load("scale/capacity.json")["calls"] if call["engine"] == engine},
                             {programs["m1-scale-run"]})
            self.assertEqual(self.load("scale/exits.json")["executable_sha256"][engine], programs["m1-scale-run with the mode exits"])
            for count in (100_000, 1_000_000):
                arm = "after" if engine == "candidate" else engine
                self.assertEqual(self.load(f"paired/before-after-{count}.json")["programs"][arm],
                                 {"revision": revision, "executable_sha256": programs["bench-canonical"]})
        self.assertEqual(self.load("paired/admission.json")["candidate_executable_sha256"], self.campaign["programs"]["candidate"]["bench-canonical"])

    def test_timing_is_complete_and_the_particles_are_unchanged(self):
        for document in self.performance.values():
            self.assertTrue(document["complete"])
            self.assertTrue(all(row["runs"] == 3 and row["failed"] == 0 for row in document["summary"].values()))
        states = {(row["particles"], row["last_checkpoint"]["sha256"]) for document in (self.performance["checkpoints"], load("scale/performance-checkpoints.json"))
                  for row in document["records"] if row["engine"] in ("before", "candidate")}
        self.assertEqual(sorted(count for count, _ in states), [1_000, 100_000, 1_000_000])
        for count in (100_000, 1_000_000):
            self.assertTrue(self.load(f"paired/before-after-{count}.json")["summary"]["final_particles_identical"])
            self.assertEqual(set(self.load(f"paired/final-state-{count}.json")["largest_absolute_difference"].values()), {0.0})
        self.assertEqual(self.load("paired/admission.json")["verdict"], "INPUT_EQUIVALENT")
        self.assertTrue(self.load("scale/repeat.json")["bit_identical"])
        regression = self.load("scale/m1-regression.json")
        self.assertEqual((regression["bit_identical"], regression["claim"]), (True, "NO_REGISTERED_RESULT"))

    def test_the_large_population_with_exits_is_exact_and_the_earlier_revision_refused_it(self):
        exits = self.load("scale/exits.json")
        runs, checks = exits["runs"], exits["checks"]
        for key in ("candidate/1000", "candidate/100000", "candidate/1000000", "candidate/1000000/repeat"):
            self.assertTrue(runs[key]["accepted"] and runs[key]["ledger_equals_population_every_step"] and runs[key]["balance_is_exact"], key)
            self.assertEqual(runs[key]["terminal"]["airborne_kg"], runs[key]["live_by_step"][-1] * PARTICLE_KG)
        self.assertEqual((runs["before/1000000"]["accepted"], runs["before/1000000"]["report_written"]), (False, False))
        self.assertIn("step 1, code 3", runs["before/1000000"]["message"])
        for count in (1_000, 100_000):
            self.assertEqual(runs[f"before/{count}"]["final_state_sha256"], runs[f"candidate/{count}"]["final_state_sha256"])
        self.assertTrue(all(checks["tracks_equal_the_earlier_revision"].values()) and checks["repeat_is_bit_identical"])
        self.assertIn(f"{1_000_000 - runs['candidate/1000000']['live_by_step'][-1]:,} of 1,000,000 particles leave", self.report)
        steps = self.campaign["stored_fraction_of_one"]["refused_step_by_seed"].values()
        self.assertEqual((len(steps), sum(step is None for step in steps)), (10, 1))

    def test_the_report_repeats_the_medians_of_the_receipts(self):
        for campaign, particles in (("ledger", 100_000), ("ledger", 1_000_000), ("two-million", 2_000_000), ("checkpoints", 100_000), ("checkpoints", 1_000_000)):
            scope = "checkpoints" if campaign == "checkpoints" else "ledger"
            engines = ("before", "candidate") + (() if campaign == "two-million" else ("original-1", "original-6"))
            values = [self.median(campaign, f"{scope}/{particles}/{engine}") for engine in engines]
            [row] = [line for line in self.report.splitlines() if line.startswith("| B") and f"| {particles:,} |" in line
                     and ("particle output every" in line) == (scope == "checkpoints")]
            for value in values:
                self.assertIn(f" {value:.1f} (", row)
            for value in values[2:]:
                ratio = value / values[1]
                self.assertIn(f"**{ratio:.2f}**" if ratio < 0.95 else f"**{ratio:.1f}**", row)
        for arm, row in self.campaign["paired_derived"].items():
            self.assertAlmostEqual(row["particle_steps_per_s"], 12 * int(arm.split("/")[1]) / sorted(row["model_wall_s"])[1])

    def test_the_report_repeats_the_device_time_the_shares_and_the_memory(self):
        total = {engine: self.device_ms(engine, 1_000_000) for engine in ("before", "candidate")}
        self.assertIn(f"needs {total['candidate']:.1f} ms on the GPU instead of {total['before']:.1f} ms", self.report)
        self.assertIn(f"{1 - total['candidate'] / total['before']:.0%}".replace("%", " %") + " of the former device time is gone", self.report)
        moving = self.device_ms("candidate", 1_000_000, "particle query producer", "shared-height wind sample", "Petterssen predictor query",
                                "Petterssen corrector", "Petterssen downstream eligibility")
        self.assertIn(f"{moving:.1f} ms per step for 1,000,000 particles", self.report)
        for particles in (100_000, 1_000_000):
            key = f"ledger/{particles}/candidate"
            share = self.median("ledger", key, "meteorology_s") / self.median("ledger", key)
            self.assertIn(f"{100 * share:.0f} %", self.report)
        for engine, expected in (("before", 632), ("candidate", 442)):
            small, large = (self.load(f"scale/buffers-{engine}.json")["particles"][count] for count in ("100000", "1000000"))
            requested = [sum(row["bytes"] * row["count"] for group in ("every_warm_step", "once_or_per_bracket") for row in listed[group])
                         for listed in (small, large)]
            self.assertAlmostEqual((requested[1] - requested[0]) / 900_000, expected, delta=1)
            self.assertIn(f"{expected} bytes", self.report)
        memory = self.load("memory.json")["runs"]
        self.assertTrue(all(row["completed"] for row in memory.values()))
        peak = memory["scale-candidate-2000000"]["sampled_peak_mib"]
        self.assertIn(f"{peak['gpu_dedicated']:,.0f} + {peak['gpu_shared']:.0f}", self.report)



class ThirdReceiptTest(unittest.TestCase):
    """Point release and spread population of #574."""

    def setUp(self):
        self.receipt = load("v3.json", ROOT / "fixtures/benchmarks/integrated-transport-v3")
        self.workloads = self.receipt["workloads"]
        self.report = REPORT_V3.read_text(encoding="utf-8")

    def cells(self, label):
        [row] = [line for line in self.report.splitlines() if line.startswith(f"| {label} |")]
        return row

    def test_spread_manifest_is_the_frozen_point_workload_with_the_box_of_538(self):
        point, spread = (load(name, ROOT / "fixtures/scale") for name in ("m1-scale-b-v1.json", "m1-scale-b-spread-v1.json"))
        self.assertEqual((spread["exits"], spread["mass_kg_per_particle"]), (RELEASE, MASS_KG))
        changed = {key for key in point.keys() | spread.keys() if point.get(key) != spread.get(key)}
        self.assertEqual(changed, {"id", "base_workload", "mass_kg_per_particle", "exits", "performance_particles"})

    def test_ledger_counts_reject_a_returning_or_divided_particle(self):
        ledger = {"airborne_kg_by_step": [3 * PARTICLE_KG, 1 * PARTICLE_KG, 1 * PARTICLE_KG]}
        self.assertEqual(v3.counts(ledger, PARTICLE_KG), [3, 1])
        self.assertEqual(v3.active_steps([3, 1], 4), 7)
        for wrong in ([1 * PARTICLE_KG, 3 * PARTICLE_KG, 0.0], [1.5 * PARTICLE_KG, 0.0]):
            with self.assertRaises(ValueError):
                v3.counts({"airborne_kg_by_step": wrong}, PARTICLE_KG)

    def test_one_program_measured_both_workloads_and_every_result_is_exact(self):
        stages = self.receipt["stages"].values()
        self.assertEqual(len({(s["candidate_revision"], s["candidate_executable_sha256"], s["preparation_sha256"]) for s in stages}), 1)
        self.assertTrue(all(value for value in self.receipt["regression"].values()))
        for workload in self.workloads.values():
            self.assertEqual((workload["timed"]["model_wall_s"]["n"], len(workload["live_by_step"])), (3, 96))
            self.assertEqual((workload["adapter"]["backend"], workload["adapter"]["adapter_class"]), ("vulkan", "hardware_gpu"))
            self.assertAlmostEqual(sum(workload["probe"]["device_ms_by_step"]), workload["probe"]["device_ms"], delta=0.1)

    def test_the_report_repeats_the_receipt(self):
        point, spread = self.workloads["point"], self.workloads["spread"]
        for label, key in (("**Complete process**", "wall_s"), ("**Model time**", "model_wall_s"), ("Weather preparation", "meteorology_s"),
                           ("**Transport** with ledger readback", "transport_s")):
            for workload in (point, spread):
                value = workload["timed"][key]
                text = self.cells(label).replace("**", "")
                self.assertIn(f"{value['median']:.2f} ({value['min']:.2f} to {value['max']:.2f})", text)
        for label, name in (("**Wind sampling, both stages**", v3.WIND_SAMPLING), ("Predictor", "Petterssen predictor query"),
                            ("Particle query", "particle query producer"), ("Corrector", "Petterssen corrector")):
            for workload in (point, spread):
                self.assertIn(f"{workload['probe']['total_ms'][name]:,.0f}", self.cells(label))
        for kind in ("Dispatched", "Active"):
            for workload in (point, spread):
                self.assertIn(f"{workload['particle_steps_per_transport_s'][kind.lower()]['median'] / 1e6:.1f} million", self.cells(f"**{kind} per transport second**"))
        self.assertIn(f"{spread['live_by_step'][-1]:,}", self.cells("Living particles after 24 h"))
        nanoseconds = [w["probe"]["total_ms"][v3.WIND_SAMPLING] / w["particle_steps"]["active"] * 1e6 for w in (point, spread)]
        self.assertIn(f"{nanoseconds[1]:.0f} instead of {nanoseconds[0]:.1f} ns", self.report)
        for column in ("gpu_dedicated", "gpu_shared"):
            label = f"GPU {column[4:]}, sampled peak"
            self.assertIn(f"| {point['memory']['sampled_peak_mib'][column]:.0f} | {spread['memory']['sampled_peak_mib'][column]:.0f} |", self.cells(label))


if __name__ == "__main__":
    unittest.main()
