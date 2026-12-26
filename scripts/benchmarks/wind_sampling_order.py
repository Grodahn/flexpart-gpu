#!/usr/bin/env python3
"""Build offline query-order controls and compare exact C6 sample captures."""

import argparse
import hashlib
import json
from pathlib import Path
import struct

import numpy as np


HEADER = struct.Struct("<5I")
QUERY = np.dtype([
    ("x", "<i4"), ("y", "<i4"), ("fx", "<f4"), ("fy", "<f4"),
    ("height", "<f4"), ("active", "<u4"), ("pad0", "<u4"), ("pad1", "<u4"),
])
WIDTH = 32
SECTOR_VALUES = 32 // 4
ABSENT = np.iinfo(np.int64).max
CASES = tuple(f"{step}-{stage}.bin" for step in (1, 84) for stage in (0, 1))
ORDER_NAMES = ("identity", "spatial", "permuted", "cell", "packed")


class Capture:
    """The original slot order and three output regions of one observed sampler."""

    def __init__(self, path):
        data = path.read_bytes()
        self.capacity, self.prefix, self.nx, self.ny, levels = HEADER.unpack_from(data)
        if not (0 < self.capacity and self.prefix <= self.capacity and self.nx > 1 and self.ny > 1 and levels > 1):
            raise ValueError(f"{path}: invalid capture header")
        query_end = HEADER.size + self.capacity * QUERY.itemsize
        height_end = query_end + levels * 4
        wind_end = height_end + 3 * self.capacity * 4
        if len(data) != wind_end + 3 * (self.capacity + 1) * 4:
            raise ValueError(f"{path}: capture length differs from its header")
        self.query = np.frombuffer(data[HEADER.size:query_end], dtype=QUERY)
        self.heights = np.frombuffer(data[query_end:height_end], dtype="<f4")
        self.wind_bits = np.frombuffer(data[height_end:wind_end], dtype="<u4").reshape(3, self.capacity)
        self.status = np.frombuffer(data[wind_end:], dtype="<u4").reshape(3, self.capacity + 1)
        if (not np.all(np.isfinite(self.heights)) or not np.all(np.diff(self.heights) > 0)
                or np.any(self.status[:, 0]) or not np.all(self.status[0] == self.status[1:])
                or not np.all(np.isin(self.status[:, 1:], [0, 2]))):
            raise ValueError(f"{path}: incomplete or invalid sample/height data")
        self.sha256 = hashlib.sha256(data).hexdigest()

    def indices(self):
        return np.arange(self.capacity, dtype="<u4")

    def stencil(self):
        """Use sample status to distinguish all lanes that actually reached the stencil."""
        q = self.query
        active = (self.indices() < self.prefix) & (q["active"] != 0)
        if not np.array_equal(active, self.status[0, 1:] == 2):
            raise ValueError("query active mask differs from the sampler's valid lanes")
        level = np.searchsorted(self.heights, q["height"], side="right") - 1
        level = level.clip(0, len(self.heights) - 2)
        cell = q["x"] + self.nx * q["y"]
        branch = np.select(
            [~active, q["height"] <= self.heights[0], q["height"] >= self.heights[-1]],
            [0, 1, 2],
            default=3,
        )
        return active, cell, level, branch


def orders(capture, active, cell, level):
    indices = capture.indices()
    safe_cell = np.where(active, cell, capture.nx * capture.ny)
    return {
        "identity": indices,
        "spatial": np.lexsort((level, safe_cell)),
        "permuted": np.random.Generator(np.random.PCG64(589)).permutation(indices),
        "cell": np.argsort(safe_cell, kind="stable"),
        "packed": np.argsort(~active, kind="stable"),
    }


def lane_groups(values, pad):
    """Consecutive 32-lane groups are a scheduling proxy for the MX150."""
    return np.pad(values, (0, -len(values) % WIDTH), constant_values=pad).reshape(-1, WIDTH)


def group_cardinality(values, absent):
    sorted_values = np.sort(lane_groups(values, absent), axis=1)
    first = (sorted_values[:, 0] != absent).astype(np.int32)
    return first + np.count_nonzero(
        (sorted_values[:, 1:] != absent) & (sorted_values[:, 1:] != sorted_values[:, :-1]), axis=1
    )


