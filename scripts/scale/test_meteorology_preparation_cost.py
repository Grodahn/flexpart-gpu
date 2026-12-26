#!/usr/bin/env python3
"""Offline checks of the #570 attribution, its receipt and the numbers of its report."""
from pathlib import Path
import unittest

import meteorology_preparation_cost as cost

ROOT = Path(__file__).resolve().parents[2]
RECEIPTS = ROOT / "fixtures/scale/meteorology-preparation-cost-570-v1"
REPORT = ROOT / "docs/research/meteorology-preparation-cost-570.md"
PARTS = ("file_read_cached", "file_digest", "endian_decode", "field_copies", "motion_identity", "snapshot_validate_once",
         "uv_pack", "w_pack", "uv_lane_digest", "w_lane_digest", "uv_staging_copy", "w_staging_copy", "uv_buffer_allocation",
         "w_buffer_allocation", "output_buffer_allocation", "uv_prepare_call", "w_prepare_call", "encoder_finish",
         "copy_submit", "pass_submit", "uv_unmap", "w_unmap", "geometry_pressure_with_validate", "geometry_without_motion",
         "geometry_with_motion", "device_uv_pass")


def raw(analyses=2, repetitions=3):
    """Every part has another time, so that a part that counts twice changes the sum."""
    parts = {name: 1.0 + index ** 2 / 7 for index, name in enumerate(PARTS)}
    production = {"read_and_hash_ms": 400.0, "geometry_ms": 500.0, "upload_encode_submit_ms": 900.0,
                  "device_wait_and_status_ms": 50.0, "identity_part_ms": 70.0}
    rows = [{"repetition": repetition, "parts_ms": parts, "production": production}
            for repetition in range(1, repetitions + 1) for _ in range(analyses)]
    adoption = {"bracket": 3.0, "three_fields": 5.0, "two_snapshot_validates": 1.5}
    return {"schema": cost.RAW_SCHEMA, "analyses": analyses, "repetitions": repetitions, "rows": rows, "adoptions": [adoption]}


class PreparationCost(unittest.TestCase):
    def test_exclusive_rows_add_up_to_production(self):
        result = cost.process(raw())
        self.assertAlmostEqual(sum(result["exclusive_s"].values()), sum(result["production_s"].values()))
        self.assertAlmostEqual(sum(result["production_s"].values()), 2 * 1.85)
        self.assertNotIn("device_uv_pass", result["exclusive_s"])
        self.assertIn("device_uv_pass", result["device_s"])

    def test_adoption_counts_eight_validations_for_each_pair(self):
        adoption = cost.process(raw())["adoption_without_driver_s"]
        self.assertAlmostEqual(adoption["total"], 0.008)
        self.assertAlmostEqual(adoption["eight_validations"], 0.006)

    def test_raw_file_states_its_own_validations(self):
        counts = {"geometry": 1, "upload": 0, "repeated_geometry": 0, "adoption": 0}
        before, after = cost.process(raw()), cost.process(raw() | {"complete_validations": counts})
        self.assertAlmostEqual(after["exclusive_s"]["three_validations"], before["exclusive_s"]["three_validations"] / 3)
        self.assertAlmostEqual(sum(after["exclusive_s"].values()), sum(after["production_s"].values()))
        self.assertEqual(after["adoption_without_driver_s"]["eight_validations"], 0)

    def test_incomplete_or_foreign_raw_file_is_refused(self):
        for change in ({"complete_validations": {"geometry": 1}}, {"rows": raw()["rows"][1:]}, {"schema": "other"}):
            with self.assertRaises(ValueError):
                cost.process(raw() | change)

    def test_receipts_support_the_report(self):
        text = REPORT.read_text(encoding="utf-8")
        for file, name, adapter in (("cloud", "sha-software", "software_wgsl"), ("cloud", "sha-instructions", "software_wgsl"),
                                    ("laptop", "plain", "hardware_gpu")):
            arm = cost.load(RECEIPTS / f"{file}.json")["arms"][name]
            self.assertEqual((arm["processes"], arm["analyses"], arm["adapter"]["adapter_class"]), (3, 9, adapter))
            exclusive = {key: value["median"] for key, value in arm["seconds"]["exclusive_s"].items()}
            production = sum(value["median"] for value in arm["seconds"]["production_s"].values())
            self.assertAlmostEqual(sum(exclusive.values()), production, delta=0.01 * production)
            self.assertIn(f"{sum(exclusive.values()):.2f}", text)
            for row in ("file_digest", "snapshot_identity", "motion_identity", "geometry_arithmetic", "lane_packing",
                        "lane_digests", "three_validations"):
                value = arm["seconds"]["exclusive_s"][row]
                spread = f" ({value['min']:.3f}-{value['max']:.3f})" if file == "laptop" else " |"
                self.assertIn(f"{value['median']:.3f}{spread}", text)

    def test_laptop_probe_agrees_with_the_runner_except_the_wait(self):
        """The wait has its own row in the report. The host groups must not depend on the probe."""
        laptop = cost.load(RECEIPTS / "laptop.json")
        production = laptop["arms"]["plain"]["seconds"]["production_s"]
        for group in ("read_and_hash_ms", "geometry_ms", "upload_encode_submit_ms"):
            runner = laptop["runner_s"][group]["median"]
            self.assertAlmostEqual(production[group]["median"], runner, delta=0.03 * runner)
        self.assertTrue(laptop["arms"]["timestamps"]["device_timestamps"])


if __name__ == "__main__":
    unittest.main()
