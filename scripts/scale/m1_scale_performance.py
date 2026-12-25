#!/usr/bin/env python3
"""Time the M1-SCALE performance release of one frozen stage (#466).

No tracer and no debugger. Every measurement is a new process. The engines alternate, and
their order reverses with every repetition. Two output scopes stay apart:

* ``ledger``       no particle output; the candidate reads its small device ledger every step
* ``checkpoints``  particle output at every output time of the workload

``before`` is an earlier candidate revision with a frozen stage of its own (``--before``). It runs
in the same alternation, so the comparison of two revisions does not rest on another day.

``original-1`` and ``original-6`` are separate baselines of the same executable. The original
reads and writes in container memory, the candidate on the data drive.

A failed candidate run ends the campaign: a lost device can affect every later run. The records
so far stay in ``performance.json``, which then says ``"complete": false``.
``--collect`` rebuilds that file from the run records of a campaign that was interrupted.
"""
import argparse
import csv
import ctypes
from ctypes import wintypes
import io
import json
import os
from pathlib import Path
import re
import statistics
import subprocess
import time

from m1_scale import (CANDIDATE_ENV, OBSERVER, ROOT, candidate_command, container, digest, load, moment, original_case,
                      prepared_of, require, write_json)

SENSORS = ("timestamp", "memory.used", "utilization.gpu", "clocks.gr", "clocks.mem", "temperature.gpu", "pstate")
WARMUP_PARTICLES = 1000  # Loads images, drivers and caches. Not part of a result.
CANDIDATE_LIMIT_S = 3600  # A lost device can leave the process waiting forever.
SCOPES = {"ledger": 0, "checkpoints": 1}  # IPOUT of the original
ENGINES = ("candidate", "original-1", "original-6")
GPU_ENGINES = ("candidate", "before")


class MemoryCounters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
            "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]


def peak_memory(process):
    """Peak working set and peak commit of an ended child whose handle is still open."""
    counters = MemoryCounters(cb=ctypes.sizeof(MemoryCounters))
    query = ctypes.windll.kernel32.K32GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    require(query(int(process._handle), ctypes.byref(counters), counters.cb), "no process memory counters")
    return {"peak_working_set_bytes": counters.PeakWorkingSetSize, "peak_commit_bytes": counters.PeakPagefileUsage}


def sensors(text):
    rows = [row for row in csv.reader(io.StringIO(text), skipinitialspace=True) if len(row) == len(SENSORS)]
    values = {name: [float(row[i]) for row in rows if re.fullmatch(r"[\d.]+", row[i])]
              for i, name in enumerate(SENSORS) if name not in ("timestamp", "pstate")}
    return {"samples": len(rows)} | {name: {"median": statistics.median(v), "max": max(v), "min": min(v)}
                                     for name, v in values.items() if v}


