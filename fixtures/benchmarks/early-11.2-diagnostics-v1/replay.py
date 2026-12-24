"""Replay the two registered early benchmark workloads as separate timing series."""
import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import time

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT / "scripts"))
from check_corpus_reference_11_2 import audit_benchmark_case, audit_shared_inputs
from oracle_ci_images import locked_image
from write_oracle_run_manifest import (
    digest, provenance, qualified_meteo, release, release_container,
    resolve_reference, require_environment_build, tree_hashes,
)

GPU_ENV = {
    "WGPU_BACKEND": "vulkan",
    "FLEXPART_GPU_PROFILE": "1",
    "FLEXPART_GPU_PBL_CPU": "0",
    "FLEXPART_GPU_VALIDATION": "0",
    "FLEXPART_GPU_COMPACTION": "0",
    "FLEXPART_GPU_SOFTWARE": "0",
}
GPU_MANIFEST = ROOT / "fixtures/benchmarks/early-11.1-v2.json"
ORIGINAL_MANIFEST = ROOT / "fixtures/benchmarks/early-11.2-oracle-v1.json"
ARCHIVE = ORIGINAL_MANIFEST.with_name("early-11.2-oracle-v1-receipts")
REVISION = "926c4a9d9fc234dea351bf8ce1880fe244241f02"
ORACLE_TIMER = """
import json, os, resource, subprocess, time
start = time.perf_counter()
result = subprocess.run(['/oracle-build/FLEXPART'])
seconds = time.perf_counter() - start
with open('/run-case/model-timing.json', 'x') as out:
    json.dump({'model_wall_seconds': seconds, 'returncode': result.returncode,
               'child_peak_rss_kib': resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss,
               'container_logical_cpus': len(os.sched_getaffinity(0))}, out)
raise SystemExit(result.returncode)
"""


def load(path):
    return json.loads(path.read_bytes())


def save(path, data):
    with path.open("x", encoding="utf-8") as file:
        json.dump(data, file, indent=2, allow_nan=False)
        file.write("\n")


def utc():
    return datetime.now(timezone.utc).isoformat()


def host_peak(process):
    if os.name != "nt":
        return None
    class ProcessMemory(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
            (field, ctypes.c_size_t) for field in (
                "peak_working_set", "working_set", "peak_paged", "paged",
                "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile",
            )
        ]
    counters = ProcessMemory()
    counters.cb = ctypes.sizeof(counters)
    query = ctypes.windll.psapi.GetProcessMemoryInfo
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessMemory), wintypes.DWORD]
    return int(counters.peak_working_set) if query(
        int(process._handle), ctypes.byref(counters), counters.cb
    ) else None


def timed(command, directory, env=None, sample_gpu=False):
    started = utc()
    with (directory / "execution.log").open("xb") as log:
        telemetry = None
        if sample_gpu:
            telemetry_log = (directory / "nvidia-smi.csv").open("xb")
            telemetry = subprocess.Popen([
                "nvidia-smi", "--query-gpu=timestamp,index,utilization.gpu,memory.used,clocks.gr,clocks.mem,temperature.gpu",
                "--format=csv", "--loop-ms=1000",
            ], stdout=telemetry_log, stderr=subprocess.STDOUT)
        try:
            start = time.perf_counter()
            with subprocess.Popen(command, env=env, stdout=log, stderr=subprocess.STDOUT) as child:
                status = child.wait()
                wall = time.perf_counter() - start
                peak = host_peak(child) if sample_gpu else None
        finally:
            if telemetry:
                telemetry.terminate()
                telemetry.wait()
                telemetry_log.close()
    return {"start_utc": started, "end_utc": utc(), "process_wall_seconds": wall,
            "returncode": status, "host_peak_working_set_bytes": peak}


def candidate(executable, directory, count):
    report_path = directory / "candidate.json"
    result = timed([str(executable), str(GPU_MANIFEST), str(count), str(report_path)],
                   directory, {**os.environ, **GPU_ENV}, sample_gpu=True)
    save(directory / "process-timing.json", result)
    if result["returncode"] != 0:
        raise ValueError(f"GPU exit {result['returncode']}; see execution.log")
    raw = load(report_path)
    if (raw["particles"] != count or raw["measured_steps"] != 12 or raw["dt_seconds"] != 300
            or raw["adapter"]["backend"].lower() != "vulkan"
            or raw["adapter"]["adapter_class"] != "hardware_gpu"
            or raw["manifest_sha256"] != digest(GPU_MANIFEST)
            or raw["particle_output_sha256"] != digest(report_path.with_suffix(".particles.bin"))):
        raise ValueError("unexpected GPU workload, adapter or output")
    return {**result, "report_sha256": digest(report_path),
            **{name: value for name, value in raw.items()
               if name not in ("normalized_sources",)}}


