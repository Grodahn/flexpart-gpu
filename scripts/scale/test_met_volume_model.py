#!/usr/bin/env python3
"""Compare the calculated meteorology bytes with the retained receipts of stage B."""
import json
from pathlib import Path
import unittest

import met_volume_model as model

ROOT = Path(__file__).resolve().parents[2]
SCALE = ROOT / "fixtures" / "scale"
STAGE_B = model.GRIDS[0]


def load(path):
    return json.loads((SCALE / path).read_text(encoding="utf-8"))


class MetVolumeModelTest(unittest.TestCase):
    def test_grids_match_registered_workloads(self):
        for grid, name in zip(model.GRIDS, ("m1-scale-b-v1.json", "m1-scale-c-v1.json")):
            west_south_east_north = json.dumps(load(name))
            self.assertIn(f'"nx": {grid.nx}', west_south_east_north)
            self.assertIn(f'"ny": {grid.ny}', west_south_east_north)

    def test_source_and_decoded_bytes_equal_every_prepared_analysis(self):
        members = load("m1-scale-b-466-v1/preparation.json")["members"]
        rows = list(members.values()) if isinstance(members, dict) else members
        self.assertGreater(len(rows), 1)
        expected = model.per_analysis(STAGE_B)
        for row in rows:
            self.assertEqual(row["bytes"]["complete.grib"], expected["source"])
            self.assertEqual(row["bytes"]["member.f32"], expected["decoded"])

    def test_snapshot_bytes_equal_receipt(self):
        receipt = load("bracket-adoption-473-v1/receipt.json")
        measured = receipt["adoption"]["after"]["one_snapshot"]["value_bytes"]["median"]
        self.assertEqual(model.per_analysis(STAGE_B)["snapshot"], measured)

    def test_former_adoption_explains_retained_heap_within_one_percent(self):
        receipt = load("bracket-adoption-473-v1/receipt.json")
        measured = receipt["host_allocations_first_of_3_adoptions"]["after"]["retained_bytes"]
        calculated = model.removed_by_541(STAGE_B)["host"]
        self.assertLessEqual(calculated, measured)
        self.assertLess((measured - calculated) / measured, 0.01)

    def test_analyses_count_both_ends_and_reject_partial_intervals(self):
        self.assertEqual([model.analyses(h) for h in (24, *model.PERIODS_H)], [9, 17, 113, 169])
        for hours, interval in ((0, 3), (49, 3), (48, 0)):
            with self.assertRaises(ValueError):
                model.analyses(hours, interval)

    def test_document_contains_the_calculated_tables(self):
        document = (ROOT / "docs/research/m2-operational-meteorology.md").read_text(encoding="utf-8")
        for line in model.report().splitlines():
            if line.startswith(("| #466", "| Europe")):
                self.assertIn(line, document)


if __name__ == "__main__":
    unittest.main()
