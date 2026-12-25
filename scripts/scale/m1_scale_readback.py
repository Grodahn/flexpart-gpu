#!/usr/bin/env python3
"""Compare the readback policies of ``m1-scale-run performance`` on one frozen stage (#549).

All arms run the same program, workload and device work. They differ only in what the host reads:

======================== ======================= ============================ ==============
arm                      ledger                  particles leave the device   particle files
======================== ======================= ============================ ==============
``ledger``               every step              never                        none
``checkpoints``          every step              every step                   every 30 min
``checkpoints-when-due`` every step              when a file is due           every 30 min
``resident-checkpoints`` end of the run          when a file is due           every 30 min
``resident-final``       end of the run          end of the run               the last one
======================== ======================= ============================ ==============

The first two are the arms of V1 and V2. A shorter time of the others is less measuring and output
work of the runner. It is no faster arithmetic on the device.

``run``      timed processes of every arm in alternating order, then one process of each arm with the
             ``wgpu`` probe of #472, which counts readbacks, bytes and waits and times the passes
``report``   checks that all arms have equal files, final particles and balances, and writes the receipt
``failure``  damages the winds, so that the host or the device refuses the run after its first files.
             No arm may then report a result or confirm a file
"""
import argparse
import json
import os
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import statistics
import subprocess

import numpy as np

from m1_scale import CANDIDATE_ENV, ROOT, digest, load, prepared_of, require, write_json
from m1_scale_performance import CANDIDATE_LIMIT_S, WARMUP_PARTICLES, run_candidate, spread
from m1_step_cost import READBACK_ENCODER, STEP_ENCODER, measure, read_events

ARMS = ("ledger", "checkpoints", "checkpoints-when-due", "resident-checkpoints", "resident-final")
STRICT = ("ledger", "checkpoints", "checkpoints-when-due")  # They keep the ledger of every step.
WITH_FILES = ("checkpoints", "checkpoints-when-due", "resident-checkpoints")
TIMES = ("model_wall_s", "confirmed_wall_s", "meteorology_s", "without_meteorology_s", "step_s", "ledger_readback_s", "particle_readback_s", "output_s", "wall_s")
DAMAGED = "1994102400"  # The end of the third bracket. Files of the first two are written by then.
CREEP_M_S = -1e-8


def run(args):
    args.output.mkdir(parents=True)
    records = []
    plan = [(0, "ledger", WARMUP_PARTICLES)] if args.repetitions else []
    for repetition in range(1, args.repetitions + 1):
        plan += [(repetition, arm, args.particles) for arm in (ARMS if repetition % 2 else ARMS[::-1])]
    for index, (repetition, arm, particles) in enumerate(plan):
        folder = args.output / f"{index:02}-{arm}-{particles}"
        folder.mkdir()
        row = {"repetition": repetition, "warmup": repetition == 0, "arm": arm, "folder": folder.name} | run_candidate(args.stage, folder, arm, particles)
        records.append(row)
        print(json.dumps({key: row.get(key) for key in ("arm", "exit_code", "model_wall_s", "step_s", "particle_readback_s", "output_s")}), flush=True)
        require(row["exit_code"] == 0, f"{folder} failed: {row.get('error')}")
    for arm in ARMS:
        folder = args.output / f"probe-{arm}"
        folder.mkdir()
        measure(args.probe, args.stage / "workload.json", prepared_of(args.stage), folder, "gpu", args.particles, arm, CANDIDATE_LIMIT_S)
        (folder / "result/particles.bin").unlink(missing_ok=True)
    stage = load(args.stage / "stage.json")
    write_json(args.output / "campaign.json", {
        "particles": args.particles, "repetitions": args.repetitions, "revision": stage["candidate_revision"],
        "stage_sha256": digest(args.stage / "stage.json"),
        "executable_sha256": {"plain": stage["candidate_executable_sha256"], "probe": digest(args.probe)}, "records": records})