def run_candidate(run, folder, scope, particles):
    environment = {k: v for k, v in os.environ.items() if not k.startswith("FLEXPART_GPU_")} | CANDIDATE_ENV
    begin = time.perf_counter()
    # The sensor log is a file: a pipe that nobody reads stops the monitor after about 75 lines.
    with (folder / "run.log").open("xb") as log, (folder / "adapter.csv").open("xb") as samples:
        monitor = subprocess.Popen(["nvidia-smi", f"--query-gpu={','.join(SENSORS)}", "--format=csv,noheader,nounits",
                                    "-l", "1"], stdout=samples)
        process = subprocess.Popen(candidate_command(run, "performance", folder / "result", scope, str(particles)),
                                   stdout=log, stderr=subprocess.STDOUT, env=environment, cwd=ROOT)
        try:
            code = process.wait(timeout=CANDIDATE_LIMIT_S)
        except subprocess.TimeoutExpired:
            process.kill()
            code = process.wait() or 1
        wall = time.perf_counter() - begin
        monitor.terminate()
        monitor.wait()
    record = {"exit_code": code, "wall_s": wall, "adapter": sensors((folder / "adapter.csv").read_text())} | peak_memory(process)
    if code:
        return record | {"timed_out": wall >= CANDIDATE_LIMIT_S, "error": (folder / "run.log").read_text(encoding="utf-8", errors="replace")[-2000:]}
    report = load(folder / "result/report.json")
    ledger = next(iter(report["mass_ledgers"].values()))
    steps, analyses = report["steps"], report["analyses"]
    # Every particle has 1 kg, so the airborne mass is the active particle count.
    # The count after every step, as in the census of the original.
    active = ledger.get("airborne_kg_by_step", [])[:len(steps)]
    if not active:
        # A resident run has no count of the single steps (#549). None returns, so without an exit all lived.
        require(ledger["terminal"]["total"]["horizontal_exit_kg"] == 0, "unknown particle steps of a resident run with exits")
        active = [ledger["terminal"]["total"]["airborne_kg"]] * len(steps)
    transport = sum(row["step_ms"] for row in steps) / 1000
    adoption = sum(row["adoption_ms"] for row in steps) / 1000
    parts = {name: sum(row[name] for row in analyses) / 1000 for name in
             ("read_and_hash_ms", "geometry_ms", "upload_encode_submit_ms", "device_wait_and_status_ms")}
    identity = sum(row["identity_part_ms"] for row in analyses) / 1000  # Part of read_and_hash_ms.
    readback = sum(row["ledger_readback_ms"] for row in steps) / 1000
    # The binary overwrites one checkpoint file. Keep its hash only.
    (folder / "result/particles.bin").unlink(missing_ok=True)
    return record | {
        "model_wall_s": report["integration_wall_ms"] / 1000, "startup_s": sum(report["startup"].values()) / 1000,
        "step_s": transport, "ledger_readback_s": readback, "output_s": sum(row["output_ms"] for row in steps) / 1000,
        "meteorology_s": sum(parts.values()) + adoption,
        "meteorology_parts_s": parts | {"bracket_adoption": adoption}, "snapshot_identity_s": identity,
        "first_step_s": steps[0]["step_ms"] / 1000, "warm_step_median_s": statistics.median(
            (row["step_ms"] + row["ledger_readback_ms"]) / 1000 for row in steps[1:]),
        "particle_steps": sum(active), "transport_s": transport + readback, "ledger": ledger["terminal"]["total"],
        "last_checkpoint": report["last_checkpoint"], "simulated_s": report["simulated_seconds"]} | (
        # Only the outputs of #549 read the particles apart from the step.
        {"particle_readback_s": sum(row["particle_readback_ms"] for row in steps) / 1000} if "particle_readback_ms" in steps[0] else {}) | (
        {"confirmed_wall_s": report["confirmed_wall_ms"] / 1000} if "confirmed_wall_ms" in report else {})


def run_original(run, folder, scope, particles, threads, workload, preparation):
    original_case(folder / "case", workload, preparation, [workload["performance"]], particles, SCOPES[scope])
    begin = time.perf_counter()
    try:
        container(folder, prepared_of(run), OBSERVER,
                  ["bash", "/repo/scripts/scale/m1_scale_original.sh", "performance", str(threads)],
                  folder / "container.log", extra=["--tmpfs", "/work:exec,size=6g"])
    except ValueError as error:
        return {"exit_code": 1, "error": str(error)}
    wall = time.perf_counter() - begin
    timing, text = load(folder / "timing.json"), (folder / "stdout.log").read_text(errors="replace")

    def seconds(label):
        return float(re.search(re.escape(label) + r"\s*([\d.E+-]+)", text).group(1))

    manager, reading = seconds("Timemanager:"), seconds("Read wind fields:")
    writing = seconds("Write particle files:")
    # Census after every step. The first line precedes the release.
    alive = [int(count) for count in re.findall(r"Time:\s+\d+ seconds\. Total spawned:\s+\d+ alive:\s+(\d+)", text)]
    require(alive[0] == 0 and len(alive) > 1, "unexpected original particle census")
    return {"exit_code": 0, "wall_s": wall, "model_wall_s": timing["wall_s"], "particle_steps": sum(alive[1:]), "user_s": timing["user_s"],
            "peak_rss_bytes": timing["peak_rss_kib"] * 1024, "timemanager_s": manager, "meteorology_s": reading,
            "output_s": writing, "first_step_s": seconds("first timestep:"),
            # The original has no transport timer. This is its time loop without field reading and particle files.
            "transport_s": manager - reading - writing, "threads": threads}


def spread(values):
    return {"n": len(values), "median": statistics.median(values), "min": min(values), "max": max(values),
            "stdev": statistics.stdev(values) if len(values) > 1 else None}


