#!/usr/bin/env python3
"""Offline checks of the common turbulent release state (#635)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_state as release  # noqa: E402


class CommonReleaseState(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = release.load(release.FIXTURE / "registration.json")
        cls.original = release.read_original(release.FIXTURE / "output.txt")
        cls.handoff = release.load(release.FIXTURE / "handoff.json")
        cls.device = release.load(sorted(release.FIXTURE.glob("device-*.json"))[0])

    def rejected(self, change, reason):
        document = copy.deepcopy(self.handoff)
        change(document)
        with self.assertRaisesRegex(ValueError, reason):
            release.admit(document)

    def rejected_original(self, change, reason):
        original = copy.deepcopy(self.original)
        change(original)
        with self.assertRaisesRegex(ValueError, reason):
            release.audit_original(self.registration, original)

    def rejected_device(self, change, reason):
        device = copy.deepcopy(self.device)
        change(device)
        with self.assertRaisesRegex(ValueError, reason):
            release.audit_device(self.registration, self.handoff, device)

    def test_committed_files_reproduce(self):
        release.check()

    def test_all_nine_records_decode_without_loss(self):
        lines = release.admit(self.handoff)
        self.assertEqual(len(lines), 9)
        trace = self.original["prescribed", "Baseline"]
        for line, start, row in zip(lines, trace["I"].values(), trace["P"].values(), strict=True):
            values = [release.struct.unpack(">f", bytes.fromhex(word))[0] for word in line.split()[2:6]]
            self.assertEqual(values, [row["height"], start["u"], start["v"], start["w_over_sigw"]])

    def test_swapped_physical_and_normalized_velocity_fail(self):
        for index in range(9):
            def swap(document, index=index):
                particle, expected = document["particles"][index], document["expected"][index]
                particle["w_over_sigw"], expected["w_physical"] = expected["w_physical"], particle["w_over_sigw"]
                document["canonical"][index] = release.canonical(particle)
            self.rejected(swap, "physical and normalized")

    def test_missing_or_other_profile_fails(self):
        self.rejected(lambda d: d["profiles"].pop("neutral"), "missing profile")
        self.rejected(lambda d: d["particles"][0].update(profile="neutral"), "no original profile value|sigma_w")
        self.rejected(lambda d: d["profiles"]["stable"].update(h=500.0), "other profile")
        self.rejected(lambda d: d["particles"][0].update(sigma_w=0.5), "not the original profile value")
        self.rejected(lambda d: d["particles"][0].update(height_agl=81.0), "no original profile value")

    def test_nonfinite_or_inexact_value_fails(self):
        for key in release.FLOATS:
            for value in (float("nan"), float("inf"), None):
                self.rejected(lambda d, k=key, v=value: d["particles"][4].update({k: v}), "nonfinite")
        self.rejected(lambda d: d["particles"][4].update(turb_u=0.1234567890123), "not a binary32")

    def test_wrong_units_or_frame_fail(self):
        self.rejected(lambda d: d["units"].update(w_over_sigw="m/s"), "units")
        self.rejected(lambda d: d["units"].pop("sigma_w"), "units")
        self.rejected(lambda d: d.update(mean_wind_m_s=[3.0, 4.0]), "mean wind")
        self.rejected(lambda d: d.update(horizontal_frame="x and y"), "frame")

    def test_missing_field_sign_or_identity_fails(self):
        self.rejected(lambda d: d["particles"][2].pop("turb_v"), "missing or unknown field")
        self.rejected(lambda d: d["particles"][2].update(reflection_sign=0), "reflection sign")
        self.rejected(lambda d: d["particles"][2].update(logical_id=2), "logical IDs")
        self.rejected(lambda d: d["expected"].pop(), "incomplete")

    def test_changed_original_trace_fails(self):
        key = ("prescribed", "M60")
        self.rejected_original(lambda o: o[key]["I"][3].update(icbt=-1), "reflection sign")
        self.rejected_original(lambda o: o[key]["I"][3].update(idt=1), "start depends on the schedule")
        self.rejected_original(lambda o: o[key]["P"][3].update(sigw=1.0), "Hanna")
        self.rejected_original(lambda o: o[key]["P"][3].update(index=1), "table entries")
        self.rejected_original(lambda o: o[key]["I"].pop(9), "incomplete")
        self.rejected_original(lambda o: o[key]["configuration"].__setitem__(2, "1"), "Gaussian branch")

        def inactive(original):
            original[key]["A"] = original["prescribed", "Baseline"]["A"]
        self.rejected_original(inactive, "schedule was not active")

    def test_device_readback_must_prove_the_state(self):
        def execution(**values):
            return lambda d: d["execution"].update(values)

        def adapter(**values):
            return lambda d: d["execution"]["adapter"].update(values)
        self.rejected_device(execution(calculation_path="cpu_replacement"), "no device execution")
        self.rejected_device(adapter(adapter_class="hardware_gpu"), "contradicts")
        self.rejected_device(lambda d: d.update(handoff_sha256="0" * 64), "another handoff")
        self.rejected_device(lambda d: d["schedules"].pop(), "other schedules")
        self.rejected_device(lambda d: d["schedules"][1]["start"].reverse(), "differ from the declared state")
        self.rejected_device(lambda d: d["schedules"][0]["sigma_m_s"][0].__setitem__(2, 0.33), "sigw of the device")
        self.rejected_device(lambda d: d["schedules"][0].update(after=d["schedules"][0]["start"]), "did not advance")
        self.rejected_device(lambda d: d["schedules"][0].update(after=d["schedules"][1]["after"]), "not active")

    def test_zero_state_is_the_negative_control(self):
        declared = release.admit(self.handoff)
        for zero, line in zip(self.device["zero_state_control"], declared, strict=True):
            self.assertTrue(release.zero_state(zero))
            self.assertNotEqual(zero, line)
        self.rejected_device(lambda d: d["schedules"][0].update(start=d["zero_state_control"]), "declared state")
        self.rejected_device(lambda d: d.update(zero_state_control=declared), "not the zero state")


if __name__ == "__main__":
    unittest.main()
