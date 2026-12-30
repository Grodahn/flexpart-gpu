#!/usr/bin/env python3
"""Start and watch the one process of the Europe campaign over 21 days (#614).

``check`` reads the state of the machine and reports what forbids a start. ``run`` takes the measurement lock,
verifies the weather and its admission, plans, simulates once and judges the end. ``preflight`` does the same steps, takes one
sample of the monitor and ends before the simulation with the state READY. All need the qualified execution file, so
none can start before the hardware qualification. The evaluation belongs to ``europe_scale.py``.

A new folder gets everything: ``workload.json``, ``plan/``, ``run/`` with the reports of the runner, ``run.log`` with
its complete output, ``samples.csv``, ``campaign.log``, ``progress.json`` and last ``outcome.json``. Only the state
ACCEPTED is a result: exit code 0, a receipt, no failure report and a complete evaluation. Nothing is
repeated and no budget or limit is changed here.
"""
import argparse
from contextlib import contextmanager
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time

import dataset_admission
import era5_dataset
import europe_scale as scale
from europe_scale import ROOT, require, sha256

OUTCOME_SCHEMA = "flexpart-gpu.europe-scale-outcome.v1"
RUNNER_ENV = {"WGPU_BACKEND": "vulkan"} | {
    f"FLEXPART_GPU_{name}": "0" for name in ("PROFILE", "PBL_CPU", "VALIDATION", "COMPACTION", "SOFTWARE")}
BRACKET = re.compile(r"bracket (\d+) of (\d+), ")
MIB = 2 ** 20
PLAN_LIMIT_S = 600
# The sampler starts within seconds. Without it the memory of a run of hours would stay unknown.
FIRST_SAMPLE_LIMIT_S = 180
MESSAGE_INTERVAL_S = 600
LOW_MEMORY_SAMPLES = 3  # One low sample can be a short peak of another program.

MACHINE = r"""
$ErrorActionPreference='Stop'
$o=Get-CimInstance Win32_OperatingSystem
Add-Type -AssemblyName System.Windows.Forms
$g=@(nvidia-smi --query-gpu=name,driver_version,memory.total,memory.free --format=csv,noheader,nounits)
@{host_total_bytes=$o.TotalVisibleMemorySize*1024; host_free_bytes=$o.FreePhysicalMemory*1024
mains_power=([System.Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus -eq 'Online')
builds=@(Get-Process cargo,rustc,link,docker -ErrorAction SilentlyContinue).Count
runners=@(Get-Process m1-scale-run* -ErrorAction SilentlyContinue).Count; gpus=$g}|ConvertTo-Json -Compress
"""
# One line for each sample, in the order of ``scale.SAMPLES`` after seconds and bracket.
SAMPLER = r"""
$ErrorActionPreference='SilentlyContinue'
while(Get-Process -Id PID0){
$c=(Get-Counter '\GPU Process Memory(pid_PID0_*)\Dedicated Usage','\GPU Process Memory(pid_PID0_*)\Shared Usage').CounterSamples
$d=($c|?{$_.Path -like '*dedicated*'}|measure CookedValue -Sum).Sum; $s=($c|?{$_.Path -like '*shared*'}|measure CookedValue -Sum).Sum
$w=(Get-Process -Id PID0).WorkingSet64; $o=(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory*1024
$b=@(Get-Process cargo,rustc).Count
$n=(nvidia-smi --query-gpu=clocks.gr,temperature.gpu,utilization.gpu --format=csv,noheader,nounits|select -First 1) -replace ' ',''
[Console]::WriteLine("$([int64]$d),$([int64]$s),$([int64]$w),$([int64]$o),$b,$n")
Start-Sleep 15}
"""


def powershell(script):
    return ["powershell", "-NoProfile", "-Command", script]


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def machine(folder):
    """State of the machine. ``folder`` names the drive of the evidence."""
    text = subprocess.run(powershell(MACHINE), capture_output=True, text=True, check=True, timeout=120).stdout
    state = json.loads(text)
    state["gpus"] = [dict(zip(("name", "driver", "total_bytes", "free_bytes"),
                              [name, driver, int(total) * MIB, int(free) * MIB], strict=True))
                     for name, driver, total, free in ([part.strip() for part in gpu.split(",")] for gpu in state["gpus"])]
    return state | {"free_disk_bytes": shutil.disk_usage(folder).free}


