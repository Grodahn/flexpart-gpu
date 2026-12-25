#!/usr/bin/env python3
"""Campaign driver and record of the #405 vertical coordinate probe.

``run`` repeats ``src/bin/vertical-coordinate-probe.rs`` on an exclusively used adapter and
keeps every raw report. ``record`` checks the raw reports and writes the compact record that
the research note cites. ``audit`` checks the committed record against the committed shaders.
The probe is not the production path. Nothing here is a trajectory acceptance (#292).
"""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
SHADERS = ROOT / "src/bin/vertical-coordinate-probe"
RECORD = ROOT / "docs/research/vertical-coordinate-precision-405/record.json"
SCENARIO_8 = ROOT / "docs/research/transport-precision-11.2-375/scenario-8.json"
SCHEMA = "flexpart-gpu.vertical-coordinate-405.record.v1"
SOURCES = {
    "A_absolute_f32": "a_absolute_f32", "B_metre_split": "b_metre_split",
    "B_metre_split_branched": "b_metre_split_branched", "C_binary_band_split": "c_binary_band_split",
    "C_centimetre_split": "c_centimetre_split", "D_compensated": "d_compensated",
    "D_compensated_guarded": "d_compensated_guarded", "F_fixed_point": "f_fixed_point",
    "accumulate": "accumulate", "benchmark": "benchmark",
}
CANDIDATES = [name for name in SOURCES if name[1] == "_"]
# These formats must store the same bits on every device as in the host emulation.
REPRODUCIBLE = [name for name in CANDIDATES if name not in ("C_centimetre_split", "D_compensated")]
COLUMNS = ["steps", "max_abs_m", "final_signed_m", "lost_increments", "wrong_native_decisions",
           "wrong_projected_decisions", "max_abs_projected_m", "shear_displacement_m"]
PROCESSES = 3
DEVICES = {"vulkan": {}, "dx12": {"WGPU_BACKEND": "dx12"},
           "dx12-software": {"WGPU_BACKEND": "dx12", "FLEXPART_GPU_SOFTWARE": "1"}}
POLL_S = 30
QUIET_POLLS = 3


def require(condition, message):
    """Reject a campaign instead of reporting an unchecked claim."""
    if not condition:
        raise ValueError(message)


