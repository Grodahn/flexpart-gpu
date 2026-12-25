#!/usr/bin/env python3
"""Integrated transport benchmark V3: one point release and one spread population (#574).

Both workloads use the prepared analyses of #466 stage B, 24 h, 96 steps and the same number of
particles, with the ledger of every step and without a particle readback in the timed processes:

* ``point``   the release of V2 and #549, output ``ledger``
* ``spread``  the release box of #538 with its fixed seed 3, output ``spread-ledger``

``run`` starts, in this order and never two at a time:

1. an excluded warm-up and three timed processes of each workload in alternating order
2. one process of each workload with the ``wgpu`` probe of #472 (passes, readbacks, waits)
3. one process of each workload with the memory sampler of ``process_memory.py``
4. one correctness process of each workload that reads the particles. It is never a time

``report`` requires equal ledgers in all processes and equal particles with the earlier receipts,
and writes the receipt. A missing or different value is an error and no result.
"""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import statistics
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/benchmarks"), str(ROOT / "scripts/scale")]
from m1_scale import candidate_command, digest, load, prepared_of, require, write_json  # noqa: E402
from m1_scale_exits import PARTICLE_KG, execute  # noqa: E402
from m1_scale_performance import run_candidate, spread  # noqa: E402
from m1_scale_readback import on_mains, transfers  # noqa: E402
from m1_step_cost import measure, read_events, split_steps  # noqa: E402
from pass_times import pass_times  # noqa: E402
from process_memory import observe  # noqa: E402

SCOPE = {"point": "ledger", "spread": "spread-ledger"}
MASS_KG = {"point": 1.0, "spread": PARTICLE_KG}  # a particle holds binary32
REPETITIONS, LIMIT_S = 3, 600
WIND_SAMPLING = "shared-height wind sample"
TIMES = ("wall_s", "model_wall_s", "startup_s", "meteorology_s", "transport_s", "step_s", "ledger_readback_s",
         "warm_step_median_s", "peak_working_set_bytes", "peak_commit_bytes")
RECEIPTS = ROOT / "fixtures/benchmarks"


def counts(ledger, mass_kg):
    """Living particles at the end of every step. The last boundary of the record moves nothing."""
    values = [kg / mass_kg for kg in ledger["airborne_kg_by_step"][:-1]]
    live = [round(value) for value in values]
    require(all(n * mass_kg == kg for n, kg in zip(live, ledger["airborne_kg_by_step"])), "the ledger holds no whole particles")
    require(all(a >= b for a, b in zip(live, live[1:])), "a particle returned")
    return live


def active_steps(live, released):
    """Particle-steps that transported a living particle: the population at the start of each step."""
    return sum([released, *live[:-1]])


def foreign():
    """Other programs that would compete for the processor or the adapter."""
    listed = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, errors="replace", check=True).stdout.lower()
    return sorted({name for name in ("rustc.exe", "cargo.exe", "m1-scale-run.exe", "bench-canonical.exe", "plain.exe", "probe.exe") if f'"{name}"' in listed})


def run(args):
    require(on_mains(), "no timing on battery")
    args.output.mkdir(parents=True)
    stages, timed = {"point": args.point, "spread": args.spread}, []
    order = [(0, name, 1000) for name in SCOPE]
    for repetition in range(1, REPETITIONS + 1):
        order += [(repetition, name, args.particles) for name in (tuple(SCOPE) if repetition % 2 else tuple(SCOPE)[::-1])]
    for index, (repetition, name, particles) in enumerate(order):
        folder = args.output / f"{index:02}-{name}-{particles}"
        folder.mkdir()
        others = foreign()
        row = {"repetition": repetition, "warmup": repetition == 0, "workload": name, "folder": folder.name,
               "foreign_programs": others} | run_candidate(stages[name], folder, SCOPE[name], particles)
        row.pop("particle_steps", None)  # It assumes 1 kg for each particle.
        timed.append(row)
        write_json(folder / "record.json", row)
        print(json.dumps({key: row.get(key) for key in ("workload", "exit_code", "wall_s", "model_wall_s", "meteorology_s", "transport_s", "foreign_programs")}), flush=True)
        require(row["exit_code"] == 0 and not others and on_mains(), f"{folder} is no valid timing")
    memory, correctness = {}, {}
    for name, stage in stages.items():
        folder = args.output / f"probe-{name}"
        folder.mkdir()
        measure(args.probe, stage / "workload.json", prepared_of(stage), folder, "gpu", args.particles, SCOPE[name], LIMIT_S)
        print("probe", name, flush=True)
    for name, stage in stages.items():
        memory[name] = observe(candidate_command(stage, "performance", args.output / f"memory-{name}", SCOPE[name], str(args.particles)),
                               args.output / f"memory-{name}.log", LIMIT_S)
        require(memory[name]["completed"], f"memory run of {name} failed")
        print("memory", name, memory[name]["sampled_peak_mib"], flush=True)
    folder = args.output / "correctness-point"
    folder.mkdir()
    row = run_candidate(args.point, folder, "checkpoints-when-due", args.particles)
    require(row["exit_code"] == 0, "correctness run of point failed")
    summary, observed = execute(args.spread / "m1-scale-run.exe", args.spread / "workload.json", prepared_of(args.spread),
                                args.output / "correctness-spread", args.particles)
    require(summary["accepted"], "correctness run of spread failed")
    correctness = {"point": {"wall_s": row["wall_s"], "last_checkpoint": row["last_checkpoint"]},
                   "spread": summary | {"states": observed["state_sha256_by_step"]}}
    write_json(args.output / "campaign.json", {
        "particles": args.particles, "timed": timed, "memory": memory, "correctness": correctness,
        "stages": {name: load(stage / "stage.json") | {"stage_sha256": digest(stage / "stage.json")} for name, stage in stages.items()},
        "probe_sha256": digest(args.probe)})