def bisection_proxy(heights, query_heights, branch):
    """Count branch decisions with both outcomes in a group, following the shader search."""
    remaining = branch == 3
    lower = np.zeros(len(branch), dtype=np.int32)
    upper = np.full(len(branch), len(heights) - 1, dtype=np.int32)
    mixed_search_branches = 0
    while np.any(remaining):
        mid = (lower + upper) // 2
        goes_up = heights[mid] <= query_heights
        choice = np.where(remaining, goes_up, ABSENT)
        mixed_search_branches += int(np.count_nonzero(group_cardinality(choice, ABSENT) > 1))
        lower = np.where(remaining & goes_up, mid, lower)
        upper = np.where(remaining & ~goes_up, mid, upper)
        remaining &= upper - lower > 1
    return mixed_search_branches


def address_proxies(capture, order, active, level, branch):
    """Estimate sector demand before any cache reuse. Count separate corner load instructions."""
    active = active[order]
    level = level[order]
    q = capture.query[order]
    x, y = q["x"].astype(np.int64), q["y"].astype(np.int64)
    nx, ny = capture.nx, capture.ny
    starts = (x, np.minimum(x + 1, nx - 1))
    rows = (y, np.minimum(y + 1, ny - 1))
    sector_requests = 0
    footprint = set()
    for height in (level, level + 1):
        for row in rows:
            for column in starts:
                indices = (height * nx * ny + row * nx + column) // SECTOR_VALUES
                sector_requests += int(group_cardinality(np.where(active, indices, ABSENT), ABSENT).sum())
                footprint.update(np.unique(indices[active]).tolist())
    groups = lane_groups(active, False).sum(axis=1)
    return {
        "mixed_active_groups": int(np.count_nonzero((groups > 0) & (groups < WIDTH))),
        "all_inactive_groups": int(np.count_nonzero(groups == 0)),
        "mixed_top_bottom_interior_or_inactive_groups": int(
            np.count_nonzero(group_cardinality(branch[order], ABSENT) > 1)
        ),
        "mixed_bisection_branch_instances": bisection_proxy(capture.heights, q["height"], branch[order]),
        "wind_sector_requests_before_cache_proxy": 6 * sector_requests,
        "wind_unique_32b_sectors_proxy": 6 * len(footprint),
    }


def generate(source, destination):
    destination.mkdir()
    for name in ORDER_NAMES:
        (destination / name).mkdir()
    result = {}
    for case in CASES:
        capture = Capture(source / case)
        active, cell, level, branch = capture.stencil()
        result[case] = {
            "capture_sha256": capture.sha256,
            "capacity": capture.capacity,
            "active_lanes": int(active.sum()),
            "distinct_cells": int(np.unique(cell[active]).size),
            "distinct_vertical_pairs": int(np.unique(level[active]).size),
            "distinct_cell_level_pairs": int(np.unique(np.column_stack((cell[active], level[active])), axis=0).shape[0]),
            "orders": {},
        }
        for name, order in orders(capture, active, cell, level).items():
            data = order.astype("<u4").tobytes()
            (destination / name / case).write_bytes(data)
            result[case]["orders"][name] = {
                "order_sha256": hashlib.sha256(data).hexdigest(),
                **address_proxies(capture, order, active, level, branch),
            }
    (destination / "address-proxies.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


def compare(reference, candidate):
    """Exact validation before any timing comparison is admitted."""
    for case in CASES:
        before, after = Capture(reference / case), Capture(candidate / case)
        if before.sha256 != after.sha256:
            if (before.capacity, before.prefix, before.nx, before.ny) != (
                    after.capacity, after.prefix, after.nx, after.ny):
                raise ValueError(f"{case}: capture header differs")
            for name in ("query", "heights", "wind_bits", "status"):
                a, b = getattr(before, name), getattr(after, name)
                if a.shape != b.shape:
                    raise ValueError(f"{case}: different {name} shape")
                changed = np.flatnonzero(a.reshape(-1).view("<u4") != b.reshape(-1).view("<u4"))
                if changed.size:
                    raise ValueError(f"{case}: {name} has {changed.size} changed words, first {changed[0]}")
            raise ValueError(f"{case}: capture digest differs")
        print(f"{case} {before.capacity:,} slots, three wind bits and reasons per slot equal {before.sha256}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    order = commands.add_parser("order", help="generate five host-built diagnostic permutation controls")
    order.add_argument("source", type=Path)
    order.add_argument("destination", type=Path)
    comparison = commands.add_parser("compare", help="require bitwise equality in original slot order")
    comparison.add_argument("reference", type=Path)
    comparison.add_argument("candidate", type=Path)
    args = parser.parse_args()
    if args.command == "order":
        generate(args.source, args.destination)
    else:
        compare(args.reference, args.candidate)


if __name__ == "__main__":
    main()
