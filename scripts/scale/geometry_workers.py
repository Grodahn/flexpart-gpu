#!/usr/bin/env python3
"""Measure the workers of the vertical geometry in complete stage B runs (#588).

Every timed run is #466 stage B: 24 h, 1,000,000 particles, the ledger of every step and no particle
output. ``run`` starts one excluded warm-up and three processes of each arm, never two at a time:

* ``before``        the runner of the revision without workers
* ``workers-N``     the runner of this revision with ``--geometry-workers N``

``exact`` starts processes that are no timing: one with all prepared winds, one with the particles.
``report`` requires equal ledgers, winds and particles in all arms and writes the receipt.
"""
import argparse
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts/benchmarks"), str(ROOT / "scripts/scale")]
from m1_scale import CANDIDATE_ENV, digest, load, require, write_json  # noqa: E402
from m1_scale_performance import peak_memory, spread  # noqa: E402
from m1_scale_readback import on_mains  # noqa: E402

WORKLOAD = ROOT / "fixtures/scale/m1-scale-b-v1.json"
COUNTS, EXACT_COUNTS = (1, 2, 4, 6), (1, 4)
REPETITIONS, PARTICLES, LIMIT_S = 3, 1_000_000, 300
RIVALS = ("rustc.exe", "cargo.exe", "m1-scale-run.exe", "bench-canonical.exe", "plain.exe", "probe.exe")
TIMES = ("process_wall_s", "model_wall_s", "meteorology_s", "geometry_s", "transport_s", "cpu_s",
         "mean_busy_processors", "peak_working_set_bytes", "peak_commit_bytes")


def command_of(executable, workers, mode, prepared, target, *extra):
    option = [] if workers is None else ["--geometry-workers", str(workers)]
    return [str(executable), *option, mode, str(WORKLOAD), str(prepared), str(target), *extra]


def arms(before, after, counts):
    return {"before": (before, None)} | {f"workers-{count}": (after, count) for count in counts}


def processor_seconds(process):
    """User and kernel time of an ended child whose handle is still open."""
    times = [wintypes.FILETIME() for _ in range(4)]
    query = ctypes.windll.kernel32.GetProcessTimes
    query.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 4]
    require(query(int(process._handle), *map(ctypes.byref, times)), "no processor times")
    return sum((t.dwHighDateTime << 32 | t.dwLowDateTime) / 1e7 for t in times[2:])


def rivals():
    listed = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, errors="replace", check=True)
    return sorted(name for name in RIVALS if f'"{name}"' in listed.stdout.lower())


def execute(command, log):
    environment = {k: v for k, v in os.environ.items() if not k.startswith("FLEXPART_GPU_")} | CANDIDATE_ENV
    begin = time.perf_counter()
    with log.open("xb") as stream:
        process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, env=environment, cwd=ROOT)
        try:
            code = process.wait(LIMIT_S)
        finally:
            process.kill()
    require(code == 0, f"exit code {code}, see {log}")
    return {"process_wall_s": time.perf_counter() - begin, "cpu_s": processor_seconds(process)} | peak_memory(process)


def summary(report):
    """Times of one process in seconds. The parts of the preparation are those of #466."""
    parts = {name: sum(row[name] for row in report["analyses"]) / 1000 for name in
             ("read_and_hash_ms", "geometry_ms", "upload_encode_submit_ms", "device_wait_and_status_ms")}
    steps = report["steps"]
    return {"model_wall_s": report["integration_wall_ms"] / 1000, "geometry_s": parts["geometry_ms"],
            "meteorology_s": sum(parts.values()) + sum(row["adoption_ms"] for row in steps) / 1000,
            "transport_s": sum(row["step_ms"] + row["ledger_readback_ms"] for row in steps) / 1000}


def run(args):
    require(on_mains(), "no timing on battery")
    args.output.mkdir(parents=True)
    names = arms(args.before, args.after, COUNTS)
    order = [(0, "workers-1")]
    for repetition in range(REPETITIONS):
        shift = list(names)[repetition:] + list(names)[:repetition]
        order += [(repetition + 1, name) for name in shift]
    rows = []
    for index, (repetition, name) in enumerate(order):
        executable, workers = names[name]
        folder = args.output / f"{index:02}-{name}"
        others = rivals()
        record = execute(command_of(executable, workers, "performance", args.prepared, folder, "ledger", str(PARTICLES)),
                         args.output / f"{folder.name}.log")
        record |= summary(load(folder / "report.json"))
        # The model time is the only wall time in which the preparation can keep processors busy.
        record["mean_busy_processors"] = record["cpu_s"] / record["process_wall_s"]
        others = sorted({*others, *rivals()})
        rows.append({"arm": name, "repetition": repetition, "folder": folder.name, "rivals": others} | record)
        print(json.dumps({k: rows[-1][k] for k in ("arm", "process_wall_s", "model_wall_s", "geometry_s", "rivals")}), flush=True)
        require(not others and on_mains(), f"{folder.name} is no valid timing")
    write_json(args.output / "timed.json", {"rows": rows, "executables": {
        "before": digest(args.before), "after": digest(args.after)}})


