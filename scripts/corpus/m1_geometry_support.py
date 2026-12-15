"""Pre-comparison support for the frozen M1 pair."""

import json
import math
from pathlib import Path

import replay_m1_paired_production as replay


def support(device, trace):
    """Cover both members of each observed bracket, including zero-weight endpoints."""
    columns = {member: set() for member in replay.MEMBERS}
    query_count = {"original": 0, "candidate": 0}

    def add(times, x, y, role):
        i, j = math.floor(x), math.floor(y)
        replay.require(1 <= i < 63 and 1 <= j < 39, "unsupported outer slope stencil")
        query_count[role] += 1
        corners = {(i, j), (i + 1, j), (i, j + 1), (i + 1, j + 1)}
        for time in times:
            columns[replay.MEMBERS[replay.ANALYSES.index(time)]].update(corners)

    for row in trace.values():
        if row["stage"] in ("current_pbl", "endpoint"):
            x, y, _ = map(replay.f32, replay.grid_xyz(row))
            add([replay.START + time for time in row["member_times_s"]], x, y, "original")
    for step in device["steps"]:
        times = tuple(time["epoch_seconds"] for time in step["sources"]["source_times"])
        for lane in step["lanes"]:
            for key in ("current_query", "endpoint_query"):
                query = lane[key]
                add(times, query["cell_x"], query["cell_y"], "candidate")

    replay.require(query_count == {"original": 128, "candidate": 128}, "incomplete query coverage")
    status, flat_cell = device["target"]["status"]
    replay.require(status == 2 and 0 <= flat_cell < 65 * 41, "missing #272 initializer column")
    initial_y, initial_x = divmod(flat_cell, 65)
    members = {}
    for member, time, source in zip(replay.MEMBERS, replay.ANALYSES,
                                    device["input"]["staged_members"], strict=True):
        corners = columns[member]
        replay.require(corners, f"missing query corners for {member}")
        halo = {(x + dx, y + dy) for x, y in corners for dx, dy in
                ((1, 0), (-1, 0), (0, 1), (0, -1))} - corners
        initializer = {(initial_x, initial_y)} if member == replay.MEMBERS[0] else set()
        members[member] = {
            "valid_time_epoch_seconds": time,
            "source": source,
            "bilinear_cells": sorted(corners),
            "slope_neighbors_only": sorted(halo),
            "initializer_columns": sorted(initializer),
            "geometry_cells": sorted(corners | halo | initializer),
        }
    return {
        "schema": "flexpart-gpu.m1-native-geometry-support.v1",
        "case_id": replay.CASE_ID,
        "grid": {"nx": 65, "ny": 41, "origin_lon_lat_degrees": [-8, 43],
                 "spacing_degrees": [0.25, 0.25], "indexing": "zero-based southwest (x,y)"},
        "native_centers_top_down": list(range(137)),
        "native_interfaces_top_down": list(range(138)),
        "shared_target_slots_bottom_up": list(range(138)),
        "initializer_pressure_scan": {"member": replay.MEMBERS[0], "y": initial_y, "x_inclusive": [0, initial_x],
                                      "evidence_owner": "#272"},
        "query_count": query_count,
        "members": members,
    }


def frozen_support(paired_dir):
    """Verify the archived query bytes before deriving the declared support."""
    manifest = paired_dir / "run-manifest.json"
    artifacts = [("candidate observations", paired_dir / "device.json", "candidate"),
                 ("original trace", replay.ORIGINAL / "frozen-trace.txt", "oracle")]
    verification = replay.provenance.verify_artifact_set(manifest, artifacts)
    replay.require(verification["state"] == "VERIFIED", "missing support query provenance")
    device = replay.load(artifacts[0][1])
    with artifacts[1][1].open(encoding="utf-8") as stream:
        trace = replay.index_trace(map(json.loads, stream))
    result = support(device, trace)
    return json.loads(json.dumps(result)) | {"query_evidence_sha256": {
        "paired_manifest": replay.provenance.digest(manifest),
        "candidate_device": replay.provenance.digest(artifacts[0][1]),
        "original_trace": replay.provenance.digest(artifacts[1][1]),
    }}


