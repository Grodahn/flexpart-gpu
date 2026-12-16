#!/usr/bin/env python3
"""Compare the native #30 geometry supplied to the frozen M1 production path."""

import argparse
from collections import defaultdict
import csv
import io
import math
from pathlib import Path
import shutil
import sys
import zipfile

import numpy as np

from m1_geometry_support import FIXTURE, HANDOFF_SELECTION, frozen_support, replay
import m1_resolved_inputs as resolved

sys.path[:0] = [str(replay.ROOT / "scripts" / name) for name in ("etex", "vertical")]
import check_reader_envelope as reader
from compare_oracle_column import (
    HEIGHT_ABS_TOL_M, HEIGHT_REL_TOL, PRESSURE_ABS_TOL_PA, PRESSURE_REL_TOL,
)

ORACLE_EXECUTABLE = "44c1ddff0e61bdbdf9d19c3d450bc297249b5fc234f659fffbd292dc7af02adc"
PIN = "c70586c2b7f5258850705325881c61f557ea9bd8"
GRID_SHAPE = (41, 65)
POLICIES = {
    "source_pressure": {"owner": "#266", "rule": "exact independently decoded parameter 134 rounded to binary32"},
    "source_terrain": {"owner": "#266", "rule": "candidate must equal nearest binary32 of geopotential/9.81; "
                       "original reader must be within its existing two-ULP bound of that binary64 quotient"},
    "native_pressure": {"owner": "#30/#264", "absolute": PRESSURE_ABS_TOL_PA, "relative": PRESSURE_REL_TOL},
    "native_height": {"owner": "#30/#264", "absolute": HEIGHT_ABS_TOL_M, "relative": HEIGHT_REL_TOL},
}
QUANTITIES = {
    "surface_pressure": ("Pa", None, "source_pressure"),
    "terrain": ("m", "ASL (ERA5 geopotential / 9.81 m/s²)", "source_terrain"),
    "center_pressure": ("Pa", None, "native_pressure"),
    "center_agl": ("m", "AGL", "native_height"),
    "center_asl": ("m", "ASL (AGL + local terrain)", "native_height"),
    "interface_pressure": ("Pa", None, "native_pressure"),
    "interface_agl": ("m", "AGL", "native_height"),
    "interface_asl": ("m", "ASL (AGL + local terrain)", "native_height"),
}


def original_stream(path):
    """Read the probe layout in raw little-endian binary32, bottom-up in z."""
    data = np.fromfile(path, dtype="<f4")
    require = replay.require
    require(data.size == (2 + 5 * reader.INTERFACE_COUNT) * math.prod(GRID_SHAPE) and np.isfinite(data).all(),
            f"incomplete or nonfinite Fortran geometry: {path.name}")
    grids = data.reshape(-1, *GRID_SHAPE)
    ps, terrain = grids[:2]
    omega, pc, zc, pi, zi = np.split(grids[2:], 5)
    return ps, terrain, omega, pc, zc, pi, zi


