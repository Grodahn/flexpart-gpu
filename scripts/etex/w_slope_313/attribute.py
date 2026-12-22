#!/usr/bin/env python3
"""Stage and score the #313 W slope attribution on frozen FLEXPART 11.2 operands.

``stage``    writes the operand words of both sides from the committed #325 archives.
``analyze``  scores the original and device probes and writes the versioned report.
``verify``   re-derives the baseline of the committed report offline.

Diagnostic only. The scoring rule is the unchanged #186/#188 policy and no output is a
production input.
"""

import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import zipfile

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
REBASELINE = ROOT / "fixtures/etex/m1-rebaseline-11.2-v1"
GEOMETRY = "comparison/native-geometry/points.zip"
WINDS = "comparison/prepared-wind/observations.zip"
CANDIDATE = "candidate/wind-294-candidate.json"
PIN = "d511c8cf8877a7fd1e57c48308706d0930687a62"
MEMBERS = ("1994102321", "1994102400", "1994102403")
CELLS = ((23, 20), (23, 21), (24, 19), (24, 20), (24, 21), (24, 22),
         (25, 19), (25, 20), (25, 21), (25, 22), (26, 20), (26, 21))
COLUMNS = ((24, 20), (24, 21), (25, 20), (25, 21))
LEVELS = 138
INTERIOR = slice(1, LEVELS - 1)


class AttributionError(ValueError):
    """An operand, identity or observation is missing or contradicts the matrix."""


def require(condition, reason):
    if not condition:
        raise AttributionError(reason)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load(path):
    return json.loads(Path(path).read_bytes())


def words(data, *shape):
    values = np.frombuffer(data, "<f4")
    require(values.size == int(np.prod(shape)) and np.isfinite(values).all(), f"incomplete stream for {shape}")
    return values.reshape(shape)


def limit(a, b):
    """#186/#188 combined velocity rule in m/s."""
    return 1e-6 + 1e-5 * np.maximum(np.abs(a), np.abs(b))


def archives():
    """The #325 archives, bound to the 11.2 handoff that published them."""
    handoff = load(REBASELINE / "handoff.json")
    require(handoff["reference"]["pinned_commit"] == PIN and handoff["case_id"] == "M1-ERA5-DET-320",
            "foreign rebaseline handoff")
    data = {}
    for name in (GEOMETRY, WINDS, CANDIDATE):
        data[name] = (REBASELINE / name).read_bytes()
        require(digest(data[name]) == handoff["artifacts"][name], f"changed archive {name}")
    return data


def frozen_streams(data):
    """Per member: original [column, quantity, slot], candidate, and the original target."""
    streams = {}
    with zipfile.ZipFile(io.BytesIO(data[WINDS])) as archive:
        for member in MEMBERS:
            raw = words(archive.read(f"{member}.original.f32"), LEVELS * 41)
            original = np.concatenate((raw[LEVELS:LEVELS * 25].reshape(4, 6, LEVELS),
                                       raw[LEVELS * 25:].reshape(4, 4, LEVELS)), axis=1)
            candidate = words(archive.read(f"{member}.candidate.f32"), 4, 7, LEVELS)
            streams[member] = (raw[:LEVELS], original, candidate)
    return streams


def native_heights(data):
    """Native center AGL [role][member][cell, slot], bottom up with the artificial ground."""
    heights = {role: {member: np.full((len(CELLS), LEVELS), np.nan, "<f4") for member in MEMBERS}
               for role in ("original", "candidate")}
    with zipfile.ZipFile(io.BytesIO(data[GEOMETRY])) as archive, archive.open("points.csv") as entry:
        for row in csv.DictReader(io.TextIOWrapper(entry, encoding="utf-8")):
            cell = (int(row["x"]), int(row["y"]))
            if row["quantity"] == "center_agl" and cell in CELLS:
                for role, table in heights.items():
                    table[row["member"]][CELLS.index(cell), LEVELS - 1 - int(row["level_top_down"])] = float(row[role])
    for table in heights.values():
        for profile in table.values():
            profile[:, 0] = 0
            require(np.isfinite(profile).all() and (np.diff(profile) > 0).all(), "incomplete native heights")
    return heights


def operands(data):
    """Role-major [role, 25 profiles, slot]: target, 12 heights, 4 x (U, V, remapped W)."""
    streams, heights = frozen_streams(data), native_heights(data)
    target = np.asarray(json.loads(data[CANDIDATE])["target"]["heights_m_agl"], "<f4")
    result = {}
    for member, (original_target, original, candidate) in streams.items():
        result[member] = np.stack([
            np.vstack((original_target, heights["original"][member], original[:, [3, 4, 7]].reshape(12, LEVELS))),
            np.vstack((target, heights["candidate"][member], candidate[:, [0, 1, 3]].reshape(12, LEVELS)))])
        require(result[member].shape == (2, 25, LEVELS), "operand shape")
    return result


def stage(args):
    args.output.mkdir(parents=True, exist_ok=False)
    for member, values in operands(archives()).items():
        (args.output / f"{member}.operands.f32").write_bytes(values.astype("<f4").tobytes())
    print(json.dumps({"state": "STAGED", "output": str(args.output)}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("stage")
    command.add_argument("--output", type=Path, required=True)
    command.set_defaults(run=stage)
    args = parser.parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