FIXTURE = replay.ETEX / "m1-native-geometry-v1"
HANDOFF_SELECTION = {
    "prepared_uv_w_cells": "bilinear_cells",
    "w_slope_geometry_only": "slope_neighbors_only",
    "native_uv": "native_centers_top_down",
    "native_w": "native_interfaces_top_down",
    "target_uv_w": "shared_target_slots_bottom_up",
    "surface_uv": "10 m wind at each bilinear cell",
}


def verify_handoff(device, trace, basis, directory=FIXTURE):
    """Admit only the versioned report for the current, verified #288 pair."""
    manifest = replay.load(directory / "handoff.json")
    artifacts = manifest["artifacts"]
    replay.require(manifest["schema"] == "flexpart-gpu.m1-native-geometry-handoff.v1"
                   and manifest["case_id"] == replay.CASE_ID
                   and manifest["selection"] == HANDOFF_SELECTION
                   and set(artifacts) == {"support.json", "comparison.json", "points.csv.gz"},
                   "invalid native geometry handoff")
    for name, digest in artifacts.items():
        replay.check_hash(directory / name, digest)
    declared = replay.load(directory / "support.json")
    expected = json.loads(json.dumps(support(device, trace)))
    expected["query_evidence_sha256"] = {
        "paired_manifest": basis["run_manifest_sha256"],
        "candidate_device": basis["device_sha256"],
        "original_trace": basis["original_trace_sha256"],
    }
    replay.require(expected == declared, "native geometry support does not cover the verified pair")
    report = replay.load(directory / "comparison.json")
    replay.require(report["schema"] == "flexpart-gpu.m1-native-geometry-comparison.v1"
                   and report["case_id"] == replay.CASE_ID and report["paired"] == basis
                   and report["support_sha256"] == artifacts["support.json"]
                   and report["points_sha256"] == artifacts["points.csv.gz"]
                   and report["state"] == manifest["geometry_state"]
                   and report["state"] in ("EQUIVALENT", "INPUT_MISMATCH"),
                   "native geometry report attribution or status")
    member_count = sum(len(row["geometry_cells"]) for row in expected["members"].values())
    counts = {"surface_pressure": member_count, "terrain": member_count}
    for location, slots in (("center", "native_centers_top_down"), ("interface", "native_interfaces_top_down")):
        counts.update({f"{location}_{quantity}": member_count * len(expected[slots])
                       for quantity in ("pressure", "agl", "asl")})
    replay.require(report["shared_initializer"]["height_sha256"] == device["target"]["height_sha256"]
                   and report["shared_initializer"]["status"] == device["target"]["status"]
                   and set(report["members"]) == set(expected["members"])
                   and report["original_probe"]["pin"] == device["oracle_revision"]
                   and set(report["quantities"]) == set(counts),
                   "native geometry report scope")
    for step_index, step in enumerate(device["steps"]):
        members = replay.MEMBERS[step_index // 2:step_index // 2 + 2]
        for index, member in enumerate(members):
            proof = report["members"][member]
            replay.require(proof["original_reader"] == expected["members"][member]["source"]["sources_sha256"]
                           and proof["candidate_geometry_identity"] == step["sources"]["geometry_identity"][index]
                           and all(proof["candidate_uv_upload_sha256"] ==
                                   sample["shared_height"]["source_input_sha256"][index]
                                   and proof["candidate_w_upload_sha256"] ==
                                   sample["shared_height"]["corrected_w"][index]["interface_input_sha256"]
                                   for sample in step["sampling"]),
                           f"{member}: native geometry report source or execution identity")
    states = []
    for quantity, count in counts.items():
        metrics = report["statistics"][quantity]
        replay.require(metrics["count"] == count and 0 <= metrics["outside"] <= count,
                       f"incomplete native report metrics for {quantity}")
        states.append(metrics["outside"] > 0)
    replay.require(any(states) == (report["state"] == "INPUT_MISMATCH"), "native geometry verdict disagrees with metrics")
    return report["state"], artifacts