def candidate_identities(candidate, device, support_path, schema="flexpart-gpu.m1-candidate-geometry-observation.v1"):
    """Join the actual #30 objects and uploads to the archived resident input identities."""
    replay.require(candidate["schema"] == schema
                   and candidate["adapter"] == device["adapter"]
                   and candidate["input"] == device["input"]
                   and candidate["target"]["height_sha256"] == device["target"]["height_sha256"]
                   and candidate["target"]["status"] == device["target"]["status"],
                   "candidate observation identity")
    replay.check_hash(support_path, candidate["support_sha256"])
    replay.require(set(candidate["members"]) == set(replay.MEMBERS), "candidate geometry member inventory")
    for step_index, step in enumerate(device["steps"]):
        members = replay.MEMBERS[step_index // 2:step_index // 2 + 2]
        for index, member in enumerate(members):
            row = candidate["members"][member]
            source = row["source"]
            identities = step["sources"]
            replay.require((source["snapshot_sha256"], source["geometry_identity"], source["geometry_provenance"]) ==
                           (identities["source_snapshot_sha256"][index], identities["geometry_identity"][index],
                            identities["geometry_provenance"][index]),
                           f"{member}: candidate geometry does not belong to #288")
            stable_w = {key: value for key, value in row["w"].items() if key != "prepared_uv_sha256"}
            for sample in step["sampling"]:
                shared = sample["shared_height"]
                # This handle hashes U/V metadata containing a process-local context ID.
                archived_w = shared["corrected_w"][index]
                replay.require(source["input_sha256"] == shared["source_input_sha256"][index]
                               and stable_w == {key: value for key, value in archived_w.items()
                                                if key != "prepared_uv_sha256"},
                               f"{member}: candidate geometry/motion upload does not belong to #288")


def frozen_observation_hashes(args, candidate=None):
    """Lock the retained raw Fortran and selected runtime values, excluding run-local handles."""
    manifest = replay.load(FIXTURE / "handoff.json")
    reference = FIXTURE / "comparison.json"
    replay.check_hash(reference, manifest["artifacts"]["comparison.json"])
    locked = replay.load(reference)["members"]
    for member in replay.MEMBERS:
        replay.check_hash(args.oracle_dir / f"{member}.geometry.f32", locked[member]["original_raw_geometry_sha256"])
        if candidate is None:
            continue
        replay.require(columns_digest(candidate["members"][member]) == locked[member]["candidate_columns_sha256"],
                       f"{member}: candidate geometry values changed from the retained observation")


def columns_digest(observation):
    return replay.provenance.hash_bytes(replay.provenance.canonical_json(observation["columns"]))


def check_column(center, interfaces, ps, terrain):
    """Check order, pressure staggering and physical datum on either side."""
    replay.require(center.shape == (137, 3) and interfaces.shape == (138, 3)
                   and np.isfinite(center).all() and np.isfinite(interfaces).all(),
                   "invalid or missing native centers/interfaces")
    replay.require(all(np.all(np.diff(grid[:, 0]) > 0) and np.all(np.diff(grid[:, 1]) < 0)
                       and np.array_equal(grid[:, 1] + terrain, grid[:, 2])
                       for grid in (center, interfaces))
                   and np.all((interfaces[:-1, 0] < center[:, 0]) & (center[:, 0] < interfaces[1:, 0]))
                   and interfaces[0, 0] == 0 and interfaces[-1, 0] == ps and interfaces[-1, 1] == 0,
                   "native ordering, pressure staggering or AGL/ASL datum")


def datum_and_sources(args, member, spec, ps, terrain, omega):
    """Reuse the admitted original reader stream and its independent GRIB controls."""
    source = spec["source"]["sources_sha256"]
    fort15 = args.vertical_replay / f"run-{member[6:8]}-{member[8:]}" / "fort.15"
    surface = args.reader / member / "surface.grib"
    rain = args.rain / f"flux{member}"
    slots = args.reader / member / "complete.float32"
    for path in (fort15, surface, rain, slots, args.reader / member / "complete.grib"):
        replay.check_hash(path, source[path.name])
    analysis = next(time for time in reader.ANALYSES if reader.stamp(time) == member)
    fields, pv = reader.decode_inputs(fort15, rain, surface, analysis)
    reader.compare(fields, pv, slots)
    # Bind this fresh Fortran call to the original independently verified reader.
    flat = np.fromfile(slots, dtype="<f4")
    start = 4 + 4 * 138
    end = start + 138 * math.prod(GRID_SHAPE)
    replay.require(np.array_equal(omega.ravel(), flat[start:end])
                   and np.array_equal(ps.ravel(), flat[end:end + ps.size])
                   and np.array_equal(terrain.ravel(), flat[end + ps.size:end + 2 * ps.size]),
                   f"{member}: original pressure, terrain or interface 77 slots differ from #266")
    return (fields[134, 1].reshape(GRID_SHAPE)[::-1],
            fields[129, 0].reshape(GRID_SHAPE)[::-1] / reader.GRAVITY)


def center_and_interface(pc, zc, pi, zi, terrain):
    # The reader's artificial ground center is separate from the 137 native centers.
    return (np.column_stack((pc[:0:-1], zc[:0:-1], zc[:0:-1] + terrain)),
            np.column_stack((pi[::-1], zi[::-1], zi[::-1] + terrain)))


def paired_rows(args, member, spec, observed):
    cells = observed["columns"]
    replay.require([row["xy"] for row in cells] == spec["geometry_cells"],
                   f"{member}: missing, duplicated or misordered geometry cells")
    path = args.oracle_dir / f"{member}.geometry.f32"
    ps, terrain, omega, pc, zc, pi, zi = original_stream(path)
    source_ps, source_terrain = datum_and_sources(args, member, spec, ps, terrain, omega)
    for row in cells:
        x, y = row["xy"]
        original = center_and_interface(pc[:, y, x], zc[:, y, x], pi[:, y, x], zi[:, y, x], terrain[y, x])
        actual_ps, actual_terrain = map(np.float32, (row["surface_pressure_pa"], row["terrain_asl_m"]))
        candidate = tuple(np.asarray(row[key], dtype="f4") for key in ("centers", "interfaces"))
        check_column(*original, ps[y, x], terrain[y, x])
        check_column(*candidate, actual_ps, actual_terrain)
        yield x, y, "surface_pressure", None, float(ps[y, x]), float(actual_ps), float(source_ps[y, x])
        yield x, y, "terrain", None, float(terrain[y, x]), float(actual_terrain), float(source_terrain[y, x])
        for prefix, before, after in zip(("center", "interface"), original, candidate, strict=True):
            for level, (expected, actual) in enumerate(zip(before, after, strict=True)):
                for name, old, new in zip(("pressure", "agl", "asl"), expected, actual, strict=True):
                    yield x, y, f"{prefix}_{name}", level, float(old), float(new), None


def compare_point(quantity, original, candidate, independent):
    policy_id = QUANTITIES[quantity][2]
    policy = POLICIES[policy_id]
    signed = candidate - original
    absolute = abs(signed)
    relative = absolute / abs(original) if original != 0 and quantity not in ("terrain", "center_asl", "interface_asl") else None
    if policy_id == "source_pressure":
        accepted = original == candidate == np.float32(independent)
    elif policy_id == "source_terrain":
        normalized = np.float32(independent)
        # Exact candidate source decode and the independently established #266 reader envelope.
        accepted = candidate == normalized and abs(original - independent) <= 2 * np.spacing(abs(normalized))
    else:
        accepted = absolute <= max(policy["absolute"], policy["relative"] * abs(original))
    return signed, absolute, relative, bool(accepted)


def summarize(rows):
    largest = max(rows, key=lambda row: row["absolute_error"])
    return {"count": len(rows), "outside": sum(not row["within_policy"] for row in rows),
            "mean_absolute_error": math.fsum(row["absolute_error"] for row in rows) / len(rows),
            "signed_range": [min(row["signed_error"] for row in rows), max(row["signed_error"] for row in rows)],
            "largest": largest}


def compare(args, support, candidate, basis):
    statistics = defaultdict(list)
    points = args.output / "points.zip"
    with (zipfile.ZipFile(points, "x", compression=zipfile.ZIP_DEFLATED) as archive,
          archive.open("points.csv", "w") as entry,
          io.TextIOWrapper(entry, encoding="utf-8", newline="") as stream):
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(("member", "x", "y", "level_top_down", "original_fortran_slot", "quantity", "original", "candidate",
                         "independent_source", "signed_error", "absolute_error", "relative_error", "within_policy"))
        for member, spec in support["members"].items():
            for x, y, quantity, level, before, after, independent in paired_rows(
                    args, member, spec, candidate["members"][member]):
                delta, absolute, relative, accepted = compare_point(quantity, before, after, independent)
                writer.writerow((member, x, y, level, 138 - level if level is not None else None,
                                 quantity, before, after, independent,
                                 delta, absolute, relative, int(accepted)))
                row = dict(member=member, xy=[x, y], level=level, original=before, candidate=after,
                           signed_error=delta, absolute_error=absolute, within_policy=accepted)
                for key in (quantity, f"{quantity}/member/{member}", f"{quantity}/cell/{x},{y}",
                            f"{quantity}/level/{level}" if level is not None else quantity + "/surface"):
                    statistics[key].append(row)
    summary = {key: summarize(rows) for key, rows in statistics.items()}
    return {
        "schema": "flexpart-gpu.m1-native-geometry-comparison.v1",
        "case_id": replay.CASE_ID,
        "state": "INPUT_MISMATCH" if any(summary[q]["outside"] for q in QUANTITIES) else "EQUIVALENT",
        "paired": basis,
        "support_sha256": replay.provenance.digest(FIXTURE / "support.json"),
        "points_sha256": replay.provenance.digest(points),
        "source_pressure_motion": "same hash-verified fort.15: 134 Pa and 77 Pa/s (positive pressure-increasing)",
        "shared_initializer": {"owner": "#272", "height_sha256": candidate["target"]["height_sha256"],
                               "status": candidate["target"]["status"]},
        "quantities": QUANTITIES,
        "policies": POLICIES,
        "raw_representation": {
            "original": "little-endian binary32, bottom-up with artificial center at Fortran slot 1",
            "candidate": "Rust binary32 JSON from the existing runtime view, top-down",
            "original_asl": "binary32 AGL (actual original routine) + local terrain (actual original reader)",
            "normalization": "Pa and m; x/y southwest; original centers reverse slots 2..138, interfaces 1..138",
        },
        "members": {member: {
            "original_reader": spec["source"]["sources_sha256"],
            "original_raw_geometry_sha256": replay.provenance.digest(args.oracle_dir / f"{member}.geometry.f32"),
            "candidate_geometry_identity": candidate["members"][member]["source"]["geometry_identity"],
            "candidate_columns_sha256": columns_digest(candidate["members"][member]),
            "candidate_uv_upload_sha256": candidate["members"][member]["source"]["input_sha256"],
            "candidate_w_upload_sha256": candidate["members"][member]["w"]["interface_input_sha256"],
        } for member, spec in support["members"].items()},
        "original_probe": {"pin": PIN, "executable_sha256": ORACLE_EXECUTABLE,
                           "source_lf_sha256": replay.provenance.hash_bytes(
                               (replay.ROOT / "scripts/etex/m1_geometry_oracle.f90").read_text(
                                   encoding="utf-8").encode())},
        "candidate_probe": {"executable_sha256": candidate["executable_sha256"], "adapter": candidate["adapter"],
                            "raw_sha256": replay.provenance.digest(args.candidate)},
        "statistics": summary,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    resolved.add_arguments(parser)
    for name in ("oracle-dir", "candidate", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    args = resolved.offline_paths(parser, parser.parse_args())
    args.m1_paired_dir = args.m1_paired_dir or replay.ETEX / "m1-paired-production-v1"
    if args.output == FIXTURE:
        parser.error("use a fresh output directory")
    args.output.mkdir(parents=True, exist_ok=False)
    try:
        support_path = FIXTURE / "support.json"
        support = replay.load(support_path)
        replay.require(support == frozen_support(args.m1_paired_dir), "preregistered support changed or incomplete")
        candidate_execution, oracle, device, repeat, trace, basis = resolved.verified_pair(
            replay.CASE, args.m1_paired_dir, args)
        replay.require(replay.same_device_result(device, repeat), "candidate repeat changed")
        _, grids, _, _ = resolved.verified_members(args, candidate_execution, oracle, device["input"])
        resolved.coverage_evidence(device, trace, args)
        resolved.grid_evidence(replay.load(replay.CASE), device, grids, trace)
        candidate = replay.load(args.candidate)
        candidate_identities(candidate, device, support_path)
        replay.check_hash(args.oracle_dir / "m1-geometry-oracle", ORACLE_EXECUTABLE)
        frozen_observation_hashes(args, candidate)
        report = compare(args, support, candidate, basis)
    except resolved.EVIDENCE_ERRORS as error:
        replay.write_json(args.output / "comparison.json", {
            "schema": "flexpart-gpu.m1-native-geometry-comparison.v1", "case_id": replay.CASE_ID,
            "state": "BLOCKED", "reason": str(error),
        })
        return 2
    publish(args.output, report)
    return 0 if report["state"] == "EQUIVALENT" else 3


def publish(output, report):
    replay.write_json(output / "comparison.json", report)
    shutil.copyfile(FIXTURE / "support.json", output / "support.json")
    replay.write_json(output / "handoff.json", {
        "schema": "flexpart-gpu.m1-native-geometry-handoff.v1",
        "case_id": replay.CASE_ID,
        "geometry_state": report["state"],
        "artifacts": {
            "support.json": report["support_sha256"],
            "comparison.json": replay.provenance.digest(output / "comparison.json"),
            "points.zip": report["points_sha256"],
        },
        "selection": HANDOFF_SELECTION,
        "limitations": [
            "Regional mother non-ETA path for the frozen case and three named analyses only.",
            "Initializer search and the 138-slot shared target use separate #272 evidence.",
            "Prepared winds, geometric W values, slope corrections and PBL wind mapping belong to #294.",
        ],
    })


if __name__ == "__main__":
    sys.exit(main())