def transfers(events):
    """Readbacks and host waits of one process, and the device time of its forward steps."""
    readbacks, copies, device, waits = Counter(), [], [], []
    for kind, _, duration, value, label in events:
        if kind == "copy":
            copies.append(int(value))
        elif kind == "finish":
            if label == READBACK_ENCODER:
                readbacks.update(copies)
            copies = []
        elif kind == "poll" and value == 1:
            waits.append(duration / 1e6)
        elif kind == "timestamps":
            ticks = [int(tick) for tick in label.split()]
            device.append((ticks[-1] - ticks[0]) * value / 1e6)
    steps = sum(kind == "finish" and label == STEP_ENCODER for kind, _, _, _, label in events)
    require(steps == len(device), "a step without timestamps")
    return {"steps": steps, "readbacks": sum(readbacks.values()), "readback_bytes": sum(size * count for size, count in readbacks.items()),
            "readbacks_by_bytes": {str(size): count for size, count in sorted(readbacks.items())},
            "host_waits": len(waits), "host_wait_ms": sum(waits), "device_ms": sum(device), "device_step_median_ms": statistics.median(device)}


def evidence(report):
    [ledger] = report["mass_ledgers"].values()
    return {"files": [(row["epoch_s"], row["sha256"]) for row in report["checkpoint_files"]], "terminal": ledger["terminal"], "ledger": ledger}


def compare(reports):
    """Require equal results of all processes. ``reports`` holds ``(arm, report)``."""
    checked = [(arm, evidence(report)) for arm, report in reports]
    require({arm for arm, _ in checked} == set(ARMS), "an arm is missing")
    files = next(e["files"] for arm, e in checked if arm == "checkpoints")
    terminal = checked[0][1]["terminal"]
    for arm, found in checked:
        expected = files if arm in WITH_FILES else files[-1:] if arm == "resident-final" else []
        require(found["files"] == expected, f"{arm}: different particle files")
        require(found["terminal"] == terminal, f"{arm}: different final balance")
        # A run without the ledger of its steps must say so.
        require(found["ledger"]["state"] == ("PASS" if arm in STRICT else "END_VERIFIED_STEPS_NOT_RECORDED"), f"{arm}: wrong ledger state")
        require(("airborne_kg_by_step" in found["ledger"]) == (arm in STRICT), f"{arm}: wrong ledger record")
    return {"processes": len(checked), "files_of_a_run": len(files), "final_particles_sha256": files[-1][1],
            "files_sha256": [sha for _, sha in files], "terminal": terminal}


def report(args):
    campaign = load(args.campaign / "campaign.json")
    require(args.status != "FINAL" or campaign["repetitions"] >= 3, "a final comparison needs three timed processes of every arm")
    # The policies do not touch the preparation of the weather, but its time varies by more than some of their effects.
    timed = [row | {"without_meteorology_s": row["model_wall_s"] - row["meteorology_s"]} for row in campaign["records"] if not row["warmup"]]
    results = [(row["arm"], load(args.campaign / row["folder"] / "result/report.json")) for row in timed]
    results += [(arm, load(args.campaign / f"probe-{arm}/result/report.json")) for arm in ARMS]
    identity = compare(results)
    arms = {}
    for arm in ARMS:
        rows = [row for row in timed if row["arm"] == arm]
        require(len(rows) == campaign["repetitions"], f"{arm}: incomplete")
        arms[arm] = {"timed": {key: spread([row[key] for row in rows]) for key in TIMES if rows and key in rows[0]},
                     "probe": transfers(read_events(args.campaign / f"probe-{arm}/events.tsv")),
                     "ledger_of_every_step": arm in STRICT}
    write_json(args.output, {
        "schema": "flexpart-gpu.m1-scale-readback.v1", "issue": 549, "status": args.status, "identity": identity,
        **{key: campaign[key] for key in ("revision", "particles", "repetitions", "stage_sha256", "executable_sha256")},
        "statistic": "timed: seconds of the plain program, median and range of the processes. probe: one process of each arm",
        "gpu_clock_mhz_median": {row["folder"]: row["adapter"].get("clocks.gr", {}).get("median") for row in timed}, "arms": arms})


def damage(prepared, folder, winds):
    """A copy of the preparation in which the analyses in ``winds`` have one constant (u, v) [m/s]."""
    preparation = load(prepared / "preparation.json")
    layout, grid = preparation["bundle"], preparation["grid"]
    name, size = layout["file"], grid["nx"] * grid["ny"] * preparation["model_levels"]
    for stamp, member in preparation["members"].items():
        (folder / "members" / stamp).mkdir(parents=True)
        source, target = (root / "members" / stamp / name for root in (prepared, folder))
        if stamp not in winds:
            os.link(source, target)
            continue
        values = np.fromfile(source, "<f4")
        for field, wind in zip(("wind_u", "wind_v"), winds[stamp]):
            first = grid["nx"] * grid["ny"] * len(layout["surface"]) + layout["model_level"].index(field) * size
            values[first:first + size] = wind
        values.tofile(target)
        member["sha256"][name] = digest(target)
    write_json(folder / "preparation.json", preparation)


