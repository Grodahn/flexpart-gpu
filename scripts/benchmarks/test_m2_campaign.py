#!/usr/bin/env python3
"""Offline checks of the M2 campaign (#154) with synthetic processes and receipts. No GPU and no weather data."""
from contextlib import contextmanager
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m2_campaign as campaign
import m2_campaign_evidence as evidence
from m2_campaign_machine import ROOT, Machine

REVISION = "a" * 40
DRIVER = "582.42"
PARTICLES, LEDGER = b"synthetic particles", b"synthetic ledger"
FAKE_PROGRAM = r'''
import hashlib, json, sys, time
from pathlib import Path
root = Path.cwd()
sha = lambda data: hashlib.sha256(data).hexdigest()
registry, control = (json.loads((root / name).read_text()) for name in ("registry.json", "control.json"))
arguments = sys.argv[1:]
observed = arguments[0] == "--observe-allocator"
with (root / "calls.log").open("a") as log:
    log.write(" ".join(Path(a).name for a in arguments) + "\n")
if observed:
    arguments = arguments[1:]
if arguments[0] not in ("plan", "simulate"):
    gate = next(g for g in registry["gates"].values() if g["arguments"] == [a for a in arguments if a != "--list"])
    if "--list" in arguments:
        print("tests::one: test\ntests::two: test")
        sys.exit(0)
    print("adapter: NVIDIA GeForce MX150 Vulkan\nSCIENCE-B-618: 24 cases agree on x, accepted adapter true, accepted values "
          + ("false" if control["fault"] == "values" else "true"))
    print("test result: ok. %d passed; 0 failed; 0 ignored; 0 measured" % (0 if control["fault"] == "no tests" else 2))
    sys.exit(0)
mode, workload, dataset, folder = arguments[0], *map(Path, arguments[1:])
name = workload.relative_to(root).as_posix()
series, arm = next((s, a) for s in registry["series"].values() for a in s["arms"].values() if a["workload"] == name)
simulate = mode == "simulate"
place = folder.parent.name.split("-", 1)[1]
fault = control["fault"] if control["at"] == place else None
def assign(target, key, value):
    *parents, last = key.split(".")
    for part in parents:
        target = target.setdefault(part, {})
    target[last] = value
declared = json.loads(workload.read_text())
plan = {"gpu": {"batch_peak_bytes": 1000}, "host": {"batch_peak_bytes": 1000}}
for key, value in arm["plan"].items():
    assign(plan, key, value)
for rule in series["plan_differences"]:
    if series["arms"][rule["arm"]] is arm:
        assign(plan, rule["key"], 1000 + rule["bytes"])
report = {"schema": "flexpart-gpu.deterministic-run.v1", "state": "COMPLETE" if simulate else "PLANNED",
    "executable_sha256": sha(Path(__file__).read_bytes()),
    "adapter": registry["adapter"] | {"driver_info": "582.42", "device_id": 7312},
    "workload": {"id": declared["id"], "sha256": sha(workload.read_bytes()), "resources": declared["resources"],
                 "simulation_sha256": series["expected"]["simulation_sha256"]},
    "dataset": {"identity": declared["simulation"]["dataset"]}, "plan": plan}
folder.mkdir()
if fault == "hang":
    time.sleep(60)
if fault == "silent":
    sys.exit(1)
if fault in ("failure", "lost"):
    error = "Parent device is lost" if fault == "lost" else "Out of Memory"
    (folder / "failure.json").write_text(json.dumps({"state": "FAILED", "stage": "simulation", "error": error}))
    sys.exit(1)
if fault == "adapter":
    report["adapter"]["name"] = "llvmpipe"
if fault == "program":
    report["executable_sha256"] = "0" * 64
if fault == "plan":
    plan["gpu"]["batch_peak_bytes"] += 1
if simulate:
    print("bracket 1 of 2, 0 s\nbracket 2 of 2, 0 s", flush=True)
    time.sleep(0.05)
    ms = control["ms"].get(arm["name"], 100.0)
    (folder / "particles.bin").write_bytes(b"synthetic particles")
    (folder / "ledger.json").write_bytes(b"synthetic ledger")
    report |= {"final_particles": {"file": "particles.bin", "sha256": series["expected"]["final_particles_sha256"]},
        "ledger": {"file": "ledger.json", "state": "PASS", "boundaries": 97, "sha256": series["expected"]["ledger_sha256"]},
        "process_wall_ms": ms, "batches": [{"step_ms": [1.0] * 97}],
        "particle_steps": {"dispatched": 96000000, "active": 65787120},
        "timing": {"model_wall_ms": ms, "startup": {}, "weather_parts_ms": {}, "stages_ms": {"transport_with_ledger_readback": ms}},
        "memory": {"device_allocator_peak": {"samples": 8, "allocated_bytes": 1, "reserved_bytes": 2}, "host_peak_resident_bytes": 3,
                   "planned_device_peak_bytes": 4, "planned_host_peak_bytes": 5}}
    for key, value in arm["receipt"].items():
        assign(report, key, value)
    if observed:
        phases = ("cohort_allocation", "first_preparation", "release", "transport", "later_preparations", "confirmation")
        report["batches"][0]["device_allocator_by_phase"] = {
            phase: {"samples": 2, "allocated_bytes": 10 + at, "reserved_bytes": 20} for at, phase in enumerate(phases)}
        if fault == "phase":
            del report["batches"][0]["device_allocator_by_phase"]["release"]
        if fault == "phase budget":
            report["batches"][0]["device_allocator_by_phase"]["release"]["reserved_bytes"] = 10**12
        if fault == "unobserved":
            del report["batches"][0]["device_allocator_by_phase"]
    if "weather_lookahead" in report:
        report["weather_lookahead"] |= {"worker_ms": 5.0, "wait_ms": 1.0, "overlapped_ms": control["overlap"]}
    if fault == "digest":
        report["final_particles"]["sha256"] = "0" * 64
    if fault == "file":
        (folder / "particles.bin").write_bytes(b"other")
    if fault == "counter":
        report["weather"]["preparations"] = 1
    if fault == "reserved":
        report["memory"]["device_allocator_peak"]["reserved_bytes"] = 10**12
if fault != "no receipt":
    (folder / ("receipt.json" if simulate else "plan.json")).write_text(json.dumps(report))
'''
FAKE_REGRESSION = r'''
import hashlib, json, sys
from pathlib import Path
control = json.loads(Path("control.json").read_text())
Path(sys.argv[2]).mkdir()
with open("calls.log", "a") as log:
    log.write("m1_regression\n")
(Path(sys.argv[2]) / "comparison.json").write_text(json.dumps({
    "candidate_executable_sha256": control["m1_program"], "candidate_source": {"revision": "a" * 40, "dirty": False}, "adapter": {
    "adapter_class": "hardware_gpu", "backend": "vulkan", "device_type": "discrete_gpu", "name": "NVIDIA GeForce MX150",
    "software_fallback_requested": False, "driver_info": "582.42"}, "bit_identical": True, "differing_values": 0}))
'''


