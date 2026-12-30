#!/usr/bin/env python3
"""Offline checks of the guarded start of #614. A small Python program plays the runner; no device and no weather."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

import dataset_admission
import europe_run as guard
import europe_scale as europe
import test_dataset_admission
import test_europe_scale as synthetic

# Behaviour, folder with prepared reports, then the arguments of the real runner.
RUNNER = r"""
import json, os, pathlib, shutil, sys, time
behaviour, store, mode, workload, dataset, folder = sys.argv[1:]
store, folder = pathlib.Path(store), pathlib.Path(folder)
with (store / "calls").open("a") as calls:
    calls.write(mode + "\n")
assert os.environ["WGPU_BACKEND"] == "vulkan" and os.environ["FLEXPART_GPU_SOFTWARE"] == "0"
folder.mkdir()
if mode == "plan":
    if behaviour == "no plan":
        sys.exit(1)
    batches = 60 if behaviour == "long plan" else 5
    (folder / "plan.json").write_text(json.dumps({"plan": {"batch_count": batches, "cohort_capacity": 1,
        "gpu": {"batch_peak_bytes": 1}, "host": {"batch_peak_bytes": 1}}}))
    sys.exit(0)
print("a line of the driver", flush=True)
for bracket in range(1, 4):
    print(f"bracket {bracket} of 840, {bracket} s", file=sys.stderr, flush=True)
    time.sleep(0.05)
if behaviour == "stall":
    time.sleep(60)
if behaviour == "endless":
    for bracket in range(4, 2000):
        print(f"bracket {bracket} of 840, {bracket} s", file=sys.stderr, flush=True)
        time.sleep(0.05)
if behaviour in ("failure", "failure with code 0"):
    (folder / "failure.json").write_text(json.dumps({"stage": "simulation", "error": "Out of Memory", "prepared_brackets": 3}))
    sys.exit(behaviour == "failure")
if behaviour == "abort":
    os._exit(101)
time.sleep(0.6)  # The sampler needs a moment.
if behaviour != "no receipt":
    for name in ("receipt.json", "ledger.json"):
        shutil.copy(store / name, folder / name)
