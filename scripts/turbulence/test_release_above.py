#!/usr/bin/env python3
"""Offline checks of the original release above the boundary layer (#650)."""

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_above as release  # noqa: E402

FIRST = ("rise-troposphere", 1)


class ReleaseAbove(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registration = release.load(release.FIXTURE / "registration.json")
        cls.original = release.read_original(release.FIXTURE / "output.txt")

    def rejected(self, call, change, reason):
        original = copy.deepcopy(self.original)
        change(original[(*FIRST, call)])
        controls = dict.fromkeys(self.registration["original_controls"], 0)
        seen = {"release": 0, "above": 0, "in_layer": 0, "first_in_layer": 0}
        with self.assertRaisesRegex(ValueError, reason):
            release.audit_release(self.registration, original, seen)
            release.audit_steps(self.registration, original, seen, controls)

    def test_committed_files_reproduce(self):
        release.check()

    def test_a_changed_release_fails(self):
        for name, value in (("u", 0.1), ("v", 0.1), ("w_over_sigw", 1e-6), ("icbt", -1)):
            with self.subTest(name):
                self.rejected(0, lambda row, name=name, value=value: row.update({name: value}), "release: state")
        self.rejected(0, lambda row: row.update(idt=1), "release: proposal")

    def test_a_changed_step_above_fails(self):
        self.rejected(1, lambda row: row.update(u=row["u"] * 1.001), "changed the state")
        self.rejected(1, lambda row: row.update(x=row["x"] + 1e-4), "horizontal displacement above")
        self.rejected(1, lambda row: row.update(z=row["z"] + 1.0), "vertical displacement")

    def test_a_changed_first_step_in_the_layer_fails(self):
        call = next(call for call, h in enumerate(self.registration["cases"][0]["h_m"]) if h == 3000) + 1
        self.rejected(call, lambda row: row.update(x=row["x"] + 1e-4), "horizontal displacement in the layer")
        self.rejected(call, lambda row: row.update(w_over_sigw=row["w_over_sigw"] + 0.1),
                      "third number acts|vertical state depends")

    def test_a_changed_device_record_fails(self):
        records = release.load(release.FIXTURE / "device.json")
        build = release.load(release.FIXTURE / "oracle.json")["view"]["build"]["oracle_executable_sha256"]

        def rejected(change, reason):
            changed = copy.deepcopy(records)
            change(changed)
            with self.assertRaisesRegex(ValueError, reason):
                release.audit_device(self.registration, self.original, changed)

        rejected(lambda all_: all_["accepted"][0]["oracle"].update(executable_sha256=build), "another program")
        rejected(lambda all_: all_["not_met"][0]["evidence"]["oracle"].update(output_sha256="0" * 64), "another output")
        rejected(lambda all_: all_["not_met"].pop(), "incomplete device records")
        rejected(lambda all_: all_["not_met"][0].update(owner="open"), "disposition")
        rejected(lambda all_: all_["not_met"][0].update(status="MET"), "disposition")
        rejected(lambda all_: all_["not_met"][0].update(accepted=1), "number of accepted steps")
        rejected(lambda all_: all_["not_met"][0].update(candidate_m_s=all_["not_met"][0]["original_m_s"]), "accepted steps")

    def test_a_changed_particle_value_is_found(self):
        lines = (release.FIXTURE / "output.txt").read_text(encoding="utf-8").splitlines()
        words = lines[1].split()
        for column, name in enumerate(release.ROW, 4):
            changed = [*words[:column], "7", *words[column + 1:]]
            found = release.changed_values(lines, [lines[0], " ".join(changed), *lines[2:]])
            self.assertEqual([row["value"] for row in found], [name])


if __name__ == "__main__":
    unittest.main()
