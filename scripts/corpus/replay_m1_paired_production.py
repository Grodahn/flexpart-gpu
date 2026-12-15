#!/usr/bin/env python3
"""Replay and diagnose the frozen M1 production path without a trajectory tolerance."""

import argparse
from copy import deepcopy
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys

from input_equivalence import evaluate_case_file, evaluate_resolved_m1, write_report

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "provenance"))
import run_provenance as provenance

CASE_ID = "M1-ERA5-DET-277"
CASE = ROOT / f"fixtures/corpus/cases/{CASE_ID}.json"
ETEX = ROOT / "fixtures/etex"
ORIGINAL = ETEX / "m1-wind-decision-v1"
START = 782955000
ANALYSES = (782946000, 782956800, 782967600)
MEMBERS = ("1994102321", "1994102400", "1994102403")
STAGES = ("current_pbl", "predictor_raw_pbl", "endpoint", "corrector_raw", "final")
TEST = "test_m1_paired_production_trajectory"
EARTH_RADIUS_M = 6_371_000


def load(path):
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def check_hash(path, sha256):
    require(provenance.digest(path) == sha256, f"checksum mismatch for {path}")


def reference(original_run, reader, vertical_replay, rain):
    preflight = load(ETEX / "m1-oracle-preflight-v1.json")
    check_hash(CASE, preflight["case_sha256"])
    for path, digest in preflight["prior_evidence_sha256"].items():
        check_hash(ROOT / path, digest)
    manifest = provenance.load_manifest(ORIGINAL / "run-manifest.json")
    provenance.verify_manifest_integrity(manifest)
    oracle = manifest["oracle"]
    require(oracle["pinned_commit"] == preflight["pinned_reference"]["commit"]
            and oracle["worktree_dirty"] is False, "original revision/checkout")
    check_hash(original_run / "build/FLEXPART", oracle["executable_sha256"])
    records = {row["realization"]["mode"]: row for row in manifest["executions"]}
    for mode in ("frozen", "trace"):
        row = records[mode]
        require(row["attribution"] == "VERIFIED"
                and row["oracle_executable_sha256"] == oracle["executable_sha256"],
                f"original execution identity ({mode})")
        for name, digest in row["inputs_sha256"].items():
            if name.startswith("meteo/"):
                check_hash(reader / name.removeprefix("meteo/"), digest)
            elif name.startswith(f"{mode}/") or name in ("source.sha256", "source-blobs.txt", "toolchain.txt"):
                check_hash(original_run / name, digest)
            elif name.startswith("scripts/"):
                require(provenance.hash_bytes((ROOT / name).read_text(encoding="utf-8").encode())
                        == digest, f"original replay source changed: {name}")
            else:
                raise ValueError(f"unrecognized original input: {name}")
        for name, digest in row["outputs_sha256"].items():
            check_hash((original_run if name.startswith(f"{mode}/") else ORIGINAL) / name, digest)
    for member in MEMBERS:
        for name, digest in preflight["original_reader_members"][member].items():
            if name == "fort.15":
                source = vertical_replay / f"run-{member[6:8]}-{member[8:10]}" / name
            elif name == f"flux{member}":
                source = rain / name
            else:
                source = reader / member / name
            check_hash(source, digest)
    with (ORIGINAL / "frozen-trace.txt").open(encoding="utf-8") as file:
        trace = index_trace(map(json.loads, file))
    native = load(ORIGINAL / "native-particles.json")
    require(set(native) == {"lon", "lat", "z", "m001"}, "original native columns")
    require(all(len(lanes) == 16 and all(len(times) == 2 for times in lanes)
                for lanes in native.values()), "original native lane/time coverage")
    require(all(masses == [1, 1] for masses in native["m001"]), "original native kg per particle")
    case = provenance.case_manifest_identity(CASE)
    case["manifest_path"] = CASE.relative_to(ROOT).as_posix()
    require(manifest["cases"] == [case], "original case identity")
    return case, manifest, trace, native


def index_trace(rows):
    indexed = {}
    for row in rows:
        key = (row["itime"], row["ipart"], row["stage"])
        require(key not in indexed, f"duplicate original stage {key}")
        indexed[key] = row
    expected = {(step * 900, lane, stage) for step in range(4)
                for lane in range(1, 17) for stage in STAGES}
    require(expected == set(indexed), "original lane/stage inventory")
    return indexed


def grid_xyz(row):
    return [row["position"][key] for key in ("xlon", "ylat", "z")]


def geographic(xyz):
    x, y, z = xyz
    return [-8 + 0.25 * x, 43 + 0.25 * y, z]