def sha(data):
    return hashlib.sha256(data).hexdigest()


class FakeMachine(Machine):
    """A computer whose conditions a test can change. Its programs are Python scripts."""

    def __init__(self, root):
        self.root, self.revision, self.driver, self.builds, self.dedicated = root, REVISION, DRIVER, 0, 500
        self.disturb = lambda: ([], [])

    def command(self, program, arguments):
        return [sys.executable, "-I", "-S", str(program), *arguments]

    def memory_reader(self, process):
        return lambda: (self.dedicated, 1, 2, 3)

    @contextmanager
    def sensors(self, folder):
        self.summary = dict
        yield self

    def peak_memory(self, process):
        return {}

    def disturbances(self):
        return self.disturb()

    def device(self):
        return {"name": "NVIDIA GeForce MX150", "driver_info": self.driver}

    def source(self):
        return {"revision": self.revision, "dirty": False}

    def preflight(self):
        return []

    def verify_dataset(self, manifest):
        return json.loads(manifest.read_text())

    def build(self, programs, folder):
        self.builds += 1
        for name in programs:
            (folder / f"{name}.py").write_text(FAKE_PROGRAM)
        return {name: folder / f"{name}.py" for name in programs}

    def alive(self, pid):
        return True


class CampaignCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root, self.data = self.base / "checkout", self.base / "data"
        registry = json.loads((ROOT / campaign.REGISTRY).read_text(encoding="utf-8"))
        for series in registry["series"].values():
            series["expected"] |= {"final_particles_sha256": sha(PARTICLES), "ledger_sha256": sha(LEDGER)}
            if series["sample_gap_ms"]:
                series["sample_gap_ms"] = 60_000  # The load of a test computer is no subject of these tests.
            for file in (series["protocol"].split("#")[0], *(arm["workload"] for arm in series["arms"].values())):
                (self.root / file).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(ROOT / file, self.root / file)
        registry["limits_s"] = {"plan": 30, "simulate": 30, "gate": 30}
        for name, rule in registry["inputs"].items():
            path = self.data / rule["usual_path"]
            for file in rule.get("files", {"": None}):
                (path / file).parent.mkdir(parents=True, exist_ok=True)
                content = {"id": rule.get("dataset_id"), "dataset_sha256": rule.get("dataset_sha256"), "file": file}
                (path / file).write_text(json.dumps(content))
                if "files" in rule:
                    rule["files"][file] = evidence.digest(path / file)
                elif "sha256" in rule:
                    rule["sha256"] = evidence.digest(path)
        self.registry = registry
        script = self.root / "scripts/corpus/m1_regression.py"
        script.parent.mkdir(parents=True)
        script.write_text(FAKE_REGRESSION)
        (self.data / "Target").mkdir(exist_ok=True)
        self.folder, self.lock, self.machine = self.base / "run", self.data / campaign.LOCK, FakeMachine(self.root)
        self.control()

    def control(self, fault=None, at=None, ms=None, overlap=4.0):
        (self.root / "control.json").write_text(json.dumps({
            "fault": fault, "at": at, "ms": ms or {}, "overlap": overlap, "m1_program": self.program_sha()}))

    def program_sha(self):
        probe = self.base / "probe.py"
        probe.write_text(FAKE_PROGRAM)
        return evidence.digest(probe)

    def freeze(self, *series, **changes):
        path = self.root / campaign.REGISTRY
        path.parent.mkdir(parents=True, exist_ok=True)
        for target in (path, self.root / "registry.json"):
            target.write_text(json.dumps(self.registry))
        value = campaign.template(self.registry, evidence.digest(path))
        value |= {"campaign": "test", "authorization": "test only", "revision": REVISION, "driver": DRIVER, "series": list(series)}
        decided = {"order": list("ABBAAB"), "statistic": "median", "interruption": "restart_series"}
        for decisions in value["decisions"].values():
            decisions |= {key: decided[key] for key in decisions if key in decided}
        file = self.base / "freeze.json"
        file.write_text(json.dumps(value | changes))
        return file

    def make(self, *series, **changes):
        return campaign.Campaign(self.freeze(*series, **changes), self.folder, self.machine, self.data)

    def run_campaign(self, *series, restart=()):
        state = self.make(*series).run(restart)
        self.assertFalse(self.lock.exists(), "the lock was not released")
        return state

    def status(self):
        return evidence.load(self.folder / "status.json")

    def series_state(self, name):
        return self.status()["series"][name]["state"]

    def cause(self, name):
        return self.status()["series"][name]["attempts"][-1]["cause"]

    def report(self):
        return evidence.load(self.folder / "report.json")

    def calls(self):
        path = self.root / "calls.log"
        return path.read_text().splitlines() if path.exists() else []

    def simulations(self):
        return [call.split()[1] for call in self.calls() if call.startswith("simulate")]


