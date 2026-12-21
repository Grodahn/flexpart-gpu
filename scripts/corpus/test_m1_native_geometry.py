#!/usr/bin/env python3
"""Exercise integrity failures on the retained #293 contract and numeric rows."""

from copy import deepcopy
import csv
import io
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
import zipfile

import numpy as np

import compare_m1_native_geometry as geometry
import m1_selection
from m1_geometry_support import FIXTURE, frozen_support, support as derive_support, verify_handoff
from compare_m1_native_geometry import replay


REFERENCE_11_2 = replay.ETEX / "m1-reference-11.2-v1"
REBASELINE_11_2 = replay.ETEX / "m1-rebaseline-11.2-v1"


def geometry_evidence(reference=None):
    """Production device receipt, original trace, support and retained points of one release."""
    if m1_selection.selected(reference) == m1_selection.TARGET:
        m1_selection.admit_rebaseline(REBASELINE_11_2, REFERENCE_11_2)
        points = REBASELINE_11_2 / "comparison/native-geometry"
        device = REBASELINE_11_2 / "candidate/trajectory-288.json"
        trace = REFERENCE_11_2 / "trajectory/frozen-trace.txt"
        support = replay.load(REFERENCE_11_2 / "geometry/support.json")
    else:
        paired = replay.ETEX / "m1-paired-production-v1"
        points, device, trace = FIXTURE, paired / "device.json", replay.ORIGINAL / "frozen-trace.txt"
        support = frozen_support(paired)
    with trace.open(encoding="utf-8") as file:
        rows = replay.index_trace(map(json.loads, file))
    return replay.load(device), rows, support, points


class NativeGeometryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        paired = replay.ETEX / "m1-paired-production-v1"
        cls.device = replay.load(paired / "device.json")
        with (replay.ORIGINAL / "frozen-trace.txt").open(encoding="utf-8") as file:
            cls.trace = replay.index_trace(map(json.loads, file))
        cls.support = frozen_support(paired)
        cls.report = replay.load(FIXTURE / "comparison.json")
        cls.basis = cls.report["paired"]

    def test_native_geometry_handoff_and_all_recorded_point_policies(self):
        state, _ = verify_handoff(self.device, self.trace, self.basis)
        self.assertEqual(state, "EQUIVALENT")
        self.check_recorded_points(self.support, FIXTURE)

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

    def check_release(self, reference=None):
        """The support cells follow from this release's own production queries and trace."""
        device, trace, support, directory = geometry_evidence(reference)
        report = replay.load(directory / "comparison.json")
        self.assertEqual(support["case_id"], m1_selection.case_id(reference))
        self.assertEqual(report["case_id"], support["case_id"])
        self.assertEqual(report["original_probe"]["pin"], m1_selection.pinned_commit(reference))
        self.assertEqual(report["state"], "EQUIVALENT")
        replay.check_hash(directory / "points.zip", report["points_sha256"])
        derived = json.loads(json.dumps(derive_support(device, trace)))
        self.assertEqual(set(derived["members"]), set(support["members"]))
        for member, row in derived["members"].items():
            for key in ("bilinear_cells", "slope_neighbors_only", "geometry_cells"):
                self.assertEqual(row[key], support["members"][member][key])
        self.check_recorded_points(support, directory)

    def test_native_geometry_selected_reference_covers_its_production_queries(self):
        self.check_release()

    def test_native_geometry_11_2_covers_the_325_production_queries(self):
        self.check_release("11.2")

    def test_native_geometry_rejects_invalid_selection_and_foreign_support(self):
        with self.assertRaisesRegex(ValueError, "unsupported"):
            geometry_evidence("11.3")
        device, trace, *_ = geometry_evidence("11.2")
        paired = replay.load(REBASELINE_11_2 / "comparison/native-geometry/comparison.json")["paired"]
        with self.assertRaisesRegex(ValueError, "support does not cover"):
            verify_handoff(device, trace, self.basis | {"device_sha256": paired["device_sha256"]})

    def test_native_geometry_rejects_rehashed_incomplete_support_and_mixed_identity(self):
        for mutation in ("corner", "interface", "source", "role"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as temp:
                directory = Path(temp)
                manifest = replay.load(FIXTURE / "handoff.json")
                support = deepcopy(self.support)
                member = support["members"][replay.MEMBERS[0]]
                for name in manifest["artifacts"]:
                    shutil.copyfile(FIXTURE / name, directory / name)
                report = deepcopy(self.report)
                if mutation == "role":
                    report["paired"]["candidate_execution_id"] = self.basis["oracle_execution_ids"][0]
                else:
                    if mutation == "corner":
                        member["bilinear_cells"].pop()
                        member["geometry_cells"].pop()
                    elif mutation == "interface":
                        support["native_interfaces_top_down"].pop()
                    else:
                        member["source"]["fort15_sha256"] = "0" * 64
                    (directory / "support.json").write_text(json.dumps(support), encoding="utf-8")
                    report["support_sha256"] = replay.provenance.digest(directory / "support.json")
                    manifest["artifacts"]["support.json"] = report["support_sha256"]
                (directory / "comparison.json").write_text(json.dumps(report), encoding="utf-8")
                manifest["artifacts"]["comparison.json"] = replay.provenance.digest(directory / "comparison.json")
                replay.write_json(directory / "handoff.json", manifest)
                with self.assertRaisesRegex(ValueError, "support does not cover|attribution"):
                    verify_handoff(self.device, self.trace, self.basis, directory)

    def test_native_geometry_rejects_manipulated_hash(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            manifest = replay.load(FIXTURE / "handoff.json")
            for name in manifest["artifacts"]:
                shutil.copyfile(FIXTURE / name, directory / name)
            manifest["artifacts"]["points.zip"] = "0" * 64
            replay.write_json(directory / "handoff.json", manifest)
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                verify_handoff(self.device, self.trace, self.basis, directory)

    def test_native_geometry_rejects_wrong_pressure_source_before_decode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            member = replay.MEMBERS[0]
            fort = root / "run-23-21" / "fort.15"
            fort.parent.mkdir()
            fort.write_bytes(b"wrong member")
            paths = SimpleNamespace(vertical_replay=root, reader=root, rain=root)
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                geometry.datum_and_sources(paths, member, self.support["members"][member], None, None, None)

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
                     "support_sha256": replay.provenance.digest(FIXTURE / "support.json"), "members": {}}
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
        geometry.candidate_identities(candidate, self.device, FIXTURE / "support.json")
        first, second, _ = replay.MEMBERS
        candidate["members"][first]["w"] = candidate["members"][second]["w"]
        with self.assertRaisesRegex(ValueError, "geometry/motion upload"):
            geometry.candidate_identities(candidate, self.device, FIXTURE / "support.json")


if __name__ == "__main__":
    unittest.main()