def difference(actual, original):
    require(all(math.isfinite(value) for value in [*actual, *original]), "nonfinite position")
    lon, lat, vertical = (value - expected for value, expected in zip(actual, original, strict=True))
    east = math.radians(lon) * EARTH_RADIUS_M * math.cos(math.radians(original[1]))
    north = math.radians(lat) * EARTH_RADIUS_M
    return {"east_m": east, "north_m": north, "horizontal_m": math.hypot(east, north),
            "vertical_m": vertical, "position_m": math.hypot(east, north, vertical)}


def f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def wind_delta(actual, original):
    require(len(actual) == 3 and all(math.isfinite(value) for value in actual), "nonfinite wind")
    return [value - expected for value, expected in zip(actual, original, strict=True)]


def validate_sampling(observed, pair, start):
    for index, sample in enumerate(observed["sampling"]):
        query_time = start + (index // 3) * 900
        bracket = sample["bracket"]
        times = bracket["source_timestamps"]
        expected_weights = (query_time - pair[0], pair[1] - query_time)
        application = ("first_endpoint" if query_time == pair[0] else
                       "last_endpoint" if query_time == pair[1] else "linear_interior")
        require((times["lower_epoch_seconds"], times["upper_epoch_seconds"]) == pair
                and (bracket["weights"]["dt1_seconds"], bracket["weights"]["dt2_seconds"])
                == expected_weights and bracket["application"] == application,
                "device time bracket/weights")
        require(sample["field"] == ("wind_u", "wind_v", "vertical_velocity")[index % 3],
                "resident component order")
        require(len(sample["status"]) == 17 and sample["status"][0] == 0
                and all(status in (0, 2) for status in sample["status"][1:]), "device sample status")
    require(observed["device_status"] == [word for sample in observed["sampling"]
                                          for word in sample["status"]] + [0], "device commit/guard status")


def validate_mass(lanes, balance):
    total = balance["total"]
    require(balance["species"] == [total] and total["injected_kg"] == 16,
            "device kg and species inventory")
    active = [lane["mass_kg"] for lane in lanes if lane["active"]]
    require(all(mass == [1, 0, 0, 0] for mass in active), "unexpected active particle inventory")
    require(total["airborne_kg"] == sum(mass[0] for mass in active),
            "device ledger/particle stock mismatch")


def first_difference(steps, wind_control):
    for step in steps:
        for stage, control_index in (("current_pbl", 0), ("endpoint", 1), ("final", None)):
            rows = [(row["lane"], row["stages"][stage]) for row in step["lanes"]]
            for lane, row in rows:
                if any(row["delta_grid_xyz"]):
                    return {"step":step["step"],"lane":lane,"operation":f"{stage}_position",
                            "delta_grid_xyz":row["delta_grid_xyz"]}
                if control_index is not None and any(row["wind_delta_m_s"]):
                    control = wind_control["queries"][2 * (step["step"] - 1) + control_index]
                    matches = all(row["gpu_wind_m_s"][axis] == proof["gpu_m_s"]
                                  and row["original_wind_m_s"][axis] == proof["original_m_s"]
                                  for axis, proof in enumerate(control["components"]))
                    return {"step":step["step"],"lane":lane,"operation":f"{stage}_wind_sample",
                            "same_f32_query":row["same_f32_query"],"wind_delta_m_s":row["wind_delta_m_s"],
                            "matches_frozen_281_control":matches}
    return None


def compare(observation, trace, native):
    require(observation["state"] == "PASS" and observation["calculation_path"] == "wgsl_device",
            "candidate device path did not complete")
    require(observation["adapter"]["adapter_class"] == "hardware_gpu", "hardware device required")
    replay_payload(observation)
    require(observation["trajectory_policy"] == "DIAGNOSTIC_NO_PREREGISTERED_TOLERANCE",
            "trajectory policy must precede observation")
    require(len(observation["steps"]) == 4, "four production submissions required")
    result = []
    previous = None
    for step, observed in enumerate(observation["steps"]):
        start = START + 900 * step
        pair = ANALYSES[step // 2:step // 2 + 2]
        require(observed["epoch_seconds"] == start, "step clock")
        require(observed["released_slots"] == (list(range(16)) if step == 0 else []),
                "release slot inventory")
        require(len(observed["sampling"]) == 6 and len(observed["lanes"]) == 16, "device lane/stage coverage")
        validate_sampling(observed, pair, start)
        lanes = []
        for lane, device in enumerate(observed["lanes"]):
            require((device["lane"], device["original_particle"]) == (lane, lane + 1),
                    "missing, duplicate or reordered candidate lane")
            require(previous is None or previous[lane]["final_grid_xyz"] == device["current_grid_xyz"],
                    "next current did not consume the committed coordinate")
            original = {stage: trace[step * 900, lane + 1, stage] for stage in STAGES}
            row = {"lane": lane, "original_particle": lane + 1, "stages": {}}
            for stage, cpu in original.items():
                key = {"current_pbl": "current_grid_xyz", "endpoint": "predictor_grid_xyz",
                       "final": "final_grid_xyz"}.get(stage)
                if key is None:
                    continue
                actual, expected = device[key], grid_xyz(cpu)
                stage_row = {"gpu_grid_xyz": actual, "original_grid_xyz": expected,
                             "gpu_geographic": geographic(actual), "original_geographic": geographic(expected),
                             "delta_grid_xyz": [a - b for a, b in zip(actual, expected, strict=True)],
                             "delta": difference(geographic(actual), geographic(expected))}
                if stage != "final":
                    prefix = "current" if stage == "current_pbl" else "endpoint"
                    require(tuple(time + START for time in cpu["member_times_s"]) == pair,
                            "original buffered analysis pair")
                    delta = wind_delta(device[f"{prefix}_wind_m_s"], cpu["applied_wind_m_s"])
                    stage_row.update({"gpu_wind_m_s":device[f"{prefix}_wind_m_s"],
                                      "original_wind_m_s":cpu["applied_wind_m_s"],
                                      "wind_delta_m_s":delta,
                                      "same_f32_query": [f32(x) for x in actual] == [f32(x) for x in expected]})
                row["stages"][stage] = stage_row
            predictor = row["stages"]["endpoint"]
            row["gpu_raw_predictor_z_m"] = device["raw_predictor_z_m"]
            row["original_raw_predictor_z_m"] = original["predictor_raw_pbl"]["position"]["z"]
            row["gpu_corrector_grid_xyz"] = device["corrector_grid_xyz"]
            row["original_raw_corrector_z_m"] = original["corrector_raw"]["position"]["z"]
            row["gpu_stop_word"] = device["stop_word"]
            row["original_nstop"] = original["final"]["nstop"]
            row["gpu_active"] = device["active"]
            row["gpu_mass_kg"] = device["mass_kg"]
            row["observed_lower_boundary"] = device["raw_predictor_z_m"] <= 0 or device["final_grid_xyz"][2] <= 0
            row["upper_boundary_reached_or_placement"] = max(predictor["gpu_grid_xyz"][2], device["final_grid_xyz"][2]) >= (
                observation["ordinary_upper_placement_m_agl"]
            )
            if step % 2:
                column = step // 2
                native_xyz = [native[key][lane][column] for key in ("lon", "lat", "z")]
                final = row["stages"]["final"]
                row["native_output"] = {"original": native_xyz, "original_mass_kg":native["m001"][lane][column],
                                        "gpu_minus_native": difference(final["gpu_geographic"], native_xyz),
                                        "native_minus_original_internal": difference(native_xyz, final["original_geographic"])}
            lanes.append(row)
        validate_mass(observed["lanes"], observed["device_ledger"])
        previous = observed["lanes"]
        result.append({"step": step + 1, "end_epoch_seconds": start + 900,
                       "analysis_pair_epoch_seconds": list(pair), "lanes": lanes,
                       "ledger": observed["device_ledger"]})
    validate_mass(previous, observation["terminal_device_ledger"])
    return result


def replay_payload(observation):
    """Retain every observed value except wall times and device-context-local handles."""
    payload = deepcopy(observation)
    target = payload["target"]["identity"]
    source = target["initial_source"]
    context_digest = source.pop("device_context_identity")
    target_digest = target.pop("identity_sha256")
    require(all(len(digest) == 64 for digest in (context_digest, target_digest)),
            "missing run-local context/target identity")
    uv_handles = {}
    for step in payload["steps"]:
        del step["submit_wall_ms"], step["observed_wall_ms"]
        for sample in step["sampling"]:
            shared = sample["shared_height"]
            require(shared.pop("target_identity_sha256") == target_digest, "foreign shared-height target")
            for upload, wind in zip(shared["source_input_sha256"], shared["corrected_w"], strict=True):
                handle = wind.pop("prepared_uv_sha256")
                require(len(handle) == 64 and uv_handles.setdefault(upload, handle) == handle,
                        "inconsistent run-local prepared U/V handle")
    require(len(uv_handles) == len(set(uv_handles.values())) == 3,
            "wrong prepared U/V member inventory")
    # SharedHeightSourceIdentity hashes an in-process device-context address.
    # Its descendant target and prepared U/V handles are process-local as well.
    return payload


def same_device_result(first, second):
    return replay_payload(first) == replay_payload(second)



def execute(args, output):
    env = os.environ | {
        "FLEXPART_270_HANDOFF": str(args.handoff.resolve()), "FLEXPART_270_MEMBERS": str(args.members.resolve()),
        "FLEXPART_270_ORACLE": str(args.reader_probe.resolve()), "FLEXPART_281_READER": str(args.reader.resolve()),
        "FLEXPART_288_ORIGINAL": str(args.original_run.resolve()), "FLEXPART_288_REPORT": str(output),
        "FLEXPART_GPU_BACKEND": "vulkan", "WGPU_BACKEND": "vulkan", "FLEXPART_GPU_SOFTWARE": "0",
        "WGPU_FORCE_FALLBACK_ADAPTER": "0", "FLEXPART_GPU_COMPACTION": "0", "FLEXPART_GPU_VALIDATION": "0",
    }
    command = ["cargo", "test", "--locked", "--features", "era5-petterssen-replay", "--lib", TEST,
               "--", "--nocapture", "--test-threads=1"]
    with output.with_suffix(".log").open("xb") as file:
        subprocess.run(command, cwd=ROOT, env=env, stdout=file, stderr=subprocess.STDOUT, check=True)
    return load(output)


def statistics(lanes):
    errors = [row["stages"]["final"]["delta"] for row in lanes]
    return {axis: {"max": max(abs(row[axis]) for row in errors),
                   "mean_abs": math.fsum(abs(row[axis]) for row in errors) / len(errors)}
            for axis in ("east_m", "north_m", "horizontal_m", "vertical_m", "position_m")}


def write_json(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(value, file, indent=2, allow_nan=False, sort_keys=True)
        file.write("\n")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("handoff", "members", "reader-probe", "reader", "vertical-replay", "rain", "original-run", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    report = {"schema": "flexpart-gpu.m1-paired-trajectory.v1", "case_id": CASE_ID, "state": "BLOCKED",
              "trajectory_policy": "DIAGNOSTIC_NO_PREREGISTERED_TOLERANCE",
              "verdicts": {name: "BLOCKED" for name in ("input_equivalence","hardware_gpu_execution",
                        "meteorological_sampling","trajectory_comparison","boundary_and_termination",
                        "mass_conservation","provenance","reproducibility")}}
    try:
        revision = git("rev-parse", "HEAD")
        dirty = bool(git("status", "--porcelain"))
        case, original, trace, native = reference(args.original_run, args.reader, args.vertical_replay, args.rain)
        equivalence = evaluate_case_file(CASE, args.original_run / "frozen/options")
        require(equivalence["verdict"] in ("INPUT_EQUIVALENT","INPUT_EQUIVALENCE_NOT_DEMONSTRATED"),
                "input equivalence audit rejected original configuration")
        equivalence["oracle_dir"] = "frozen/options"
        write_json(output / "input-equivalence.json", equivalence)
        report["input_equivalence_reason"] = equivalence["verdict"]
        report["unresolved_equivalence_fields"] = [field["field_id"] for field in equivalence["fields"]
                                                   if field["status"] != "equivalent"]
        first = execute(args, output / "device.json")
        steps = compare(first, trace, native)
        report["gpu_particle_steps"] = sum(len(step["lanes"]) for step in steps)
        report["verdicts"]["input_equivalence"] = ("PASS" if equivalence["verdict"] == "INPUT_EQUIVALENT" else "BLOCKED")
        report["verdicts"]["hardware_gpu_execution"] = "PASS"
        report["verdicts"]["meteorological_sampling"] = "PASS"
        report["sampling_scope"] = "Canonical source/bracket/device status; different-position wind deltas are diagnostic."
        report["verdicts"]["mass_conservation"] = "PASS"
        clean_boundaries = all(row["gpu_active"] and row["gpu_stop_word"] == 0 and not row["original_nstop"]
                               and not row["observed_lower_boundary"] and not row["upper_boundary_reached_or_placement"]
                               for step in steps for row in step["lanes"])
        report["verdicts"]["boundary_and_termination"] = "PASS" if clean_boundaries else "FAIL"
        report["steps"] = steps
        report["statistics_by_step"] = [statistics(step["lanes"]) for step in steps]
        report["statistics_all_particle_steps"] = statistics([row for step in steps for row in step["lanes"]])
        report["terminal_ledger"] = first["terminal_device_ledger"]
        report["adapter"] = first["adapter"]

        second = execute(args, output / "device-repeat.json")
        compare(second, trace, native)
        repeat = same_device_result(first, second)
        report["verdicts"]["reproducibility"] = "PASS" if repeat else "FAIL"
        require(git("rev-parse", "HEAD") == revision and bool(git("status", "--porcelain")) == dirty,
                "candidate source changed during execution")
        executable = first["candidate_executable_sha256"]
        build = provenance.candidate_build_identity(revision, executable)
        inputs = {case["manifest_path"]:case["case_manifest_sha256"],
                  "source/members.json":first["input"]["staged_manifest_sha256"],
                  "source/handoff-manifest.json":first["input"]["handoff_sha256"],
                  "source/reader-comparison.json":first["input"]["reader_comparison_sha256"]}
        for name, digest in zip(MEMBERS, first["input"]["complete_envelope_sha256"], strict=True):
            inputs[f"meteo/{name}/complete.grib"] = digest
        inputs.update({f"src/shaders/{name}.wgsl":digest for name, digest in first["shader_sha256"].items()})
        controls = {"wind":ETEX/"m1-frozen-wind-281-v1/hardware-report.json",
                    "x":ETEX/"m1-petterssen-x-v2/hardware-report.json"}
        report["isolated_controls"] = {}
        for name, path in controls.items():
            control = load(path)
            require(control["state"] == "PASS", f"isolated {name} gate")
            relative = path.relative_to(ROOT).as_posix()
            inputs[relative] = provenance.digest(path)
            report["isolated_controls"][name] = {"path":relative, "sha256":inputs[relative],
                                                  "scope":"frozen queries only", "state":"PASS"}
        report["first_observed_difference"] = first_difference(steps, load(controls["wind"]))
        adapter = first["adapter"]["name"] + "/" + first["adapter"]["backend"]
        candidate = provenance.build_execution_record(role="candidate", case=case, candidate_revision=revision,
            candidate_executable_sha256=executable, candidate_build=build, runtime_adapter=adapter,
            realization={"mode":"production", "repeated":True}, inputs_sha256=inputs,
            outputs_sha256={f"candidate/{name}":provenance.digest(output / name)
                            for name in ("device.json","device-repeat.json","input-equivalence.json")})
        paired = provenance.create_run_manifest(cases=[case], executions=[candidate, *(row for row in original["executions"] if row["role"] == "oracle")],
            candidate={"revision":revision,"worktree_dirty":dirty,"executable_sha256":executable,"build":build},
            oracle=original["oracle"], runtime={"adapter":adapter})
        provenance.verify_manifest_integrity(paired)
        provenance.write_run_manifest(paired, output / "run-manifest.json")
        # Audit consumes the sealed manifest. The resolved report must not be a manifest input/output hash.
        resolved = evaluate_resolved_m1(CASE, output, args)
        write_report(resolved, output / "input-equivalence-resolved-v1.json")
        report["input_equivalence_reason"] = resolved["verdict"]
        report["unresolved_equivalence_fields"] = [field["field_id"] for field in resolved["fields"]
                                                   if field["status"] != "equivalent"]
        report["verdicts"]["input_equivalence"] = {
            "INPUT_EQUIVALENT": "PASS", "INPUT_EQUIVALENCE_NOT_DEMONSTRATED": "BLOCKED",
            "INPUT_MISMATCH": "FAIL", "INTEGRITY_ERROR": "FAIL",
        }[resolved["verdict"]]
        report["run_manifest_sha256"] = provenance.digest(output / "run-manifest.json")
        report["verdicts"]["provenance"] = "PASS" if paired["attribution"]["state"] == "VERIFIED" else "BLOCKED"
        report["state"] = "FAIL" if "FAIL" in report["verdicts"].values() else "BLOCKED"
        report["execution_state"] = "PASS"
    except (OSError, ValueError, KeyError, provenance.ProvenanceError, subprocess.CalledProcessError) as error:
        report["error"] = str(error)
        report["execution_state"] = "FAIL" if isinstance(error, subprocess.CalledProcessError) else "BLOCKED"
        if report.get("gpu_particle_steps"):
            report["state"] = "FAIL"
    write_json(output / "comparison.json", report)
    print(json.dumps({key:report[key] for key in ("state","execution_state","verdicts")}), flush=True)
    complete = (report["execution_state"] == "PASS" and report["state"] != "FAIL"
                and report["verdicts"]["provenance"] == "PASS")
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