class CompleteCampaign(CampaignCase):
    def test_campaign_runs_every_series_in_its_registered_order(self):
        times = {"lookahead": 95.0, "indexed": 90.0, "host cache": 95.1, "both": 50.0}
        self.control(ms=times)
        self.assertEqual(self.run_campaign("663", "618", "573", "662"), "COMPLETE")
        self.assertEqual(self.machine.builds, 1)
        wanted = [Path(self.registry["series"][name]["arms"][arm]["workload"]).name
                  for name, order in (("663", "ABBA"), ("618", "DIIDDI"), ("573", "ABBAAB"), ("662", "RHLBBLHRRHLB")) for arm in order]
        self.assertEqual(self.simulations(), wanted)
        report = self.report()
        verdicts = {name: series["criterion"]["verdict"] for name, series in report["series"].items()}
        # Exactly at the limit is met; 4.9 % is not. The combination is reported and never judged.
        self.assertEqual(verdicts, {"663": "MET", "618": "MET", "573": "MET", "662": "NOT_MET"})
        arms = report["series"]["662"]["attempts"][0]["arms"]
        self.assertEqual(arms["B"]["ratio_to_reference"], 0.5)
        self.assertEqual(arms["R"]["process_wall_ms"], {"n": 3, "median": 100.0, "min": 100.0, "max": 100.0, "values": [100.0] * 3})
        self.assertEqual(report["series"]["618"]["attempts"][0]["arms"]["D"]["transport_first_bracket_ms"]["median"], 12)
        for series in report["series"].values():
            self.assertTrue(series["hardware_gate"].startswith("OPEN"))
            self.assertIs(series["attempts"][0]["exact_results"]["equal"], True)
        progress = self.status()["progress"]
        self.assertEqual((progress["complete"], progress["not_run"]), (progress["steps"], 0))
        self.assertIn("| `process_wall_ms` |", (self.folder / "report.md").read_text(encoding="utf-8"))
        # A second call measures nothing again, also on a computer that could not measure now.
        self.machine.disturb = lambda: ([], ["cargo.exe"])
        before = self.calls()
        self.assertEqual(self.run_campaign("663", "618", "573", "662"), "COMPLETE")
        self.assertEqual(self.calls(), before)

    def test_missing_overlap_is_not_met_despite_the_time(self):
        self.control(ms={"lookahead": 50.0}, overlap=0.0)
        self.assertEqual(self.run_campaign("573"), "COMPLETE")
        self.assertEqual(self.report()["series"]["573"]["criterion"]["verdict"], "NOT_MET")

    def test_equal_gates_run_once_and_changed_inputs_run_again(self):
        file = self.freeze("618", "662")
        value = json.loads(file.read_text())
        value["decisions"]["662"]["additional_gates"] = ["science-466", "m1-446"]
        file.write_text(json.dumps(value))
        one = campaign.Campaign(file, self.folder, self.machine, self.data)
        self.assertEqual(one.run(), "COMPLETE")
        steps = {step["id"]: step for step in self.status()["series"]["662"]["attempts"][0]["steps"]}
        self.assertEqual((steps["science-466"]["state"], steps["science-466"]["reused_from"]), ("REUSED", "#618 attempt 1"))
        self.assertEqual(self.calls().count("m1_regression"), 1)
        # The same gate with another byte in its input folder has another identity.
        (one.input("prepared_466") / "another").write_text("x")
        self.assertFalse(one.reuse(dict(steps["science-466"])))
        self.assertTrue(one.reuse(dict(steps["m1-446"])))