def failures(workload, stamps):
    """Failures after the first files: by name the winds, the release and what the program must say."""
    grid = workload["grid"]
    # A node in the middle of the domain, so the particle lies exactly on a cell edge.
    node = {"id": "CELL-EDGE", "lon_deg": grid["xlon0_deg"] + grid["nx"] // 2 * grid["dx_deg"],
            "lat_deg": grid["ylat0_deg"] + grid["ny"] // 2 * grid["dy_deg"], "z_m_agl": 3000.0}
    return {
        # The host refuses the analysis. The device has accepted every step so far.
        "invalid-analysis": ({DAMAGED: (float("nan"), 0.0)}, workload["performance"], "non-finite value in WindU"),
        # The device refuses a step (#538): no wind, then a drift to the west of less than 2^-25 of a cell.
        "refused-step": ({stamp: (0.0 if stamp < DAMAGED else CREEP_M_S, 0.0) for stamp in stamps}, node, "forward mass ledger rejected step"),
    }


def failure(args):
    args.output.mkdir(parents=True)
    environment = {k: v for k, v in os.environ.items() if not k.startswith("FLEXPART_GPU_")} | CANDIDATE_ENV
    workload, prepared = load(args.stage / "workload.json"), prepared_of(args.stage)
    runs = []
    for name, (winds, release, message) in failures(workload, load(prepared / "preparation.json")["members"]).items():
        folder = args.output / name
        damage(prepared, folder / "prepared", winds)
        write_json(folder / "workload.json", workload | {"performance": release})

        def execute(arm):
            process = subprocess.run([str((args.stage / "m1-scale-run.exe").resolve()), "performance", str((folder / "workload.json").resolve()),
                                      str((folder / "prepared").resolve()), str((folder / arm).resolve()), arm, str(args.particles)],
                                     env=environment, cwd=ROOT, capture_output=True, text=True, errors="replace", timeout=300, check=False)
            return {"failure": name, "arm": arm, "exit_code": process.returncode, "error": process.stderr.strip()[-300:],
                    "result_files": sorted(path.name for path in (folder / arm).iterdir())}

        with ThreadPoolExecutor(3) as pool:  # Small runs that nobody times.
            for row in pool.map(execute, ARMS):
                print(json.dumps(row), flush=True)
                runs.append(row)
        for row in runs[-len(ARMS):]:
            require(row["exit_code"] != 0 and message in row["error"], f"{name}, {row['arm']}: not refused as expected")
            require(row["result_files"] == (["particles.bin.unconfirmed"] if row["arm"] in WITH_FILES else []), f"{name}, {row['arm']}: wrong files")
    stage = load(args.stage / "stage.json")
    write_json(args.receipt, {
        "schema": "flexpart-gpu.failed-program.v1", "issue": 549, "revision": stage["candidate_revision"],
        "executable_sha256": stage["candidate_executable_sha256"], "particles": args.particles,
        "damage": f"winds of the analysis {DAMAGED}, or of all analyses, so that a run fails after its first files", "runs": runs})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("run")
    command.add_argument("stage", type=Path, help="frozen stage of m1_scale.py")
    command.add_argument("probe", type=Path, help="the same source with the wgpu probe of #472")
    command.add_argument("output", type=Path, help="new directory")
    command.add_argument("--particles", type=int, default=1_000_000)
    command.add_argument("--repetitions", type=int, default=3,
                         help="0 runs only the probe: files, balances and counts, which do not depend on the load of the machine")
    command.set_defaults(call=run)
    command = commands.add_parser("report")
    command.add_argument("campaign", type=Path)
    command.add_argument("output", type=Path, help="new JSON file")
    command.add_argument("--status", choices=("PRELIMINARY", "FINAL"), required=True)
    command.set_defaults(call=report)
    command = commands.add_parser("failure")
    command.add_argument("stage", type=Path)
    command.add_argument("output", type=Path, help="new directory on the drive of the prepared data")
    command.add_argument("receipt", type=Path, help="new JSON file")
    command.add_argument("--particles", type=int, default=1000)
    command.set_defaults(call=failure)
    args = parser.parse_args()
    args.call(args)


if __name__ == "__main__":
    main()
