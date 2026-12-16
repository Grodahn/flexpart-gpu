#!/usr/bin/env python3
"""Compare original and production GPU prepared winds on the #294 support."""

import argparse
from bisect import bisect_left
from copy import deepcopy
from collections import defaultdict
import csv
import io
import math
from pathlib import Path
import zipfile

import numpy as np

from compare_m1_native_geometry import GRID_SHAPE, PIN, candidate_identities, summarize
from compare_oracle_column import VERTICAL_VELOCITY_ABS_TOL_MS, VERTICAL_VELOCITY_REL_TOL
from m1_geometry_support import FIXTURE, replay, verify_handoff
import m1_resolved_inputs as resolved

LEVELS = 138
ORIGINAL_EXECUTABLE = "b2d4d49ce9cc986eb055cf599e77403f7714715fe33d08bc23719cd36b8440a0"
PREREGISTRATION = "b5b8d6b"
CANDIDATE_REVISION = "33774f85bd300b5534caf1672b649b76e73b5994"
ORACLE_IMAGE = "sha256:25c11f1644c6b90ac93ed403198f97da9c3be794e8f7f690e67ae1c06b461eff"
PREPARED_QUANTITIES = {"shared_u", "shared_v", "shared_w", "zero_slope_w", "x_slope_w", "y_slope_w"}
WIND_ABS = 1e-6
WIND_REL = 1e-5
FIELDS = (
    "meteorology.candidate_transformation",
    "meteorology.oracle_transformation",
    "representation_differences",
)
require = replay.require


def read_stream(path, size):
    values = np.fromfile(path, dtype="<f4")
    require(path.stat().st_size == 4 * size and values.size == size and np.isfinite(values).all(),
            f"incomplete or nonfinite wind stream: {path.name}")
    return values


def geometry_brackets(support, target, original_targets, geometry_dir=FIXTURE):
    """Prove bracket coverage using the sealed geometry and each side's own target."""
    with zipfile.ZipFile(geometry_dir / "points.zip") as archive, archive.open("points.csv") as entry:
        rows = csv.DictReader(io.TextIOWrapper(entry, encoding="utf-8", newline=""))
        heights = {
            (row["member"], int(row["x"]), int(row["y"]), row["quantity"], int(row["level_top_down"])):
            (float(row["original"]), float(row["candidate"]))
            for row in rows if row["quantity"] in ("center_agl", "interface_agl")
        }
    counts = defaultdict(int)
    for member, spec in support["members"].items():
        targets = (original_targets[member], target)
        for x, y in spec["bilinear_cells"]:
            column = {(x, y), (x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)}
            require(column <= {tuple(xy) for xy in spec["geometry_cells"]}, f"{member} ({x},{y}): omitted slope column")
            for role, levels in enumerate(targets):
                for quantity, count in (("center_agl", LEVELS - 1), ("interface_agl", LEVELS)):
                    native = [heights[member, x, y, quantity, k][role] for k in reversed(range(count))]
                    if quantity == "center_agl":
                        native.insert(0, 0.0)
                    require(all(a < b for a, b in zip(native, native[1:])), "nonmonotonic native geometry")
                    for slot in support["shared_target_slots_bottom_up"][1:-1]:
                        require(native[0] < levels[slot] <= native[-1],
                                f"unsupported {member} ({x},{y}) slot {slot}, role {role}, {quantity}")
                        counts["center" if quantity == "center_agl" else "interface"] += 1
    return dict(counts)


def source_columns(args, member, spec):
    columns = spec["bilinear_cells"]
    winds = read_stream(args.reader_probe / f"{member}.uv.f32", 2 * LEVELS * math.prod(GRID_SHAPE))
    winds = winds.reshape(2, LEVELS, *GRID_SHAPE)
    motion = replay.load(args.handoff / member / "motion.json")
    require(len(motion["values"]) == LEVELS * math.prod(GRID_SHAPE), f"{member}: native motion dimensions")
    omega = np.asarray(motion["values"], dtype="<f4").reshape(LEVELS, *GRID_SHAPE)[::-1]
    require(bool(np.isfinite(omega).all()) and np.all(omega[-1] == 0), f"{member}: native motion or top zero")
    return [np.vstack((winds[:, :, y, x], omega[:, y, x])) for x, y in columns]


