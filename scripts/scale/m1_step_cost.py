#!/usr/bin/env python3
"""Attribute the particle-independent cost of one resident transport step (#472).

``run`` starts the pinned M1-SCALE runner over the first bracket of the frozen stage B workload.
Every measurement is a new process. Three arms separate the cost of the measurement itself:

* ``plain``  the unmodified executable
* ``host``   the same source with the ``wgpu`` boundary probe, host timers only
* ``gpu``    the same executable, plus a timestamp query at both ends of every compute pass

``report`` reads the event files. Host events never contain each other, so their sum plus the
named remainder is the step. GPU intervals are the differences of consecutive timestamps of one
command buffer, so they do not overlap either. Host and GPU tables overlap in time: the host
waits while the GPU works. They must not be added.
"""
import argparse
from collections import Counter, defaultdict
import ctypes
from datetime import timedelta
import json
import os
from pathlib import Path
import statistics
import subprocess
import time

from m1_scale import CANDIDATE_ENV, ROOT, digest, load, moment, prepared_of, require, write_json
from m1_scale_performance import SENSORS, sensors

ARMS = ("plain", "host", "gpu")
BRACKET_HOURS = 3
STEP_ENCODER, READBACK_ENCODER = "forward_timeloop_step_encoder", "gpu_readback_encoder"
LIMIT_S = 180
LONG_GAP_MS = 1  # Host code between two wgpu calls; the usual gap is below 1 microsecond.
HOST_GROUPS = {
    "pipeline_construction": ("shader_module", "bind_group_layout", "pipeline_layout", "compute_pipeline", "drop_pipeline"),
    "buffer_allocation": ("buffer", "buffer_unmap", "write_buffer", "drop_buffer"),
    "bind_groups": ("bind_group", "drop_bind_group"),
    "command_encoding": ("command_encoder", "pass_begin", "pass_command", "pass_end", "copy", "clear", "finish"),
    "submit": ("submit",),
    "device_wait": ("poll",),
}
GROUP_OF = {kind: group for group, kinds in HOST_GROUPS.items() for kind in kinds}
# Pipeline labels of the passes. An unknown label is an error, so no pass can disappear.
# Scan in every step until #476, then once per bracket in its first step.
SCANS = ("shared-height query preparation status", "shared-height wind qualification")
GPU_GROUPS = {
    **dict.fromkeys(SCANS, "preparation_scan"),
    "resident reset": "sampling_other_passes", "particle query producer": "sampling_other_passes",
    "resident #87 adapter": "sampling_other_passes", "resident result status": "sampling_other_passes",
    "temporal_interpolation_pipeline": "sampling_other_passes",
    "horizontal_interpolation_pipeline": "sampling_horizontal_passes",
    "vertical_sample_pipeline": "sampling_vertical_passes",
    "shared-height wind sample": "sampling_wind_passes",  # Replaces the per-level passes since #471.
    "Petterssen predictor query": "transport_passes",
    # The corrector changes the particles in place since #511.
    "Petterssen private corrector": "transport_passes", "Petterssen corrector": "transport_passes",
    "Petterssen downstream eligibility": "transport_passes",
    "release initialization": "release_and_ledger_passes",
    # The summation passes of the audit have existed since #505.
    "forward mass partial sums": "release_and_ledger_passes", "forward mass combined sums": "release_and_ledger_passes",
    "forward mass audit": "release_and_ledger_passes",
    # Until #511 each step published a copy. Since then a release step places its batch.
    "forward particle publication": "release_and_ledger_passes", "forward release placement": "release_and_ledger_passes",
}


def cpu_times():
    """Idle and total processor time of the machine [100 ns]."""
    idle, kernel, user = (ctypes.c_ulonglong() for _ in range(3))
    require(ctypes.windll.kernel32.GetSystemTimes(*map(ctypes.byref, (idle, kernel, user))), "no system times")
    return idle.value, kernel.value + user.value  # kernel time contains idle time


