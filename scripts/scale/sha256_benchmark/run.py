"""Run the SHA-256 benchmark of #587 in separate processes and combine the reports.

    python run.py run <program> <prepared folder> <new folder> [--processes 3] [--lock DIR] [--synthetic]
    python run.py report <new receipt> <folder> --machine TEXT --revision SHA

`run` waits for the lock directory and for the end of other builds and measurements. It repeats a
process during which one of them started, or with much CPU load of other programs, and keeps the
rejected report under another name.
"""

import argparse
import hashlib
import json
import os
import ssl
import statistics
import subprocess
import sys
import time
from pathlib import Path

PARTS = ["file", "snapshot", "motion", "uv_lanes", "w_lanes"]
RIVALS = ("cargo.exe", "rustc.exe", "link.exe", "cl.exe", "m1", "flexpart", "sha256-benchmark")
MAX_BACKGROUND = 0.10  # CPU time of other programs, as a share of all threads
ATTEMPTS = 12


def rivals():
    if os.name != "nt":
        return []
    text = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, errors="replace")
    names = {line.split('","')[0].strip('"').lower() for line in text.stdout.splitlines()}
    return sorted(name for name in names if name.startswith(RIVALS))


def busy_seconds():
    """CPU time of all programs, without the idle time [s]."""
    if os.name == "nt":
        import ctypes

        times = (ctypes.c_uint64 * 3)()
        pointers = [ctypes.byref(times, 8 * i) for i in range(3)]
        assert ctypes.windll.kernel32.GetSystemTimes(*pointers)
        idle, kernel, user = times
        return (kernel + user - idle) * 1e-7
    fields = [int(v) for v in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:9]]
    return (sum(fields) - fields[3] - fields[4]) / os.sysconf("SC_CLK_TCK")


def openssl(path):
    """OpenSSL of Python on one file, a second independent implementation."""
    data = path.read_bytes()
    seconds = []
    for _ in range(5):
        start = time.perf_counter()
        digest = hashlib.sha256(data).hexdigest()
        seconds.append(time.perf_counter() - start)
    return {"version": ssl.OPENSSL_VERSION, "sha256": digest, "bytes": len(data),
            "wall_s": sorted(seconds[1:])}


def wait_until_quiet():
    quiet = 0
    while quiet < 4:
        quiet = 0 if rivals() else quiet + 1
        time.sleep(5)


def run(a):
    a.output.mkdir(parents=True)
    preparation = json.loads((a.prepared / "preparation.json").read_text())
    first = sorted(s for s in preparation["members"] if s >= "1994102318")[0]
    file = a.prepared / "members" / first / preparation["bundle"]["file"]
    command = [str(a.program), str(a.prepared)]
    for number in range(a.processes):
        for attempt in range(ATTEMPTS):
            while a.lock:
                try:
                    a.lock.mkdir()
                    break
                except FileExistsError:
                    time.sleep(10)
            try:
                wait_until_quiet()
                report = a.output / f"{number}.json"
                start, busy = time.monotonic(), busy_seconds()
                child = subprocess.Popen([*command, str(report)] + ["--synthetic"] * a.synthetic)
                seen = set()
                while child.poll() is None:
                    seen |= {n for n in rivals() if not n.startswith("sha256-benchmark")}
                    time.sleep(3)
                if child.returncode:
                    sys.exit(f"process {number} failed with {child.returncode}")
                wall = time.monotonic() - start
                # The program has one thread, so it can use at most its wall time.
                background = max(0.0, busy_seconds() - busy - wall) / (wall * os.cpu_count())
                result = json.loads(report.read_text())
                result["conditions"] = {"rivals": sorted(seen), "background_share": background,
                                        "process_wall_s": wall, "attempt": attempt}
                result["openssl"] = openssl(file)
                report.write_text(json.dumps(result))
            finally:
                if a.lock:
                    a.lock.rmdir()
            print(number, attempt, result["conditions"], flush=True)
            if not seen and background <= MAX_BACKGROUND:
                break
            report.rename(a.output / f"{number}-rejected-{attempt}.json")
        else:
            sys.exit(f"no quiet run in {ATTEMPTS} attempts")