def obstacles(execution, state):
    """Everything that forbids a start. An empty list is the only permission."""
    resources, stop, found = execution["resources"], execution["stop"], []

    def need(condition, detail):
        if not condition:
            found.append(detail)
    need(state["host_total_bytes"] >= resources["host_budget_bytes"], "the host budget exceeds the memory of the machine")
    need(state["host_free_bytes"] >= stop["available_host_bytes_at_start"],
         f"{state['host_free_bytes']} bytes of host memory are free, {stop['available_host_bytes_at_start']} are needed")
    need(state["free_disk_bytes"] >= stop["free_disk_bytes_at_start"],
         f"{state['free_disk_bytes']} bytes are free on the drive, {stop['free_disk_bytes_at_start']} are needed")
    need(state["mains_power"], "the machine is not on mains power")
    need(state["builds"] == 0, "a compiler or Docker client is running")
    need(state["runners"] == 0, "another runner is running")
    gpu = next((gpu for gpu in state["gpus"] if gpu["driver"] == execution["adapter"]["driver_info"]
                and execution["adapter"]["name"].endswith(gpu["name"])), None)
    need(gpu, f"the qualified adapter and driver are not here: {execution['adapter']}")
    if gpu:
        need(gpu["total_bytes"] >= resources["gpu_budget_bytes"], "the device budget exceeds the memory of the card")
        planned = resources["gpu_budget_bytes"] - resources["gpu_reserve_bytes"]
        need(gpu["free_bytes"] >= planned, f"{gpu['free_bytes']} bytes of the card are free, the plan can need {planned}")
    return found


def admission(execution):
    """The receipt that this program accepts every analysis of the dataset (#813). Run 1 had none."""
    require("admission" in execution, "the execution names no admission of the dataset, see docs/dataset-admission.md")
    declared = execution["admission"]
    receipt = json.loads(scale.frozen(ROOT, declared["receipt"]["file"], declared["receipt"]["sha256"]))
    dataset_admission.check_identity(receipt, declared["identity"])
    return receipt


@contextmanager
def measurement_lock(path, purpose):
    """The shared directory lock. A foreign lock is an error and is never taken over."""
    try:
        path.mkdir()
    except FileExistsError:
        raise ValueError(f"{path} is held by another campaign; ask its owner") from None
    owner = path / "owner.json"
    try:
        owner.write_text(json.dumps({"purpose": purpose, "pid": os.getpid(), "since": utc()}) + "\n", encoding="utf-8")
        yield
    finally:
        owner.unlink(missing_ok=True)
        path.rmdir()


@contextmanager
def awake():
    """Windows must not sleep during an unattended run."""
    if os.name != "nt":
        yield
        return
    continuous, system = 0x80000000, 0x00000001
    require(ctypes.windll.kernel32.SetThreadExecutionState(continuous | system), "Windows does not stay awake")
    try:
        yield
    finally:
        ctypes.windll.kernel32.SetThreadExecutionState(continuous)


def remaining(marks, brackets, per_batch):
    """Seconds to the end after the last mark, and what the number rests on.

    ``marks`` are the times of the brackets so far. Particles leave during a batch, so its brackets get faster. After
    the first batch the same bracket of the batch before is the measure, until then only the mean.
    """
    done = len(marks)
    batch, position = divmod(done - 1, per_batch)
    if batch == 0:
        return marks[-1] / done * (brackets - done), "mean bracket, too high during the first batch"
    start, end = marks[(batch - 1) * per_batch], marks[batch * per_batch]
    batches_after = brackets // per_batch - batch - 1
    return end - marks[(batch - 1) * per_batch + position] + batches_after * (end - start), "batch before"


