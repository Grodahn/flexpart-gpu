#!/usr/bin/env python3
"""Offline checks of the revised PBL corpus inputs (#151)."""

import copy
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pbl_case_inputs as inputs  # noqa: E402

import generate_fortran_fixtures as fixtures  # noqa: E402
import input_equivalence as gate  # noqa: E402

ROOT = inputs.ROOT
PROFILE = "reference/oracle-meteorology/synthetic-grib-v2.json"
UNRESOLVED = {"meteorology.candidate_transformation", "meteorology.oracle_transformation", "domain_grid",
              "vertical_coordinate", "representation_differences"}


class PblCaseInputs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = json.loads((inputs.FIXTURE / "observation.json").read_text(encoding="utf-8"))

    def test_stored_observation_agrees_with_cases_fixtures_and_replay(self):
        rows = inputs.check(self.document)
        self.assertEqual([row["regime"] for row in rows.values()], ["stable", "neutral", "unstable"])

    def test_opposite_flux_sign_selects_another_regime(self):
        profile = inputs.weather.load_profile(PROFILE)
        for case, wrong in (("PBL-STABLE-004-R2", "unstable"), ("PBL-UNSTABLE-006-R2", "stable")):
            result = inputs.replay(self.document["cases"][case]["weather"], profile, upward_flux_sign=-1.0)
            self.assertEqual(inputs.regime(result["h"], 1.0 / result["oli"]), wrong)

    def test_reversed_temperature_column_is_rejected(self):
        for case in inputs.CASES:
            with self.subTest(case=case):
                reversed_document = copy.deepcopy(self.document)
                weather = reversed_document["cases"][case]["weather"]
                levels = sorted((key for key in weather if key.startswith("130/")),
                                key=lambda key: int(key.split("/")[1]))
                temperatures = [weather[key] for key in levels]
                self.assertLess(temperatures[0], temperatures[-1])
                weather.update(zip(levels, reversed(temperatures), strict=True))
                with self.assertRaisesRegex(ValueError, "message 130/"):
                    inputs.check(reversed_document)

    def test_predecessors_ran_with_the_limited_mixing_height(self):
        regimes = {"PBL-STABLE-004": "unstable", "PBL-NEUTRAL-005": "neutral", "PBL-UNSTABLE-006": "stable"}
        for case, expected in regimes.items():
            observed = self.document["predecessors"][case]
            self.assertEqual(observed["sampled"]["h"], [4500.0, 4500.0])
            self.assertEqual(set(observed["local_step_regimes"]), {expected})

    def test_changed_evidence_is_rejected(self):
        case = "PBL-STABLE-004-R2"
        for reason, change in (
            ("local_step_regimes", lambda d: d["cases"][case]["local_step_regimes"].update(unstable=1)),
            ("different values", lambda d: d["cases"][case]["cells"].append([0.3, 0.01, 0.0, 500.0, 20.0, 0.08, 1])),
            ("message 146/0", lambda d: d["cases"][case]["weather"].update({"146/0": -20.0})),
            ("sampled h", lambda d: d["cases"][case]["sampled"].update(h=[480.0, 484.0])),
            ("mixing_height_m", lambda d: d["cases"][case]["cells"][0].__setitem__(3, 485.0)),
            ("other history", lambda d: d["predecessors"]["PBL-STABLE-004"].update(local_step_regimes={"stable": 1})),
        ):
            changed = copy.deepcopy(self.document)
            change(changed)
            with self.assertRaisesRegex(ValueError, reason):
                inputs.check(changed)

    def test_gate_keeps_the_unproven_fields_open(self):
        """The #52 gate is unchanged: it still has no way to accept evidence for these fields."""
        for case in inputs.CASES:
            report = gate.evaluate_case_file(ROOT / f"fixtures/corpus/cases/{case}.json")
            self.assertEqual(report["verdict"], "INPUT_EQUIVALENCE_NOT_DEMONSTRATED")
            open_fields = {field["field_id"] for field in report["fields"] if field["status"] != "equivalent"}
            self.assertEqual(open_fields, UNRESOLVED)
            self.assertIn(PROFILE.split("/")[-1].removesuffix(".json"), json.dumps(report["conversions"]))

    def test_generator_rejects_a_flux_that_the_original_discards(self):
        case = inputs.case_document("PBL-NEUTRAL-005-R2")
        case["surface"]["sensible_heat_flux_w_m2"] = 0
        with self.assertRaises(SystemExit):
            fixtures.pbl_meteo_args("PBL-NEUTRAL-005-R2", case, 3)


if __name__ == "__main__":
    unittest.main()
