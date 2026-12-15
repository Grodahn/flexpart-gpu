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
    members = {}
    for member, time, source in zip(replay.MEMBERS, replay.ANALYSES,
                                    device["input"]["staged_members"], strict=True):
        corners = columns[member]
        replay.require(corners, f"missing query corners for {member}")
        halo = {(x + dx, y + dy) for x, y in corners for dx, dy in
                ((1, 0), (-1, 0), (0, 1), (0, -1))} - corners
        initializer = {(44, 0)} if member == replay.MEMBERS[0] else set()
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
        "initializer_pressure_scan": {"member": replay.MEMBERS[0], "y": 0, "x_inclusive": [0, 44],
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