def compare_rows(member, columns, original, candidate, native):
    """Yield the complete native, prepared and directional point table."""
    for (x, y), orig, gpu, src in zip(columns, original, candidate, native, strict=True):
        require(bool(np.array_equal(orig[:3].view("<u4"), src.view("<u4"))),
                f"{member} ({x},{y}): original reader U/V or signed omega differ from verified source")
        for control in (orig[7:10], gpu[3:6]):
            require(bool(np.array_equal(control[:, [0, -1]], control[0, [0, -1]][None, :].repeat(3, axis=0))),
                    f"{member} ({x},{y}): slope control modified an endpoint")
        for values, full, geometric in ((orig[7:10], orig[5], orig[6]), (gpu[3:6], gpu[2], gpu[6])):
            require(bool(np.array_equal(values[0, [0, -1]], full[[0, -1]]))
                    and bool(np.array_equal(full[[0, -1]], geometric[[0, -1]])),
                    f"{member} ({x},{y}): W endpoint is not a native interface copy")

        for quantity, reference, actual, slots, policy in (
            ("u10", orig[0, :1], src[0, :1], range(1), "source"),
            ("v10", orig[1, :1], src[1, :1], range(1), "source"),
            ("native_u", orig[0, :0:-1], src[0, :0:-1], range(LEVELS - 1), "source"),
            ("native_v", orig[1, :0:-1], src[1, :0:-1], range(LEVELS - 1), "source"),
            ("omega", orig[2, ::-1], src[2, ::-1], range(LEVELS), "source"),
            ("geometric_w", orig[6, ::-1], gpu[6, ::-1], range(LEVELS), "geometric"),
            ("shared_u", orig[3], gpu[0], range(LEVELS), "combined"),
            ("shared_v", orig[4], gpu[1], range(LEVELS), "combined"),
            ("shared_w", orig[5], gpu[2], range(LEVELS), "combined"),
            ("zero_slope_w", orig[7], gpu[3], range(LEVELS), "combined"),
            ("x_slope_w", orig[8, 1:-1].astype(float) - orig[7, 1:-1],
             gpu[4, 1:-1].astype(float) - gpu[3, 1:-1], range(1, LEVELS - 1), "combined"),
            ("y_slope_w", orig[9, 1:-1].astype(float) - orig[7, 1:-1],
             gpu[5, 1:-1].astype(float) - gpu[3, 1:-1], range(1, LEVELS - 1), "combined"),
        ):
            for slot, expected, observed in zip(slots, reference, actual, strict=True):
                expected, observed = float(expected), float(observed)
                error = observed - expected
                if policy == "geometric":
                    limit = max(VERTICAL_VELOCITY_ABS_TOL_MS, VERTICAL_VELOCITY_REL_TOL * abs(expected))
                elif policy == "combined":
                    limit = WIND_ABS + WIND_REL * max(abs(expected), abs(observed))
                else:
                    limit = 0.0
                original_slot = LEVELS - slot if quantity in {"native_u", "native_v", "omega", "geometric_w"} else slot + 1
                yield dict(member=member, x=x, y=y, slot=slot, original_fortran_slot=original_slot, quantity=quantity,
                           original=expected, candidate=observed, signed_error=error, absolute_error=abs(error),
                           limit=limit, within_policy=abs(error) <= limit)


def stable_candidate(receipt):
    """Exclude the context and its descendant handles as in the #288 repeat check."""
    stable = deepcopy(receipt)
    target = stable["target"]["identity"]
    context = target["initial_source"].pop("device_context_identity")
    require(len(context) == len(target.pop("identity_sha256")) == 64, "invalid device context or target handle")
    handles = set()
    for row in stable["members"].values():
        require(row["source"].pop("device_context_identity") == context, "foreign device context")
        handles.add(row["w"].pop("prepared_uv_sha256"))
    require(len(handles) == len(replay.MEMBERS) and all(len(handle) == 64 for handle in handles),
            "invalid prepared U/V handles")
    return stable


