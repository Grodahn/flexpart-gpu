"""Count NVIDIA driver threads of the test targets with and without the kept device (#307).

Diagnostic only. The plan is fixed here and runs start_probe.py once per process:
  counts   every GPU target, unrestricted: unchanged with one test thread, with the
           kept device with one test thread and with the default number.
  starved  one CPU core shared with a busy process, which delays the thread.

Each of --base and --kept is a directory with `<target>.exe` of one build.
Example: python measure_targets.py --base base --kept kept --out out --plan counts
"""
import argparse
import collections
import concurrent.futures
import hashlib
import json
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
DEVICE_WORKER = "nvoglv64.dll+0x10328a0"
LOW_PRIORITY_WORKER = "nvoglv64.dll+0xf0bcf0"
TIMEOUT_EXIT = "0x0000dead"
SERIAL = ["--test-threads=1"]
TARGETS = """accumulation_gpu backward_timeloop canonical_timeloop_meteorology convection_chain
cpu_gpu_comparison forward_timeloop horizontal_gpu integration meteorology_composition
meteorology_resident pbl_options_contract precipitation_members_gpu precipitation_resident_gpu
precipitation_temporal_gpu settling_gpu shared_height_gpu shared_height_query shared_height_vector
shared_height_w_gpu surface_flux_temporal_gpu temporal_gpu validation_etex vertical_gpu""".split()
# These create and release many short contexts on the hardware adapter.
STARVED = {"temporal_gpu": [], "cpu_gpu_comparison": ["cpu_gpu_advection", "cpu_gpu_hanna"],
           "integration": ["scientific_invariants", "species_nuclide", "deposition_decay"]}
STARVED_PROCESSES = 6
CORES = [0x4, 0x10, 0x40, 0x100]


def plan(name):
    """Yield (label, build, target, probe options, test arguments)."""
    if name == "counts":
        for target in TARGETS:
            yield f"{target}.base.serial", "base", target, [], SERIAL
            yield f"{target}.kept.serial", "kept", target, [], SERIAL
            yield f"{target}.kept.default", "kept", target, [], []
        return
    for run in range(STARVED_PROCESSES):
        for target, selection in STARVED.items():
            for build in ("base", "kept"):
                yield f"{target}.{build}.starved.{run}", build, target, ["--spin", "1"], selection + SERIAL


def measure(job, core, options):
    label, build, target, probe, arguments = job
    exe = pathlib.Path(getattr(options, build)) / f"{target}.exe"
    out = pathlib.Path(options.out) / label
    affinity = ["--affinity", hex(core)] if probe else []
    subprocess.run([sys.executable, str(HERE / "start_probe.py"), "--exe", str(exe), "--out", str(out),
                    "--timeout", str(options.timeout), *probe, *affinity, "--", *arguments],
                   check=True, stdout=subprocess.DEVNULL)
    record = json.loads(pathlib.Path(f"{out}.json").read_text(encoding="utf-8"))
    kinds = collections.Counter(r["function"] if r["valid"] else "<invalid>" for r in record["records"])
    log = pathlib.Path(f"{out}.log").read_text(encoding="utf-8", errors="replace")
    row = {"label": label, "exit": record["exit"], "tests_ok": log.count("... ok"),
           "tests_failed": log.count("... FAILED"),
           "devices": kinds[DEVICE_WORKER],
           "low_priority_workers": kinds[LOW_PRIORITY_WORKER] + kinds["<invalid>"],
           "invalid_start_objects": kinds["<invalid>"],
           "crash": record["crash"] and record["crash"]["address"],
           "exe_sha256": hashlib.sha256(exe.read_bytes()).hexdigest()}
    print(*list(row.values())[:-1], flush=True)
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for name in ("--base", "--kept", "--out"):
        parser.add_argument(name, required=True)
    parser.add_argument("--plan", choices=("counts", "starved"), required=True)
    parser.add_argument("--timeout", type=int, default=240)
    options = parser.parse_args()
    pathlib.Path(options.out).mkdir(parents=True, exist_ok=True)
    jobs = collections.deque(plan(options.plan))

    def worker(core):
        rows = []
        while jobs:
            try:
                rows.append(measure(jobs.popleft(), core, options))
            except IndexError:
                break
        return rows

    with concurrent.futures.ThreadPoolExecutor(len(CORES)) as pool:
        rows = [row for part in pool.map(worker, CORES) for row in part]
    rows.sort(key=lambda row: row["label"])
    pathlib.Path(options.out, f"{options.plan}.json").write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
