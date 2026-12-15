#!/usr/bin/env python3
"""Check the frozen paired receipt and rejection of changed validation evidence."""

from copy import deepcopy
import json
import shutil
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import m1_resolved_inputs as resolved

import replay_m1_paired_production as replay


class PairedProductionReceiptTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = replay.ETEX / "m1-paired-production-v1"
        cls.device = replay.load(cls.fixture / "device.json")
        cls.repeat = replay.load(cls.fixture / "device-repeat.json")
        with (replay.ORIGINAL / "frozen-trace.txt").open(encoding="utf-8") as file:
            cls.trace = replay.index_trace(map(json.loads, file))
        cls.native = replay.load(replay.ORIGINAL / "native-particles.json")

    def test_receipt_reconstructs_all_lanes_and_preserves_input_gate(self):
        manifest = replay.provenance.load_manifest(self.fixture / "run-manifest.json")
        replay.provenance.verify_manifest_integrity(manifest)
        candidate = next(row for row in manifest["executions"] if row["role"] == "candidate")
        self.assertEqual(manifest["attribution"]["state"], "VERIFIED")
        for name, digest in candidate["outputs_sha256"].items():
            replay.check_hash(self.fixture / Path(name).name, digest)
        comparison = replay.load(self.fixture / "comparison.json")
        self.assertEqual(comparison["state"], "BLOCKED")
        replay.check_hash(self.fixture / "run-manifest.json", comparison["run_manifest_sha256"])
        self.assertTrue(comparison["first_observed_difference"]["matches_frozen_281_control"])
        self.assertEqual(comparison["trajectory_policy"], "DIAGNOSTIC_NO_PREREGISTERED_TOLERANCE")
        self.assertTrue(replay.same_device_result(self.device, self.repeat))
        steps = replay.compare(self.device, self.trace, self.native)
        self.assertEqual(comparison["gpu_particle_steps"], 64)
        self.assertEqual(steps, comparison["steps"])
        self.assertEqual(comparison["terminal_ledger"]["total"]["airborne_kg"], 16)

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
                replay.check_hash(altered, "0" * 64)
            altered.write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                replay.check_hash(altered, "0" * 64)


    def test_resolved_receipt_binding_rejects_missing_changed_and_mixed_runs(self):
        manifest = replay.provenance.load_manifest(self.fixture / "run-manifest.json")
        original = replay.provenance.load_manifest(replay.ORIGINAL / "run-manifest.json")
        paths = SimpleNamespace(original_run=Path(), reader=Path(), vertical_replay=Path(), rain=Path())
        with patch.object(replay, "reference", return_value=(manifest["cases"][0], original, self.trace, self.native)):
            candidate, oracle, *_ = resolved.verified_pair(replay.CASE, self.fixture, paths)
            self.assertEqual(candidate["role"], "candidate")
            self.assertEqual([row["realization"]["mode"] for row in oracle], ["frozen", "trace"])
            with tempfile.TemporaryDirectory() as temp:
                directory = Path(temp)
                for name in ("run-manifest.json", "device.json", "device-repeat.json"):
                    shutil.copyfile(self.fixture / name, directory / name)
                (directory / "device-repeat.json").write_bytes((directory / "device.json").read_bytes())
                with self.assertRaisesRegex(replay.provenance.ProvenanceError, "hash differs"):
                    resolved.verified_pair(replay.CASE, directory, paths)
                (directory / "device-repeat.json").unlink()
                with self.assertRaises(FileNotFoundError):
                    resolved.verified_pair(replay.CASE, directory, paths)
                changed = deepcopy(original)
                changed["executions"][1]["execution_id"] = "0" * 64
                with patch.object(replay, "reference", return_value=(manifest["cases"][0], changed, self.trace, self.native)):
                    with self.assertRaisesRegex(ValueError, "execution identity"):
                        resolved.verified_pair(replay.CASE, self.fixture, paths)

    def test_resolved_grid_rejects_wrong_origin_scan_and_cell(self):
        case = replay.load(replay.CASE)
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

    def test_resolved_geometry_rejects_wrong_datum_order_and_motion(self):
        report = replay.load(resolved.ETEX / "m1-resolved-input-equivalence-v1/report.json")
        fields = {row["field_id"]: row for row in report["fields"]}
        geometry = fields["vertical_coordinate"]["candidate"]
        verticals = geometry["native"]
        motions = {}
        for member, motion in fields["meteorology.candidate_transformation"]["candidate"]["motion"].items():
            motions[member] = {key: motion[f"source_{key}"] for key in ("kind", "sign", "unit", "vertical_staggering")}
            motions[member]["source_id"] = motion["source_id"]
        with tempfile.TemporaryDirectory() as temp:
            probe = Path(temp)
            (probe / "oracle.txt").write_text(" ".join(map(str, geometry["original_heights_agl_m"])) + "\n")
            resolved.geometry_and_motion(self.device, verticals, motions, probe, self.trace)
            changes = [
                ("geometry_provenance", "height_reference", "asl", "runtime height_reference"),
                ("geometry_provenance", "source_vertical_ordering", "decreasing", "runtime source_vertical_ordering"),
                ("geometry_provenance", "pressure_algorithm_id", "foreign", "runtime pressure_algorithm_id"),
                ("motion_provenance", "source_sign", "positive_upward", "runtime motion sign"),
                ("motion_provenance", "source_id", "wrong-pressure-member", "runtime motion source_id"),
                ("motion_provenance", "conversion", "geometric m/s positive downward", "upward W normalization"),
                ("motion_provenance", "algorithm_id", "unproved", "upward W normalization"),
            ]
            for source, key, wrong, message in changes:
                with self.subTest(key=key):
                    device = deepcopy(self.device)
                    device["steps"][0]["sources"][source][0][key] = wrong
                    with self.assertRaisesRegex(resolved.InputMismatch, message):
                        resolved.geometry_and_motion(device, verticals, motions, probe, self.trace)


if __name__ == "__main__":
    unittest.main()
