#!/usr/bin/env python3
"""Offline checks of the #588 campaign, its receipt and the numbers of its report."""
from pathlib import Path
import unittest

import geometry_workers as workers
from m1_scale import load

ROOT = Path(__file__).resolve().parents[2]
RECEIPT = ROOT / "fixtures/scale/geometry-workers-588-v1/receipt.json"
REPORT = ROOT / "docs/benchmarks/geometry-workers-588-v1.md"


class GeometryWorkers(unittest.TestCase):
    def test_before_gets_no_option_that_it_does_not_know(self):
        names = workers.arms("old", "new", (1, 4))
        self.assertEqual(names, {"before": ("old", None), "workers-1": ("new", 1), "workers-4": ("new", 4)})
        before, after = (workers.command_of(*names[name], "science", "prepared", "out") for name in ("before", "workers-4"))
        self.assertEqual(before[:2], ["old", "science"])
        self.assertEqual(after[:4], ["new", "--geometry-workers", "4", "science"])
        self.assertEqual(before[1:], after[3:])

    def test_a_difference_between_the_arms_is_an_error(self):
        self.assertEqual(workers.same([{"a": 1}, {"a": 1}], "ledger"), {"a": 1})
        with self.assertRaisesRegex(ValueError, "ledger differs"):
            workers.same([1, 1, 2], "ledger")

    def test_receipt_holds_complete_arms_and_exact_results(self):
        receipt = load(RECEIPT)
        self.assertEqual(set(receipt["integrated"]), {"before", *(f"workers-{count}" for count in workers.COUNTS)})
        for arm in receipt["integrated"].values():
            self.assertEqual({value["n"] for value in arm.values()}, {workers.REPETITIONS})
        self.assertEqual(receipt["adapter"]["adapter_class"], "hardware_gpu")
        self.assertEqual({ledger["state"] for ledger in receipt["exact"]["mass_ledger"].values()}, {"PASS"})
        # The final particles of V2, #549 and V3.
        self.assertTrue(receipt["exact"]["final_particles"]["sha256"].startswith("77cd286b"))
        self.assertEqual(len(receipt["exact"]["prepared_winds"]), 9)
        self.assertEqual(len(receipt["isolated"]["analyses"]), 9)

    def test_report_gives_the_numbers_of_the_receipt(self):
        receipt, text = load(RECEIPT), REPORT.read_text(encoding="utf-8")
        for name, arm in receipt["integrated"].items():
            values = " | ".join(f"{arm[key]['median']:.2f}" for key in ("geometry_s", "meteorology_s", "model_wall_s", "process_wall_s"))
            self.assertIn(values, text, name)
        totals = workers.isolated_totals(receipt["isolated"])
        self.assertIn(" | ".join(f"{totals[count] / 1000:.3f}" for count in (1, 2, 4, 6)), text)


if __name__ == "__main__":
    unittest.main()
