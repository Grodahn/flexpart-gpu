#!/usr/bin/env python3
"""Offline checks of the diagnostic timestep route (#630)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import timestep_route as route  # noqa: E402


class TimestepRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = route.load(route.FIXTURE / "registration.json")
        cls.original = route.read_original(route.FIXTURE / "output.txt")
        cls.device = route.load(sorted(route.FIXTURE.glob("device-*.json"))[0])

    def rejected_original(self, change, reason):
        original = copy.deepcopy(self.original)
        change(original)
        with self.assertRaisesRegex(ValueError, reason):
            route.audit_original(self.registration, original)

    def rejected_device(self, change, reason):
        device = copy.deepcopy(self.device)
        change(device)
        with self.assertRaisesRegex(ValueError, reason):
            route.audit_device(self.registration, self.original, device)

    def test_committed_files_reproduce(self):
        route.check()

    def test_arms_are_the_registered_comparison_matrix(self):
        """The fixed arms equal the table of the binding #630 registration."""
        text = (route.ROOT / self.registration["comparison_registration"]).read_text(encoding="utf-8")
        table = {}
        for line in text.splitlines():
            cells = [cell.strip() for cell in line.strip("| \n").split("|")]
            if line.startswith("|") and len(cells) == 4 and cells[1].isdigit():
                table[cells[0]] = (int(cells[1]), int(cells[2]))
        fixed = {arm["id"]: (arm["local_step_s"], arm["substeps"])
                 for arm in self.registration["arms"] if route.fixed(arm)}
        self.assertEqual(fixed, table)
        self.assertEqual(len(fixed), 9)

    def test_adaptive_original_carries_its_proposal_over_the_interval(self):
        steps = self.original["Original"]["L"]
        carried = 0
        for lane in range(1, 10):
            last = max(key for key in steps if key[:2] == (lane, 1))
            first = steps[lane, 2, 1]
            self.assertEqual(first["used"], steps[last]["idt"])
            carried += steps[last]["used"] != steps[last]["idt"]
        self.assertGreater(carried, 0, "no last step was shortened, so the carry was not visible")

    def test_original_time_errors_fail(self):
        def shorter(original):
            original["D"]["L"][1, 1, 2]["used"] -= 1
        self.rejected_original(shorter, "used step")

        def elapsed(original):
            original["Original"]["L"][1, 1, 2]["elapsed"] += 1
        self.rejected_original(elapsed, "elapsed time")
        self.rejected_original(lambda o: o["D"]["L"].pop((1, 1, 2)), "missing local step")
        self.rejected_original(lambda o: o["D"]["L"].pop((9, 2, 15)), "incomplete time accounting")
        self.rejected_original(lambda o: o["B"]["N"][1, 1, 1].pop(), "random numbers")

    def test_other_start_state_or_schedule_fails(self):
        self.rejected_original(lambda o: o["C"]["S"][1,].update(w_over_sigw=0.0), "start record")
        self.rejected_original(lambda o: o["Original"]["S"][1,].update(idt=300), "first proposal")
        self.rejected_original(lambda o: o["C"]["C"].__setitem__(5, "10"), "other schedule")
        self.rejected_original(lambda o: o.pop("M60"), "unexpected original arms")

    def test_incomplete_device_report_fails(self):
        self.rejected_device(lambda d: d["execution"].update(calculation_path="not_executed"), "no device execution")
        self.rejected_device(lambda d: d["execution"]["adapter"].update(adapter_class="hardware_gpu"), "adapter class")
        self.rejected_device(lambda d: d.update(original_output_sha256="0"), "another input")
        self.rejected_device(lambda d: d["arms"].pop(), "other arms")
        self.rejected_device(lambda d: d["observation_times_s"].pop(), "observation times")
        self.rejected_device(lambda d: d["arms"][1]["one_step"].update(outside=1), "one_step rule")
        self.rejected_device(lambda d: d["arms"][2]["reused_number_control"].update(outside=0), "reuse control")
        self.rejected_device(lambda d: d["arms"][3]["ledger"].update(elapsed_s=0), "device ledger")
        self.rejected_device(lambda d: d["arms"][4].update(random_word_pairs=1), "random addresses")
        self.rejected_device(lambda d: d.update(partition_equal=False), "partition")


if __name__ == "__main__":
    unittest.main()
