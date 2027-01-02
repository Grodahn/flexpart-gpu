#!/usr/bin/env python3
"""Offline checks of the original values of a fixed local step (#630)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import timestep_local as local  # noqa: E402


class TimestepLocal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = local.load(local.FIXTURE / "registration.json")
        cls.rows = local.read_original(local.FIXTURE / "output.txt")

    def rejected(self, key, name, change, reason):
        rows = copy.deepcopy(self.rows)
        rows[key][name] = change(rows[key][name])
        with self.assertRaisesRegex(ValueError, reason):
            local.report(self.registration, rows)

    def test_committed_files_reproduce(self):
        local.check()

    def test_arms_are_those_of_the_registered_comparison(self):
        plan = (local.ROOT / "docs/research/turbulence-timestep-630-registration.md").read_text(encoding="utf-8")
        for arm in self.registration["arms"]:
            self.assertIn(arm["id"], plan)
            self.assertEqual(self.registration["interval_s"] % arm["local_step_s"], 0)

    def test_every_case_class_has_rows(self):
        total = {}
        for case in local.current_report()["cases"].values():
            for name, count in case.items():
                total[name] = total.get(name, 0) + count
        for name in ("exits_with_rest", "exits_at_end", "starts_above", "corrected"):
            self.assertGreater(total[name], 0, name)

    def test_changed_rows_fail(self):
        key = ("stable", "C", 1, 1)
        self.rejected(("I", *key), "idt", lambda value: value + 1, "length of the last step")
        self.rejected(("I", *key), "w_over_sigw", lambda value: value * 1.001, "state of the layer")
        self.rejected(("L", *key, 2), "elapsed", lambda value: value + 60, "elapsed time")
        self.rejected(("L", *key, 2), "z", lambda value: 401.0, "follows the exit")
        self.rejected(("L", *key, 2), "z", lambda value: 399.999, "from the mixing height")

    def test_an_additional_row_fails(self):
        rows = copy.deepcopy(self.rows)
        rows[("I", "stable", "C", 9, 1)] = rows[("I", "stable", "C", 1, 1)]
        with self.assertRaisesRegex(ValueError, "outside of the registration"):
            local.report(self.registration, rows)

    def test_changed_device_report_fails(self):
        counts = {"intervals": 864, "local_steps": 5249, "starts_above": 179, "with_steps": 685}
        reports = local.read_device("warp")
        local.check_device("warp", reports, self.registration, counts)
        changes = (
            ("another adapter", lambda r: r["original"]["adapter"].update(backend="vulkan"), "adapter"),
            ("other source", lambda r: r["original"]["sha256"].update({"Cargo.toml": "0" * 64}), "changed after"),
            ("missed bound", lambda r: r["original"]["result"]["quantities"]["height"].update(worst_in_bounds=1.01),
             "comparison with the original"),
            ("missing row", lambda r: r["original"]["result"]["quantities"]["height"].update(compared=863), "863 of"),
            ("broken rule", lambda r: r["original"]["result"].update(broken_exact_rules=1), "with the original"),
            ("other order", lambda r: r["pair-order"]["result"]["new_pair"]["C"].update(met=1), "with the new pair"),
            ("order without effect", lambda r: r["pair-order"]["result"].update(
                pair_before=r["pair-order"]["result"]["new_pair"]), "before the step makes no difference"),
            ("unexplained rest", lambda r: r["production"]["result"]["exchanged"].update(broken_exact_rules=1),
             "whole difference"),
            ("rule without effect", lambda r: r["production"]["result"]["without"].update(
                pair=r["production"]["result"]["exchanged"]), "pair makes no difference"),
            ("wrong rule accepted", lambda r: r["wrong-rules"]["result"]["start_wind"].update(worst_in_bounds=9.9),
             "start_wind is not rejected"),
            ("wrong rule left out", lambda r: r["wrong-rules"]["result"].pop("start_wind"), "set of wrong rules"),
        )
        for name, change, reason in changes:
            with self.subTest(name):
                changed = copy.deepcopy(reports)
                change(changed)
                with self.assertRaisesRegex(ValueError, reason):
                    local.check_device("warp", changed, self.registration, counts)

    def complete_run(self):
        """Two particles of arm C; the second leaves the layer after two local steps of its first interval."""
        rows = [{"time_s": time, "heights_m": [10.0, 500.0], "masses_kg": [1.0, 1.0],
                 "mixing_heights_m": [400.0, 400.0], "elapsed_s": [300, 300], "above_layer_s": [0, 300],
                 "local_steps": [5, 0], "substeps": [20, 0], "corrected": [0, 1]} for time in range(300, 3601, 300)]
        rows[0].update(above_layer_s=[0, 180], local_steps=[5, 2], substeps=[20, 8], corrected=[0, 0])
        arm = next(arm for arm in self.registration["arms"] if arm["id"] == "C")
        return {"schema": "flexpart-gpu.timestep-local-run.v1", "route": "timestep_diagnostic_local_steps_v1",
                "case_id": "PBL-STABLE-004-R2", "arm": arm, "logical_ids": [1, 2], "intervals": rows}

    def test_incomplete_run_fails(self):
        summary = local.check_run(self.complete_run(), self.registration)
        self.assertEqual(summary, {"particles": 2, "local_steps": 62, "above_layer_s": 3480})
        changes = (
            ("elapsed_s", [300, 240], "time account"), ("local_steps", [4, 2], "time account"),
            ("substeps", [20, 9], "substeps"), ("corrected", [1, 0], "correction"),
            ("heights_m", [10.0], "missing particles"), ("heights_m", [10.0, float("nan")], "invalid value"),
            ("masses_kg", [1.0, 0.0], "invalid value"), ("time_s", 600, "output times"),
        )
        for column, value, reason in changes:
            with self.subTest(column=column, value=value):
                document = self.complete_run()
                document["intervals"][0][column] = value
                with self.assertRaisesRegex(ValueError, reason):
                    local.check_run(document, self.registration)
        document = self.complete_run()
        document["logical_ids"] = [2, 1]
        with self.assertRaisesRegex(ValueError, "order of the particles"):
            local.check_run(document, self.registration)


if __name__ == "__main__":
    unittest.main()