def spread(values):
    return {"median": statistics.median(values), "min": min(values), "max": max(values)}


def process_summary(report):
    """Seconds for all nine analyses, median of the repetitions."""
    names = sorted({row["implementation"] for row in report["rows"]})
    result = {}
    for name in names:
        passes = {}
        for row in report["rows"]:
            if row["implementation"] == name:
                total = passes.setdefault(row["repetition"], dict.fromkeys([*PARTS, "cpu"], 0.0))
                for part in PARTS:
                    total[part] += row["wall_s"][part]
                total["cpu"] += row["cpu_s"]
        for total in passes.values():
            total["sum"] = sum(total[part] for part in PARTS)
        keys = next(iter(passes.values()))
        result[name] = {k: statistics.median(p[k] for p in passes.values()) for k in keys}
    return result


def report(a):
    paths = sorted(p for p in a.folder.glob("*.json") if p.stem.isdigit())
    reports = [json.loads(p.read_text()) for p in paths]
    if len(reports) < 3:
        sys.exit("three processes are needed")
    first = reports[0]
    if any(r["digests"] != first["digests"] or r["synthetic"] != first["synthetic"] for r in reports):
        sys.exit("the processes have different digests")
    summaries = [process_summary(r) for r in reports]
    size = first["bytes_per_analysis"]["file"]
    chunks = {}
    for r in reports:
        for row in r["chunks"]:
            chunks.setdefault(row["implementation"], {}).setdefault(str(row["chunk_bytes"]), []).append(row["wall_s"])
    speed = [r["openssl"]["bytes"] / 1e6 / statistics.median(r["openssl"]["wall_s"]) for r in reports]
    receipt = {
        "schema": "flexpart-gpu.sha256-benchmark-587.receipt.v1", "issue": 587,
        "machine": a.machine, "revision": a.revision, "processes": len(reports),
        "synthetic": first["synthetic"], "os": first["os"], "cpu_features": first["cpu_features"],
        "frozen_identities_checked": first["frozen_identities_checked"],
        "bytes_per_analysis": first["bytes_per_analysis"],
        "statistic": "seconds for nine analyses: median of the repetitions of a process, then median, minimum and maximum of the processes",
        "seconds": {n: {k: spread([s[n][k] for s in summaries]) for k in summaries[0][n]} for n in summaries[0]},
        "chunk_mb_per_s": {} if not chunks else {n: {c: size / 1e6 / statistics.median(v) for c, v in by.items()}
                                                for n, by in chunks.items() if n != "no_hash"},
        "openssl_of_python": {"version": first["openssl"]["version"], "file_mb_per_s": spread(speed)},
        "allocations": first["allocations"], "digests": first["digests"],
        "conditions": [r["conditions"] for r in reports],
        "raw_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths},
    }
    with a.receipt.open("x", newline="\n") as file:
        file.write(json.dumps(receipt, indent=1) + "\n")
    base = receipt["seconds"]["sha2_010"]["sum"]["median"]
    for name, row in receipt["seconds"].items():
        cells = " ".join(f"{k} {v['median']:.3f} ({v['min']:.3f}-{v['max']:.3f})" for k, v in row.items())
        print(f"{name:14}{base / row['sum']['median']:.2f}x {cells}")
    for name, row in receipt["chunk_mb_per_s"].items():
        print(f"{name:14}", " ".join(f"{c}: {v:.0f}" for c, v in row.items()), "MB/s")
    print("openssl", receipt["openssl_of_python"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    p = commands.add_parser("run")
    p.add_argument("program", type=Path)
    p.add_argument("prepared", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--processes", type=int, default=3)
    p.add_argument("--lock", type=Path)
    p.add_argument("--synthetic", action="store_true")
    p.set_defaults(call=run)
    p = commands.add_parser("report")
    p.add_argument("receipt", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--machine", required=True)
    p.add_argument("--revision", required=True)
    p.set_defaults(call=report)
    a = parser.parse_args()
    a.call(a)


if __name__ == "__main__":
    main()
