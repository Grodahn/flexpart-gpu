#!/usr/bin/env python3
"""Offline checks of the #487 step-architecture campaign: its aggregation and its receipts."""
import copy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/benchmarks"), str(ROOT / "scripts/scale")]
import step_architecture  # noqa: E402

RECEIPTS = ROOT / "fixtures/benchmarks/step-architecture-487-v1"
VARIANTS = ("A_transaction", "A_coalesced_publish", "D_parallel_audit", "B_terminal", "C_constructive")


def variant(name, total):
    return {"variant": name, "resident_populations": 1, "device_bytes": 16, "pass_ms": {"transport": total},
            "command_buffer_ms": total, "iterations": 11, "full_population_copies_per_step": 0,
            "record_writes_per_particle": 1.0, "words_cleared_per_step": 4}


def report(totals, revision="abc"):
    """One synthetic probe report with the given command-buffer time per variant."""
    faults = [{"fault": fault, "variant": name, "baseline_accepted": True,
               "step_accepted": fault in step_architecture.UNDETECTED_FAULTS,
               "accepted_particles_changed": False, "device_errors": []}
              for fault in step_architecture.REJECTED_FAULTS + step_architecture.UNDETECTED_FAULTS
              for name in VARIANTS]
    equivalence = {"particles": [{"variant": name, "identical_to_A_transaction": True, "differing_words": 0}
                                 for name in VARIANTS[1:]]}
    return {"schema": step_architecture.PROBE_SCHEMA, "revision": revision, "adapter": {"name": "probe"},
            "timestamp_period_ns": 1.0, "species": 1, "exit_permille": 10, "particle_mass_kg": 0.1,
            "ledger_relative_tolerance": 1e-4,
            "particles": {"1000": {"variants": [variant(name, total) for name, total in totals.items()],
                                   "equivalence": equivalence, "faults": faults,
                                   "closure_resolution": [], "closure_residual": {},
                                   "production_balance": {}, "carried_stock": {},
                                   "exit_share_choice": {}, "reduction_tiles": 1,
                                   "probe_device_bytes": 16}}}


TOTALS = {"A_transaction": 8.0, "A_coalesced_publish": 6.0, "D_parallel_audit": 4.0,
          "B_terminal": 2.0, "C_constructive": 1.0}


class AggregationTest(unittest.TestCase):
    def test_summarize_takes_the_median_across_processes(self):
        reports = [report({**TOTALS, "C_constructive": value}) for value in (1.0, 2.0, 9.0)]
        record = step_architecture.summarize(reports)["particles"]["1000"]
        spread = record["variants"]["C_constructive"]["command_buffer_ms"]
        self.assertEqual((spread["median"], spread["min"], spread["max"], spread["n"]), (2.0, 1.0, 9.0, 3))

    def test_ladder_isolates_one_change_per_rung(self):
        rungs = step_architecture.summarize([report(TOTALS)])["particles"]["1000"]["ladder"]
        self.assertEqual([(rung["from"], rung["to"]) for rung in rungs],
                         [(before, after) for before, after, _ in step_architecture.LADDER])
        complete = next(rung for rung in rungs if rung["isolates"] == "the complete step architecture")
        self.assertEqual((complete["saved_ms"], complete["factor"]), (7.0, 8.0))

    def test_summarize_rejects_processes_of_different_revisions(self):
        with self.assertRaises(ValueError):
            step_architecture.summarize([report(TOTALS), report(TOTALS, revision="other")])

    def test_summarize_rejects_changed_particle_results(self):
        broken = report(TOTALS)
        broken["particles"]["1000"]["equivalence"]["particles"][0].update(
            {"identical_to_A_transaction": False, "differing_words": 7})
        with self.assertRaises(ValueError):
            step_architecture.summarize([broken])

    def test_summarize_rejects_a_published_faulty_step(self):
        broken = report(TOTALS)
        broken["particles"]["1000"]["faults"][0]["step_accepted"] = True
        with self.assertRaises(ValueError):
            step_architecture.summarize([broken])

    def test_summarize_accepts_a_refused_configuration_without_claiming_detection(self):
        tolerated = report(TOTALS)
        for row in tolerated["particles"]["1000"]["faults"]:
            row.update({"baseline_accepted": False, "step_accepted": True})
        step_architecture.summarize([tolerated])

    def test_summarize_rejects_a_fault_in_no_expectation_list(self):
        broken = report(TOTALS)
        broken["particles"]["1000"]["faults"][0]["fault"] = "something_new"
        with self.assertRaises(ValueError):
            step_architecture.summarize([broken])

    def test_summarize_rejects_a_missing_fault_injection(self):
        broken = report(TOTALS)
        broken["particles"]["1000"]["faults"] = [
            row for row in broken["particles"]["1000"]["faults"] if row["variant"] != "C_constructive"]
        with self.assertRaises(ValueError):
            step_architecture.summarize([broken])

    def test_summarize_rejects_processes_that_measured_different_passes(self):
        broken = copy.deepcopy(report(TOTALS))
        broken["particles"]["1000"]["variants"][0]["pass_ms"] = {"other": 1.0}
        with self.assertRaises(ValueError):
            step_architecture.summarize([report(TOTALS), broken])


class ReceiptTest(unittest.TestCase):
    """The registered campaign must still carry the claims the report rests on."""

    @classmethod
    def setUpClass(cls):
        path = RECEIPTS / "campaign.json"
        if not path.exists():
            raise unittest.SkipTest(f"{path} is not registered")
        cls.campaign = json.loads(path.read_text(encoding="utf-8"))

    def test_campaign_has_three_processes_of_one_revision(self):
        self.assertEqual(self.campaign["schema"], step_architecture.SCHEMA)
        self.assertGreaterEqual(self.campaign["processes"], 3)
        self.assertEqual(len(self.campaign["revision"]), 40)

    def test_campaign_covers_the_required_population_sizes(self):
        self.assertEqual(sorted(self.campaign["particles"], key=int), ["100000", "1000000"])

    def test_campaign_keeps_every_variant_of_the_ladder(self):
        for size, record in self.campaign["particles"].items():
            self.assertEqual(sorted(record["variants"]), sorted(VARIANTS), size)

    def test_campaign_claims_still_hold(self):
        for size, record in self.campaign["particles"].items():
            step_architecture.check_claims(record, size)

    def test_campaign_reports_the_resolution_of_the_closure_test(self):
        for size, record in self.campaign["particles"].items():
            rows = record["closure_resolution"]
            self.assertTrue(rows, size)
            self.assertTrue(all("A_transaction" in row and "C_constructive" in row for row in rows), size)


if __name__ == "__main__":
    unittest.main()