def original(directory, count, source_run, image, metadata, weather, selection):
    shutil.copytree(source_run / "options", directory / "options")
    (directory / "output").mkdir()
    (directory / "pathnames").write_bytes(
        b"./options/\n./output/\n/oracle-meteo/\n/oracle-meteo/AVAILABLE\n============================================\n"
    )
    case = ARCHIVE / f"case-{count}.json"
    audit_benchmark_case(ROOT / load(ORIGINAL_MANIFEST)["case"], case, count,
                         directory / "options", ROOT / "fixtures/corpus/fortran/ADV-ANA-001")
    profile = load(selection.manifest_path)["execution_profile"]
    command = release_container(image["image_id"], [
        (ROOT, "/repo", True), (weather, "/oracle-meteo", True),
        (metadata.parent / "artifacts", "/oracle-build", True), (directory, "/run-case", False),
    ], "/run-case", ["bash", "-euc", """
python3 /repo/scripts/write_oracle_run_manifest.py check-runtime-profile --oracle-manifest "$1" > runtime-profile.json
exec python3 -c "$2"
""", "--", "/repo/" + selection.manifest_path.relative_to(ROOT).as_posix(), ORACLE_TIMER],
        profile["runtime_environment"])
    timing = timed(command, directory)
    save(directory / "process-timing.json", timing)
    if timing["returncode"] != 0:
        raise ValueError(f"Original exit {timing['returncode']}; see execution.log")
    log = (directory / "execution.log").read_text(errors="replace")
    observed = [tuple(map(int, row)) for row in re.findall(
        r"Time:\s*(\d+) seconds\. Total spawned:\s*(\d+) alive:\s*(\d+) terminated:\s*(\d+)", log)]
    if ("CONGRATULATIONS" not in log or selection.pinned_commit not in log
            or "turbulence switched off" not in log
            or observed != [(0, 0, 0, 0)] + [(step * 300, count, count, 0) for step in range(1, 13)]):
        raise ValueError("original markers or particle census failed")
    start = time.perf_counter()
    with (directory / "decode.log").open("xb") as stream:
        subprocess.run([sys.executable, "scripts/corpus/decode_oracle_output.py", "--raw-dir",
                        str(directory / "output"), "--releases", str(directory / "options/RELEASES"),
                        "--output", str(directory / "oracle-summary.json")],
                       stdout=stream, stderr=subprocess.STDOUT, check=True)
    decode_seconds = time.perf_counter() - start
    decoded = load(directory / "oracle-summary.json")
    if decoded["release_mass_kg"] != count or decoded["file_count"] != 2:
        raise ValueError("unexpected original release mass or output cadence")
    phase_names = {"read_wind_seconds": r"Read wind fields:", "timemanager_seconds": r"Timemanager:",
                   "first_timestep_seconds": r"first timestep:", "write_particle_seconds": r"Write particle files:",
                   "reported_total_seconds": r"Total running time:"}
    phases = {}
    for key, pattern in phase_names.items():
        match = re.search(pattern + r"\s*([\d.Ee+-]+)\s+seconds", log)
        phases[key] = float(match[1]) if match else None
    model = load(directory / "model-timing.json")
    return {**timing, **model, **phases, "decode_seconds_after_model": decode_seconds,
            "particle_census": observed, "runtime_profile": load(directory / "runtime-profile.json"),
            "decoded_mass_kg": decoded["release_mass_kg"], "decoded_concentration_files": decoded["file_count"],
            "nominal_particle_steps_per_model_second": count * 12 / model["model_wall_seconds"],
            "simulated_time_per_model_second": 3600 / model["model_wall_seconds"],
            "case_sha256": digest(case), "options": tree_hashes(directory / "options"),
            "pathnames_sha256": digest(directory / "pathnames"),
            "outputs": tree_hashes(directory / "output"),
            "decoded_output_sha256": digest(directory / "oracle-summary.json"),
            "execution_log_sha256": digest(directory / "execution.log")}


