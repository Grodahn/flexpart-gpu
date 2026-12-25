#!/usr/bin/env python3
"""Offline checks of the readback comparison (#549) with synthetic reports and probe events."""
import copy
import unittest

import m1_scale_readback as readback
from m1_step_cost import READBACK_ENCODER, STEP_ENCODER

FILES = [{"epoch_s": 1800, "sha256": "a"}, {"epoch_s": 3600, "sha256": "b"}]


def report(arm):
    strict = arm in readback.STRICT
    ledger = {"state": "PASS" if strict else "END_VERIFIED_STEPS_NOT_RECORDED", "terminal": {"total": {"airborne_kg": 1.0}}}
    if strict:
        ledger["airborne_kg_by_step"] = [1.0]
    files = FILES if arm in readback.WITH_FILES else FILES[-1:] if arm == "resident-final" else []
    return copy.deepcopy({"mass_ledgers": {"release": ledger}, "checkpoint_files": files})


class ReadbackTest(unittest.TestCase):
    def setUp(self):
        self.reports = {arm: report(arm) for arm in readback.ARMS}

    def compare(self):
        return readback.compare(list(self.reports.items()))

    def test_equal_runs_pass_and_name_the_final_particles(self):
        self.assertEqual((self.compare()["final_particles_sha256"], self.compare()["files_of_a_run"]), ("b", 2))

    def test_a_missing_arm_or_a_different_result_is_refused(self):
        def missing():
            del self.reports["resident-final"]

        def early_file():
            self.reports["resident-checkpoints"]["checkpoint_files"][0]["sha256"] = "x"

        def lost_file():
            del self.reports["checkpoints-when-due"]["checkpoint_files"][0]

        def final_file():
            self.reports["resident-final"]["checkpoint_files"][0]["sha256"] = "x"

        def balance():
            self.reports["resident-final"]["mass_ledgers"]["release"]["terminal"]["total"]["airborne_kg"] = 0.5
        for change in (missing, early_file, lost_file, final_file, balance):
            self.setUp()
            change()
            with self.assertRaises(ValueError, msg=change.__name__):
                self.compare()

    def test_a_resident_run_must_not_claim_the_ledger_of_its_steps(self):
        self.reports["resident-final"]["mass_ledgers"]["release"]["state"] = "PASS"
        with self.assertRaises(ValueError):
            self.compare()
        self.setUp()
        self.reports["resident-checkpoints"]["mass_ledgers"]["release"]["airborne_kg_by_step"] = [1.0]
        with self.assertRaises(ValueError):
            self.compare()

    def test_only_copies_of_a_readback_count_as_transfers(self):
        ms = 1_000_000
        events = [("copy", 0, 0, 500.0, ""), ("finish", 0, 0, 0.0, STEP_ENCODER), ("poll", 0, 3 * ms, 1.0, ""),
                  ("timestamps", 0, 0, 1.0, f"0 {ms} {2 * ms}"), ("poll", 0, 9 * ms, 0.0, ""),
                  ("copy", 0, 0, 16.0, ""), ("finish", 0, 0, 0.0, READBACK_ENCODER), ("poll", 0, ms, 1.0, "")]
        found = readback.transfers(events)
        self.assertEqual((found["readbacks"], found["readback_bytes"], found["host_waits"], found["host_wait_ms"], found["device_ms"], found["steps"]),
                         (1, 16, 2, 4.0, 2.0, 1))
        with self.assertRaises(ValueError):
            readback.transfers([*events, ("finish", 0, 0, 0.0, STEP_ENCODER)])


if __name__ == "__main__":
    unittest.main()
