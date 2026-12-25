#!/usr/bin/env python3
"""Offline checks of the readback comparison (#549) with synthetic reports and probe events."""
import copy
import json
from pathlib import Path
import unittest

import m1_scale_readback as readback
from m1_step_cost import READBACK_ENCODER, STEP_ENCODER

ROOT = Path(__file__).resolve().parents[2]
RECEIPTS = ROOT / "fixtures/benchmarks/readback-policies-549-v1"
FILES = [{"epoch_s": 1800, "sha256": "a"}, {"epoch_s": 3600, "sha256": "b"}]


def report(arm):
    strict = arm in readback.STRICT
    ledger = {"state": "PASS" if strict else "END_VERIFIED_STEPS_NOT_RECORDED", "terminal": {"total": {"airborne_kg": 1.0}}}
    if strict:
        ledger["airborne_kg_by_step"] = [1.0]
    files = FILES if arm in readback.WITH_FILES else FILES[-1:] if arm == "resident-final" else []
    return copy.deepcopy({"mass_ledgers": {"release": ledger}, "checkpoint_files": files})


class ReadbackTest(unittest.TestCase):
    def setUp(self):
        self.reports = {arm: report(arm) for arm in readback.ARMS}

    def compare(self):
        return readback.compare(list(self.reports.items()))

    def test_equal_runs_pass_and_name_the_final_particles(self):
        self.assertEqual((self.compare()["final_particles_sha256"], self.compare()["files_of_a_run"]), ("b", 2))

    def test_a_missing_arm_or_a_different_result_is_refused(self):
        def missing():
            del self.reports["resident-final"]

        def early_file():
            self.reports["resident-checkpoints"]["checkpoint_files"][0]["sha256"] = "x"

        def lost_file():
            del self.reports["checkpoints-when-due"]["checkpoint_files"][0]

        def final_file():
            self.reports["resident-final"]["checkpoint_files"][0]["sha256"] = "x"

        def balance():
            self.reports["resident-final"]["mass_ledgers"]["release"]["terminal"]["total"]["airborne_kg"] = 0.5
        for change in (missing, early_file, lost_file, final_file, balance):
            self.setUp()
            change()
            with self.assertRaises(ValueError, msg=change.__name__):
                self.compare()

    def test_a_resident_run_must_not_claim_the_ledger_of_its_steps(self):
        self.reports["resident-final"]["mass_ledgers"]["release"]["state"] = "PASS"
        with self.assertRaises(ValueError):
            self.compare()
        self.setUp()
        self.reports["resident-checkpoints"]["mass_ledgers"]["release"]["airborne_kg_by_step"] = [1.0]
        with self.assertRaises(ValueError):
            self.compare()

    def test_only_copies_of_a_readback_count_as_transfers(self):
        ms = 1_000_000
        events = [("copy", 0, 0, 500.0, ""), ("finish", 0, 0, 0.0, STEP_ENCODER), ("poll", 0, 3 * ms, 1.0, ""),
                  ("timestamps", 0, 0, 1.0, f"0 {ms} {2 * ms}"), ("poll", 0, 9 * ms, 0.0, ""),
                  ("copy", 0, 0, 16.0, ""), ("finish", 0, 0, 0.0, READBACK_ENCODER), ("poll", 0, ms, 1.0, "")]
        found = readback.transfers(events)
        self.assertEqual((found["readbacks"], found["readback_bytes"], found["host_waits"], found["host_wait_ms"], found["device_ms"], found["steps"]),
                         (1, 16, 2, 4.0, 2.0, 1))
        with self.assertRaises(ValueError):
            readback.transfers([*events, ("finish", 0, 0, 0.0, STEP_ENCODER)])


class ReceiptTest(unittest.TestCase):
    def setUp(self):
        self.receipt = json.loads((RECEIPTS / "readback.json").read_text(encoding="utf-8"))

    def test_the_final_particles_are_those_of_the_second_transport_benchmark(self):
        v2 = json.loads((ROOT / "fixtures/benchmarks/integrated-transport-v2/scale/performance-checkpoints.json").read_text(encoding="utf-8"))
        final = {row["last_checkpoint"]["sha256"] for row in v2["records"] if row["engine"] == "candidate" and row["particles"] == self.receipt["particles"]}
        self.assertEqual(final, {self.receipt["identity"]["final_particles_sha256"]})
        self.assertEqual(self.receipt["identity"]["files_of_a_run"], 48)

    def test_each_policy_reads_the_particles_and_the_ledger_as_often_as_it_says(self):
        sizes = {arm: row["probe"]["readbacks_by_bytes"] for arm, row in self.receipt["arms"].items()}
        particles, ledger = str(96 * self.receipt["particles"]), "1568"
        # 96 steps and the end boundary. A resident run reads the last step and the balance.
        self.assertEqual({arm: (row.get(particles, 0), row[ledger]) for arm, row in sizes.items()}, {
            "ledger": (0, 97), "checkpoints": (97, 97), "checkpoints-when-due": (48, 97), "resident-checkpoints": (48, 2), "resident-final": (1, 2)})

    def test_the_report_shows_the_counts_of_the_receipt(self):
        report = (ROOT / "docs/benchmarks/readback-policies-549-v1.md").read_text(encoding="utf-8")
        for arm, row in self.receipt["arms"].items():
            probe = row["probe"]
            self.assertIn(f"| `{arm}` | {probe['readbacks']} | {probe['readback_bytes'] / 1e6:,.1f} | {probe['host_waits']} |", report)
            time = row["timed"]["without_meteorology_s"]
            self.assertIn(f"| `{arm}` | {time['median']:.1f} ({time['min']:.1f} to {time['max']:.1f}) |", report)
            self.assertIn(f"| {probe['device_ms'] / 1000:.2f} |", report)
        self.assertIn(self.receipt["status"], report)

    def test_the_clock_check_repeats_the_counts_of_the_campaign(self):
        clock = json.loads((RECEIPTS / "device-clock.json").read_text(encoding="utf-8"))
        self.assertEqual((clock["revision"], clock["executable_sha256"]), (self.receipt["revision"], self.receipt["executable_sha256"]["probe"]))
        for probes in clock["probes"].values():
            for arm, row in self.receipt["arms"].items():
                self.assertEqual([probes[arm][key] for key in ("readbacks", "readback_bytes", "host_waits")],
                                 [row["probe"][key] for key in ("readbacks", "readback_bytes", "host_waits")])

    def test_no_failed_program_reported_a_result_or_confirmed_a_file(self):
        # The device refused a step through the fault of #538, so that case exists before its repair only.
        for name, failures in (("failed-program.json", ("invalid-analysis",)), ("failed-program-before-538.json", ("invalid-analysis", "refused-step"))):
            runs = json.loads((RECEIPTS / name).read_text(encoding="utf-8"))["runs"]
            self.assertEqual(sorted((row["failure"], row["arm"]) for row in runs), sorted((failure, arm) for failure in failures for arm in readback.ARMS))
            for row in runs:
                self.assertEqual(row["exit_code"], 1)
                self.assertEqual(row["result_files"], ["particles.bin.unconfirmed"] if row["arm"] in readback.WITH_FILES else [])


if __name__ == "__main__":
    unittest.main()