class Failures(CampaignCase):
    def fail(self, fault, at="B-1", cause="", state="FAILED"):
        self.control(fault, at)
        self.assertEqual(self.run_campaign("663"), "INCOMPLETE")
        self.assertEqual(self.series_state("663"), state)
        self.assertIn(cause, self.cause("663"))
        return self.report()["series"]["663"]

    def test_failure_receipt_is_kept_and_the_series_never_runs_again(self):
        series = self.fail("failure", cause="stage simulation: Out of Memory")
        self.assertEqual(series["criterion"]["verdict"], "FAILED")
        attempt = series["attempts"][0]
        self.assertEqual(attempt["not_run"], ["B-2", "A-2"])
        self.assertEqual([(run["step"], run["outcome"]) for run in attempt["runs"]], [("A-1", "CONFIRMED"), ("B-1", "FAILURE_RECEIPT")])
        self.assertIsNone(attempt["arms"])
        before = self.calls()
        self.control()
        self.assertEqual(self.run_campaign("663"), "INCOMPLETE")
        self.assertEqual(self.calls(), before)
        with self.assertRaisesRegex(campaign.Blocked, "never repeated"):
            self.run_campaign("663", restart=["663"])
        self.assertFalse(self.lock.exists())

    def test_end_without_any_report_is_no_failure_receipt(self):
        series = self.fail("silent", cause="NO_REPORT: exit code 1")
        self.assertEqual(series["attempts"][0]["runs"][1]["outcome"], "NO_REPORT")
        self.assertFalse(list(self.folder.rglob("failure.json")))

    def test_success_without_receipt_fails(self):
        self.fail("no receipt", cause="NO_REPORT: exit code 0")

    def test_other_particles_fail(self):
        self.fail("digest", cause="is not the registered one")

    def test_changed_result_file_fails(self):
        self.fail("file", cause="differs from the receipt")

    def test_other_counter_fails(self):
        self.fail("counter", cause="weather.preparations is 1")

    def test_other_adapter_fails(self):
        self.fail("adapter", cause="another adapter: name is llvmpipe")

    def test_other_program_fails(self):
        self.fail("program", cause="another program")

    def test_changed_plan_of_a_run_fails(self):
        self.fail("plan", cause="another plan")

    def test_exceeded_reservation_fails(self):
        self.fail("reserved", cause="exceeds the device budget")

    def test_unregistered_plan_stops_before_the_first_run(self):
        self.fail("plan", at="plan-B", cause="gpu.batch_peak_bytes is")
        self.assertEqual(self.simulations(), [])

    def test_time_limit_kills_the_process(self):
        self.registry["limits_s"]["simulate"] = 1.5
        self.fail("hang", cause="TIMEOUT")

    def test_dedicated_memory_beyond_the_budget_fails(self):
        self.machine.dedicated = 1_282_000_001
        self.fail(None, cause="the budget is 1282000000")

    def test_sampler_without_values_fails(self):
        self.machine.dedicated = 0
        self.fail(None, cause="saw no device memory")

    def test_gate_without_tests_fails(self):
        self.fail("no tests", cause="ran 0 of 2 tests")
        self.assertEqual(self.simulations(), [])

    def test_regression_values_are_required(self):
        self.control("values")
        self.assertEqual(self.run_campaign("618"), "INCOMPLETE")
        self.assertIn("did not print", self.cause("618"))

    def test_handled_failure_goes_on_and_a_lost_device_halts(self):
        self.control("failure", "A-1")
        self.assertEqual(self.run_campaign("663", "573"), "INCOMPLETE")
        self.assertEqual((self.series_state("663"), self.series_state("573")), ("FAILED", "FAILED"))
        shutil.rmtree(self.folder)
        self.control("lost", "A-1")
        self.assertEqual(self.run_campaign("663", "573"), "INCOMPLETE")
        self.assertEqual((self.series_state("663"), self.series_state("573")), ("FAILED", "NOT_RUN"))

    def test_receipt_changed_after_the_run_gives_no_report(self):
        self.assertEqual(self.run_campaign("663"), "COMPLETE")
        path = next(self.folder.glob("series/663/attempt-1/*-A-1/result/receipt.json"))
        path.write_text(path.read_text() + " ")
        with self.assertRaisesRegex(ValueError, "was changed after its run"):
            campaign.write_report(self.folder)