def summarize(rows, key):
    values = [row[key] for row in rows if row["status"] == "completed" and row[key] is not None]
    return ({"median": statistics.median(values), "min": min(values), "max": max(values),
             "sample_stdev": statistics.stdev(values) if len(values) > 1 else None}
            if values else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive-data", required=True, type=Path)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--build-status", required=True, type=Path)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--repetitions", type=int, default=3, choices=(3, 5))
    args = parser.parse_args()
    args.output = args.output.resolve()
    archive_data = args.archive_data.resolve()
    executable = args.candidate.resolve()
    selection = resolve_reference(root=ROOT)
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != REVISION:
        raise ValueError("wrong candidate revision")
    subprocess.run(["git", "diff", "--quiet", "HEAD", "--"], check=True)
    status = load(args.build_status)
    metadata = Path(status["metadata"])
    build = load(metadata)
    image = locked_image(ROOT, "fortran", pull=False, environment=selection.environment)
    identity = release.release_identity(ROOT, selection, args.checkout, image, release.toolchain_identity(image["image_id"]))
    if build["identity"] != identity or not release.valid_release(metadata.parent, identity):
        raise ValueError("invalid pinned build")
    require_environment_build(selection, build)
    weather, _ = qualified_meteo(ROOT, ROOT / "fixtures/corpus/fortran/ADV-ANA-001",
                                  image["image_id"], selection.environment)
    if args.prepare_only:
        print(weather)
        return
    args.output.mkdir()
    history = load(ORIGINAL_MANIFEST)
    if history["predecessor"]["sha256"] != digest(GPU_MANIFEST):
        raise ValueError("changed candidate workload")
    inputs = {}
    for count in history["particle_counts"]:
        retained = archive_data / f"n{count}-rep1"
        manifest = load(ARCHIVE / retained.name / "run_manifest.json")
        provenance.verify_manifest_integrity(manifest)
        audit_shared_inputs(manifest, retained / "options", archive_data.parent.parent.parent / "oracle-cache/meteo")
        # Weather is regenerated under the active toolchain. Distinguish the old
        # and new GRIB bytes even if the normalized profile was reused.
        inputs[count] = retained
    executable_hash = digest(executable)
    save(args.output / "identity.json", {
        "schema": "flexpart-gpu.early-baseline-diagnostics.v1", "scientific_verdict": "NON_COMPARABLE", "speedup": None,
        "candidate_revision": REVISION, "candidate_executable_sha256": executable_hash,
        "candidate_manifest_sha256": digest(GPU_MANIFEST), "candidate_env": GPU_ENV,
        "original_workload_sha256": digest(ORIGINAL_MANIFEST), "original_revision": selection.pinned_commit,
        "original_environment": selection.environment, "original_image": image,
        "original_reference_manifest_sha256": selection.manifest_sha256,
        "original_build_sha256": digest(metadata), "original_build": build,
        "original_weather": tree_hashes(weather), "original_options_source": "archived #324 per-size deck",
        "sample_count": args.repetitions,
    })
    all_rows = []
    for count, retained in inputs.items():
        for index in range(args.repetitions + 1):
            order = ("gpu", "original") if index % 2 == 0 else ("original", "gpu")
            for arm in order:
                row = {"arm": arm, "particles": count, "repetition": index, "warmup": index == 0}
                directory = args.output / f"{arm}-{count}-{index}"
                directory.mkdir()
                try:
                    details = (candidate(executable, directory, count) if arm == "gpu" else
                               original(directory, count, retained, image, metadata, weather, selection))
                    row.update(status="completed", **details)
                except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
                    row.update(status="failed", error=str(error))
                all_rows.append(row)
                save(directory / "receipt.json", row)
                print(directory.name, row["status"], row.get("process_wall_seconds", row.get("error")), flush=True)
    if (digest(executable) != executable_hash or not release.valid_release(metadata.parent, identity)
            or release.verify_release(selection, args.checkout) != identity["source"]):
        raise ValueError("a pinned executable or source changed")
    summary = {}
    for arm, keys in {
        "gpu": ("process_wall_seconds", "measured_wall_seconds", "invariant_audit_seconds",
                "particle_steps_per_second", "simulated_time_wall_ratio", "host_peak_working_set_bytes"),
        "original": ("process_wall_seconds", "model_wall_seconds", "timemanager_seconds",
                     "nominal_particle_steps_per_model_second", "simulated_time_per_model_second", "child_peak_rss_kib"),
    }.items():
        for count in inputs:
            rows = [row for row in all_rows if row["arm"] == arm and row["particles"] == count and not row["warmup"]]
            summary[f"{arm}-{count}"] = {"attempts": len(rows), "completed": sum(r["status"] == "completed" for r in rows),
                                        **{key: summarize(rows, key) for key in keys}}
    save(args.output / "aggregate.json", {"scientific_verdict": "NON_COMPARABLE", "speedup": None, "series": summary})
    return 0 if all(row["status"] == "completed" for row in all_rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())