def exact(args):
    args.output.mkdir(parents=True)
    for name, (executable, workers) in arms(args.before, args.after, EXACT_COUNTS).items():
        for mode, extra in (("science", ()), ("performance", ("checkpoints-when-due", str(PARTICLES)))):
            folder = args.output / f"{mode}-{name}"
            execute(command_of(executable, workers, mode, args.prepared, folder, *extra), args.output / f"{folder.name}.log")
            for large in [*folder.glob("*.f32"), *folder.glob("particles.bin")]:
                large.unlink()  # The report keeps the hash.
            print(folder.name, flush=True)


def same(values, name):
    require(all(value == values[0] for value in values), f"{name} differs between the arms")
    return values[0]


def report(args):
    timed = load(args.timed / "timed.json")
    rows = [row for row in timed["rows"] if row["repetition"]]
    names = list(arms(None, None, COUNTS))
    documents = [load(args.timed / row["folder"] / "report.json") for row in timed["rows"]]
    for row, document in zip(timed["rows"], documents):
        expected = None if row["arm"] == "before" else int(row["arm"].split("-")[1])
        used = document.get("geometry_workers", {}).get("used")
        require(used == expected, f"{row['folder']}: {used} workers instead of {expected}")
    exact_names = list(arms(None, None, EXACT_COUNTS))
    science = [load(args.exact / f"science-{name}/report.json") for name in exact_names]
    particles = [load(args.exact / f"performance-{name}/report.json") for name in exact_names]
    result = {"schema": "flexpart-gpu.geometry-workers.receipt.v1", "issue": 588,
              "before_revision": args.before_revision, "after_revision": args.after_revision, "machine": args.machine,
              "executables_sha256": timed["executables"], "workload_sha256": digest(WORKLOAD),
              "adapter": same([d["adapter"] for d in documents + science + particles], "adapter"),
              "exact": {
                  "mass_ledger": same([d["mass_ledgers"] for d in documents + particles], "ledger"),
                  "heights_m_agl_equal": bool(same([d["heights_m_agl"] for d in documents + science + particles], "heights")),
                  "final_particles": same([d["last_checkpoint"] for d in particles], "final particles"),
                  "checkpoints": len(same([d["checkpoint_files"] for d in particles], "checkpoints")),
                  "prepared_winds": same([d["prepared_winds"] for d in science], "prepared winds"),
                  "science_cases": len(same([d["cases"] for d in science], "science particles"))},
              "integrated": {name: {key: spread([row[key] for row in rows if row["arm"] == name]) for key in TIMES} for name in names},
              "isolated": load(args.isolated)}
    require(all(value["n"] == REPETITIONS for arm in result["integrated"].values() for value in arm.values()), "incomplete timing")
    write_json(args.receipt, result)
    for name, values in result["integrated"].items():
        print(name, {key: round(values[key]["median"], 3) for key in TIMES[:7]})
    for name, value in isolated_totals(result["isolated"]).items():
        print("isolated", name, round(value, 1), "ms")


def isolated_totals(isolated):
    """Milliseconds for the nine analyses, median of the repetitions of each, for each number of workers."""
    analyses = isolated["analyses"].values()
    counts = next(iter(analyses))["workers"]
    return {count: sum(statistics.median(a["geometry_ms"][i]) for a in analyses) for i, count in enumerate(counts)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, function in (("run", run), ("exact", exact)):
        sub = commands.add_parser(name)
        for argument in ("before", "after", "prepared", "output"):
            sub.add_argument(argument, type=lambda text: Path(text).resolve())
        sub.set_defaults(function=function)
    sub = commands.add_parser("report")
    for argument in ("timed", "exact", "isolated", "receipt"):
        sub.add_argument(argument, type=Path)
    for option in ("before-revision", "after-revision", "machine"):
        sub.add_argument(f"--{option}", required=True)
    sub.set_defaults(function=report)
    args = parser.parse_args()
    args.function(args)


if __name__ == "__main__":
    main()