class LockAndContinuation(CampaignCase):
    def after(self, step, disturbance):
        """Report a disturbance once the given step has started."""
        def disturb():
            started = self.folder.exists() and any(self.folder.glob(f"series/*/attempt-1/*-{step}/record.json"))
            return disturbance if started else ([], [])
        self.machine.disturb = disturb

    def test_foreign_lock_blocks_and_stays(self):
        self.lock.mkdir()
        with self.assertRaisesRegex(campaign.Blocked, "without a name"):
            self.make("663").run()
        self.assertTrue(self.lock.is_dir())
        self.assertFalse(self.folder.exists())
        self.assertEqual((self.calls(), self.machine.builds), ([], 0))

    def test_own_stale_lock_is_not_taken_over(self):
        self.lock.mkdir()
        owner = {"campaign": "test", "pid": 1, "host": campaign.socket.gethostname()}
        (self.lock / "owner.json").write_text(json.dumps(owner))
        self.machine.alive = lambda pid: False
        with self.assertRaisesRegex(campaign.Blocked, "is not running"):
            self.make("663").run()
        self.assertEqual(json.loads((self.lock / "owner.json").read_text()), owner)

    def test_blocked_preflight_starts_nothing_and_can_continue(self):
        self.machine.driver, self.machine.revision = "999.99", "b" * 40
        self.machine.disturb = lambda: (["m1-scale-run.exe"], ["rustc.exe"])
        (self.data / self.registry["inputs"]["dataset"]["usual_path"]).unlink()
        self.assertEqual(self.run_campaign("663"), "BLOCKED")
        cause = self.status()["causes"][0]
        for part in ("the checkout is", "the physical adapter is", "uses the device", "rustc.exe", "input dataset is missing"):
            self.assertIn(part, cause)
        self.assertEqual((self.calls(), self.machine.builds, self.series_state("663")), ([], 0, "NOT_RUN"))
        self.setUp()  # the same campaign on a computer that is ready
        self.assertEqual(self.run_campaign("663"), "COMPLETE")

    def test_blocked_before_the_first_timed_process_continues_in_place(self):
        self.after("plan-B", ([], ["cargo.exe"]))
        self.assertEqual(self.run_campaign("663"), "BLOCKED")
        self.assertEqual((self.series_state("663"), self.simulations()), ("BLOCKED", []))
        self.machine.disturb = lambda: ([], [])
        self.assertEqual(self.run_campaign("663"), "COMPLETE")
        self.assertEqual((len(self.status()["series"]["663"]["attempts"]), self.machine.builds), (1, 1))
        self.assertEqual(sum(call.startswith("plan ") for call in self.calls()), 2)

    def interrupt(self):
        self.after("B-1", ([], ["no mains power"]))
        self.assertEqual(self.run_campaign("663"), "INCOMPLETE")
        self.assertEqual(self.series_state("663"), "INTERRUPTED")
        self.assertEqual(self.report()["series"]["663"]["criterion"]["verdict"], "NOT_EVALUATED")
        self.machine.disturb = lambda: ([], [])

    def test_interrupted_series_restarts_only_on_request_and_keeps_its_history(self):
        self.interrupt()
        before = self.calls()
        self.assertEqual(self.run_campaign("663"), "INCOMPLETE")
        self.assertEqual(self.calls(), before, "an interrupted series went on by itself")
        self.assertEqual(self.run_campaign("663", restart=["663"]), "COMPLETE")
        self.assertEqual(len(self.simulations()), 2 + 4)
        attempts = self.report()["series"]["663"]["attempts"]
        self.assertEqual([attempt["state"] for attempt in attempts], ["INTERRUPTED", "COMPLETE"])
        self.assertEqual([run["step"] for run in attempts[0]["runs"]], ["A-1", "B-1"])
        self.assertEqual(attempts[1]["steps"][0]["state"], "REUSED")

    def test_restart_against_the_protocol_is_refused(self):
        self.registry["series"]["663"]["interruption"] = "never"
        freeze = self.freeze("663")
        value = json.loads(freeze.read_text())
        value["decisions"]["663"] = {}
        freeze.write_text(json.dumps(value))
        self.after("B-1", ([], ["no mains power"]))
        run = lambda restart=(): campaign.Campaign(freeze, self.folder, self.machine, self.data).run(restart)
        run()
        self.machine.disturb = lambda: ([], [])
        with self.assertRaisesRegex(campaign.Blocked, "no second attempt"):
            run(["663"])

    def test_second_program_on_the_device_is_a_registered_stop(self):
        self.after("A-1", (["bench-canonical.exe"], []))
        self.run_campaign("663")
        self.assertEqual(self.series_state("663"), "FAILED")

    def test_user_interruption_releases_the_lock(self):
        one = self.make("663")
        original = one.simulate

        def cut(*arguments):
            original(*arguments)
            raise KeyboardInterrupt
        one.simulate = cut
        with self.assertRaises(KeyboardInterrupt):
            one.run()
        self.assertFalse(self.lock.exists())
        self.assertEqual(self.series_state("663"), "INTERRUPTED")

    def test_killed_campaign_is_found_interrupted(self):
        self.interrupt()
        status = self.status()
        state = status["series"]["663"]
        state["state"] = state["attempts"][0]["state"] = state["attempts"][0]["steps"][4]["state"] = "RUNNING"
        (self.folder / "status.json").write_text(json.dumps(status))
        self.assertEqual(self.run_campaign("663"), "INCOMPLETE")
        self.assertEqual(self.cause("663"), "the campaign process ended without control")
        self.assertEqual(self.status()["progress"]["interrupted"], 1)

    def test_folder_of_another_freeze_and_changed_program_are_refused(self):
        self.interrupt()
        with self.assertRaisesRegex(campaign.Blocked, "another freeze"):
            self.make("663", campaign="other").run()
        program = self.folder / self.status()["programs"]["runner"]["path"]
        program.write_text("changed")
        self.assertEqual(self.run_campaign("663", restart=["663"]), "BLOCKED")
        self.assertIn("was changed", self.status()["causes"][0])


