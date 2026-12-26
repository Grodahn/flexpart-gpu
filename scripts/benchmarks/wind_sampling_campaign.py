#!/usr/bin/env python3
"""Run the bounded C6 offline-order experiment against frozen Stage B."""

import argparse
import os
from pathlib import Path
import subprocess

import numpy as np

from integrated_transport_v3 import (
    ROOT, SCOPE, digest, foreign, load, measure, on_mains, prepared_of,
    read_events, require, split_steps, write_json,
)
import m1_step_cost
from wind_sampling_baseline import sample_times
from wind_sampling_order import CASES, Capture, compare, generate
from pass_times import pass_times
import process_memory

MODES = ("direct", "identity", "spatial", "permuted", "packed", "cell")
OBSERVED_STEPS = (1, 84)
REPEATS = 3
DEVICE_MODES = ("direct", "cell-step", "tile-step", "tile-four")
SORT_PASSES = ("C6 histogram", "C6 prefix sum", "C6 scatter")
INDEXED = "C6 indexed wind sample"
CONTROL_VARIABLES = ("C6_CAPTURE_DIR", "C6_ORDER_DIR", "C6_DEVICE_SORT")


def check_hardware_window():
    competitors = foreign()
    ac_power = on_mains()
    require(ac_power and not competitors, f"uncontrolled hardware measurement: AC={ac_power}, competitors={competitors}")


def run_case(args, stage, scope, folder, count, *, capture=None, order=None, sort=None, probe=False, memory=False):
    """Use one process, fixed backend, and the same prepared member identities."""
    folder.mkdir()
    if capture is not None:
        capture.mkdir()
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(("FLEXPART_GPU_", "STEP_PROBE_", "C6_"))}
    environment.update(m1_step_cost.CANDIDATE_ENV)
    environment["WGPU_BACKEND"] = "dx12" if args.software else "vulkan"
    if args.software:
        environment["FLEXPART_GPU_SOFTWARE"] = "1"
    if capture is not None:
        environment["C6_CAPTURE_DIR"] = str(capture.resolve())
    if order is not None:
        environment["C6_ORDER_DIR"] = str(order.resolve())
    if sort is not None:
        environment["C6_DEVICE_SORT"] = sort
    if probe or (args.device_sort and capture is None and not memory):
        original = m1_step_cost.CANDIDATE_ENV
        m1_step_cost.CANDIDATE_ENV = environment | {"STEP_PROBE_MEMORY": "1"}
        try:
            check_hardware_window()
            conditions = measure(
                args.executable, stage / "workload.json", prepared_of(stage),
                folder, "gpu" if probe else "plain", count, scope, 600,
            )
        finally:
            m1_step_cost.CANDIDATE_ENV = original
    else:
        command = [
            str(args.executable.resolve()), "performance", str((stage / "workload.json").resolve()),
            str(prepared_of(stage)), str((folder / "result").resolve()), scope, str(count),
        ]
        if not args.software:
            check_hardware_window()
        conditions = None
        if memory:
            original = process_memory.CANDIDATE_ENV
            process_memory.CANDIDATE_ENV = environment
            try:
                conditions = process_memory.observe(command, folder / "run.log", 600)
                require(conditions["completed"] and conditions["samples"] > 0, "missing the memory sample")
            finally:
                process_memory.CANDIDATE_ENV = original
        else:
            with (folder / "run.log").open("xb") as log:
                subprocess.run(command, env=environment, cwd=ROOT, timeout=600, stdout=log,
                               stderr=subprocess.STDOUT, check=True)
    if not args.software and capture is None:
        check_hardware_window()
    report_path = folder / "result/report.json"
    report = load(report_path)
    adapter = report["adapter"]
    staged = load(stage / "stage.json")
    require(report["state"] == "COMPLETE" and report["particles"] == count, "incomplete C6 run")
    require(report["workload"]["sha256"] == staged["workload_sha256"], "unexpected workload")
    require(report["preparation_sha256"] == staged["preparation_sha256"], "unexpected preparation")
    require(report["executable_sha256"] == digest(args.executable), "unexpected executable")
    require(len(report["steps"]) == 96 and len(report["analyses"]) == 9, "unexpected duration")
    require(report["mass_ledgers"] and all(row["state"] == "PASS" and row["steps"] == 97
                                           for row in report["mass_ledgers"].values()), "ledger failure")
    if args.software:
        require(adapter["adapter_class"] == "software_wgsl", "missing software WGSL device")
    else:
        require(adapter["adapter_class"] == "hardware_gpu" and "MX150" in adapter["name"],
                "unexpected hardware adapter")
    checkpoint = report["last_checkpoint"]
    if capture is None:
        require(checkpoint is None and not report["checkpoint_files"], "timed process read particles")
    else:
        require(checkpoint is not None and len(report["checkpoint_files"]) == 1, "expected final-only output")
        require(digest(report_path.parent / checkpoint["file"]) == checkpoint["sha256"],
                "final state bytes differ from their report")
    measurement = None
    if probe:
        events_path = folder / "events.tsv"
        events = read_events(events_path)
        traces = split_steps(events)
        require(len(traces) == 97, "missing trace boundaries")
        by_step, sort_counts = [], []
        sample_indices = range(96) if args.device_sort else OBSERVED_STEPS
        for iteration in sample_indices:
            step = traces[iteration]
            indexed = sum(event[0] == "pass_end" and event[4] == INDEXED for event in step["events"])
            require(indexed == (2 if sort is not None or order is not None else 0), "unexpected indexed dispatches")
            step["events"] = [(*event[:4], "shared-height wind sample")
                              if event[4] == INDEXED else event for event in step["events"]]
            times = sample_times(step)
            require(len(times) == 2, "missing timed predictor or corrector")
            pass_ms = pass_times(step)
            rebuild = sort is not None and (sort != "tile-four" or iteration % 4 == 0)
            require(all((name in pass_ms) == rebuild for name in SORT_PASSES), "unexpected sort dispatches")
            row = report["steps"][iteration]
            by_step.append({
                "iteration": iteration,
                "sample_ms": times,
                "device_step_ms": sum(pass_ms.values()),
                "host_step_ms_including_ledger": row["step_ms"] + row["ledger_readback_ms"],
                "sort_kernel_ms": {name: pass_ms.get(name, 0) for name in SORT_PASSES},
                "sort_input_barrier_ms": sum(pass_ms.get(f"copies and barriers before {name}", 0)
                                             for name in SORT_PASSES),
                "before_wind_sample_ms": pass_ms["copies and barriers before shared-height wind sample"],
            })
            sort_counts.append(int(rebuild))
        memory_samples = [tuple(map(int, event[4].split())) for event in events if event[0] == "memory"]
        require(memory_samples and all(len(row) == 5 for row in memory_samples), "missing wgpu memory evidence")
        measurement = {
            "events_sha256": digest(events_path),
            "conditions": conditions,
            "samples": by_step,
            "sort_rebuilds": sum(sort_counts),
            "max_wgpu_buffer_bytes": max(row[1] for row in memory_samples) or None,
            "max_wgpu_allocator_used_bytes": max(row[3] for row in memory_samples),
            "max_wgpu_allocator_reserved_bytes": max(row[4] for row in memory_samples),
            "queue_submissions": sum(event[0] == "submit" for event in events),
        }
    evidence = {
        "report_sha256": digest(report_path),
        "measurement": measurement,
        "memory": conditions if memory else None,
        "conditions": conditions if not memory else None,
        "transport_ms": sum(row["step_ms"] + row["ledger_readback_ms"] for row in report["steps"]),
        "process_ms": report["process_wall_ms"],
    }
    write_json(folder / "evidence.json", evidence)
    return report, evidence


