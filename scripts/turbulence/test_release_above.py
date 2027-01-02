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


if __name__ == "__main__":
    unittest.main()