def passes(events):
    """Milliseconds of every pass, summed over the run, and the device time of each step."""
    rows = [pass_times(step) for step in split_steps(events)]
    total = defaultdict(float)
    for row in rows:
        for name, value in row.items():
            total[name] += value
    return {"total_ms": {name: value for name, value in total.items() if value >= 0.05},
            "device_ms_by_step": [sum(row.values()) for row in rows],
            "wind_sampling_ms_by_step": [row.get(WIND_SAMPLING, 0.0) for row in rows]}


def report(args):
    campaign = load(args.campaign / "campaign.json")
    particles, result = campaign["particles"], {}
    for name in SCOPE:
        rows = [row for row in campaign["timed"] if row["workload"] == name and not row["warmup"]]
        require(len(rows) == REPETITIONS, f"{name}: incomplete timing")
        documents = [load(args.campaign / folder / "report.json") for folder in
                     (*(f"{row['folder']}/result" for row in rows), f"probe-{name}/result", f"memory-{name}", f"correctness-{name}/result")]
        ledgers = [next(iter(document["mass_ledgers"].values())) for document in documents]
        # The timed, probed, sampled and read-back processes have the same ledger at every boundary.
        require(all(ledger == ledgers[0] and ledger["state"] == "PASS" for ledger in ledgers), f"{name}: different ledgers")
        live = counts(ledgers[0], MASS_KG[name])
        dispatched, active = particles * len(live), active_steps(live, particles)
        steps = [[step["step_ms"] + step["ledger_readback_ms"] for step in document["steps"]] for document in documents[:REPETITIONS]]
        parts = {key: spread([row["meteorology_parts_s"][key] for row in rows]) for key in rows[0]["meteorology_parts_s"]}
        parts["snapshot_identity_in_read_and_hash"] = spread([row["snapshot_identity_s"] for row in rows])
        events = read_events(args.campaign / f"probe-{name}/events.tsv")
        result[name] = {
            "workload": documents[0]["workload"], "output": documents[0]["output"], "adapter": documents[0]["adapter"],
            "timed": {key: spread([row[key] for row in rows]) for key in TIMES}, "meteorology_parts_s": parts,
            "step_ms_by_step_median": [statistics.median(values) for values in zip(*steps)],
            "gpu_clock_mhz_median": [row["adapter"].get("clocks.gr", {}).get("median") for row in rows],
            "gpu_temperature_c_max": [row["adapter"].get("temperature.gpu", {}).get("max") for row in rows],
            "particle_steps": {"dispatched": dispatched, "active": active},
            "particle_steps_per_transport_s": {kind: spread([count / row["transport_s"] for row in rows])
                                               for kind, count in (("dispatched", dispatched), ("active", active))},
            "probe": transfers(events) | passes(events) | {"steps_wall_ms": sum(s["step_ms"] + s["ledger_readback_ms"] for s in documents[REPETITIONS]["steps"])},
            "memory": campaign["memory"][name], "ledger_terminal": ledgers[0]["terminal"]["total"], "live_by_step": live,
            "correctness_wall_s": campaign["correctness"][name].get("wall_s")}
    write_json(args.output, {
        "schema": "flexpart-gpu.integrated-transport-v3.v1", "issue": 574, "main_revision": args.main_revision, "particles": particles,
        "stages": campaign["stages"], "probe_sha256": campaign["probe_sha256"],
        "statistic": "timed: median and range of three plain processes. probe and memory: one process each",
        "regression": regression(campaign["correctness"], result), "workloads": result})


def regression(correctness, result):
    """Exact comparison with the retained receipts of #549 and #538. No tolerance."""
    earlier = load(RECEIPTS / "readback-policies-549-v1/readback.json")["identity"]
    stress = load(RECEIPTS / "cell-fraction-538-v1/edge-stress.json")["runs"]["3"]["candidate"]
    checks = {
        "point_final_particles_equal_549_and_v2": correctness["point"]["last_checkpoint"]["sha256"] == earlier["final_particles_sha256"],
        "point_balance_equals_549": result["point"]["ledger_terminal"] == earlier["terminal"]["total"],
        "spread_final_particles_equal_538": correctness["spread"]["final_state_sha256"] == stress["final_state_sha256"],
        "spread_balance_equals_538": result["spread"]["ledger_terminal"] == stress["terminal"],
        "spread_ledger_equals_counted_population_every_step": correctness["spread"]["ledger_equals_population_every_step"],
        "spread_timed_ledger_equals_counted_population": result["spread"]["live_by_step"] == correctness["spread"]["live_by_step"]}
    require(all(checks.values()), f"different result: {[name for name, good in checks.items() if not good]}")
    return checks | {"point_final_sha256": correctness["point"]["last_checkpoint"]["sha256"],
                     "spread_final_sha256": correctness["spread"]["final_state_sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("run")
    command.add_argument("point", type=Path, help="frozen stage of m1_scale.py for m1-scale-b-v1.json")
    command.add_argument("spread", type=Path, help="frozen stage of the same program for m1-scale-b-spread-v1.json")
    command.add_argument("probe", type=Path, help="the same source with the wgpu probe of #472")
    command.add_argument("output", type=Path, help="new directory")
    command.add_argument("--particles", type=int, default=1_000_000)
    command.set_defaults(call=run)
    command = commands.add_parser("report")
    command.add_argument("campaign", type=Path)
    command.add_argument("output", type=Path, help="new JSON file")
    command.add_argument("--main-revision", required=True, help="revision of main whose library was measured")
    command.set_defaults(call=report)
    args = parser.parse_args()
    args.call(args)


if __name__ == "__main__":
    main()
