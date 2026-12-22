#!/usr/bin/env python3
"""Refresh the #272/#293/#294 evidence on the frozen M1 support for #314.

``FLEXPART_270_REFERENCE`` selects the release. 11.1 recomputes the #314
report from fresh observations. 11.2 (unset) joins the retained #325 candidate
observations with the #320 originals and recomputes the same coverage and
decisions from their raw words; it runs no harness and no original. Both modes
return 3 while the prepared winds are an ``INPUT_MISMATCH``.
"""

import argparse
from collections import Counter
from copy import deepcopy
import csv
import io
from pathlib import Path
import sys
import zipfile

import compare_m1_native_geometry as geometry
import compare_m1_prepared_wind as wind
import m1_selection
import m1_resolved_inputs as resolved
from m1_geometry_support import FIXTURE, frozen_support, replay, verify_handoff

sys.path.insert(0, str(replay.ROOT / "scripts/interpolation"))
import attribute_shared_height as height

require = replay.require
load = replay.load
digest = replay.provenance.digest
ALGORITHM = "ecmwf_hybrid_ab_local_ps_fulllevel_coefficient_mean_v2"
ATTRIBUTION = replay.ROOT / "fixtures/interpolation/shared-height-attribution-v1/report.json"
REFERENCE_11_2 = replay.ETEX / "m1-reference-11.2-v1"
REBASELINE_11_2 = replay.ETEX / "m1-rebaseline-11.2-v1"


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


def target_initializer(reference_dir, rebaseline_dir, gpu):
    """Recompute the #314 word comparison of the #325 initializer against the #320 probe words."""
    hardware = load(rebaseline_dir / "candidate/initializer-272.json")
    observed = load(rebaseline_dir / "candidate/initializer-272-observation.json")
    recorded = load(rebaseline_dir / "comparison/initializer-325.json")
    surface, original, _ = height.decode_original((reference_dir / "attribution/original.f32").read_bytes(),
                                                  (reference_dir / "attribution/trace.txt").read_text())
    rows, case = height.candidate_observation(observed, hardware, hardware, {"candidate": gpu}, refreshed=True,
                                              pin=m1_selection.pinned_commit(m1_selection.TARGET))
    evidence = hardware["gpu_evidence"]
    require(hardware["state"] == "PASS" and hardware["oracle_reference_version"] == m1_selection.TARGET
            and evidence["comparison"]["verdict"] == "passed"
            and evidence["comparison"]["compared_value_count"] == height.LEVELS
            and observed["surface_bits"][0] == surface["pressure"] == original["pressure"][0],
            "incomplete 11.2 initializer execution or changed surface pressure")
    words = []
    for slot, (row, point) in enumerate(zip(rows, recorded["points"], strict=True)):
        pressure_word = row["level"][3] if slot else surface["pressure"]
        require(pressure_word == original["pressure"][slot], f"slot {slot}: full-level pressure word differs")
        expected, actual = original["target"][slot], row["device_height_bits"]
        require((point["slot"], point["original_word"], point["device_word"]) == (slot, expected, actual)
                and point["signed_error_m"] == height.value(actual) - height.value(expected)
                and point["within_policy"], f"slot {slot}: retained initializer comparison differs")
        words.append((expected, actual))
    require(words[0] == (0, 0), "positive zero AGL origin")
    differing = sum(expected != actual for expected, actual in words)
    require(differing == recorded["differing_height_words"], "retained initializer summary differs")
    return {"matched_full_level_pressure_words": len(rows) - 1, "differing_height_words": differing,
            "max_abs_height_error_m": max(abs(height.value(a) - height.value(e)) for e, a in words),
            "target_sha256": case["target_height_sha256"]}


def target_exceedances(directory, report):
    """Recount every retained prepared-wind point against its recorded #294 limit."""
    replay.check_hash(directory / "observations.zip", report["observations_sha256"])
    counts, outside = Counter(), Counter()
    with (zipfile.ZipFile(directory / "observations.zip") as archive, archive.open("points.csv") as entries,
          io.TextIOWrapper(entries, encoding="utf-8", newline="") as stream):
        exceedances = []
        for row in csv.DictReader(stream):
            error = float(row["candidate"]) - float(row["original"])
            within = abs(error) <= float(row["limit"])
            require(error == float(row["signed_error"]) and within == (row["within_policy"] == "True"),
                    "retained prepared-wind point differs from its own words")
            counts[row["quantity"]] += 1
            outside[row["quantity"]] += not within
            if not within:
                exceedances.append(row)
    require({name: (counts[name], outside[name]) for name in counts}
            == {name: (row["count"], row["outside"]) for name, row in report["statistics"].items()},
            "retained prepared-wind statistics differ from the points")
    with (directory / "exceedances.csv").open(encoding="utf-8", newline="") as stream:
        published = [{key: value for key, value in row.items() if key != "candidate_target_m_agl"}
                     for row in csv.DictReader(stream)]
    require(published == exceedances, "published exceedances differ from the points")
    return {name: {"count": counts[name], "outside": outside[name]} for name in counts}