def measure(executable, workload_file, prepared, folder, arm, particles, scope="ledger", limit_s=LIMIT_S):
    environment = {k: v for k, v in os.environ.items() if not k.startswith(("FLEXPART_GPU_", "STEP_PROBE_"))} | CANDIDATE_ENV
    if arm != "plain":
        environment |= {"STEP_PROBE_OUTPUT": str((folder / "events.tsv").resolve()), "STEP_PROBE_GPU": str(int(arm == "gpu"))}
    command = [str(executable.resolve()), "performance", str(workload_file.resolve()), str(prepared),
               str((folder / "result").resolve()), scope, str(particles)]
    idle, total = cpu_times()
    with (folder / "run.log").open("xb") as log, (folder / "adapter.csv").open("xb") as samples:
        monitor = subprocess.Popen(["nvidia-smi", f"--query-gpu={','.join(SENSORS)}", "--format=csv,noheader,nounits", "-l", "1"],
                                   stdout=samples)
        try:
            code = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, env=environment, cwd=ROOT,
                                  timeout=limit_s, check=False).returncode
        finally:
            monitor.terminate()
            monitor.wait()
    require(code == 0, f"{folder} failed with exit code {code}")
    idle_after, total_after = cpu_times()
    return {"machine_cpu_busy": 1 - (idle_after - idle) / (total_after - total),
            "adapter": sensors((folder / "adapter.csv").read_text())}


def run(args):
    args.output.mkdir(parents=True)
    workload, prepared = load(args.stage / "workload.json"), prepared_of(args.stage)
    workload["end"] = (moment(workload["start"]) + timedelta(hours=BRACKET_HOURS)).strftime("%Y%m%d%H%M%S")
    write_json(args.output / "workload.json", workload)
    executables = {"plain": args.plain, "host": args.probe, "gpu": args.probe}
    records = []
    for repetition in range(args.repetitions):
        plan = [(particles, arm) for particles in args.particles for arm in ARMS]
        for particles, arm in plan if repetition % 2 == 0 else plan[::-1]:
            folder = args.output / f"{repetition}-{arm}-{particles}"
            folder.mkdir()
            row = {"repetition": repetition, "arm": arm, "particles": particles, "folder": folder.name}
            records.append(row | measure(executables[arm], args.output / "workload.json", prepared, folder, arm, particles))
            print(json.dumps(records[-1]), flush=True)
            time.sleep(1)
    # The probe must not change a result: the final particles of both executables are compared.
    identity = {}
    for arm in ("plain", "gpu"):
        folder = args.output / f"identity-{arm}"
        folder.mkdir()
        measure(executables[arm], args.output / "workload.json", prepared, folder, arm, max(args.particles), "checkpoints")
        identity[arm] = load(folder / "result/report.json")["last_checkpoint"]
        (folder / "result/particles.bin").unlink()
    write_json(args.output / "campaign.json", {
        "revision": args.revision, "stage_sha256": digest(args.stage / "stage.json"),
        "executable_sha256": {"plain": digest(args.plain), "probe": digest(args.probe)},
        "final_particles": identity, "records": records})


def read_events(path):
    events = []
    with path.open(encoding="utf-8") as lines:
        for line in lines:
            kind, start, duration, value, label = line.rstrip("\n").split("\t")
            events.append((kind, int(start), int(duration), float(value), label))
    return events


def split_steps(events):
    """One list per submitted step encoder, from the end of one ledger readback to the end of the next."""
    steps, window, previous, readback = [], [], None, False
    for event in events:
        window.append(event)
        if event[0] == "finish":
            readback = event[4] == READBACK_ENCODER
        if event[0] == "timestamps" and steps and steps[-1]["ticks"] is None:
            steps[-1]["ticks"] = (event[3], [int(tick) for tick in event[4].split()])
        if event[0] == "poll" and event[3] == 1 and readback:
            end = event[1] + event[2]
            if any(e[0] == "finish" and e[4] == STEP_ENCODER for e in window):
                steps.append({"start": previous, "end": end, "events": window, "ticks": None})
            window, previous, readback = [], end, False
    return steps


