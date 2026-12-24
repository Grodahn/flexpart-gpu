#!/usr/bin/env python3
"""Find the largest particle count that one frozen M1-SCALE stage can run on this machine (#466).

Each count is a new process over the first hour of the workload. The script samples dedicated
and shared GPU memory of that process. A guard stops the process before the host runs short of
memory, because the driver moves GPU memory that does not fit into host memory. A guard stop is
a missing result and never a success. These runs give no campaign timing.
"""
import argparse
import ctypes
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import threading
import time

from m1_scale import CANDIDATE_ENV, ROOT, digest, load, moment, prepared_of, require, write_json

MIB = 2 ** 20
SAMPLER = """while($true){{
$c=(Get-Counter '\\GPU Process Memory(pid_{pid}_*)\\Dedicated Usage','\\GPU Process Memory(pid_{pid}_*)\\Shared Usage' -ea 0).CounterSamples
$d=($c|?{{$_.Path -like '*dedicated*'}}|measure CookedValue -Sum).Sum/1MB
$s=($c|?{{$_.Path -like '*shared*'}}|measure CookedValue -Sum).Sum/1MB
$w=(Get-Process -Id {pid} -ea 0).WorkingSet64/1MB
[Console]::WriteLine((@($d,$s,$w)|%{{([double]$_).ToString('F0',[cultureinfo]::InvariantCulture)}}) -join ' ')
}}"""


class MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
        (name, ctypes.c_ulonglong) for name in ("total", "free", "page_total", "page_free", "virtual_total",
                                                "virtual_free", "extended")]


def free_host_mib():
    status = MemoryStatus(length=ctypes.sizeof(MemoryStatus))
    require(ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)), "no host memory status")
    return status.free / MIB


def scratch_bytes_per_particle(levels):
    """Lower bound from ``src/gpu/meteorology/resident.rs`` (ResidentSpatial): U, V, W x two stages x two analyses.

    Each level keeps a 32 byte horizontal query and a 4 byte sample, and a 4 byte height and value of the column.
    """
    return 3 * 2 * 2 * levels * (32 + 4 + 4 + 4)


def probe(run, workload_file, folder, particles, guard_mib, limit_s):
    environment = {k: v for k, v in os.environ.items() if not k.startswith("FLEXPART_GPU_")} | CANDIDATE_ENV
    result, before = folder / f"particles-{particles}", free_host_mib()
    command = [str((run / "m1-scale-run.exe").resolve()), "performance", str(workload_file.resolve()),
               str(prepared_of(run)), str(result.resolve()), "ledger", str(particles)]
    stop, rows, lowest = [], [], [before]
    begin = time.perf_counter()
    with (folder / f"particles-{particles}.log").open("xb") as log:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=environment, cwd=ROOT)

        def guard():
            while process.poll() is None:
                lowest[0] = min(lowest[0], free_host_mib())
                if lowest[0] < guard_mib:
                    stop.append(f"guard: less than {guard_mib} MiB of host memory free")
                    process.kill()
                time.sleep(0.02)

        def sample():
            for line in sampler.stdout:
                values = line.split()
                if len(values) == 3:
                    rows.append([float(value) for value in values])

        sampler = subprocess.Popen(["powershell", "-NoProfile", "-Command", SAMPLER.format(pid=process.pid)],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        for target in (guard, sample):
            threading.Thread(target=target, daemon=True).start()
        try:
            code = process.wait(limit_s)
        except subprocess.TimeoutExpired:
            stop.append(f"time limit of {limit_s} s")
            process.kill()
            code = process.wait()
        sampler.kill()
    row = {"particles": particles, "completed": code == 0 and not stop, "exit_code": code, "stopped_by": stop[0] if stop else None,
           "seconds": time.perf_counter() - begin, "free_host_before_mib": before, "free_host_min_mib": lowest[0],
           "sampled_peak_mib": {name: max(r[i] for r in rows) for i, name in
                                enumerate(("gpu_dedicated", "gpu_shared", "working_set"))} if rows else None}
    if row["completed"]:
        steps = load(result / "report.json")["steps"]
        row["step_and_ledger_ms"] = [s["step_ms"] + s["ledger_readback_ms"] for s in steps]
    else:
        row["log_tail"] = (folder / f"particles-{particles}.log").read_text(encoding="utf-8", errors="replace")[-600:]
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path, help="frozen stage of m1_scale.py")
    parser.add_argument("output", type=Path, help="new directory")
    parser.add_argument("--particles", type=int, nargs="+", required=True)
    parser.add_argument("--guard-mib", type=int, default=5120)
    parser.add_argument("--limit-s", type=float, default=100)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    workload, preparation = load(args.run / "workload.json"), load(prepared_of(args.run) / "preparation.json")
    workload["end"] = (moment(workload["start"]) + timedelta(hours=1)).strftime("%Y%m%d%H%M%S")
    write_json(args.output / "workload-first-hour.json", workload)
    levels = preparation["model_levels"] + 1
    rows = []
    for particles in args.particles:
        row = probe(args.run, args.output / "workload-first-hour.json", args.output, particles, args.guard_mib, args.limit_s)
        row["scratch_lower_bound_mib"] = scratch_bytes_per_particle(levels) * particles / MIB
        rows.append(row)
        print(json.dumps(row), flush=True)
        time.sleep(3)  # The driver returns shared memory after the process has ended.
    write_json(args.output / "capacity.json", {
        "schema": "flexpart-gpu.m1-scale-capacity.v1", "workload": workload["id"], "stage_sha256": digest(args.run / "stage.json"),
        "candidate_executable_sha256": load(args.run / "stage.json")["candidate_executable_sha256"], "levels": levels,
        "scratch_lower_bound_bytes_per_particle": scratch_bytes_per_particle(levels), "runs": rows})


if __name__ == "__main__":
    main()
