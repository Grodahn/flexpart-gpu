#!/usr/bin/env python3
"""Exercise integrity failures on the retained #293 contract and numeric rows."""

import csv
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import zipfile

import numpy as np

import compare_m1_native_geometry as geometry
from compare_m1_native_geometry import replay, resolved


REBASELINE = resolved.ROOT / "fixtures/etex/m1-rebaseline-11.2-v1"
POINTS = REBASELINE / "comparison/native-geometry"


class NativeGeometryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = replay.load(REBASELINE / "candidate/trajectory-288.json")
        with (resolved.REFERENCE / "trajectory/frozen-trace.txt").open(encoding="utf-8") as file:
            cls.trace = replay.index_trace(map(json.loads, file))
        cls.support = replay.load(geometry.SUPPORT)

    def test_native_geometry_all_recorded_points_follow_their_policies(self):
        report = replay.load(POINTS / "comparison.json")
        self.assertEqual((report["case_id"], report["state"]), (self.support["case_id"], "EQUIVALENT"))
        self.assertEqual(report["support_sha256"], resolved.provenance.digest(geometry.SUPPORT))
        resolved.check_hash(POINTS / "points.zip", report["points_sha256"])
        self.check_recorded_points(self.support, POINTS)

    def test_native_geometry_support_covers_every_production_and_original_query(self):
        """The preregistered cells are exactly the ones the device and the original read."""
        cells = {member: set() for member in replay.MEMBERS}

        def add(members, x, y):
            for member in members:
                cells[member].update((column, row) for column in (x, x + 1) for row in (y, y + 1))
        for index, step in enumerate(self.device["steps"]):
            members = replay.MEMBERS[index // 2:index // 2 + 2]
            for lane in step["lanes"]:
                for stage in ("current_query", "endpoint_query"):
                    add(members, lane[stage]["cell_x"], lane[stage]["cell_y"])
        for row in self.trace.values():
            if row["stage"] in ("current_pbl", "endpoint"):
                x, y, _ = replay.grid_xyz(row)
                first = next(i for i, epoch in enumerate(replay.ANALYSES)
                             if epoch == replay.START + row["member_times_s"][0])
                add(replay.MEMBERS[first:first + 2], int(x), int(y))
        for member, columns in cells.items():
            spec = self.support["members"][member]
            self.assertEqual(sorted(columns), sorted(map(tuple, spec["bilinear_cells"])))
            neighbors = {(x + dx, y + dy) for x, y in columns for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))}
            self.assertLessEqual(columns | neighbors, set(map(tuple, spec["geometry_cells"])))

    def check_recorded_points(self, support, directory):
        expected_inventory = {
            (member, x, y, quantity, level)
            for member, spec in support["members"].items()
            for x, y in spec["geometry_cells"]
            for quantity in geometry.QUANTITIES
            for level in (range(137) if quantity.startswith("center_") else
                          range(138) if quantity.startswith("interface_") else [None])
        }
        with (zipfile.ZipFile(directory / "points.zip") as archive, archive.open("points.csv") as entry,
              io.TextIOWrapper(entry, encoding="utf-8", newline="") as stream):
            for row in csv.DictReader(stream):
                level = int(row["level_top_down"]) if row["level_top_down"] else None
                expected_inventory.remove((row["member"], int(row["x"]), int(row["y"]), row["quantity"], level))
                source = float(row["independent_source"]) if row["independent_source"] else None
                difference = geometry.compare_point(row["quantity"], float(row["original"]), float(row["candidate"]), source)
                self.assertEqual(difference[:2], (float(row["signed_error"]), float(row["absolute_error"])))
                self.assertEqual(difference[2], float(row["relative_error"]) if row["relative_error"] else None)
                self.assertTrue(difference[3] and row["within_policy"] == "1")
                self.assertEqual(row["original_fortran_slot"], "" if level is None else str(138 - level))
        self.assertEqual(expected_inventory, set())

    def test_native_geometry_rejects_wrong_pressure_source_before_decode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            member = replay.MEMBERS[0]
            fort = root / "run-23-21" / "fort.15"
            fort.parent.mkdir()
            fort.write_bytes(b"wrong member")
            paths = SimpleNamespace(vertical_replay=root, reader=root, rain=root)
            spec = {"source": {"sources_sha256": replay.load(resolved.READER)["cases"][member]["sha256"]}}
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                geometry.datum_and_sources(paths, member, spec, None, None, None)

    def test_native_geometry_rejects_omitted_candidate_column(self):
        member = replay.MEMBERS[0]
        spec = self.support["members"][member]
        observation = {"columns": [{"xy": xy} for xy in spec["geometry_cells"][1:]]}
        with self.assertRaisesRegex(ValueError, "missing, duplicated or misordered geometry cells"):
            list(geometry.paired_rows(None, member, spec, observation))

    def test_native_geometry_rejects_wrong_pressure_motion_staggering_and_datum(self):
        # Independent simple top-down profiles for negative controls.
        pi = np.arange(138, dtype="f4")
        zi = pi[::-1]
        pc = pi[:-1] + np.float32(0.5)
        zc = zi[:-1] - np.float32(0.5)
        terrain = np.float32(89)
        centers = np.column_stack((pc, zc, zc + terrain))
        interfaces = np.column_stack((pi, zi, zi + terrain))
        geometry.check_column(centers, interfaces, pi[-1], terrain)
        for bad_centers, bad_interfaces in (
            (centers[:, [0, 2, 1]], interfaces),
            (centers[::-1], interfaces),
            (centers, interfaces[:-1]),
            (centers, interfaces[:, [1, 0, 2]]),
        ):
            with self.assertRaises(ValueError):
                geometry.check_column(bad_centers, bad_interfaces, pi[-1], terrain)

    def test_native_geometry_rejects_candidate_motion_from_another_member(self):
        steps = self.device["steps"]
        candidate = {"schema": "flexpart-gpu.m1-candidate-geometry-observation.v1", "adapter": self.device["adapter"],
                     "input": self.device["input"], "target": self.device["target"],
                     "support_sha256": resolved.provenance.digest(geometry.SUPPORT), "members": {}}
        for step_index, members in ((0, replay.MEMBERS[:2]), (2, replay.MEMBERS[1:])):
            step = steps[step_index]
            for i, member in enumerate(members):
                sources = step["sources"]
                shared = step["sampling"][0]["shared_height"]
                candidate["members"][member] = {
                    "source": {"snapshot_sha256": sources["source_snapshot_sha256"][i],
                               "geometry_identity": sources["geometry_identity"][i],
                               "geometry_provenance": sources["geometry_provenance"][i],
                               "input_sha256": shared["source_input_sha256"][i]},
                    "w": shared["corrected_w"][i],
                }
        geometry.candidate_identities(candidate, self.device)
        first, second, _ = replay.MEMBERS
        candidate["members"][first]["w"] = candidate["members"][second]["w"]
        with self.assertRaisesRegex(ValueError, "geometry/motion upload"):
            geometry.candidate_identities(candidate, self.device)


if __name__ == "__main__":
    unittest.main()