def summarize(records, simulated):
    table = {}
    keys = ("wall_s", "model_wall_s", "transport_s", "meteorology_s", "output_s", "first_step_s", "warm_step_median_s",
            "peak_working_set_bytes", "peak_commit_bytes", "peak_rss_bytes")
    for name in sorted({(r["scope"], r["particles"], r["engine"]) for r in records if not r["warmup"]}):
        rows = [r for r in records if (r["scope"], r["particles"], r["engine"]) == name and not r["warmup"]]
        good = [r for r in rows if r["exit_code"] == 0]
        entry = {"runs": len(rows), "failed": len(rows) - len(good)}
        if good:
            entry |= {key: spread([r[key] for r in good]) for key in keys if key in good[0]}
            entry["particle_steps_per_transport_s"] = spread([r["particle_steps"] / r["transport_s"] for r in good])
            entry["particle_steps_per_model_s"] = spread([r["particle_steps"] / r["model_wall_s"] for r in good])
            entry["simulated_s_per_model_s"] = spread([simulated / r["model_wall_s"] for r in good])
        table["/".join(map(str, name))] = entry
    return table


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run", type=Path, help="frozen stage of m1_scale.py")
    parser.add_argument("output", type=Path, help="new directory")
    parser.add_argument("--particles", type=int, nargs="+", required=True)
    parser.add_argument("--scopes", nargs="+", choices=SCOPES, default=list(SCOPES))
    parser.add_argument("--engines", nargs="+", choices=(*ENGINES, "before"), default=list(ENGINES))
    parser.add_argument("--before", type=Path, help="frozen stage of the earlier revision, for the engine 'before'")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--no-warmup", action="store_true")
    parser.add_argument("--collect", action="store_true", help="run nothing, summarize an existing output directory")
    args = parser.parse_args()
    workload, preparation = load(args.run / "workload.json"), load(prepared_of(args.run) / "preparation.json")
    stage = load(args.run / "stage.json")
    require(("before" in args.engines) == (args.before is not None), "the engine 'before' and --before belong together")
    runs = {"candidate": args.run} | ({"before": args.before} if args.before else {})
    stages = {name: load(run / "stage.json") for name, run in runs.items()}
    for name, run in runs.items():
        require(digest(run / "m1-scale-run.exe") == stages[name]["candidate_executable_sha256"], f"{name} changed")
        require(all(stages[name][key] == stage[key] for key in ("workload_sha256", "preparation_sha256")), "stages of different workloads")
    if not args.collect:
        args.output.mkdir(parents=True)
    plan = [] if args.no_warmup else [(True, 0, args.scopes[0], WARMUP_PARTICLES, engine) for engine in args.engines]
    for particles in args.particles:
        for scope in args.scopes:
            for repetition in range(args.repetitions):
                order = args.engines if repetition % 2 == 0 else args.engines[::-1]
                plan += [(False, repetition, scope, particles, engine) for engine in order]
    records = []
    for index, (warmup, repetition, scope, particles, engine) in enumerate(plan):
        folder = args.output / f"{index:02}-{engine}-{scope}-{particles}"
        if args.collect:
            if (folder / "record.json").exists():
                records.append(load(folder / "record.json"))
            elif folder.exists():
                records.append({"index": index, "warmup": warmup, "repetition": repetition, "scope": scope,
                                "particles": particles, "engine": engine, "exit_code": None, "error": "interrupted"})
            continue
        folder.mkdir()
        if engine in GPU_ENGINES:
            row = run_candidate(runs[engine], folder, scope, particles)
        else:
            row = run_original(args.run, folder, scope, particles, int(engine.split("-")[1]), workload, preparation)
        row = {"index": index, "warmup": warmup, "repetition": repetition, "scope": scope, "particles": particles,
               "engine": engine} | row
        write_json(folder / "record.json", row)
        records.append(row)
        print(json.dumps({key: row.get(key) for key in
                          ("index", "engine", "scope", "particles", "exit_code", "wall_s", "model_wall_s", "transport_s")}), flush=True)
        if engine in GPU_ENGINES and row["exit_code"]:
            break
    simulated = (moment(workload["end"]) - moment(workload["start"])).total_seconds()
    write_json(args.output / "performance.json", {
        "schema": "flexpart-gpu.m1-scale-performance.v1", "workload": workload["id"], "stage_sha256": digest(args.run / "stage.json"),
        "candidate_revision": stage["candidate_revision"], "candidate_executable_sha256": stage["candidate_executable_sha256"],
        **({"before_revision": stages["before"]["candidate_revision"],
            "before_executable_sha256": stages["before"]["candidate_executable_sha256"]} if args.before else {}),
        "planned_runs": len(plan), "complete": len(records) == len(plan) and not any(r["exit_code"] != 0 for r in records),
        "summary": summarize(records, simulated), "records": records})


if __name__ == "__main__":
    main()
