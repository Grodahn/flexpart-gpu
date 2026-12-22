#!/usr/bin/env python3
"""Recompute the retained production trajectory and reject changed validation evidence."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

import m1_resolved_inputs as resolved
import m1_trajectory as replay


REBASELINE = resolved.ROOT / "fixtures/etex/m1-rebaseline-11.2-v1"
CASE = resolved.ROOT / "fixtures/corpus/cases/M1-ERA5-DET-320.json"


class ProductionTrajectoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = replay.load(REBASELINE / "candidate/trajectory-288.json")
        cls.repeat = replay.load(REBASELINE / "candidate/trajectory-288-repeat.json")
        original = resolved.REFERENCE / "trajectory"
        with (original / "frozen-trace.txt").open(encoding="utf-8") as file:
            cls.trace = replay.index_trace(map(json.loads, file))
        cls.native = replay.load(original / "native-particles.json")

    def test_receipt_reconstructs_every_lane_and_keeps_the_input_mismatch(self):
        comparison = replay.load(REBASELINE / "comparison/trajectory-325.json")
        self.assertTrue(replay.same_device_result(self.device, self.repeat))
        self.assertEqual(self.device["adapter"]["adapter_class"], "hardware_gpu")
        self.assertEqual(replay.compare(self.device, self.trace, self.native), comparison["steps"])
        self.assertEqual(comparison["gpu_particle_steps"], 64)
        self.assertEqual(comparison["trajectory_policy"], "DIAGNOSTIC_NO_PREREGISTERED_TOLERANCE")
        self.assertEqual(comparison["scoring_owner"], "#292")
        self.assertEqual(comparison["terminal_ledger"]["total"]["airborne_kg"], 16)
        equivalence = replay.load(REBASELINE / "input-equivalence.json")
        self.assertEqual((equivalence["case_id"], equivalence["verdict"]), (CASE.stem, "INPUT_MISMATCH"))
        fields = {row["field_id"]: row for row in equivalence["fields"]}
        device = resolved.provenance.digest(REBASELINE / "candidate/trajectory-288.json")
        for name in ("vertical_coordinate", "meteorology.candidate_transformation"):
            self.assertEqual(fields[name]["candidate"]["device_sha256"], device)

    def test_rejects_bad_runtime_observations(self):
        cases = [
            ("software adapter", ("adapter", "adapter_class"), "software_wgsl", "hardware device"),
            ("duplicate lane", ("steps", 0, "lanes", 1, "lane"), 0, "reordered candidate lane"),
            ("changed position", ("steps", 1, "lanes", 0, "current_grid_xyz"), [24, 20, 10], "committed coordinate"),
            ("midnight endpoint", ("steps", 1, "sampling", 3, "bracket", "application"), "first_endpoint", "time bracket"),
            ("midnight current", ("steps", 2, "sampling", 0, "bracket", "application"), "last_endpoint", "time bracket"),
            ("mass x1000", ("steps", 0, "device_ledger", "total", "injected_kg"), 16000, "device kg"),
            ("NaN wind", ("steps", 0, "lanes", 0, "current_wind_m_s", 0), float("nan"), "nonfinite wind"),
            ("foreign target", ("steps", 0, "sampling", 0, "shared_height", "target_identity_sha256"),
             "0" * 64, "foreign shared-height target"),
            ("guard failure", ("steps", 0, "device_status", -1), 1, "commit/guard status"),
        ]
        for name, path, replacement, detail in cases:
            with self.subTest(name=name):
                changed = deepcopy(self.device)
                parent = changed
                for field in path[:-1]:
                    parent = parent[field]
                parent[path[-1]] = replacement
                with self.assertRaisesRegex(ValueError, detail):
                    replay.compare(changed, self.trace, self.native)

    def test_rejects_duplicate_or_missing_original_trace_row(self):
        rows = list(self.trace.values())
        with self.assertRaisesRegex(ValueError, "duplicate original stage"):
            replay.index_trace([*rows, rows[0]])
        with self.assertRaisesRegex(ValueError, "stage inventory"):
            replay.index_trace(rows[1:])

    def test_rejects_changed_or_missing_original_artifact(self):
        with tempfile.TemporaryDirectory() as directory:
            altered = Path(directory) / "complete.grib"
            with self.assertRaises(FileNotFoundError):
                resolved.check_hash(altered, "0" * 64)
            altered.write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                resolved.check_hash(altered, "0" * 64)

    def test_resolved_grid_rejects_wrong_origin_scan_and_cell(self):
        case = replay.load(CASE)
        runtime = self.device["target"]["identity"]["initial_source"]["grid"]
        reader = dict(runtime, source_scanning_mode=0)
        grids = {member: (runtime, reader) for member in replay.MEMBERS}
        resolved.grid_evidence(case, self.device, grids, self.trace)
        for key, wrong in (("xlon0_deg", -7.75), ("nx", 41), ("dy_deg", 0.5), ("source_scanning_mode", 64)):
            with self.subTest(key=key):
                altered = dict(grids, **{replay.MEMBERS[0]: (runtime, dict(reader, **{key: wrong}))})
                with self.assertRaisesRegex(resolved.InputMismatch, "reader origin, spacing and scan"):
                    resolved.grid_evidence(case, self.device, altered, self.trace)
        device = deepcopy(self.device)
        device["steps"][0]["lanes"][0]["current_query"]["cell_y"] += 1
        with self.assertRaisesRegex(resolved.InputMismatch, "GPU query cell"):
            resolved.grid_evidence(case, device, grids, self.trace)

    def test_resolved_coverage_and_boundary_controls(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            for mode in ("frozen", "trace"):
                (path / mode).mkdir()
                (path / mode / "AVAILABLE").write_text("one\ntwo\nthree\n" + "".join(
                    f"{member[:8]} {member[8:]}0000 {member}/complete.grib\n" for member in replay.MEMBERS))
            paths = SimpleNamespace(original_run=path)
            coverage = resolved.coverage_evidence(self.device, self.trace, paths)
            self.assertEqual([row["application"] for row in coverage["queries"]][3:5],
                             ["last_endpoint", "first_endpoint"])
            changes = [
                (("steps", 1, "sampling", 3, "bracket", "application"), "first_endpoint"),
                (("steps", 2, "sources", "source_times", 0, "epoch_seconds"), replay.ANALYSES[0]),
                (("steps", 2, "sampling", 0, "sources", 0), "0" * 64),
                (("mass_ledger", "steps", -1, "time_seconds"), 2700),
            ]
            for keys, wrong in changes:
                with self.subTest(keys=keys):
                    device = deepcopy(self.device)
                    parent = device
                    for key in keys[:-1]:
                        parent = parent[key]
                    parent[keys[-1]] = wrong
                    with self.assertRaises(resolved.InputMismatch):
                        resolved.coverage_evidence(device, self.trace, paths)
        resolved.representation_evidence(self.device, self.trace)
        changed = deepcopy(self.device)
        changed["steps"][0]["lanes"][0]["raw_predictor_z_m"] = -0.1
        with self.assertRaisesRegex(resolved.InputMismatch, "ground crossing"):
            resolved.representation_evidence(changed, self.trace)

if __name__ == "__main__":
    unittest.main()