def digest(path):
    """SHA-256 with LF line ends, equal on every checkout."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def host_builds():
    """Compilers of any session; their load reaches the submission times."""
    listing = subprocess.run(["tasklist", "/fo", "csv", "/nh"] if os.name == "nt" else ["ps", "-eo", "comm"],
                             check=True, capture_output=True, text=True, errors="replace").stdout.lower()
    return [name for name in ("rustc", "cargo") if name in listing]


def shader_hashes():
    return {name: digest(SHADERS / f"{stem}.wgsl") for name, stem in SOURCES.items()}


def other_processes(own=None):
    """Compute processes on the NVIDIA adapter, without our own probe."""
    listing = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,process_name", "--format=csv,noheader"],
                             check=True, capture_output=True, text=True).stdout.splitlines()
    rows = [line.split(", ", 1) for line in listing if ", " in line]
    return sorted(name for pid, name in rows if int(pid) != own)


@contextmanager
def measurement_lock(path, deadline):
    """Hold the lock directory that all measuring sessions of this machine share.

    It is taken after ``QUIET_POLLS`` free observations; the pauses let an earlier waiter go first.
    """
    path, free = Path(path), 0
    while True:
        require(time.time() < deadline, "the machine did not become free")
        free = 0 if path.exists() or other_processes() or host_builds() else free + 1
        if free > QUIET_POLLS:
            try:
                path.mkdir()
                break
            except FileExistsError:
                free = 0
        time.sleep(POLL_S)
    owner = path / "owner.txt"
    try:
        owner.write_text(f"#405 since {time.strftime('%H:%M:%S')}\n", encoding="utf-8")
        yield
    finally:
        owner.unlink(missing_ok=True)
        path.rmdir()


def run(arguments):
    """Collect the numerics and undisturbed performance processes in one new directory."""
    output = Path(arguments.output)
    output.mkdir(parents=True)
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, check=True, capture_output=True,
                              text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "--", "src", "Cargo.toml", "Cargo.lock"], cwd=ROOT,
                           check=True, capture_output=True, text=True).stdout
    require(not dirty, "the probe sources are not committed")
    environment = {**os.environ, "FLEXPART_GPU_CANDIDATE_REVISION": revision, "WGPU_BACKEND": "vulkan"}
    probe = str(Path(arguments.probe).resolve())
    with measurement_lock(arguments.lock, time.time() + arguments.timeout_s):
        for name, selection in DEVICES.items():
            subprocess.run([probe, "numerics", str(output / f"numerics-{name}.json")],
                           env={**environment, **selection}, check=True)
        for index in range(1, PROCESSES + 1):
            target = output / f"performance-{index}.json"
            disturbed = set()
            process = subprocess.Popen([probe, "performance", str(target)], env=environment)
            while process.poll() is None:
                disturbed.update(other_processes(process.pid) + host_builds())
                time.sleep(2)
            require(process.returncode == 0, "the probe failed")
            require(not disturbed, f"{target.name} was disturbed by {sorted(disturbed)}")


def rounded(value):
    return float(f"{value:.4g}")


def compact_case(case):
    rows = []
    for horizon in case["horizons"]:
        wrong = horizon["wrong_decisions"]
        rows.append([horizon["steps"], rounded(horizon["max_abs_m"]), rounded(horizon["final_signed_m"]),
                     horizon["lost_increments"], wrong["native"], wrong["projected"],
                     rounded(horizon["max_abs_projected_m"]), rounded(horizon["shear_displacement_m"])])
    weight = case["weight_error"]
    return {"horizons": rows, "weight_error": [rounded(weight["projected"]), rounded(weight["native"])]}


def check_numerics(report):
    require(report["shader_sha256"] == shader_hashes(), "the numerics report used other shaders")
    limits = load(SCENARIO_8)["rule"]["rounding_limits"]
    for name, candidate in report["result"]["candidates"].items():
        different = candidate["device_words_different_from_host_emulation"]
        require(name not in REPRODUCIBLE or different == 0, f"{name}: {different} device words differ")
        for case, value in candidate["cases"].items():
            for horizon in value["horizons"]:
                bound = horizon["bound_m"]
                # The compiler removes the error terms of D, so its bound is a claim that fails.
                require(name == "D_compensated" or bound is None
                        or horizon["max_abs_m"] <= bound * (1 + 1e-9) + 1e-11,
                        f"{name} {case}: error exceeds the derived bound")
            if case.startswith("scenario_8"):
                # The Z part of the #204 rule for equal winds; its smaller limit for both stages.
                require(value["horizons"][0]["max_abs_m"] <= limits["predictor_z_m"], f"{name} {case}: #204 rule")


def performance(reports):
    """Median over processes of the median of each process."""
    rows = {}
    for report in reports:
        require(report["shader_sha256"] == shader_hashes(), "a performance report used other shaders")
        require(not report["software_adapter"], "software timings are not hardware performance")
        for row in report["result"]["runs"]:
            key = (row["work"], row["input"], row["candidate"])
            rows.setdefault(key, []).append(row["ms_per_update"])
    result = []
    for (work, source, candidate), values in rows.items():
        require(len(values) == PROCESSES, f"{candidate}: incomplete processes")
        medians = [value["median"] for value in values]
        median = statistics.median(medians)
        baseline = statistics.median(v["median"] for v in rows[(work.replace("native", "projected"), "ordinary",
                                                               "A_absolute_f32")])
        result.append({
            "work": work, "input": source, "candidate": candidate, "ms_per_update": rounded(median),
            "process_medians_ms": [rounded(value) for value in medians],
            "sample_range_ms": [rounded(min(v["min"] for v in values)), rounded(max(v["max"] for v in values))],
            "particle_updates_per_s": rounded(reports[0]["result"]["particles"] / median * 1e3),
            "relative_to_A": rounded(median / baseline),
        })
    return result


def record(arguments):
    raw = Path(arguments.raw)
    numerics = {path.stem.removeprefix("numerics-"): load(path) for path in sorted(raw.glob("numerics-*.json"))}
    timed = [load(raw / f"performance-{index + 1}.json") for index in range(PROCESSES)]
    require("vulkan" in numerics, "missing hardware numerics")
    revisions = {report["revision"] for report in [*numerics.values(), *timed]}
    require(len(revisions) == 1 and None not in revisions, "reports of different revisions")
    for report in numerics.values():
        check_numerics(report)
    main = numerics["vulkan"]["result"]
    first = timed[0]["result"]
    document = {
        "schema": SCHEMA, "issue": 405, "revision": revisions.pop(), "shader_sha256": shader_hashes(),
        "raw_reports_sha256": {path.name: digest(path) for path in sorted(raw.glob("*.json"))},
        "numerics": {
            "inputs_sha256": main["inputs_sha256"], "shear_per_s": main["shear_per_s"], "step_s": main["step_s"],
            "devices": {name: {
                "adapter": report["adapter"],
                "device_words_different_from_host_emulation": {
                    key: value["device_words_different_from_host_emulation"]
                    for key, value in report["result"]["candidates"].items()},
            } for name, report in numerics.items()},
            "columns": COLUMNS, "weight_error_columns": ["projected", "native"],
            "cases": [{**case, "candidates": {name: compact_case(value["cases"][case["id"]])
                                              for name, value in main["candidates"].items()}}
                      for case in main["cases"]],
        },
        "performance": {
            "adapter": timed[0]["adapter"], "processes": PROCESSES,
            **{key: first[key] for key in ("particles", "record_bytes", "workgroup", "updates_per_sample",
                                           "samples", "warm_up_s")},
            "empty_submission_ms": [rounded(report["result"]["empty_submission_ms"]) for report in timed],
            "function_checks": first["function_checks"], "runs": performance(timed),
        },
    }
    lines = json.dumps(document, indent=1, allow_nan=False)
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    # One line per innermost list keeps the record reviewable.
    RECORD.write_text(collapse(lines) + "\n", encoding="utf-8", newline="\n")
    audit()


def collapse(text):
    """Put lists of scalars on one line."""
    output, pending = [], None
    for line in text.splitlines():
        stripped = line.strip()
        if pending is not None:
            if stripped.endswith(("[", "{")):
                output.extend(pending)
                pending = [line] if stripped.endswith("[") else None
                if pending is None:
                    output.append(line)
            elif stripped.rstrip(",") == "]":
                output.append(pending[0] + " ".join(part.strip() for part in pending[1:]) + stripped)
                pending = None
            else:
                pending.append(line)
        elif stripped.endswith("["):
            pending = [line]
        else:
            output.append(line)
    return "\n".join(output)


def audit(path=RECORD):
    """Check the committed record: shaders, inputs and the findings that the note states."""
    document = load(path)
    require(document["schema"] == SCHEMA, "unexpected schema")
    require(document["shader_sha256"] == shader_hashes(), "the shaders changed after the measurement")
    numerics = document["numerics"]
    for name, expected in numerics["inputs_sha256"].items():
        require(digest(ROOT / name) == expected, f"{name} changed after the measurement")
    for device in numerics["devices"].values():
        different = device["device_words_different_from_host_emulation"]
        require(all(different[name] == 0 for name in REPRODUCIBLE), "a device result is not reproducible")
        require(different["D_compensated"] > 0, "the note says that the compiler removes the compensation")
    cases = numerics["cases"]
    require(sum(case["original_heights_reproduced"] for case in cases) == 16 * 8 + 8 * 2,
            "the original heights are incomplete")
    for case in cases:
        require(set(case["candidates"]) == set(CANDIDATES), f"{case['id']}: missing candidate")
        plain, absolute = (case["candidates"][name]["horizons"] for name in ("D_compensated", "A_absolute_f32"))
        require(plain == absolute, f"{case['id']}: unguarded compensation differs from A")
    timing = document["performance"]
    require(timing["particles"] == 1_000_000 and timing["record_bytes"] == 96, "unexpected workload")
    require(timing["adapter"]["adapter_class"] == "hardware_gpu", "no hardware timing")
    measured = {row["candidate"] for row in timing["runs"] if row["work"] == "update"}
    require(measured == set(CANDIDATES), "a candidate has no timing")
    require(any(row["input"] == "ordinary_adjacent_words" for row in timing["runs"]),
            "the placement of the second word has no timing")
    return document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run")
    runner.add_argument("--probe", required=True)
    runner.add_argument("--output", required=True)
    runner.add_argument("--lock", required=True, help="shared lock directory of this machine")
    runner.add_argument("--timeout-s", type=int, default=3600)
    writer = commands.add_parser("record")
    writer.add_argument("--raw", required=True)
    commands.add_parser("audit")
    arguments = parser.parse_args()
    if arguments.command == "run":
        run(arguments)
    elif arguments.command == "record":
        record(arguments)
    else:
        audit()
        print("vertical coordinate record: consistent")


if __name__ == "__main__":
    sys.exit(main())
