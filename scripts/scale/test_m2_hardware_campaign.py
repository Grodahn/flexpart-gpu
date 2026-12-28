#!/usr/bin/env python3
"""Order, checks and criteria of the common hardware campaign, with receipts of a stand-in program."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m2_hardware_campaign as campaign  # noqa: E402

ADAPTER = {"adapter_class": "hardware_gpu", "backend": "vulkan", "name": "stand-in"}
WALL_MS = {"573-synchronous": 100.0, "573-lookahead": 90.0, "662-reference": 100.0, "662-host-cache": 80.0,
           "662-lookahead": 85.0, "662-both": 75.0, "combined": 70.0}


def receipt(name):
    arm = campaign.ARMS[name]
    workload = json.loads((campaign.WORKLOADS / arm["workload"]).read_text(encoding="utf-8"))
    found = {
        "state": "COMPLETE", "adapter": ADAPTER, "executable_sha256": "e" * 64, "workload": workload,
        "final_particles": {"sha256": arm["particles"]}, "ledger": {"sha256": arm["ledger"]},
        "cohort_execution": {"batches": arm["batches"]}, "weather": {"preparations": 9 * arm["batches"]},
        "dataset": {"identity": workload["simulation"]["dataset"]}, "process_wall_ms": WALL_MS.get(name, 50.0),
        "timing": {"model_wall_ms": 1.0, "stages_ms": {
            "weather": 1.0, "transport_with_ledger_readback": 8.0 if name in ("618-indexed", "combined") else 10.0}},
        "memory": {"device_allocator_peak": {"reserved_bytes": 5}, "host_peak_resident_bytes": 5,
                   "planned_device_peak_bytes": 5}}
    if arm["hits"]:
        found["weather_host_cache"] = {"statistics": {"held_bytes": 535_605_048, "total": {
            "hits": arm["hits"], "over_budget": 0, "evictions": 0}}}
    if arm["workers"]:
        found["weather_lookahead"] = {"overlapped_ms": 1.0, "statistics": {
            "started": arm["workers"], "taken": arm["workers"], "cancelled": 0, "over_budget": 0}}
    return found


def stand_in(change=None):
    """Replacement of one process. ``change`` may edit record and receipt before they are written."""
    def execute(_program, _dataset, name, folder, sampled):
        record = {"arm": name, "exit_code": 0, "sampled": sampled, "device_memory": {
            "samples": 9, "largest_gap_ms": 30.0, "dedicated_peak_bytes": 7, "shared_peak_bytes": 7} if sampled else {}}
        found = receipt(name)
        if change:
            change(name, record, found)
        (folder / "run").mkdir(parents=True)
        (folder / "run/receipt.json").write_text(json.dumps(found), encoding="utf-8")
        return record
    return execute


class CampaignTest(unittest.TestCase):
    def run_campaign(self, change=None):
        with tempfile.TemporaryDirectory() as folder:
            output, lock = Path(folder) / "out", Path(folder) / "lock"
            with mock.patch.object(campaign, "execute", stand_in(change)), mock.patch("builtins.print"):
                campaign.campaign(["program"], Path("dataset"), output, lock)
            self.assertFalse(lock.exists())
            return campaign.evaluate(output), sorted(path.name for path in output.iterdir())

    def test_complete_campaign_decides_every_owner(self):
        summary, folders = self.run_campaign()
        self.assertTrue(summary["complete"])
        self.assertEqual(len(folders), 41)
        self.assertEqual({k: v["state"] for k, v in summary["decisions"].items()}, dict.fromkeys(
            ("573", "618", "662", "663"), "PASS"))
        quotients = {(c["candidate"], c["reference"], c["value"]): c["quotient"]
                     for c in summary["combined"]["comparisons"]}
        self.assertEqual(quotients[("combined", "662-reference", "process_wall_ms")], 0.7)
        self.assertEqual(len(quotients), 7)

    def test_every_workload_is_committed_for_the_dataset(self):
        for name, arm in campaign.ARMS.items():
            workload = json.loads((campaign.WORKLOADS / arm["workload"]).read_text(encoding="utf-8"))
            self.assertEqual(workload["simulation"]["dataset"]["dataset_sha256"], campaign.DATASET_SHA256, name)
        used = {name for plan in campaign.SERIES.values() for name in plan["order"]}
        self.assertEqual(used, set(campaign.ARMS))

    def test_a_small_gain_or_no_overlap_is_rejected(self):
        def slower(name, _record, found):
            if name in ("573-lookahead", "662-host-cache"):
                found["process_wall_ms"] = 96.0
            if name == "618-indexed":
                found["timing"]["stages_ms"]["transport_with_ledger_readback"] = 9.1
        states = {k: v["state"] for k, v in self.run_campaign(slower)[0]["decisions"].items()}
        self.assertEqual(states, {"573": "REJECTED", "618": "REJECTED", "662": "REJECTED", "663": "PASS"})

        def no_overlap(name, _record, found):
            if name == "573-lookahead":
                found["weather_lookahead"]["overlapped_ms"] = 0.0
        self.assertEqual(self.run_campaign(no_overlap)[0]["decisions"]["573"]["state"], "REJECTED")

    def test_a_failure_ends_its_series_and_decides_nothing(self):
        def broken(name, record, found, key):
            if name != "618-indexed":
                return
            if key == "exit":
                record["exit_code"] = 1
            elif key == "receipt":
                found["state"] = "FAILED"
            elif key == "adapter":
                found["adapter"] = ADAPTER | {"adapter_class": "software"}
            elif key == "budget":
                found["memory"]["device_allocator_peak"]["reserved_bytes"] = 2_000_000_001
            else:
                found[key]["sha256"] = "0" * 64
        for key in ("exit", "receipt", "adapter", "budget", "final_particles", "ledger"):
            with self.subTest(key):
                summary, folders = self.run_campaign(lambda *run, key=key: broken(*run, key))
                self.assertFalse(summary["complete"])
                self.assertEqual(summary["decisions"]["618"]["state"], "UNDECIDED")
                self.assertEqual(summary["decisions"]["573"]["state"], "PASS")
                # Two of six timed processes and four of ten sampled ones ran.
                self.assertEqual(len(folders), 41 - 4 - 6)

    def test_counters_and_sampled_memory_are_checked(self):
        def cache(name, _record, found):
            if name == "662-both":
                found["weather_host_cache"]["statistics"]["total"]["hits"] = 17

        def dedicated(name, record, _found):
            if name == "663-phase-aware":
                record["device_memory"]["dedicated_peak_bytes"] = 1_282_000_001

        def rare(name, record, _found):
            if name == "663-phase-aware":
                record["device_memory"]["largest_gap_ms"] = 101.0
        for change, owner in ((cache, "662"), (dedicated, "663"), (rare, "663")):
            summary, _ = self.run_campaign(change)
            self.assertEqual(summary["decisions"][owner]["state"], "UNDECIDED", owner)

    def test_a_held_lock_starts_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            output, lock = Path(folder) / "out", Path(folder) / "lock"
            lock.mkdir()
            with mock.patch.object(campaign, "execute", side_effect=AssertionError("started")):
                self.assertRaises(FileExistsError, campaign.campaign, ["program"], Path("dataset"), output, lock)
            self.assertTrue(lock.exists())

    @unittest.skipUnless(sys.platform == "win32", "Windows counters")
    def test_windows_counters_are_read(self):
        reader = campaign.DeviceMemory(4)
        reader.prefix = "pid_"  # every process, because this test uses no device
        values = [reader.read() for _ in range(3)]
        reader.close()
        self.assertTrue(all(len(value) == 2 for value in values if value is not None))


if __name__ == "__main__":
    unittest.main()