def verify_device_order(captures, mode):
    """Prove that the sort reaches every slot and each rebuilt order is grouped by key."""
    order_digests = {}
    for step in OBSERVED_STEPS:
        first, second = [captures / f"{step}-{stage}.order.bin" for stage in range(2)]
        order = np.fromfile(first, dtype="<u4")
        capture = Capture(captures / f"{step}-0.bin")
        require(np.array_equal(np.sort(order), capture.indices()), "incomplete device permutation")
        require(digest(first) == digest(second), "corrector did not reuse the predictor order")
        if mode != "tile-four" or step % 4 == 0:
            q = capture.query
            tile = 1 if mode == "cell-step" else 4
            tiles_x, tiles_y = (capture.nx + tile - 1) // tile, (capture.ny + tile - 1) // tile
            active, _, _, _ = capture.stencil()
            key = np.where(active, q["x"] // tile + tiles_x * (q["y"] // tile),
                           tiles_x * tiles_y + capture.indices() % 256)
            sorted_keys = key[order]
            require(np.all(sorted_keys[:-1] <= sorted_keys[1:]), "device bucket keys decreased")
        order_digests[str(step)] = digest(first)
    return order_digests


def run(args):
    """Stage final-only checks separately from the timestamped trials."""
    args.output.mkdir()
    results = {}
    hardware_lock = Path(os.environ["FLEXPART_DATA_ROOT"]) / "Target/gpu-measurement.lock"
    hardware_lock.mkdir()
    try:
        workload = args.workload
        if args.device_sort:
            require(workload == "spread", "the device-sort campaign is limited to the Stage B spread workload")
            modes = DEVICE_MODES
        else:
            modes = MODES if workload == "spread" and not args.software else MODES[:4]
        scope = SCOPE[workload]
        count = 1_000 if args.software else 1_000_000
        correctness_scope = f"{workload}-final"
        ref_capture = args.output / "reference-capture"
        reference, base = run_case(args, args.stage, correctness_scope, args.output / "verify-direct",
                                   count, capture=ref_capture)
        if not args.software:
            frozen = load(ROOT / "fixtures/benchmarks/integrated-transport-v3/v3.json")
            require(reference["last_checkpoint"]["sha256"] == frozen["regression"][f"{workload}_final_sha256"],
                    "the direct checkpoint differs from the frozen V3 checkpoint")
        results["direct"] = base | {
            "final_state_sha256": reference["last_checkpoint"]["sha256"],
            "capture_sha256": {name: digest(ref_capture / name) for name in CASES},
            "timings": [],
        }
        orders = args.output / "orders"
        if not args.device_sort:
            generate(ref_capture, orders)
        for mode in modes[1:]:
            capture = args.output / f"capture-{mode}"
            candidate, evidence = run_case(
                args, args.stage, correctness_scope, args.output / f"verify-{mode}", count,
                capture=capture, order=None if args.device_sort else orders / mode,
                sort=mode if args.device_sort else None,
            )
            compare(ref_capture, capture)
            for key in ("adapter", "mass_ledgers", "last_checkpoint", "workload", "preparation_sha256"):
                require(reference[key] == candidate[key], f"{mode}: unequal {key}")
            results[mode] = evidence | {
                "device_permutation_sha256": verify_device_order(capture, mode) if args.device_sort else None,
                "final_state_sha256": candidate["last_checkpoint"]["sha256"],
                "capture_sha256": {name: digest(capture / name) for name in CASES},
                "timings": [],
            }
        if not args.software and not args.verify_only:
            for repetition in range(REPEATS):
                plan = modes[repetition:] + modes[:repetition]
                for mode in plan:
                    order = orders / mode if mode != "direct" and not args.device_sort else None
                    sort = mode if mode != "direct" and args.device_sort else None
                    prefix = "plain" if args.device_sort else "probe"
                    name = f"{prefix}-{repetition + 1}-{mode}"
                    timed, evidence = run_case(
                        args, args.stage, scope, args.output / name, count, order=order,
                        sort=sort, probe=not args.device_sort,
                    )
                    require_matched_run(timed, reference, name)
                    results[mode]["timings"].append(evidence)
                    print(name, evidence["transport_ms"], flush=True)
            if args.device_sort:
                for mode in modes:
                    sort = None if mode == "direct" else mode
                    traced, probe = run_case(args, args.stage, scope, args.output / f"probe-{mode}",
                                             count, sort=sort, probe=True)
                    require_matched_run(traced, reference, f"probe-{mode}")
                    results[mode]["probe"] = probe
                    timed, evidence = run_case(args, args.stage, scope, args.output / f"memory-{mode}",
                                               count, sort=sort, memory=True)
                    require_matched_run(timed, reference, f"memory-{mode}")
                    results[mode]["memory_process"] = evidence
        write_json(args.output / "summary.json", {
            "schema": "flexpart-gpu.wind-sampling-589-campaign.v1",
            "device_sort": args.device_sort,
            "stage_sha256": digest(args.stage / "stage.json"),
            "executable_sha256": digest(args.executable),
            "adapter": reference["adapter"],
            "results": results,
        })
    finally:
        hardware_lock.rmdir()


def require_matched_run(timed, reference, name):
    for key in ("adapter", "mass_ledgers", "workload", "preparation_sha256", "heights_m_agl"):
        require(timed[key] == reference[key], f"{name}: mismatching {key}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="instrumented wgpu 31 stage runner")
    parser.add_argument("stage", type=Path, help="retained V3 point or spread stage directory")
    parser.add_argument("workload", choices=tuple(SCOPE))
    parser.add_argument("output", type=Path, help="new campaign directory")
    parser.add_argument("--software", action="store_true", help="1,000 slots with WARP, equality only")
    parser.add_argument("--device-sort", action="store_true", help="resident index sort instead of offline ordering")
    parser.add_argument("--verify-only", action="store_true", help="skip timestamped processes")
    args = parser.parse_args()
    require(not any(os.environ.get(key) for key in CONTROL_VARIABLES), "remove C6 overrides")
    require(not any(key.startswith("STEP_PROBE_") for key in os.environ), "remove timestamp overrides")
    run(args)


if __name__ == "__main__":
    main()