class Freeze(CampaignCase):
    def refuse(self, message, *series, **changes):
        with self.assertRaisesRegex(ValueError, message):
            self.make(*series, **changes)

    def test_template_is_refused_until_phase_f_has_decided(self):
        value = campaign.template(self.registry, "0" * 64)
        with self.assertRaisesRegex(ValueError, "campaign, authorization, revision, driver, series"):
            campaign.admit(value, self.registry)
        for key in ("campaign", "authorization", "driver", "series"):
            self.refuse(f"has not fixed: {key}", "663", **{key: None})
        self.refuse("has not decided order", "573", decisions={"573": {"order": None, "statistic": "median", "interruption": "never"}})
        self.refuse("open are", "573", decisions={})

    def test_registered_values_cannot_be_changed(self):
        self.refuse("open are", "618", decisions={"618": {"order": list("DI")}})
        self.refuse("equally often", "573", decisions={"573": {"order": list("ABB"), "statistic": "median", "interruption": "never"}})
        self.refuse("only the median", "573", decisions={"573": {"order": list("AB"), "statistic": "min", "interruption": "never"}})
        self.refuse("not the frozen one", "663", registry_sha256="0" * 64)
        self.refuse("unknown or repeated", "614")
        self.refuse("unknown or missing keys", "663", max_ratio=1.0)

    def test_changed_workload_is_refused(self):
        path = self.root / self.registry["series"]["663"]["arms"]["A"]["workload"]
        path.write_text(path.read_text() + " ")
        self.refuse("is not the registered workload", "663")