sys.exit(3 if behaviour == "receipt with code 3" else 0)
"""
SAMPLER = "import time\nwhile True:\n    print('969000000,84000000,1000000000,{free},0,1695,68,50', flush=True)\n    time.sleep(0.05)"


def state(**changes):
    """A machine that fits the synthetic execution."""
    return {"host_total_bytes": 34_000_000_000, "host_free_bytes": 19_000_000_000, "free_disk_bytes": 50_000_000_000,
            "mains_power": True, "builds": 0, "runners": 0,
            "gpus": [{"name": "adapter", "driver": "1.0", "total_bytes": 2 ** 31, "free_bytes": 2 ** 31}]} | changes


class GuardedRunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw, cls.ledger, _ = synthetic.long_run()

    def setUp(self):
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)
        self.lock = self.root / "gpu-measurement.lock"
        self.runner, self.fake = self.root / "m1-scale-run.exe", self.root / "fake.py"
        self.runner.write_bytes(b"synthetic runner")
        self.fake.write_text(RUNNER, encoding="utf-8")
        (self.root / "ledger.json").write_bytes(self.ledger)

    def admit(self, execution, dataset):
        """A receipt for the program of the execution. Returns the manifest that it admits."""
        receipt, manifest, _ = test_dataset_admission.example()
        receipt["program"]["executable_sha256"] = execution["program"]["executable_sha256"]
        receipt["dataset"]["dataset_sha256"] = manifest["dataset_sha256"] = dataset
        file = self.root / "admission.json"
        file.write_text(json.dumps(receipt), encoding="utf-8")
        execution["admission"] = {"receipt": {"file": str(file), "sha256": europe.sha256(file.read_bytes())},
                                  "identity": dataset_admission.identity(receipt)}
        return manifest

    def run_campaign(self, behaviour="", observe=state, free=16_000_000_000, stop=None, dataset=None, name="evidence",
                     change=lambda execution, manifest: None, simulate=True):
        execution = synthetic.execution()
        execution["program"]["executable_sha256"] = europe.sha256(self.runner.read_bytes())
        execution["stop"] |= stop or {}
        manifest = self.admit(execution, synthetic.LONG["dataset"]["dataset_sha256"])
        change(execution, manifest)
        file = self.root / "execution.json"
        file.write_text(json.dumps(execution), encoding="utf-8")
        campaign, identity = europe.load_campaign(None, file)
        raw = copy.deepcopy(self.raw)
        raw["executable_sha256"] = execution["program"]["executable_sha256"]
        if behaviour == "bad receipt":
            raw["population"]["active_by_interval"][5] -= 1
        (self.root / "receipt.json").write_text(json.dumps(raw), encoding="utf-8")
        manifest["dataset_sha256"] = dataset or manifest["dataset_sha256"]
        with mock.patch("builtins.print"):
            return guard.campaign_run(
                campaign, identity, file, self.runner, self.root / "dataset.json", self.root / name, self.lock,
                observe=lambda _: observe(), program=[sys.executable, str(self.fake), behaviour, str(self.root)],
                sampler=lambda _: [sys.executable, "-c", SAMPLER.format(free=free)], poll_s=0.05,
                verify=lambda path, declared: manifest, simulate=simulate)

    def calls(self):
        file = self.root / "calls"
        return file.read_text().split() if file.exists() else []

    def saved(self, name="evidence"):
        return json.loads((self.root / name / "outcome.json").read_bytes())

    def test_confirmed_run_is_accepted_and_complete(self):
        outcome = self.run_campaign()
        folder = self.root / "evidence"
        self.assertEqual((outcome["state"], outcome["exit_code"], self.calls()), ("ACCEPTED", 0, ["plan", "simulate"]))
        self.assertEqual(outcome, self.saved())
        self.assertEqual(outcome["admission"]["negative_humidity_cells"], 11)
        self.assertFalse(self.lock.exists())
        log = (folder / "run.log").read_text(encoding="utf-8")
        self.assertIn("a line of the driver", log)
        self.assertIn("bracket 3 of 840", log)
        rows = europe.read_samples((folder / "samples.csv").read_text(encoding="utf-8"))
        self.assertEqual((len(rows), rows[-1]["host_free_bytes"]), (outcome["samples"], 16e9))
        progress = json.loads((folder / "progress.json").read_bytes())
        self.assertEqual((progress["brackets_done"], progress["brackets"]), (3, 840))
        receipt, _, samples = europe.load_run(synthetic.bound(), folder)
        self.assertEqual(europe.sha256(receipt), outcome["receipt_sha256"])
        self.assertTrue(samples)
        self.assertEqual(json.loads((folder / "workload.json").read_bytes())["simulation"]["end_utc"], "2019-01-10T00:00:00Z")

    def test_every_other_end_is_no_result_and_nothing_is_repeated(self):
        for behaviour, expected, code in (
                ("failure", "FAILED", 1), ("failure with code 0", "FAILED", 0), ("abort", "FAILED", 101), ("no receipt", "FAILED", 0),
                ("receipt with code 3", "FAILED", 3), ("bad receipt", "NOT_ACCEPTED", 0)):
            with self.subTest(behaviour):
                (self.root / "calls").unlink(missing_ok=True)
                outcome = self.run_campaign(behaviour, name=behaviour)
                self.assertEqual((outcome["state"], outcome["exit_code"]), (expected, code))
                self.assertEqual(self.calls(), ["plan", "simulate"])
                self.assertFalse(self.lock.exists())
                with self.assertRaises(ValueError):
                    europe.load_run(synthetic.bound(), self.root / behaviour)
        self.assertEqual(self.saved("failure")["failure"], {"stage": "simulation", "error": "Out of Memory", "prepared_brackets": 3})
        self.assertIsNone(self.saved("abort")["failure"])

    def test_limits_stop_the_process(self):
        for behaviour, stop, free, reason in (
                ("stall", {"stalled_bracket_seconds": 1}, 16e9, "no new bracket"),
                ("endless", {}, 1e9, "too little free host memory")):
            with self.subTest(reason):
                outcome = self.run_campaign(behaviour, stop=stop, free=int(free), name=behaviour)
                self.assertEqual((outcome["state"], outcome["stopped"]), ("STOPPED", reason))
                self.assertFalse(self.lock.exists())
        with mock.patch.object(guard.scale, "estimate", return_value={"model_s": [0, 1]}):
            outcome = self.run_campaign("endless", stop={"process_seconds": 1}, name="limit")
        self.assertEqual((outcome["state"], outcome["stopped"]), ("STOPPED", "process limit"))

    def test_missing_sampler_stops_early(self):
        with mock.patch.object(guard, "FIRST_SAMPLE_LIMIT_S", 0.5), mock.patch.object(sys.modules[__name__], "SAMPLER", "pass#{free}"):
            outcome = self.run_campaign("endless")
        self.assertEqual((outcome["state"], outcome["stopped"], outcome["samples"]), ("STOPPED", "no resource samples", 0))

    def test_sampler_that_does_not_start_ends_the_runner(self):
        # No system starts a program whose argument holds a null character.
        with mock.patch.object(sys.modules[__name__], "SAMPLER", "\0{free}"):
            outcome = self.run_campaign("stall")
        self.assertEqual((outcome["state"], outcome["step"]), ("FAILED", "simulation"))
        self.assertFalse(self.lock.exists())

    def test_interruption_ends_the_runner_and_frees_the_lock(self):
        with mock.patch.object(guard.Watch, "reason_to_stop", side_effect=KeyboardInterrupt):
            outcome = self.run_campaign("stall")
        self.assertEqual((outcome["state"], outcome["stopped"]), ("STOPPED", "interrupted"))
        self.assertFalse(self.lock.exists())

    def test_refused_start_never_simulates(self):
        for name, options, step in (
                ("weather", {"dataset": "0" * 64}, "weather"), ("no plan", {"behaviour": "no plan"}, "plan"),
                ("long plan", {"behaviour": "long plan"}, "plan"),
                ("memory", {"observe": lambda: state(host_free_bytes=1)}, "start conditions")):
            with self.subTest(name):
                outcome = self.run_campaign(name=name, **options)
                self.assertEqual((outcome["state"], outcome["step"]), ("REFUSED", step))
                self.assertNotIn("simulate", self.calls())
                self.assertFalse(self.lock.exists())
        self.assertIn("below the upper estimate", self.saved("long plan")["error"])

    def test_preflight_does_every_step_but_the_simulation(self):
        outcome = self.run_campaign(simulate=False)
        self.assertEqual((outcome["state"], outcome["step"], self.calls()), ("READY", "monitor", ["plan"]))
        self.assertEqual(outcome, self.saved())
        self.assertEqual(outcome["monitor_sample"]["host_free_bytes"], 16e9)
        self.assertFalse((self.root / "evidence/run").exists())
        self.assertFalse(self.lock.exists())
        for name, options, step in (("memory", {"observe": lambda: state(host_free_bytes=1)}, "start conditions"),
                                    ("weather", {"dataset": "0" * 64}, "weather")):
            outcome = self.run_campaign(name=name, simulate=False, **options)
            self.assertEqual((outcome["state"], outcome["step"]), ("REFUSED", step))
        with mock.patch.object(sys.modules[__name__], "SAMPLER", "pass#{free}"):
            outcome = self.run_campaign(name="monitor", simulate=False)
        self.assertEqual((outcome["state"], outcome["step"]), ("REFUSED", "monitor"))

    def test_another_plan_than_bound_is_refused(self):
        def other_plan(execution, _):
            execution["plan"]["cohort_capacity"] = 2
        outcome = self.run_campaign(change=other_plan)
        self.assertEqual((outcome["state"], outcome["step"], self.calls()), ("REFUSED", "plan", ["plan"]))
        self.assertIn("another plan than bound", outcome["error"])

    def test_start_needs_the_admission_of_the_dataset(self):
        def without(execution, _):
            del execution["admission"], execution["plan"]
            execution["schema"] = europe.EXECUTION_SCHEMA_V1

        def other_count(execution, _):
            execution["admission"]["identity"]["negative_humidity_cells"] = 12

        def other_receipt(execution, _):
            execution["admission"]["receipt"]["sha256"] = "0" * 64

        def other_file(_, manifest):
            manifest["analyses"][1]["sha256"] = "changed"
        for change, step, text in ((without, "start conditions", "names no admission"),
                                   (other_count, "start conditions", "another negative_humidity_cells"),
                                   (other_receipt, "start conditions", "another identity"),
                                   (other_file, "weather", "does not cover every analysis")):
            with self.subTest(change.__name__):
                outcome = self.run_campaign(name=change.__name__, change=change)
                self.assertEqual((outcome["state"], outcome["step"], self.calls()), ("REFUSED", step, []))
                self.assertIn(text, outcome["error"])

    def test_foreign_lock_and_old_folder_stay_untouched(self):
        self.lock.mkdir()
        outcome = self.run_campaign()
        self.assertEqual((outcome["state"], outcome["step"], self.calls()), ("REFUSED", "lock", []))
        self.assertTrue(self.lock.is_dir())
        self.assertEqual(list(self.lock.iterdir()), [])
        with self.assertRaises(FileExistsError):
            self.run_campaign()

    def test_another_program_is_refused(self):
        file = self.root / "execution.json"
        file.write_text(json.dumps(synthetic.execution()), encoding="utf-8")
        campaign, identity = europe.load_campaign(None, file)
        with mock.patch("builtins.print"):
            outcome = guard.campaign_run(campaign, identity, file, self.runner, self.root / "d", self.root / "e", self.lock,
                                         observe=lambda _: state())
        self.assertIn("another program", outcome["error"])


class RegisteredRun2Test(unittest.TestCase):
    def test_files_of_run_2_belong_together(self):
        file = europe.ROOT / "fixtures/scale/europe-21d-50m-614-execution-v2.json"
        campaign, _ = europe.load_campaign(None, file)
        execution = campaign["execution"]
        receipt = guard.admission(execution)
        self.assertEqual((receipt["analysis_count"], receipt["normalizations"]["negative_humidity_cells"]), (171, 11))
        device = json.loads((file.parent / "europe-21d-50m-614-run-2-v1/device-check.json").read_bytes())
        self.assertEqual((device["state"], device["executable_sha256"]), ("PASS", execution["program"]["executable_sha256"]))
        admitted = {str(entry["valid_time_epoch_seconds"]): entry["snapshot_sha256"] for entry in receipt["analyses"]}
        self.assertEqual({time: entry["snapshot_sha256"] for time, entry in device["analyses"].items()},
                         {time: admitted[time] for time in ("1546149600", "1546570800", "1546592400")})
        self.assertLess(europe.estimate(campaign, execution["plan"]["batches"])["model_s"][1], execution["stop"]["process_seconds"])


class StartConditionTest(unittest.TestCase):
    def test_every_missing_condition_is_named(self):
        execution = synthetic.execution()
        self.assertEqual(guard.obstacles(execution, state()), [])
        card = state()["gpus"][0]
        for change, text in (
                ({"host_total_bytes": 8 * 10 ** 9}, "host budget"), ({"host_free_bytes": 13_999_999_999}, "host memory are free"),
                ({"free_disk_bytes": 1}, "drive"), ({"mains_power": False}, "mains"), ({"builds": 1}, "compiler"),
                ({"runners": 1}, "another runner"), ({"gpus": []}, "qualified adapter"),
                ({"gpus": [card | {"driver": "2.0"}]}, "qualified adapter"), ({"gpus": [card | {"total_bytes": 2 ** 30}]}, "device budget"),
                ({"gpus": [card | {"free_bytes": 2 ** 30}]}, "card are free")):
            with self.subTest(text):
                found = guard.obstacles(execution, state(**change))
                self.assertEqual(len(found), 1)
                self.assertIn(text, found[0])

    def test_time_left_follows_the_batch_before(self):
        # Two batches of four brackets, which get faster while particles leave.
        marks = [10, 20, 28, 34, 40, 50]
        self.assertEqual(guard.remaining(marks[:2], 12, 4)[0], 100)
        left, basis = guard.remaining(marks[:5], 12, 4)
        self.assertEqual((left, basis), (60, "batch before"))
        self.assertEqual(guard.remaining(marks, 12, 4)[0], 50)

    def test_lock_names_its_owner(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "lock"
            with self.assertRaises(RuntimeError), guard.measurement_lock(path, "test"):
                self.assertEqual(json.loads((path / "owner.json").read_text())["pid"], os.getpid())
                raise RuntimeError
            self.assertFalse(path.exists())
        self.assertEqual(threading.active_count(), 1)


if __name__ == "__main__":
    unittest.main()