def run_target(output, reference_dir=REFERENCE_11_2, rebaseline_dir=REBASELINE_11_2):
    """Re-derive the 11.2 pressure-correction decision from the retained #320/#325 evidence."""
    handoff = m1_selection.admit_rebaseline(rebaseline_dir, reference_dir)
    artifacts = handoff["artifacts"]
    names = ("candidate/geometry-293.json", "candidate/wind-294-candidate.json", "candidate/trajectory-288.json")
    native, gpu, device = (load(rebaseline_dir / name) for name in names)
    # The #325 harnesses read the #293 support; #325 proved its cells equal to the #320 support.
    locks = {row["harness_lock"]: row for row in load(rebaseline_dir / "comparison/lock-identity-325.json")["rows"]}
    support = locks["fixtures/etex/m1-native-geometry-v1/support.json"]
    require(support["identical"] is True and support["reference_11_2"] == "m1-reference-11.2-v1/geometry/support.json",
            "#325 support lock identity")
    verify_candidate(native, gpu, device)
    initializer = target_initializer(reference_dir, rebaseline_dir, gpu)
    geometry_report = load(rebaseline_dir / "comparison/native-geometry/comparison.json")
    report = load(rebaseline_dir / "comparison/prepared-wind/comparison.json")
    reference_handoff = digest(reference_dir / "handoff.json")
    for name, row in (("native geometry", geometry_report), ("prepared wind", report)):
        require(row["case_id"] == handoff["case_id"] and row["paired"]["reference_handoff_sha256"] == reference_handoff,
                f"{name}: case or #320 reference")
    require(geometry_report["state"] == "EQUIVALENT"
            and geometry_report["support_sha256"] == digest(reference_dir / "geometry/support.json"),
            "native geometry exceeds its owning policy or uses another support")
    require(report["candidate"]["sha256"] == artifacts["candidate/wind-294-candidate.json"]
            and report["native_geometry_artifacts_sha256"] == {
                name: artifacts[f"comparison/native-geometry/{name}"] for name in ("comparison.json", "points.zip")},
            "prepared-wind comparison does not own these candidate and geometry artifacts")
    statistics = target_exceedances(rebaseline_dir / "comparison/prepared-wind", report)
    require((report["state"] == "EQUIVALENT") == (not any(row["outside"] for row in statistics.values())),
            "prepared-wind state contradicts its points")
    audit = resolved.audit._validate_report(load(rebaseline_dir / "input-equivalence.json"),
                                            expected_case_id=handoff["case_id"])
    require(audit["verdict"] == handoff["input_equivalence_verdict"], "input-equivalence verdict")
    replay.write_json(output / "handoff.json", {
        "schema": "flexpart-gpu.m1-full-level-pressure-handoff.v2", "case_id": handoff["case_id"],
        "reference": handoff["reference"], "reference_handoff_sha256": reference_handoff,
        "rebaseline_handoff_sha256": digest(rebaseline_dir / "handoff.json"),
        "retained_artifacts_sha256": {name: artifacts[name] for name in (
            *names, "candidate/initializer-272.json", "candidate/initializer-272-observation.json",
            "comparison/initializer-325.json", "comparison/native-geometry/comparison.json",
            "comparison/prepared-wind/comparison.json", "comparison/prepared-wind/observations.zip",
            "input-equivalence.json")},
        "initializer": initializer,
        "native_geometry_state": geometry_report["state"], "prepared_wind": statistics,
        "first_sampled_support_failure": report["first_sampled_support_failure"],
        "prepared_wind_verdict": report["state"], "input_equivalence_verdict": audit["verdict"],
        "scientific_m1_verdict": handoff["scientific_m1_verdict"],
    })
    return 0 if report["state"] == "EQUIVALENT" else 3


def target_main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    args.output.mkdir(parents=True, exist_ok=False)
    try:
        return run_target(args.output)
    except resolved.EVIDENCE_ERRORS as error:
        replay.write_json(args.output / "blocked.json", {"state": "BLOCKED", "reason": str(error)})
        return 2


def main():
    if m1_selection.selected() == m1_selection.TARGET:
        return target_main()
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