class Watch:
    """One runner process with its log, samples and limits."""

    def __init__(self, command, folder, stop, per_batch, say, sampler=None, poll_s=1.0):
        self.command, self.folder, self.stop, self.per_batch, self.say = command, folder, stop, per_batch, say
        self.sampler, self.poll_s = sampler or (lambda pid: powershell(SAMPLER.replace("PID0", str(pid)))), poll_s
        self.marks, self.brackets, self.samples, self.low_memory, self.told = [], None, 0, 0, None

    def elapsed(self):
        return time.monotonic() - self.begin

    def read_log(self, stream):
        with (self.folder / "run.log").open("x", encoding="utf-8", newline="\n") as log:
            for line in stream:
                now = self.elapsed()
                log.write(f"{now:.1f} {line.rstrip()}\n")
                log.flush()
                found = BRACKET.match(line)
                if found:
                    self.marks.append(now)
                    self.brackets = int(found[2])
                    self.report_progress()

    def report_progress(self):
        left, basis = remaining(self.marks, self.brackets, self.per_batch)
        done, now = len(self.marks), self.marks[-1]
        state = {"updated_utc": utc(), "brackets": self.brackets, "brackets_done": done, "elapsed_s": round(now, 1),
                 "remaining_s": round(left), "remaining_from": basis, "process_limit_s": self.stop["process_seconds"],
                 "expected_beyond_the_limit": now + left > self.stop["process_seconds"]}
        pending = self.folder / "progress.json.new"
        pending.write_text(json.dumps(state, indent=1) + "\n", encoding="utf-8")
        try:
            pending.replace(self.folder / "progress.json")
        except PermissionError:
            pass  # Somebody reads the file. The next bracket writes it again.
        if self.told is None or now - self.told >= MESSAGE_INTERVAL_S:
            self.told = now
            self.say(f"bracket {done} of {self.brackets}, {now / 3600:.2f} h, about {left / 3600:.2f} h left ({basis})")

    def read_samples(self, stream):
        with (self.folder / "samples.csv").open("x", encoding="utf-8", newline="\n") as file:
            file.write(",".join(scale.SAMPLES) + "\n")
            for line in stream:
                values = line.strip().split(",")
                try:
                    numbers = [float(value) for value in values]
                except ValueError:
                    continue  # A counter that does not exist yet.
                if len(numbers) == len(scale.SAMPLES) - 2:
                    file.write(f"{self.elapsed():.1f},{len(self.marks)},{','.join(values)}\n")
                    file.flush()
                    self.samples += 1
                    free = numbers[scale.SAMPLES.index("host_free_bytes") - 2]
                    self.low_memory = self.low_memory + 1 if free < self.stop["available_host_bytes_min"] else 0

    def reason_to_stop(self):
        now = self.elapsed()
        if now > self.stop["process_seconds"]:
            return "process limit"
        if now - (self.marks[-1] if self.marks else 0) > self.stop["stalled_bracket_seconds"]:
            return "no new bracket"
        if self.low_memory >= LOW_MEMORY_SAMPLES:
            return "too little free host memory"
        if not self.samples and now > FIRST_SAMPLE_LIMIT_S:
            return "no resource samples"
        return None

    def run(self):
        """Run to the end or to a limit. The runner never outlives this call."""
        self.begin, stopped = time.monotonic(), None
        process = subprocess.Popen(self.command, cwd=ROOT, env=os.environ | RUNNER_ENV, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        readers, sampler = [threading.Thread(target=self.read_log, args=(process.stdout,))], None
        try:
            readers[0].start()
            sampler = subprocess.Popen(self.sampler(process.pid), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            readers.append(threading.Thread(target=self.read_samples, args=(sampler.stdout,)))
            readers[1].start()
            while process.poll() is None and not stopped:
                stopped = self.reason_to_stop()
                if not stopped:
                    time.sleep(self.poll_s)
        except KeyboardInterrupt:
            stopped = "interrupted"
        finally:
            for child in filter(None, (process, sampler)):
                if child.poll() is None:
                    child.kill()
                child.wait()
            for reader in readers:
                reader.join()
            for child in filter(None, (process, sampler)):
                child.stdout.close()
        return {"exit_code": process.returncode, "stopped": stopped, "seconds": round(self.elapsed(), 1),
                "brackets_done": len(self.marks), "samples": self.samples}


def first_sample(command):
    """One line of the monitor for this process. A run would stop without samples, but only after minutes."""
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    limit = threading.Timer(FIRST_SAMPLE_LIMIT_S, process.kill)
    limit.start()
    try:
        for line in process.stdout:
            try:
                numbers = [float(value) for value in line.strip().split(",")]
            except ValueError:
                continue
            if len(numbers) == len(scale.SAMPLES) - 2:
                return dict(zip(scale.SAMPLES[2:], numbers, strict=True))
        raise ValueError("the monitor gives no sample")
    finally:
        limit.cancel()
        process.kill()
        process.wait()
        process.stdout.close()


def judge(end, run_folder):
    """State of an ended process from its exit code and the reports of the runner (docs/dataset-simulations.md)."""
    receipt, failure = run_folder / "receipt.json", run_folder / "failure.json"
    if failure.is_file():
        report = json.loads(failure.read_bytes())
        kept = {name: report.get(name) for name in ("stage", "error", "prepared_brackets")}
        return "STOPPED" if end["stopped"] else "FAILED", {"failure": kept, "failure_sha256": sha256(failure.read_bytes())}
    if end["stopped"]:
        return "STOPPED", {}
    if end["exit_code"] != 0:
        return "FAILED", {"failure": None, "note": "the runner left no failure report: panic, abort or kill, see run.log"}
    if not receipt.is_file():
        return "FAILED", {"failure": None, "note": "exit code 0 without a receipt"}
    return "COMPLETE", {"receipt_sha256": sha256(receipt.read_bytes())}


class EndOfPreflight(Exception):
    """Everything before the simulation has passed."""


def campaign_run(campaign, identity, execution_file, runner, dataset, folder, lock, observe=machine, program=None,
                 sampler=None, poll_s=1.0, verify=era5_dataset.verify_manifest, simulate=True):
    """One guarded campaign. Returns the outcome, which is also the last file of the folder.

    Tests replace the machine, the program, the sampler and the verification of the weather.
    """
    execution, name = campaign["execution"], campaign["execution"]["id"]
    folder.mkdir()
    outcome = {"schema": OUTCOME_SCHEMA, "campaign_sha256": identity, "execution_sha256": sha256(execution_file.read_bytes()),
               "started_utc": utc(), "state": "REFUSED", "step": "lock"}

    def say(text):
        line = f"{utc()} {text}"
        print(line, flush=True)
        with (folder / "campaign.log").open("a", encoding="utf-8", newline="\n") as log:
            log.write(line + "\n")
    try:
        with measurement_lock(lock, f"#614 {name}"), awake():
            outcome["step"] = "start conditions"
            scale.check(campaign)
            require(sha256(runner.read_bytes()) == execution["program"]["executable_sha256"], "another program than qualified")
            receipt = admission(execution)
            outcome["machine"] = state = observe(folder)
            require(not (found := obstacles(execution, state)), "; ".join(found))

            outcome["step"] = "weather"
            say("verify every file of the dataset")
            declaration = era5_dataset.load_json(ROOT / campaign["dataset"]["declaration"])
            manifest = verify(dataset, era5_dataset.Dataset(declaration))
            require(manifest["dataset_sha256"] == campaign["dataset"]["dataset_sha256"], "another dataset than declared")
            outcome["admission"] = dataset_admission.check(receipt, manifest, execution["admission"]["identity"])

            outcome["step"] = "plan"
            program = program or [str(runner)]
            workload = folder / "workload.json"
            scale.write(workload, scale.workload(campaign, name, manifest["dataset_sha256"]))
            planned = subprocess.run([*program, "plan", str(workload), str(dataset), str(folder / "plan")], cwd=ROOT,
                                     env=os.environ | RUNNER_ENV, capture_output=True, text=True, encoding="utf-8",
                                     errors="replace", timeout=PLAN_LIMIT_S)
            (folder / "plan.log").write_text(planned.stdout + planned.stderr, encoding="utf-8", newline="\n")
            report = folder / "plan/plan.json"
            require(planned.returncode == 0 and report.is_file(), f"no plan, exit code {planned.returncode}: see plan.log and plan/")
            plan = json.loads(report.read_bytes())["plan"]
            expected = scale.estimate(campaign, plan["batch_count"])
            outcome["plan"] = {"batches": plan["batch_count"], "cohort_capacity": plan["cohort_capacity"],
                               "device_peak_bytes": plan["gpu"]["batch_peak_bytes"],
                               "host_peak_bytes": plan["host"]["batch_peak_bytes"], "estimated_model_s": expected["model_s"]}
            say(f"plan: {outcome['plan']}")
            require(expected["model_s"][1] <= execution["stop"]["process_seconds"],
                    f"the process limit is below the upper estimate of {expected['model_s'][1]:.0f} s")
            bound = {name: outcome["plan"][name] for name in scale.PLAN}
            require(bound == execution["plan"], f"another plan than bound: {execution['plan']}")
            require(not (found := obstacles(execution, observe(folder))), "; ".join(found))
            if not simulate:
                outcome["step"] = "monitor"
                sampler = sampler or (lambda pid: powershell(SAMPLER.replace("PID0", str(pid))))
                outcome |= {"monitor_sample": first_sample(sampler(os.getpid())), "state": "READY"}
                raise EndOfPreflight

            outcome |= {"step": "simulation", "state": "FAILED"}  # From here on it is no refused start.
            say("start the simulation")
            watch = Watch([*program, "simulate", str(workload), str(dataset), str(folder / "run")], folder, execution["stop"],
                          scale.analyses_per_pass(campaign) - 1, say, sampler, poll_s)
            end = watch.run()
            state, facts = judge(end, folder / "run")
            outcome |= end | facts | {"state": state}
            for file in ("run.log", "samples.csv"):
                if (folder / file).is_file():
                    outcome[f"{Path(file).stem}_sha256"] = sha256((folder / file).read_bytes())
        if outcome["state"] == "COMPLETE":  # The lock is free again. The evaluation uses no device.
            outcome |= {"state": "NOT_ACCEPTED", "step": "evaluation"}
            files = [(folder / "run" / file).read_bytes() for file in ("receipt.json", "ledger.json")]
            receipt = json.loads(files[0])
            scale.evaluate(campaign, manifest["dataset_sha256"], receipt, files[1])
            scale.weather_costs(campaign, receipt)
            outcome["state"] = "ACCEPTED"
    except EndOfPreflight:
        pass
    except Exception as error:  # Whatever went wrong, the folder says so and there is no result.
        outcome["error"] = f"{type(error).__name__}: {error}"
    outcome["ended_utc"] = utc()
    scale.write(folder / "outcome.json", outcome)
    say(f"{outcome['state']} in step {outcome['step']}: {outcome.get('error') or outcome.get('stopped') or outcome.get('failure') or ''}")
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "preflight", "run"):
        command = commands.add_parser(name)
        command.add_argument("execution", type=Path, help="qualified execution file")
        command.add_argument("folder", type=Path, help="new folder for the evidence")
        if name != "check":
            command.add_argument("--runner", type=Path, required=True, help="qualified m1-scale-run")
            command.add_argument("--dataset", type=Path, required=True, help="dataset.json of #611")
    args = parser.parse_args()
    campaign, identity = scale.load_campaign(None, args.execution)
    lock = era5_dataset.data_root() / "Target/gpu-measurement.lock"
    if args.command == "check":
        scale.check(campaign)
        admission(campaign["execution"])
        state = machine(args.folder.resolve().parent)
        found = obstacles(campaign["execution"], state) + ([f"{lock} is held"] if lock.exists() else [])
        print(json.dumps({"machine": state, "obstacles": found}, indent=1))
        return 1 if found else 0
    outcome = campaign_run(campaign, identity, args.execution, args.runner.resolve(), args.dataset.resolve(),
                           args.folder.resolve(), lock, simulate=args.command == "run")
    return 0 if outcome["state"] == ("ACCEPTED" if args.command == "run" else "READY") else 1


if __name__ == "__main__":
    sys.exit(main())