def host_costs(step):
    """Milliseconds and counts of one step.

    The remainder is host code outside of ``wgpu``. Its gaps above ``LONG_GAP_MS`` are listed apart.
    """
    cost, count, detail = defaultdict(float), Counter(), defaultdict(float)
    probe, previous = 0.0, step["start"]
    for kind, start, duration, value, label in step["events"]:
        if kind == "timestamps":  # Written during a probe event, not an event of its own.
            continue
        ms, gap, previous = duration / 1e6, (start - previous) / 1e6, start + duration
        if gap > LONG_GAP_MS:
            cost["long_host_gaps"] += gap
            count["long_host_gaps"] += 1
        if kind == "probe":
            probe += ms
            continue
        require(start >= step["start"], "event outside of its step")
        cost[GROUP_OF[kind]] += ms
        count[kind] += 1
        detail[kind] += ms
        if kind == "pass_end":
            detail[f"pass_end: {label}"] += ms
            count[f"pass_end: {label}"] += 1
        if kind == "copy":
            count[f"copy bytes {int(value)}"] += 1
        if kind == "compute_pipeline":
            detail[f"compute_pipeline: {label}"] += ms
        if kind == "buffer":
            count["buffer_bytes"] += int(value)
    total = (step["end"] - step["start"]) / 1e6 - probe
    cost["other_host_code"] = total - sum(cost.values())
    require(cost["other_host_code"] >= 0, "host events overlap")
    return {"step": total, **cost}, count, detail


def gpu_costs(step, plane_bytes):
    """Milliseconds between consecutive timestamps of one command buffer, by the work in between."""
    period, ticks = step["ticks"]
    require(all(a <= b for a, b in zip(ticks, ticks[1:])), "timestamps go backwards")
    begin = next(i for i, e in enumerate(step["events"]) if e[0] == "command_encoder" and e[4] == STEP_ENCODER)
    cost, count, copies, index = defaultdict(float), Counter(), [], 0

    def close(group):
        nonlocal index
        cost[group] += (ticks[index + 1] - ticks[index]) * period / 1e6
        count[group] += 1
        index += 1

    def close_gap():
        # Plane copies stand alone between the scans and the adapter of one analysis.
        planes = [size for size in copies if size == plane_bytes]
        require(not planes or len(planes) == len(copies), "mixed copies between two passes")
        close("plane_copies" if planes else "other_copies_and_barriers")
        copies.clear()

    for kind, _, _, value, label in step["events"][begin:]:
        if kind == "copy":
            copies.append(int(value))
        elif kind == "pass_end":
            close_gap()
            close(GPU_GROUPS[label])
        elif kind == "finish":
            close_gap()
            break
    require(index == len(ticks) - 1, "passes and timestamps do not match")
    cost["command_buffer"] = (ticks[-1] - ticks[0]) * period / 1e6
    return cost, count


def attribution(host, detail, gpu):
    """The three shares that #472 asks for, for one step with timestamps.

    The scan counts its device time and the encoding of its passes. The host encodes before the
    device starts, so the two do not overlap. The rest is the step without the first two shares.
    """
    # A step may run no scan and build no pipeline (#471, #476); its share is then zero.
    scan = gpu.get("preparation_scan", 0.0) + sum(detail.get(f"pass_end: {label}", 0.0) for label in SCANS)
    pipelines = host.get("pipeline_construction", 0.0)
    return {"step": host["step"], "preparation_scan": scan, "pipeline_construction": pipelines,
            "rest": host["step"] - scan - pipelines,
            "wait_beyond_command_buffer": host["device_wait"] - gpu["command_buffer"]}


def spread(values):
    return {"median": statistics.median(values), "min": min(values), "max": max(values)}


def medians(rows):
    """Median over the warm steps of one process, for every key of any step."""
    return {key: statistics.median(row.get(key, 0) for row in rows) for key in sorted({k for row in rows for k in row})}


def across(processes):
    return {key: spread([p.get(key, 0) for p in processes]) for key in sorted({k for p in processes for k in p})}


