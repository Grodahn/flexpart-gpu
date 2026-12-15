#!/usr/bin/env python3
"""Check the frozen paired receipt and rejection of changed validation evidence."""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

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


if __name__ == "__main__":
    unittest.main()