def sampled_slots(support, target, original_targets, device, same_point):
    """Map all archived stages to the actual member/height slots they can read."""
    member_at = {spec["valid_time_epoch_seconds"]: member for member, spec in support["members"].items()}
    slots = {member: set() for member in member_at.values()}
    require(len(same_point["queries"]) == 8, "missing #281 same-point queries")
    for row in same_point["queries"]:
        require(row["state"] == "PASS" and len(row["components"]) == 3
                and all(part["state"] == "PASS" for part in row["components"]), "incomplete #281 wind control")
        for epoch in row["bracket_epoch_seconds"]:
            member = member_at[epoch]
            heights = original_targets[member].tolist()
            indices = [bisect_left(heights, height) for height in row["original_target_bounds_m_agl"]]
            require(len(indices) == 2 and indices[1] == indices[0] + 1
                    and [heights[index] for index in indices] == row["original_target_bounds_m_agl"],
                    "original query bounds differ from the prepared target")
            slots[member].update(indices)
    for step in device["steps"]:
        members = [member_at[time["epoch_seconds"]] for time in step["sources"]["source_times"]]
        for lane in step["lanes"]:
            for stage in ("current_query", "endpoint_query"):
                upper = bisect_left(target, lane[stage]["height_agl_m"])
                require(0 < upper < len(target), "production query outside the prepared target")
                for member in members:
                    slots[member].update((upper - 1, upper))
    return {member: sorted(values) for member, values in slots.items()}


def gpu_evidence(rows, basis, artifacts, raw_hashes, shader_hashes, adapter, revision=CANDIDATE_REVISION):
    """Use the #281 error-in-limit-units encoding for heterogeneous field magnitudes."""
    device_rows = [row for row in rows if row["quantity"] in PREPARED_QUANTITIES]
    errors = [row["absolute_error"] / row["limit"] for row in device_rows]
    failure_index = next((index for index, error in enumerate(errors) if error > 1), None)
    count = len(errors)
    compared = count if failure_index is None else failure_index + 1
    def digest(value):
        return replay.provenance.hash_bytes(replay.provenance.canonical_json(value))

    return {
        "schema": {"id": "flexpart-gpu.gpu-execution-evidence", "version": 1}, "case_id": replay.CASE_ID,
        "candidate": {
            "implementation_id": "production-shared-height-uvw/error-in-limit-units",
            "revision": revision, "shader_sha256": digest(shader_hashes),
            "input_sha256": digest({"paired": basis, "native_geometry": artifacts}),
        },
        "execution": {"status": "passed", "calculation_path": "wgsl_device", "adapter": adapter,
                      "failure": None, "skip_reason": None},
        "oracle": {
            "implementation_id": "FLEXPART-11.1 verttransform_ecmwf and verttransform_ecmwf_windfields",
            "revision": PIN, "executable_sha256": ORIGINAL_EXECUTABLE,
            "output_sha256": digest({name: sha for name, sha in raw_hashes.items() if name.endswith(".original.f32")}),
        },
        "comparison": {
            "verdict": "passed" if failure_index is None else "failed",
            "policy": {"absolute_tolerance": 1.0, "relative_tolerance": 0.0},
            "compared_value_count": compared, "oracle_value_count": count, "candidate_value_count": count,
            "max_absolute_error": max(errors[:compared]),
            "max_relative_error": 1.0 if any(errors[:compared]) else 0.0,
            "first_failure": None if failure_index is None else {
                "kind": "tolerance_exceeded", "index": failure_index, "oracle_value": 0.0,
                "candidate_value": errors[failure_index],
            },
        },
    }


def prepare_inputs(args):
    paired_dir = args.m1_paired_dir or replay.ETEX / "m1-paired-production-v1"
    production, oracle, device, repeat, trace, basis = resolved.verified_pair(replay.CASE, paired_dir, args)
    require(replay.same_device_result(device, repeat), "candidate repeat changed")
    state, artifacts = verify_handoff(device, trace, basis)
    require(state == "EQUIVALENT", "native geometry comparison did not pass")
    support = replay.load(FIXTURE / "support.json")
    _, grids, _, _ = resolved.verified_members(args, production, oracle, device["input"])
    resolved.coverage_evidence(device, trace, args)
    resolved.grid_evidence(replay.load(replay.CASE), device, grids, trace)
    wind = resolved.check_control(resolved.WIND, production["inputs_sha256"][resolved.WIND.relative_to(replay.ROOT).as_posix()])
    gpu = replay.load(args.candidate / "candidate.json")
    candidate_identities(gpu, device, FIXTURE / "support.json", "flexpart-gpu.m1-candidate-prepared-wind.v1")
    verify_wind_observations(args, gpu, device)
    return support, artifacts, basis, wind, gpu, device


