#!/usr/bin/env python3
"""Check the retained native particle masses and their fail-closed controls (#564)."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from corpus import decode_native_particle_mass as decoder, native_mass_closure as proof  # noqa: E402


class DecoderTest(unittest.TestCase):
    def test_native_order_and_counters(self):
        self.assertEqual(decoder.by_time((1, 2, 3, 4, 5, 6), 2, 3), [[1, 3, 5], [2, 4, 6]])
        with self.assertRaises(ValueError):
            decoder.by_time((1, 2, 3), 2, 3)
        log = (proof.RETAINED / "fortran.log").read_text(encoding="utf-8")
        self.assertEqual(decoder.logged_counters(log), [{"alive": 1024, "spawned": 1024, "terminated": 0}] * 2)


class RetainedProofTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.copy = Path(temporary.name) / "proof"
        shutil.copytree(proof.PROOF, self.copy)

    def edit(self, name, change):
        path = self.copy / name
        document = json.loads(path.read_bytes())
        change(document)
        path.write_text(json.dumps(document), encoding="utf-8")

    def test_six_originals_close_and_the_retained_release_has_1024_kg(self):
        report = proof.verify()
        self.assertEqual([state["remaining_mass_kg"] for state in report["retained_1024_kg"]["output_times"]],
                         [1024.0, 1024.0])
        for case, result in report["cases"].items():
            with self.subTest(case):
                self.assertEqual(result["closure"]["verdict"], "PASS")
                self.assertEqual([state["time_s"] for state in result["closure"]["output_times"]], [3600])
                self.assertEqual(result["gate"]["invariants"]["INV-PROVENANCE-BINDING"], "PASS")

    def test_changed_evidence_is_rejected(self):
        case = proof.CASES[1]

        def lose_mass(document):
            document["species"][0]["values"][-1][0] = 0.0

        def claim(document):
            document["cases"][case]["closure"]["residual_relative"] = 0.0

        for name, change in ((f"{case}/{proof.TRANSCRIPT}", lose_mass), ("report.json", claim),
                             ("forward-mass-v2-corrected.json", lose_mass)):
            with self.subTest(name):
                shutil.copytree(proof.PROOF, self.copy, dirs_exist_ok=True)
                self.edit(name, change)
                with self.assertRaises(ValueError):
                    proof.verify(self.copy)

    def test_a_run_is_not_its_own_control(self):
        case = proof.CASES[0]
        shutil.copy(self.copy / case / proof.ON, self.copy / case / proof.OFF)
        with self.assertRaisesRegex(ValueError, "own control"):
            proof.verify(self.copy)


if __name__ == "__main__":
    unittest.main()