class Registry(unittest.TestCase):
    """The committed registry against the committed protocols."""

    def setUp(self):
        self.registry = json.loads((ROOT / campaign.REGISTRY).read_text(encoding="utf-8"))

    def test_registry_matches_workloads_and_documents(self):
        campaign.check_registry(self.registry, ROOT)
        for name, series in self.registry["series"].items():
            document = (ROOT / series["protocol"].split("#")[0]).read_text(encoding="utf-8")
            for value in (series["expected"]["final_particles_sha256"], series["expected"]["ledger_sha256"]):
                self.assertIn(value, document, name)
            for arm in series["arms"].values():
                self.assertIn(Path(arm["workload"]).name.replace("-v1.json", ""), document.replace("$ARM", "spread"), name)

    def test_thresholds_are_the_registered_ones(self):
        criteria = {name: series["criterion"] for name, series in self.registry["series"].items()}
        self.assertEqual({name: rule.get("max_ratio") for name, rule in criteria.items()}, {"573": 0.95, "618": 0.90, "662": 0.95, "663": None})
        self.assertIs(criteria["573"]["overlap_required"], True)
        self.assertEqual({name: "".join(series["order"] or "-") for name, series in self.registry["series"].items()},
                         {"573": "-", "618": "DIIDDI", "662": "RHLBBLHRRHLB", "663": "ABBA"})

    def test_version_2_only_adds_the_combined_series(self):
        path = ROOT / "fixtures/benchmarks/m2-hardware-campaign-v2.json"
        second = json.loads(path.read_text(encoding="utf-8"))
        campaign.check_registry(second, ROOT)
        series, workloads = second["series"].pop("154"), self.registry["series"]["662"]["arms"]
        self.assertEqual({key: value for key, value in second.items() if key != "note"},
                         {key: value for key, value in self.registry.items() if key != "note"})
        self.assertEqual(series["order"], "R B C CP CP C B R R B C CP".split())
        self.assertEqual(series["expected"], self.registry["series"]["662"]["expected"])
        self.assertEqual([series["arms"][arm]["sha256"] for arm in "RB"], [workloads[arm]["sha256"] for arm in "RB"])
        document = (ROOT / series["protocol"].split("#")[0]).read_text(encoding="utf-8")
        for arm in ("B", "C", "CP"):
            self.assertIn(f"{series['arms'][arm]['plan']['gpu.batch_peak_bytes']:,}", document)

    def test_version_3_only_adds_the_observed_runs_of_663(self):
        second, third = (json.loads((ROOT / f"fixtures/benchmarks/m2-hardware-campaign-v{version}.json").read_text(encoding="utf-8"))
                         for version in (2, 3))
        campaign.check_registry(third, ROOT)
        self.assertEqual(third["series"]["663"].pop("observed_arms"), ["A", "B"])
        self.assertEqual({key: value for key, value in third.items() if key != "note"},
                         {key: value for key, value in second.items() if key != "note"})

    def test_registry_never_selects_software(self):
        environment = self.registry["environment"]
        self.assertEqual((environment["WGPU_BACKEND"], environment["FLEXPART_GPU_SOFTWARE"], environment["WGPU_FORCE_FALLBACK_ADAPTER"]),
                         ("vulkan", "0", "0"))
        self.assertEqual(self.registry["adapter"]["adapter_class"], "hardware_gpu")

    def test_other_simulation_in_one_arm_is_refused(self):
        changed = copy.deepcopy(self.registry)
        changed["series"]["663"]["arms"]["B"] = changed["series"]["573"]["arms"]["B"]
        with self.assertRaisesRegex(ValueError, "simulate different things"):
            campaign.check_registry(changed, ROOT)