def report(args):
    campaign = load(args.campaign / "campaign.json")
    grid = load(args.campaign / "workload.json")["grid"]
    plane_bytes = grid["nx"] * grid["ny"] * 4
    identity = campaign["final_particles"]
    require(identity["plain"] == identity["gpu"], "the probe changed the particles")
    result, adoption, startup, analyses = {}, [], [], []
    for particles in sorted({r["particles"] for r in campaign["records"]}):
        entry = {}
        for arm in ARMS:
            wall, first, host, counts, details, gpu, gpu_counts, terminal, shares, scans = ([] for _ in range(10))
            for record in campaign["records"]:
                if (record["arm"], record["particles"]) != (arm, particles):
                    continue
                folder = args.campaign / record["folder"]
                runner = load(folder / "result/report.json")
                rows = runner["steps"]
                startup.append(runner["startup"])
                analyses += [{k: v for k, v in a.items() if k != "analysis"} for a in runner["analyses"]]
                adoption.append(rows[0]["adoption_ms"])
                first.append(rows[0]["step_ms"] + rows[0]["ledger_readback_ms"])
                wall.append(statistics.median(r["step_ms"] + r["ledger_readback_ms"] for r in rows[1:]))
                if arm == "plain":
                    continue
                steps = split_steps(read_events(folder / "events.tsv"))
                require(len(steps) == len(rows) + 1, "one encoder per step and one terminal encoder")
                warm = steps[1:-1]  # Not the first step after the start and not the terminal ledger step.
                costs = [host_costs(step) for step in warm]
                host.append(medians([c[0] for c in costs]))
                counts.append(medians([c[1] for c in costs]))
                details.append(medians([c[2] for c in costs]))
                terminal.append(host_costs(steps[-1])[0])
                if arm == "gpu":
                    device = [gpu_costs(step, plane_bytes) for step in warm]
                    gpu.append(medians([d[0] for d in device]))
                    gpu_counts.append(medians([d[1] for d in device]))
                    opening = gpu_costs(steps[0], plane_bytes)  # The first step of the only bracket.
                    scans.append({"dispatches_first_step": opening[1]["preparation_scan"], "gpu_ms_first_step": opening[0]["preparation_scan"],
                                  "dispatches_bracket": opening[1]["preparation_scan"] + sum(d[1]["preparation_scan"] for d in device)})
                    shares.append(medians([attribution(c[0], c[2], d[0]) for c, d in zip(costs, device)]))
            entry[arm] = {"processes": len(wall), "warm_step_ms": spread(wall), "first_step_ms": spread(first)}
            if arm != "plain":
                entry[arm] |= {"host_ms": across(host), "host_counts": counts[0], "host_detail_ms": across(details),
                               "terminal_step_host_ms": across(terminal)}
                require(all(c == counts[0] for c in counts), "counts differ between processes")
            if arm == "gpu":
                entry[arm] |= {"gpu_ms": across(gpu), "gpu_interval_counts": gpu_counts[0],
                               "attribution_ms": across(shares), "bracket_scans": across(scans)}
        result[particles] = entry
    write_json(args.output, {
        "schema": "flexpart-gpu.m1-step-cost.v1", "issue": 472, "revision": campaign["revision"],
        "stage_sha256": campaign["stage_sha256"], "executable_sha256": campaign["executable_sha256"],
        "statistic": "median over the warm steps of one process, then median, minimum and maximum over the processes",
        "final_particles": identity, "bracket_adoption_ms": spread(adoption),
        "startup_ms": across(startup), "analysis_ms": across(analyses),
        "machine_cpu_busy": spread([r["machine_cpu_busy"] for r in campaign["records"]]),
        "gpu_clock_mhz_median": spread([r["adapter"]["clocks.gr"]["median"] for r in campaign["records"]]),
        "particles": result})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("run")
    command.add_argument("stage", type=Path, help="frozen stage of m1_scale.py")
    command.add_argument("plain", type=Path, help="executable of the pinned revision")
    command.add_argument("probe", type=Path, help="the same source with the wgpu probe")
    command.add_argument("output", type=Path, help="new directory")
    command.add_argument("--revision", required=True)
    command.add_argument("--particles", type=int, nargs="+", default=[1, 1000])
    command.add_argument("--repetitions", type=int, default=3)
    command.set_defaults(call=run)
    command = commands.add_parser("report")
    command.add_argument("campaign", type=Path)
    command.add_argument("output", type=Path, help="new JSON file")
    command.set_defaults(call=report)
    args = parser.parse_args()
    args.call(args)


if __name__ == "__main__":
    main()
