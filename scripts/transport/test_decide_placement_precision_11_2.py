"""Fail-closed regressions for the FLEXPART 11.2 Scenario 8 precision decision (#375)."""

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import decide_placement_precision_11_2 as decision  # noqa: E402


def step_height(observation, ulps):
    """Move the corrected device height by whole binary32 steps."""
    height = decision.rule.scalar(decision.neighbour(observation["corrected"]["height_m"]["value"], ulps))
    observation["corrected"]["height_m"] = height


class PrecisionDecisionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = json.loads(decision.RECORD.read_text(encoding="utf-8"))
        cls.rows = decision.original_rows()

    def rejected(self, change):
        record = copy.deepcopy(self.record)
        change(record)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "record.json"
            path.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaises((ValueError, KeyError)):
                decision.audit(path)

    def test_committed_decision_audits_offline(self):
        result = decision.audit()
        self.assertEqual((result["state"], result["decision"], result["reference"]), ("PASS", "RETAINED", "11.2"))
        self.assertEqual(self.record["devices"][0]["adapter"]["adapter_class"], "hardware_gpu")

    def test_every_row_is_evaluated_for_every_admissible_operand(self):
        for device in self.record["devices"]:
            for row in device["rows"]:
                pairs = self.rows[row["id"]]["admissible_u_f32"]
                self.assertEqual([e["original_u_bits"] for e in row["evaluations"]],
                                 [[speed["bits"] for speed in pair] for pair in pairs])

    def test_11_1_trace_is_diagnostic_and_consistent(self):
        for row in decision.legacy_diagnostic(self.rows)["rows"]:
            self.assertTrue(row["stage_positions_identical"] and row["w_operands_identical"]
                            and row["traced_u_is_admissible"], row)

    def test_operand_inversion_recovers_a_known_pair(self):
        start, current = 0.25, decision.neighbour(decision.f32(92.66667), 3)
        advanced = decision.neighbour(current, -4)
        predicted = start + decision.x_increment(current, 1)
        final = predicted + decision.x_increment(decision.correction(current, advanced), 1)
        self.assertIn((current, advanced), decision.admissible_u(start, predicted, final, 1))

    def test_operand_outside_the_search_range_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "not exhaustive"):
            decision.admissible_u(0.25, 0.76, 0.76, 1)

    def test_unchanged_rule_rejects_a_placement_beyond_its_limit(self):
        row = self.rows[8]
        stored = next(r for r in self.record["devices"][0]["rows"] if r["id"] == 8)["stages"]
        decision.evaluate(row, stored)
        for ulps in (-3, 4):
            observation = copy.deepcopy(stored)
            step_height(observation, ulps)
            with self.assertRaisesRegex(ValueError, "rounding envelope"):
                decision.evaluate(row, observation)

    def test_changed_rule_is_rejected(self):
        changed = {name: "0" * 64 for name in decision.RULE_SHA256}
        with patch.object(decision, "RULE_SHA256", changed), self.assertRaisesRegex(ValueError, "changed #204"):
            decision.audit()

    def test_historical_reference_cannot_decide(self):
        with patch.dict(os.environ, {"FLEXPART_GPU_TRANSPORT_TOP_REFERENCE": "11.1"}), \
                self.assertRaisesRegex(ValueError, "11.2 transport reference"):
            decision.decide(Path("unused.json"))

    def test_altered_records_are_rejected(self):
        def software_only(record):
            record["devices"][0]["adapter"]["adapter_class"] = "software_wgsl"

        changes = {
            "decision": lambda r: r["decision"].update(m1_acceptance="ACCEPTED"),
            "tolerance": lambda r: r["decision"]["new_tolerances"].append(1e-3),
            "limits": lambda r: r["rule"]["rounding_limits"].update(corrector_z_m=1.0),
            "reference": lambda r: r["original"].update(version="11.1"),
            "operand": lambda r: r["original"]["rows"][0]["admissible_u_f32"].pop(),
            "missing hardware": software_only,
            "missing row": lambda r: r["devices"][0]["rows"].pop(),
            "missing evaluation": lambda r: r["devices"][0]["rows"][0]["evaluations"].pop(),
            "lanes": lambda r: r["devices"][0]["rows"][0].update(identical_active_lanes=1),
            "device state": lambda r: step_height(r["devices"][0]["rows"][0]["stages"], 1),
            "fate": lambda r: r["devices"][0]["rows"][0]["stages"].update(stop_word=1),
            "summary": lambda r: r["summary"].update(rows_per_adapter=9),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.rejected(change)


if __name__ == "__main__":
    unittest.main()