class ObservedRuns(CampaignCase):
    """The allocator by phase of #663 comes from runs of its own, before the timed ones."""

    def setUp(self):
        super().setUp()
        self.registry["series"]["663"]["observed_arms"] = ["A", "B"]

    def test_observed_runs_come_first_and_give_no_times(self):
        self.assertEqual(self.run_campaign("663"), "COMPLETE")
        calls = [call.split()[0] for call in self.calls() if "simulate" in call]
        self.assertEqual(calls, ["--observe-allocator"] * 2 + ["simulate"] * 4)
        series = self.report()["series"]["663"]
        attempt = series["attempts"][0]
        self.assertEqual(series["criterion"]["verdict"], "MET")
        self.assertEqual(set(series["criterion"]["observed"]), {"observe-A", "observe-B", "A-1", "B-1", "B-2", "A-2"})
        self.assertEqual([len(attempt[part]) for part in ("observed_runs", "runs")], [2, 4])
        self.assertEqual(attempt["exact_results"]["compared_runs"], 6)
        for run in attempt["observed_runs"]:
            self.assertNotIn("metrics", run)
            self.assertEqual(run["allocator_by_phase"][0]["release"]["allocated_bytes"], 12)
        self.assertIn("| observe-B | 1 | release | 12 | 20 |", (self.folder / "report.md").read_text(encoding="utf-8"))

    def test_missing_phase_or_exceeded_budget_fails_the_series(self):
        for fault, cause in (("phase", "not observed in release"), ("phase budget", "release has"), ("unobserved", "no allocator values")):
            with self.subTest(fault):
                self.folder = self.base / fault.replace(" ", "-")
                self.control(fault=fault, at="observe-A")
                self.assertEqual(self.run_campaign("663"), "INCOMPLETE")
                self.assertEqual(self.series_state("663"), "FAILED")
                self.assertIn(cause, self.cause("663"))

    def test_a_timed_run_must_not_be_observed(self):
        report = {"batches": [{"device_allocator_by_phase": {"release": {}}}]}
        with self.assertRaisesRegex(evidence.Failed, "timed run"):
            evidence.check_phases(report, False)


class Samples(unittest.TestCase):
    def test_metrics_read_a_genuine_receipt(self):
        """The retained receipt of #613 has the format of the runner, so the synthetic ones cannot hide another."""
        with zipfile.ZipFile(ROOT / "fixtures/scale/europe-48h-50m-613-v1/runs.zip") as archive:
            receipt = json.loads(archive.read("uncached-1/receipt.json"))
        values = evidence.metrics(receipt, {}, {"first_bracket": [0, 12]})
        self.assertEqual(values["process_wall_ms"], receipt["process_wall_ms"])
        self.assertEqual(values["allocator_reserved_bytes"], 1_023_410_176)
        self.assertEqual(values["transport_first_bracket_ms"], sum(receipt["batches"][0]["step_ms"][:12]))
        arm = {"sha256": receipt["workload"]["sha256"]}
        frozen = {"executable_sha256": receipt["executable_sha256"], "dataset": receipt["dataset"]["identity"],
                  "adapter": json.loads((ROOT / campaign.REGISTRY).read_text())["adapter"] | {"driver_info": DRIVER}}
        evidence.check_identity(receipt, arm, {"simulation_sha256": receipt["workload"]["simulation_sha256"]}, frozen)
        evidence.require_values(receipt["plan"], {"batch_count": 29, "cohort_count": 29, "cohort_capacity": 1756555,
                                                  "gpu.batch_peak_bytes": 1717986784, "host.batch_peak_bytes": 2146891062}, "plan")

    def summary(self, times, end, marks=(1.0, 2.0)):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "samples.csv"
            path.write_text("\n".join([",".join(evidence.SAMPLE_COLUMNS), *(f"{t},{round(100 * t)},0,1,2" for t in times), ""]))
            return evidence.summarize_samples(path, list(marks), end, 100)

    def test_gaps_count_from_the_start_to_the_end_of_the_process(self):
        dense = [i * 0.05 for i in range(61)]
        result = self.summary(dense, 3.02)
        self.assertTrue(result["rate_sufficient"])
        self.assertEqual([result["dedicated_by_phase"][name]["dedicated"] for name in evidence.WINDOWS], [95, 195, 300])
        self.assertFalse(self.summary(dense, 3.2)["rate_sufficient"], "a sampler that stopped early")
        self.assertFalse(self.summary(dense[4:], 3.02)["rate_sufficient"], "a sampler that started late")
        self.assertFalse(self.summary([], 1.0)["rate_sufficient"])

    def test_sparse_samples_prove_no_resource_safety(self):
        series = {"criterion": {"kind": "resources"}}
        verdict = evidence.judge(series, True, [{"step": "A-1", "samples": {"rate_sufficient": False}}])
        self.assertEqual(verdict["verdict"], "NOT_EVALUATED")


if __name__ == "__main__":
    unittest.main()
