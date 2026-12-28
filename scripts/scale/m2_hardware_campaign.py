#!/usr/bin/env python3
"""Run and judge the common hardware campaign of #573, #618, #662 and #663.

``docs/benchmarks/m2-hardware-campaign.md`` owns the question, the criteria and the stop rules. This tool
starts the frozen workloads in the registered order, one process each, and checks every receipt.

  run        all series on the hardware; writes ``summary.json`` and fails unless every series is complete
  evaluate   judge the records of an earlier ``run`` again

A series ends at its first failure and the others go on. Nothing is repeated or left out silently.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
WORKLOADS = ROOT / "fixtures/scale"
ENVIRONMENT = {"FLEXPART_GPU_PROFILE": "0", "FLEXPART_GPU_PBL_CPU": "0", "FLEXPART_GPU_VALIDATION": "0",
               "FLEXPART_GPU_COMPACTION": "0", "FLEXPART_GPU_SOFTWARE": "0", "WGPU_BACKEND": "vulkan"}
DATASET_SHA256 = "6a4cdf9747a76dfbc00333ccd53c26a6c2b1300ca25a4878f5dcdafa2c81a2f1"
SPREAD = {"particles": "d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3",
          "ledger": "8a01c69f13ca2c109743ac11204debec7d52cb120e69fed5a981107716dba299"}
POINT = {"particles": "77cd286b7340eecc028b37c88218163d719d0862654597a575d4b65e473335fb",
         "ledger": "448febf35759fc4cd65dba556aa311838aa5e9165512b657eca3f8bc0be2f277"}
PROCESS_LIMIT_S = 300
LARGEST_SAMPLE_GAP_MS = 100.0
BUILD_PROGRAMS = ("cargo.exe", "rustc.exe", "link.exe", "m1-scale-run.exe")


def arm(name, expected, batches, hits=None, workers=None):
    """One frozen workload with the results, partition and counters that every run of it must have."""
    return {"workload": f"deterministic-stage-b-{name}-v1.json", "batches": batches, "hits": hits,
            "workers": workers} | expected


ARMS = {
    "663-conservative": arm("spread-663-conservative", SPREAD, 2),
    "663-phase-aware": arm("spread-663-phase-aware", SPREAD, 1),
    "573-synchronous": arm("point-573-synchronous", POINT, 1),
    "573-lookahead": arm("point-573-lookahead", POINT, 1, workers=7),
    "618-direct": arm("spread", SPREAD, 1),
    "618-indexed": arm("spread-618-cell-index", SPREAD, 1),
    "662-reference": arm("spread-662-reference", SPREAD, 3),
    "662-host-cache": arm("spread-662-host-cache", SPREAD, 3, hits=18),
    "662-lookahead": arm("spread-662-lookahead", SPREAD, 3, workers=21),
    "662-both": arm("spread-662-both", SPREAD, 3, hits=18, workers=7),
    "combined": arm("spread-m2-combined", SPREAD, 3, hits=18, workers=7),
    "combined-phase-aware": arm("spread-m2-combined-phase-aware", SPREAD, 3, hits=18, workers=7),
}
R, H, L, B, C = "662-reference", "662-host-cache", "662-lookahead", "662-both", "combined"
A, P = "663-conservative", "663-phase-aware"
S, W = "573-synchronous", "573-lookahead"
D, I = "618-direct", "618-indexed"
# The first series also reads every weather file once, so no timed process starts with a cold file cache.
SERIES = {
    "phase-aware-663": {"sampled": True, "order": [A, P, P, A]},
    "lookahead-573": {"sampled": False, "order": [S, W, W, S, S, W]},
    "cell-index-618": {"sampled": False, "order": [D, I, I, D, D, I]},
    "weather-662": {"sampled": False, "order": [R, H, L, B, C, C, B, L, H, R, R, H, L, B, C]},
    # The sampler needs processor time, so these processes are no part of a timed series.
    "memory": {"sampled": True, "order": [S, W, D, I, R, H, L, B, C, "combined-phase-aware"]},
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=1, allow_nan=False)
        stream.write("\n")


class DeviceMemory:
    """Dedicated and shared device memory of one process, read directly from the Windows counters.

    ``Get-Counter`` of the older sampler needs one second for a value. A query here needs less than 5 ms.
    """
    COUNTERS = (r"\GPU Process Memory(*)\Dedicated Usage", r"\GPU Process Memory(*)\Shared Usage")
    LARGE, MORE_DATA = 0x400, 0x800007D2

    class Item(ctypes.Structure):
        _fields_ = [("name", ctypes.c_wchar_p), ("status", ctypes.c_uint32), ("value", ctypes.c_longlong)]

    def __init__(self, pid):
        self.pdh, self.prefix = ctypes.WinDLL("pdh"), f"pid_{pid}_"
        self.query, self.counters = ctypes.c_void_p(), []
        require(self.pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.query)) == 0, "no performance query")
        for path in self.COUNTERS:
            counter = ctypes.c_void_p()
            require(self.pdh.PdhAddEnglishCounterW(self.query, path, 0, ctypes.byref(counter)) == 0, path)
            self.counters.append(counter)

    def read(self):
        """Bytes [dedicated, shared], or None while the process has no device memory."""
        if self.pdh.PdhCollectQueryData(self.query) != 0:
            return None
        values = [self._sum(counter) for counter in self.counters]
        return None if None in values else values

    def _sum(self, counter):
        size, count = ctypes.c_uint32(0), ctypes.c_uint32(0)
        for _ in range(4):  # the number of instances can grow between two calls
            buffer = ctypes.create_string_buffer(size.value) if size.value else None
            status = self.pdh.PdhGetFormattedCounterArrayW(
                counter, self.LARGE, ctypes.byref(size), ctypes.byref(count), buffer) & 0xFFFFFFFF
            if status == 0 and buffer:
                items = ctypes.cast(buffer, ctypes.POINTER(self.Item))
                own = [items[i].value for i in range(count.value)
                       if items[i].status in (0, 1) and items[i].name.startswith(self.prefix)]
                return sum(own) if own else None
            if status != self.MORE_DATA:
                return None
        return None

    def close(self):
        self.pdh.PdhCloseQuery(self.query)


def sample(process, reader):
    """Sampled peaks until the process ends, with the largest time between two samples."""
    peaks, count, gap, last = [0, 0], 0, 0.0, None
    while process.poll() is None:
        values = reader.read()
        now = time.perf_counter()
        if values:
            peaks = [max(pair) for pair in zip(peaks, values)]
            count, gap = count + 1, max(gap, (now - last) * 1e3 if last else 0.0)
            last = now
        time.sleep(0.02)
    return {"samples": count, "largest_gap_ms": gap, "dedicated_peak_bytes": peaks[0],
            "shared_peak_bytes": peaks[1]}


def running_builds():
    listing = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True).stdout
    names = {line.split('","')[0].strip('"').lower() for line in listing.splitlines() if line}
    return sorted(names.intersection(BUILD_PROGRAMS))


def execute(program, dataset, name, folder, sampled):
    """One process of one arm. Returns its record; the receipt is judged by ``check``."""
    require(not running_builds(), f"another build or simulation is running: {running_builds()}")
    environment = {k: v for k, v in os.environ.items() if not k.startswith("FLEXPART_GPU_")} | ENVIRONMENT
    command = [*program, "simulate", str(WORKLOADS / ARMS[name]["workload"]), str(dataset), str(folder / "run")]
    folder.mkdir()
    memory = {}
    with (folder / "run.log").open("xb") as log:
        process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=environment, cwd=ROOT)
        limit = threading.Timer(PROCESS_LIMIT_S, process.kill)
        limit.start()
        try:
            if sampled:
                reader = DeviceMemory(process.pid)
                memory = sample(process, reader)
                reader.close()
            code = process.wait()
        finally:
            limit.cancel()
            if process.poll() is None:
                process.kill()
    return {"arm": name, "exit_code": code, "sampled": sampled, "device_memory": memory}


def check(record, receipt):
    """The values of a valid run. Any other result, plan or counter is an error."""
    name, expected = record["arm"], ARMS[record["arm"]]
    require(record["exit_code"] == 0, f"{name}: exit code {record['exit_code']}")
    require(receipt is not None and receipt["state"] == "COMPLETE", f"{name}: no complete receipt")
    adapter = receipt["adapter"]
    require(adapter["adapter_class"] == "hardware_gpu" and adapter["backend"] == "vulkan", f"{name}: {adapter}")
    found = {"particles": receipt["final_particles"]["sha256"], "ledger": receipt["ledger"]["sha256"],
             "batches": receipt["cohort_execution"]["batches"], "preparations": receipt["weather"]["preparations"],
             "dataset": receipt["dataset"]["identity"]["dataset_sha256"]}
    wanted = {"particles": expected["particles"], "ledger": expected["ledger"], "batches": expected["batches"],
              "preparations": 9 * expected["batches"], "dataset": DATASET_SHA256}
    require(found == wanted, f"{name}: {found} instead of {wanted}")
    cache, ahead = receipt.get("weather_host_cache"), receipt.get("weather_lookahead")
    require((cache is None) == (expected["hits"] is None), f"{name}: host cache")
    require((ahead is None) == (expected["workers"] is None), f"{name}: lookahead")
    if cache:
        total = cache["statistics"]["total"]
        counted = [total["hits"], total["over_budget"], total["evictions"], cache["statistics"]["held_bytes"]]
        require(counted == [expected["hits"], 0, 0, 535_605_048], f"{name}: host cache {counted}")
    if ahead:
        counted = [ahead["statistics"][key] for key in ("started", "taken", "cancelled", "over_budget")]
        require(counted == [expected["workers"]] * 2 + [0, 0], f"{name}: lookahead {counted}")
    resources, memory = receipt["workload"]["resources"], receipt["memory"]
    budget = resources["gpu_budget_bytes"]
    require(memory["device_allocator_peak"]["reserved_bytes"] <= budget, f"{name}: device budget")
    require(memory["host_peak_resident_bytes"] <= resources["host_budget_bytes"], f"{name}: host budget")
    if record["sampled"]:
        sampled = record["device_memory"]
        require(sampled["samples"] > 0, f"{name}: no device memory sampled")
        require(sampled["dedicated_peak_bytes"] <= budget, f"{name}: dedicated device memory {sampled}")
        require(sampled["largest_gap_ms"] <= LARGEST_SAMPLE_GAP_MS, f"{name}: sampled too rarely {sampled}")
    stages = receipt["timing"]["stages_ms"]
    return {"process_wall_ms": receipt["process_wall_ms"], "model_wall_ms": receipt["timing"]["model_wall_ms"],
            "transport_ms": stages["transport_with_ledger_readback"], "weather_ms": stages["weather"],
            "overlapped_ms": ahead["overlapped_ms"] if ahead else None,
            "planned_device_peak_bytes": memory["planned_device_peak_bytes"],
            "allocator": memory["device_allocator_peak"],
            "host_peak_resident_bytes": memory["host_peak_resident_bytes"],
            "identity": [receipt["executable_sha256"], adapter]}


def ratio(runs, candidate, reference, value):
    """Medians, all values and their quotient. Below 1 the candidate is shorter."""
    sides = {name: [run["values"][value] for run in runs if run["arm"] == name] for name in (candidate, reference)}
    medians = {name: statistics.median(values) for name, values in sides.items()}
    return {"value": value, "candidate": candidate, "reference": reference, "all": sides, "medians": medians,
            "quotient": medians[candidate] / medians[reference]}


def judge(series):
    """Registered criteria for complete series only. An incomplete one decides nothing."""
    def complete(name):
        return series[name]["state"] == "COMPLETE" and series[name]["runs"]

    decisions = {name: {"state": "UNDECIDED", "reason": "incomplete series"} for name in ("573", "618", "662", "663")}
    combined = {"state": "UNDECIDED", "reason": "incomplete series"}
    if runs := complete("lookahead-573"):
        result = ratio(runs, W, S, "process_wall_ms")
        overlap = all(run["values"]["overlapped_ms"] > 0 for run in runs if run["arm"] == W)
        passed = result["quotient"] <= 0.95 and overlap
        decisions["573"] = {"state": "PASS" if passed else "REJECTED", "overlap_in_every_run": overlap} | result
    if runs := complete("cell-index-618"):
        result = ratio(runs, I, D, "transport_ms")
        decisions["618"] = {"state": "PASS" if result["quotient"] <= 0.90 else "REJECTED"} | result
    if runs := complete("weather-662"):
        result = ratio(runs, H, R, "process_wall_ms")
        decisions["662"] = {"state": "PASS" if result["quotient"] <= 0.95 else "REJECTED"} | result
        pairs = ((L, R), (B, R), (C, R), (B, H), (B, L), (C, B))
        combined = {"state": "REPORTED", "threshold": None,
                    "comparisons": [ratio(runs, *pair, "process_wall_ms") for pair in pairs]
                    + [ratio(runs, C, B, "transport_ms")]}
    if complete("phase-aware-663"):
        decisions["663"] = {"state": "PASS", "scope": "part 2 only; part 1 is a separate test"}
    return {"decisions": decisions, "combined": combined}


def evaluate(output):
    """Check all records of ``output`` in the registered order."""
    series, identities = {}, []
    for name, plan in SERIES.items():
        runs, failure = [], None
        for index, planned in enumerate(plan["order"]):
            folder = output / f"{name}-{index + 1:02}-{planned}"
            try:
                record = json.loads((folder / "record.json").read_text(encoding="utf-8"))
                require((record["arm"], record["sampled"]) == (planned, plan["sampled"]), f"{folder.name}: other arm")
                path = folder / "run/receipt.json"
                receipt = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
                values = check(record, receipt)
                identities.append(values.pop("identity"))
                require(identities[-1] == identities[0], f"{folder.name}: another program or adapter")
            except (OSError, ValueError, KeyError, TypeError) as error:
                failure = f"{folder.name}: {type(error).__name__}: {error}"
                break
            runs.append({"arm": planned, "values": values, "device_memory": record["device_memory"],
                         "receipt_sha256": digest(path)})
        series[name] = {"state": "INCOMPLETE" if failure else "COMPLETE", "failure": failure, "runs": runs}
    program, adapter = identities[0] if identities else (None, None)
    return {"schema": "flexpart-gpu.m2-hardware-campaign.v1", "executable_sha256": program, "adapter": adapter,
            "complete": all(entry["state"] == "COMPLETE" for entry in series.values()), "series": series,
            } | judge(series)


def campaign(program, dataset, output, lock):
    """Hold the measurement lock and start every process of every series."""
    output.mkdir()
    lock.mkdir()  # fails if another campaign holds it
    try:
        (lock / "owner.txt").write_text(f"m2_hardware_campaign.py pid {os.getpid()} {output}\n", encoding="utf-8")
        for name, plan in SERIES.items():
            for index, planned in enumerate(plan["order"]):
                folder = output / f"{name}-{index + 1:02}-{planned}"
                print(folder.name, flush=True)
                try:
                    record = execute(program, dataset, planned, folder, plan["sampled"])
                    write_json(folder / "record.json", record)
                    path = folder / "run/receipt.json"
                    check(record, json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    print(f"series {name} ends: {error}", flush=True)
                    break
    finally:
        (lock / "owner.txt").unlink(missing_ok=True)
        lock.rmdir()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("run")
    start.add_argument("program", type=Path, help="m1-scale-run, release build with the feature eccodes")
    start.add_argument("dataset", type=Path, help="dataset.json of m1-scale-b")
    start.add_argument("output", type=Path, help="new folder")
    commands.add_parser("evaluate").add_argument("output", type=Path)
    args = parser.parse_args()
    if args.command == "run":
        lock = Path(os.environ["FLEXPART_DATA_ROOT"]) / "Target/gpu-measurement.lock"
        campaign([str(args.program.resolve(strict=True))], args.dataset.resolve(strict=True), args.output, lock)
    summary = evaluate(args.output)
    if args.command == "run":
        write_json(args.output / "summary.json", summary)
    print(json.dumps({key: summary[key] for key in ("complete", "decisions", "combined")}, indent=1))
    return 0 if summary["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