def verify_wind_observations(args, gpu, device):
    shader_names = ("shared_height_uv", "shared_height_w_remap", "interior_w_slope")
    for name in shader_names:
        replay.check_hash(replay.ROOT / "src/shaders" / f"{name}.wgsl", gpu["shader_sha256"][name])
        require(gpu["shader_sha256"][name] == device["shader_sha256"][name], f"{name}: shader differs from #288")
    replay.check_hash(args.candidate_executable, gpu["executable_sha256"])
    target = np.asarray(gpu["target"]["heights_m_agl"], dtype="<f4")
    require(target.size == LEVELS and np.isfinite(target).all() and (np.diff(target) > 0).all()
            and replay.provenance.hash_bytes(target.tobytes()) == gpu["target"]["height_sha256"],
            "invalid candidate target height values")
    repeat_gpu = replay.load(args.candidate_repeat / "candidate.json")
    require(stable_candidate(gpu) == stable_candidate(repeat_gpu), "candidate observations did not reproduce")
    for directory in (args.original, args.original_repeat):
        replay.check_hash(directory / "m1-prepared-wind-oracle", ORIGINAL_EXECUTABLE)


def compare(args, prepared=None, geometry_dir=FIXTURE, revision=CANDIDATE_REVISION):
    support, artifacts, basis, wind, gpu, device = prepare_inputs(args) if prepared is None else prepared
    targets = {}
    paired = {}
    raw_paths = []
    for member, spec in support["members"].items():
        columns = spec["bilinear_cells"]
        proof = gpu["members"][member]
        require(proof["columns"] == columns and proof["production_column_status"] == proof["control_column_status"] == 2,
                f"{member}: omitted wind column or failed device preparation")
        reference_path = args.original / f"{member}.original.f32"
        candidate_path = args.candidate / f"{member}.candidate.f32"
        replay.check_hash(candidate_path, proof["raw_sha256"])
        replay.check_hash(args.candidate_repeat / candidate_path.name, proof["raw_sha256"])
        replay.check_hash(args.original_repeat / reference_path.name, replay.provenance.digest(reference_path))
        reference = read_stream(reference_path, LEVELS * (1 + 10 * len(columns)))
        targets[member] = reference[:LEVELS]
        original = np.concatenate((reference[LEVELS:LEVELS * (1 + 6 * len(columns))].reshape(-1, 6, LEVELS),
                                   reference[LEVELS * (1 + 6 * len(columns)):].reshape(-1, 4, LEVELS)), axis=1)
        candidate = read_stream(candidate_path, LEVELS * 7 * len(columns)).reshape(-1, 7, LEVELS)
        paired[member] = (columns, original, candidate, source_columns(args, member, spec))
        raw_paths.extend((reference_path, candidate_path))
    original_height = np.fromstring((args.reader_probe / "oracle.txt").read_text().splitlines()[0], sep=" ", dtype="<f4")
    require(all(np.array_equal(t, original_height) for t in targets.values()), "original target differs from #270/#272")
    target = gpu["target"]["heights_m_agl"]
    brackets = geometry_brackets(support, target, targets, geometry_dir)
    stage_slots = sampled_slots(support, target, targets, device, replay.load(resolved.WIND))
    rows = [row for member, values in paired.items() for row in compare_rows(member, *values)]
    by_quantity = defaultdict(list)
    for row in rows:
        by_quantity[row["quantity"]].append(row)
    first = next((row for row in rows if not row["within_policy"]), None)
    prepared_state = "INPUT_MISMATCH" if first else "EQUIVALENT"
    first_stage_support_failure = next((row for row in rows if row["quantity"] in {"shared_u", "shared_v", "shared_w"}
                                       and row["slot"] in stage_slots[row["member"]] and not row["within_policy"]), None)
    raw_hashes = {path.name: replay.provenance.digest(path) for path in raw_paths}
    with zipfile.ZipFile(args.output / "observations.zip", "x", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in raw_paths:
            archive.writestr(zipfile.ZipInfo(path.name), path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        with archive.open("points.csv", "w") as entry, io.TextIOWrapper(entry, encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    return {
        "schema": "flexpart-gpu.m1-prepared-wind-comparison.v1", "case_id": replay.CASE_ID,
        "state": prepared_state, "preregistration": PREREGISTRATION, "paired": basis,
        "audit_fields": {FIELDS[0]: prepared_state, FIELDS[1]: prepared_state, FIELDS[2]: "NOT_DEMONSTRATED"},
        "first_failure": first, "native_geometry_artifacts_sha256": artifacts,
        "geometry_brackets": brackets, "unsupported_stencils": [],
        "oracle": {"revision": PIN, "executable_sha256": ORIGINAL_EXECUTABLE, "build_image": ORACLE_IMAGE},
        "candidate": gpu, "same_point_control": wind,
        "reproduced_raw_observations": True,
        "gpu_execution_evidence": gpu_evidence(rows, basis, artifacts, raw_hashes, gpu["shader_sha256"], gpu["adapter"], revision),
        "sampled_slots_by_member": stage_slots, "first_sampled_support_failure": first_stage_support_failure,
        "representation_scope": "Prepared forcing and sampled branch ordering for the frozen case only. "
                                "The #280 conditional ground action and #204/#289 placement precision are separate.",
        "raw_sha256": raw_hashes,
        "observations_sha256": replay.provenance.digest(args.output / "observations.zip"),
        "statistics": {name: summarize(group) for name, group in by_quantity.items()},
    }


def resolved_audit(args, report, fresh_vertical=None):
    """Attach the verified #294 finding to a fresh #293-resolved canonical audit."""
    audit = resolved.audit
    args.m1_native_geometry = True
    paired_dir = args.m1_paired_dir or replay.ETEX / "m1-paired-production-v1"
    result = audit.evaluate_resolved_m1(replay.CASE, paired_dir, args)
    require(result["verdict"] == audit.VERDICT_NOT_DEMONSTRATED
            and all(field["status"] == ("not_demonstrated" if field["field_id"] in FIELDS else "equivalent")
                    for field in result["fields"]), "the #293 baseline audit did not reproduce")
    if fresh_vertical is not None:
        index = next(i for i, row in enumerate(result["fields"]) if row["field_id"] == audit.FIELD_VERTICAL_COORDINATE)
        result["fields"][index] = fresh_vertical
        result["provenance_dependency"]["note"] += " The #314 replay refreshes the scoped native geometry and prepared winds."
    verdict = report["state"]
    evidence = {"prepared_wind_comparison_sha256": replay.provenance.digest(args.output / "comparison.json"),
                "first_failure": report["first_failure"], "first_sampled_support_failure": report["first_sampled_support_failure"]}
    for index, field in enumerate(result["fields"]):
        field_id = field["field_id"]
        if field_id in FIELDS[:2]:
            if verdict == "INPUT_MISMATCH":
                result["fields"][index] = audit._mismatch(
                    field_id, "The paired original and production GPU prepared winds exceed the existing field policy.",
                    field["candidate"] | evidence, field["oracle"])
            else:
                result["fields"][index] = audit._equivalent(
                    field_id, "Paired original and production GPU prepared winds agree on the declared support.",
                    field["candidate"] | evidence, field["oracle"])
        elif field_id == FIELDS[2]:
            result["fields"][index] = audit._not_demonstrated(
                field_id, "The same-point control supports the frozen PBL sampling branch. "
                          "The field-wide forcing comparison and separate placement and boundary evidence "
                          "do not establish equivalence for all declared representation differences.",
                field["candidate"] | evidence, field["oracle"])
    result["verdict"] = audit._overall_verdict(result["fields"])
    return audit._validate_report(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    resolved.add_arguments(parser)
    for name in ("original", "original-repeat", "candidate", "candidate-repeat", "candidate-executable", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = resolved.offline_paths(parser, parser.parse_args())
    args.output.mkdir(parents=True, exist_ok=False)
    try:
        report = compare(args)
        replay.write_json(args.output / "comparison.json", report)
        replay.write_json(args.output / "input-equivalence.json", resolved_audit(args, report))
    except resolved.EVIDENCE_ERRORS as error:
        report = {"schema": "flexpart-gpu.m1-prepared-wind-comparison.v1", "case_id": replay.CASE_ID,
                  "state": "BLOCKED", "reason": str(error)}
        filename = "blocked.json" if (args.output / "comparison.json").exists() else "comparison.json"
        replay.write_json(args.output / filename, report)
    return {"EQUIVALENT": 0, "BLOCKED": 2, "INPUT_MISMATCH": 3}[report["state"]]


if __name__ == "__main__":
    raise SystemExit(main())
