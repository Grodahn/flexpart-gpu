#!/usr/bin/env python3
"""Sample the memory of one GPU program run for the joint transport benchmark (#199, #466).

The timing runners do not observe GPU memory per process. This probe repeats one command outside
of the timing campaign and uses the sampler of ``m1_scale_capacity.py``. Its run times are no
benchmark results, because the sampler itself needs processor time.

GPU values are sampled peaks and can miss a short maximum. The working set and commit peaks come
from the operating system and are exact.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/scale"))
from m1_scale import CANDIDATE_ENV, require, write_json  # noqa: E402
from m1_scale_capacity import SAMPLER, free_host_mib  # noqa: E402
from m1_scale_performance import peak_memory  # noqa: E402

COLUMNS = ("gpu_dedicated", "gpu_shared", "working_set")
MINIMUM_FREE_MIB = 5120


def parse_sample(line):
    """One sampler line in MiB, or None while a counter does not exist yet."""
    values = line.split()
    return [float(value) for value in values] if len(values) == len(COLUMNS) else None


def observe(command, log, limit_s):
    """Run ``command`` and return its memory record. A failed or stopped run stays marked."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("FLEXPART_GPU_")} | CANDIDATE_ENV
    rows, lowest, stopped = [], [free_host_mib()], []
    with Path(log).open("xb") as stream:
        process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, env=environment, cwd=ROOT)
        sampler = subprocess.Popen(["powershell", "-NoProfile", "-Command", SAMPLER.format(pid=process.pid)],
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)

        def sample():
            for line in sampler.stdout:
                row = parse_sample(line)
                if row:
                    rows.append(row)

        def guard():
            while True:
                try:
                    process.wait(0.05)
                    return
                except subprocess.TimeoutExpired:
                    lowest[0] = min(lowest[0], free_host_mib())
                if lowest[0] < MINIMUM_FREE_MIB:
                    stopped.append(f"less than {MINIMUM_FREE_MIB} MiB of host memory free")
                    process.kill()
                    return

        for target in (sample, guard):
            threading.Thread(target=target, daemon=True).start()
        try:
            code = process.wait(limit_s)
        except subprocess.TimeoutExpired:
            stopped.append(f"time limit of {limit_s} s")
            process.kill()
            code = process.wait()
        sampler.kill()
    return {"command": [Path(command[0]).name, *command[1:]], "exit_code": code, "stopped_by": stopped,
            "completed": code == 0 and not stopped, "samples": len(rows), "free_host_min_mib": lowest[0],
            "sampled_peak_mib": {name: max(row[i] for row in rows) for i, name in enumerate(COLUMNS)} if rows else None,
            } | peak_memory(process)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("report", type=Path, help="new JSON file; the program log is written next to it")
    parser.add_argument("--limit-s", type=float, default=600)
    parser.add_argument("command", nargs=argparse.REMAINDER, help="program and arguments, after --")
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    require(command, "no command")
    record = observe(command, args.report.with_suffix(".log"), args.limit_s)
    write_json(args.report, record)
    print(json.dumps(record, indent=1))
    require(record["completed"], "the observed run did not complete")


if __name__ == "__main__":
    main()
