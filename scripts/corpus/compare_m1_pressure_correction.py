#!/usr/bin/env python3
"""Refresh the #272/#293/#294 evidence on the frozen M1 support for #314."""

import argparse
from copy import deepcopy
import csv
import io
from pathlib import Path
import sys
import zipfile

import compare_m1_native_geometry as geometry
import compare_m1_prepared_wind as wind
import m1_resolved_inputs as resolved
from m1_geometry_support import FIXTURE, frozen_support, replay, verify_handoff

sys.path.insert(0, str(replay.ROOT / "scripts/interpolation"))
import attribute_shared_height as height

require = replay.require
load = replay.load
digest = replay.provenance.digest
ALGORITHM = "ecmwf_hybrid_ab_local_ps_fulllevel_coefficient_mean_v2"
ATTRIBUTION = replay.ROOT / "fixtures/interpolation/shared-height-attribution-v1/report.json"


def stable_target(target):
    target = deepcopy(target)
    target["identity"].pop("identity_sha256")
    target["identity"]["initial_source"].pop("device_context_identity")
    return target


def verify_candidate(native, gpu, device):
    """Hold frozen input identities fixed and join the fresh native and wind uploads."""
    require(native["schema"] == "flexpart-gpu.m1-candidate-geometry-observation.v1"
            and gpu["schema"] == "flexpart-gpu.m1-candidate-prepared-wind.v1"
            and native["adapter"] == gpu["adapter"] == device["adapter"]
            and native["input"] == gpu["input"] == device["input"]
            and native["executable_sha256"] == gpu["executable_sha256"]
            and stable_target(native["target"]) == stable_target(gpu["target"])
            and native["target"]["status"] == device["target"]["status"] == [2, 44],
            "fresh candidate input, executable, adapter or target identity")
    support_hash = digest(FIXTURE / "support.json")
    require(native["support_sha256"] == gpu["support_sha256"] == support_hash
            and set(native["members"]) == set(gpu["members"]) == set(replay.MEMBERS),
            "fresh candidate support identity")
    for step_index, step in enumerate(device["steps"]):
        for index, member in enumerate(replay.MEMBERS[step_index // 2:step_index // 2 + 2]):
            row = native["members"][member]
            other = gpu["members"][member]
            source = row["source"]
            provenance = source["geometry_provenance"]
            old = step["sources"]["geometry_provenance"][index]
            stable = old | {key: provenance[key] for key in ("pressure_algorithm_id", "pressure_reconstruction")}
            require(provenance == stable and provenance["pressure_algorithm_id"] == ALGORITHM
                    and f":pressure={ALGORITHM}:" in source["geometry_identity"]
                    and source["snapshot_sha256"] == step["sources"]["source_snapshot_sha256"][index]
                    and {k: v for k, v in source.items() if k != "device_context_identity"}
                    == {k: v for k, v in other["source"].items() if k != "device_context_identity"},
                    f"{member}: native geometry is not the geometry uploaded for wind preparation")
            for key in ("correction_algorithm", "horizontal_sha256", "normalization"):
                archived = step["sampling"][0]["shared_height"]["corrected_w"][index]
                require(row["w"][key] == other["w"][key] == archived[key], f"{member}: changed W {key}")
            require(row["w"]["interface_input_sha256"] == other["w"]["interface_input_sha256"],
                    f"{member}: W interface upload mismatch")


def compare_initializer(args, gpu):
    historical_path, _, _, _ = height.frozen_evidence()
    historical = load(historical_path)
    hardware, observed, frozen = map(load, (args.hardware, args.observed, ATTRIBUTION))
    surface, original, _ = height.original_observation(args.attribution_oracle)
    require(digest(args.attribution_oracle / "original.f32") == frozen["original_observation_sha256"],
            "fresh #311 original words differ from the frozen original")
    case_rows, case = height.candidate_observation(observed, hardware, historical, {"candidate": gpu}, refreshed=True)
    evidence = hardware["gpu_evidence"]
    revision = evidence["candidate"]["revision"]
    require(len(revision) == 40 and all(c in "0123456789abcdef" for c in revision)
            and hardware["state"] == "PASS"
            and evidence["comparison"]["verdict"] == "passed"
            and evidence["comparison"]["compared_value_count"] == height.LEVELS
            and evidence["comparison"]["policy"] == historical["gpu_evidence"]["comparison"]["policy"]
            and evidence["oracle"]["output_sha256"] == historical["gpu_evidence"]["oracle"]["output_sha256"]
            and [q["status"] for q in hardware["canonical_queries"]] == [[0, 2]] * 6
            and len(hardware["member_statuses"]) == len(historical["member_statuses"]) == 3
            and all(row["uv_completed_columns"] == row["w_completed_columns"] == 65 * 41
                    for row in hardware["member_statuses"])
            and hardware["negative_controls"] == {
                key: "PASS" for key in ("foreign_source_geometry", "stale_target_reuse", "wrong_time_reuse")
            }
            and observed["surface_bits"][0] == surface["pressure"] == original["pressure"][0]
            and observed["surface_bits"][0] == case_rows[0]["interface"][3]
            and case["target_height_sha256"] == gpu["target"]["height_sha256"],
            "incomplete initializer execution or changed surface pressure/status")
    rows = []
    for slot, row in enumerate(case_rows):
        expected = original["target"][slot]
        actual = row["device_height_bits"]
        require(expected == height.bits(case["heights"][slot]["oracle_m_agl"]),
                f"slot {slot}: #272 and original native target differ")
        require(row["interface"][3] == frozen["heights"][slot]["candidate_native_bits"]["interface"][3],
                f"slot {slot}: interface pressure changed")
        pressure_word = row["level"][3] if slot else surface["pressure"]
        require(pressure_word == original["pressure"][slot], f"slot {slot}: full-level pressure word differs")
        rows.append({"slot": slot, "fortran_level": slot + 1, "full_level_pressure_word": pressure_word if slot else None,
                     "interface_pressure_word": row["interface"][3], "original_height_word": expected,
                     "uploaded_height_word": row["normalized_height_bits"], "device_height_word": actual,
                     "signed_height_error_m": height.value(actual) - height.value(expected)})
    require(rows[0]["device_height_word"] == rows[0]["original_height_word"] == 0, "positive zero AGL origin")
    return {"schema": "flexpart-gpu.m1-full-level-pressure-initializer.v1", "gpu_evidence": evidence,
            "surface_pressure_pa": height.value(surface["pressure"]), "selected_xy_zero_based": [44, 0],
            "matched_full_level_pressure_words": 137, "exact_device_copy": True,
            "max_abs_height_error_m": max(abs(row["signed_height_error_m"]) for row in rows),
            "differing_height_words": sum(row["original_height_word"] != row["device_height_word"] for row in rows),
            "target_sha256": case["target_height_sha256"], "hardware_sha256": digest(args.hardware),
            "candidate_executable_sha256": digest(args.initializer_executable), "observation_sha256": digest(args.observed),
            "original_probe_sha256": digest(args.attribution_oracle / "original.f32"),
            "original_probe_executable_sha256": digest(args.attribution_oracle / "oracle"), "rows": rows}


def publish_handoff(output, initializer, native, report):
    """Retain the before/after ledger plus target heights for all remaining failures."""
    old_wind_dir = replay.ETEX / "m1-prepared-wind-v1"
    old_geometry_path = FIXTURE / "comparison.json"
    old_wind_path = old_wind_dir / "comparison.json"
    old_geometry, old_wind = load(old_geometry_path), load(old_wind_path)
    wind_dir = output / "prepared-wind"
    selected = {(row["member"], row["x"], row["y"], row["slot"], row["quantity"]): row
                for row in load(ATTRIBUTION)["wind_counterfactuals"]}
    spot_checks = []
    remaining = output / "remaining-wind-exceedances.csv"
    with (zipfile.ZipFile(wind_dir / "observations.zip") as archive, archive.open("points.csv") as entries,
          io.TextIOWrapper(entries, encoding="utf-8", newline="") as stream,
          remaining.open("x", encoding="utf-8", newline="") as file):
        points = csv.DictReader(stream)
        writer = csv.DictWriter(file, fieldnames=[*points.fieldnames, "original_target_m_agl", "candidate_target_m_agl"],
                                lineterminator="\n")
        writer.writeheader()
        for row in points:
            slot = int(row["slot"])
            key = row["member"], int(row["x"]), int(row["y"]), slot, row["quantity"]
            if key in selected:
                spot_checks.append(row | {"previous_signed_error_m_s": selected.pop(key)["observed_signed_error_m_s"]})
            if row["within_policy"] == "False":
                level = initializer["rows"][slot]
                writer.writerow(row | {"original_target_m_agl": height.value(level["original_height_word"]),
                                       "candidate_target_m_agl": height.value(level["device_height_word"])})
    require(not selected, "missing #311 wind points in the complete comparison")

    def before_after(before, after, quantities):
        return {quantity: {phase: {key: stats[quantity][key] for key in ("count", "outside", "largest")}
                           for phase, stats in (("previous", before["statistics"]), ("fresh", after["statistics"]))}
                for quantity in quantities}

    paths = ("initializer.json", "native-geometry/handoff.json", "native-geometry/comparison.json",
             "prepared-wind/comparison.json", "prepared-wind/input-equivalence.json",
             "prepared-wind/observations.zip", remaining.name)
    replay.write_json(output / "handoff.json", {
        "schema": "flexpart-gpu.m1-full-level-pressure-handoff.v1",
        "case_id": replay.CASE_ID, "fresh_artifacts_sha256": {name: digest(output / name) for name in paths},
        "baseline_sha256": {"geometry": digest(old_geometry_path), "wind": digest(old_wind_path),
                            "attribution": digest(ATTRIBUTION)},
        "native_geometry": before_after(old_geometry, native, native["quantities"]),
        "prepared_wind": before_after(old_wind, report, report["statistics"]),
        "attribution_wind_spot_checks": spot_checks,
        "first_sampled_support_failure": report["first_sampled_support_failure"],
        "prepared_wind_verdict": report["state"],
        "input_equivalence_verdict": load(wind_dir / "input-equivalence.json")["verdict"],
    })


def run(args):
    paired_dir = args.m1_paired_dir or replay.ETEX / "m1-paired-production-v1"
    production, oracle, device, repeat, trace, basis = resolved.verified_pair(replay.CASE, paired_dir, args)
    require(replay.same_device_result(device, repeat), "frozen candidate repeat changed")
    _, grids, _, _ = resolved.verified_members(args, production, oracle, device["input"])
    resolved.coverage_evidence(device, trace, args)
    resolved.grid_evidence(load(replay.CASE), device, grids, trace)
    verify_handoff(device, trace, basis)
    support = load(FIXTURE / "support.json")
    require(support == frozen_support(paired_dir), "preregistered support changed")
    native, gpu = load(args.geometry), load(args.candidate / "candidate.json")
    verify_candidate(native, gpu, device)
    wind.verify_wind_observations(args, gpu, device)
    locked = load(replay.ETEX / "m1-prepared-wind-v1/comparison.json")["raw_sha256"]
    for name in replay.MEMBERS:
        path = args.original / f"{name}.original.f32"
        replay.check_hash(path, locked[path.name])
    replay.check_hash(args.oracle_dir / "m1-geometry-oracle", geometry.ORACLE_EXECUTABLE)
    geometry.frozen_observation_hashes(args)
    initializer = compare_initializer(args, gpu)

    geometry_dir = args.output / "native-geometry"
    geometry_dir.mkdir()
    geometry_args = argparse.Namespace(**(vars(args) | {"output": geometry_dir, "candidate": args.geometry}))
    native_report = geometry.compare(geometry_args, support, native, basis)
    native_report["candidate_probe"]["revision"] = initializer["gpu_evidence"]["candidate"]["revision"]
    replay.write_json(args.output / "initializer.json", initializer)
    native_report["initializer_sha256"] = digest(args.output / "initializer.json")
    geometry.publish(geometry_dir, native_report)
    artifacts = load(geometry_dir / "handoff.json")["artifacts"]
    require(native_report["state"] == "EQUIVALENT", "fresh native geometry exceeds its owning policy")

    wind_dir = args.output / "prepared-wind"
    wind_dir.mkdir()
    wind_args = argparse.Namespace(**(vars(args) | {"output": wind_dir}))
    control = resolved.check_control(resolved.WIND, production["inputs_sha256"][resolved.WIND.relative_to(replay.ROOT).as_posix()])
    prepared = (support, artifacts, basis, control, gpu, device)
    report = wind.compare(wind_args, prepared, geometry_dir, native_report["candidate_probe"]["revision"])
    replay.write_json(wind_dir / "comparison.json", report)
    audit = resolved.audit
    vertical = audit._equivalent(
        audit.FIELD_VERTICAL_COORDINATE,
        "All native geometry rows and the independent shared initializer pass their existing policies.",
        {"artifacts": artifacts, "initializer_sha256": native_report["initializer_sha256"],
         "geometry": {member: row["source"]["geometry_provenance"] for member, row in native["members"].items()}},
        {"original_probe": native_report["original_probe"], "artifacts": artifacts})
    replay.write_json(wind_dir / "input-equivalence.json", wind.resolved_audit(wind_args, report, vertical))
    publish_handoff(args.output, initializer, native_report, report)
    return 0 if report["state"] == "EQUIVALENT" else 3


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    resolved.add_arguments(parser)
    for name in ("oracle-dir", "geometry", "hardware", "observed", "attribution-oracle", "initializer-executable",
                 "original", "original-repeat", "candidate", "candidate-repeat", "candidate-executable", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = resolved.offline_paths(parser, parser.parse_args())
    args.output.mkdir(parents=True, exist_ok=False)
    try:
        return run(args)
    except resolved.EVIDENCE_ERRORS as error:
        replay.write_json(args.output / "blocked.json", {"state": "BLOCKED", "reason": str(error)})
        return 2


if __name__ == "__main__":
    sys.exit(main())
