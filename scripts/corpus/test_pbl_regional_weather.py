#!/usr/bin/env python3
"""Tests of the regional weather of the PBL cases (#520). The first class needs no ecCodes and no device."""
import contextlib
import copy
import io
import json
import math
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import pbl_regional_weather as regional  # noqa: E402

try:
    import eccodes
except ImportError:
    eccodes = None

DATASETS = regional.REGISTRATION.parent
# The files of the original have a registered hash, and another version writes other header bytes.
VERSION = "2.34.1"


def documents(case):
    return regional.load(regional.original_path(case)), regional.load(regional.ROOT / f"fixtures/corpus/cases/{case}.json")


def perfect_candidate(original, declared):
    """What a candidate with the words of the original would read back."""
    domain = declared["domain"]
    candidate = copy.deepcopy(original) | {"side": "candidate"}
    candidate["grid"] = {key: domain[key] for key in ("nx", "ny", "dx_deg", "dy_deg", "xlon0_deg", "ylat0_deg")}
    for field in (*candidate["surface"].values(), *candidate["levels"].values()):
        field["cells"] = domain["nx"] * domain["ny"] * 2
    candidate["samples"] = [sample | {"x": x, "y": y, "time_s": time}
                            for x, y in sorted(regional.sampled_positions(original, domain))
                            for time in regional.SAMPLE_TIMES_S for sample in original["samples"]]
    return candidate


class Criteria(unittest.TestCase):
    def test_registration_binds_its_files_and_covers_all_cases(self):
        self.assertEqual(tuple(regional.registration()["cases"]), regional.CASES)

    def test_equal_words_pass_and_each_error_fails_its_criterion(self):
        next_word = lambda v: struct.unpack("<f", struct.pack("<i", struct.unpack("<i", struct.pack("<f", v))[0] + 1))[0]  # noqa: E731

        def change(path, function):
            def apply(document):
                for key in path[:-1]:
                    document = document[key]
                document[path[-1]] = function(document[path[-1]])
            return apply
        controls = {
            "grid": change(("grid", "dx_deg"), lambda _: 11.25),
            "heights": change(("model_heights_m", 5), next_word),
            "surface": change(("surface", "mixing_height_m", "max", 0), next_word),
            "wind": change(("levels", "u_m_s", "min", 7), next_word),
            "uniform": change(("levels", "air_density_kg_m3", "max", 30), next_word),
            "density_levels": change(("levels", "air_density_kg_m3", "min", 30), lambda v: v * (1 + 3e-6)),
            "density_samples": change(("samples", 20, "density_gradient_kg_m4"), lambda v: v * 1.01),
        }
        for case in regional.CASES:
            original, declared = documents(case)
            candidate = perfect_candidate(original, declared)
            self.assertEqual(set(regional.compare(original, candidate, declared).values()), {None}, case)
            for name, apply in controls.items():
                wrong = copy.deepcopy(candidate)
                apply(wrong)
                self.assertIsNotNone(regional.compare(original, wrong, declared)[name], f"{case} {name}")
            fewer = candidate | {"samples": candidate["samples"][len(original["samples"]):]}
            self.assertIsNotNone(regional.compare(original, fewer, declared)["density_samples"])
            partial = copy.deepcopy(candidate)
            partial["surface"]["mixing_height_m"]["cells"] -= 1
            self.assertIsNotNone(regional.compare(original, partial, declared)["uniform"])
            for other in set(regional.CASES) - {case}:
                self.assertIsNotNone(regional.compare(documents(other)[0], candidate, declared)["heights"])

    def test_a_record_without_a_pair_is_refused(self):
        levels = range(1, regional.LEVELS + 1)
        surface = regional.SURFACE + (142, 143)
        model = {(p, k) for p in regional.MODEL for k in levels}
        source = dict.fromkeys(model | {(regional.ORIGINAL_MOTION, k) for k in levels} | {(p, 0) for p in surface} | {(152, 0)})
        target = dict.fromkeys(model | {(regional.REGIONAL_MOTION, k) for k in levels}
                               | {(p, int(p == 134)) for p in surface} | {(129, 0)})
        self.assertEqual(len(regional.record_pairs("case", source, target)), 196)
        for wrong in ((source | {(164, 0): None}, target), (source, target | {(164, 0): None}),
                      ({key: None for key in source if key[0] != 152}, target)):
            with self.assertRaisesRegex(ValueError, "other records"):
                regional.record_pairs("case", *wrong)

    def test_inverse_steps_give_the_smallest_value_that_is_not_less(self):
        for flux in (-20.0, 0.07999998331069946, -0.010000001639127731, 0.19999998807907104, 120.0, 150.0, 500.0):
            amount = regional.hourly_amount(flux)
            self.assertGreaterEqual(amount / 3600.0, flux * (1 - math.copysign(1e-15, flux)))
            self.assertLess(abs(amount / 3600.0 - flux), abs(flux) * 2.0**-19)
        self.assertEqual(regional.hourly_amount(0.0), 0.0)
        value = regional.log_pressure(101325.0)
        self.assertGreaterEqual(math.exp(value), 101325.0)
        self.assertLess(math.exp(math.nextafter(value, 0.0)), 101325.0)


@unittest.skipUnless(eccodes, "the diagnosis of the surface fields reads the dataset with ecCodes")
class OpenCriteria(unittest.TestCase):
    """Exit code of the CI command, ``compare --open surface wind``, on made-up readbacks."""

    @classmethod
    def setUpClass(cls):
        cls.readbacks = {}
        for case in regional.CASES:
            original, declared = documents(case)
            right = perfect_candidate(original, declared) | {
                "case_id": case, "adapter": {"name": "none"}, "revision": "none",
                "dataset_sha256": regional.load(DATASETS / case / "dataset.json")["dataset_sha256"]}
            # One step of rounding, so that both open criteria fail as on a device.
            right["levels"]["u_m_s"]["min"][3] = right["levels"]["u_m_s"]["max"][3] = 5.000000476837158
            for side in ("min", "max"):
                right["surface"]["mixing_height_m"][side] = [v + 3e-4 for v in right["surface"]["mixing_height_m"][side]]
            cls.readbacks[case, ""] = right
            for control in regional.CONTROLS:
                wrong = copy.deepcopy(right) | {"control": control}
                if control == "wrong_flux_sign":
                    wrong["surface"]["inv_obukhov_length_per_m"] = {"min": [-0.5], "max": [-0.5], "cells": 2048}
                elif control == "other_column":
                    wrong["model_heights_m"][5] += 1.0
                else:
                    wrong["levels"]["air_density_kg_m3"]["max"][0] += 0.01
                cls.readbacks[case, control] = wrong

    def exit_code(self, change=None, case="PBL-STABLE-004-R2", options=("--open", "surface", "wind")):
        documents = dict(self.readbacks)
        if change:
            documents[case, ""] = copy.deepcopy(documents[case, ""])
            change(documents[case, ""])
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for index, document in enumerate(documents.values()):
                paths.append(str(Path(folder) / f"{index}.json"))
                Path(paths[-1]).write_text(json.dumps(document), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as output, contextlib.redirect_stderr(io.StringIO()):
                try:
                    return regional.main(["compare", *paths, *options]), output.getvalue()
                except ValueError as error:  # Ends the program with exit 1.
                    return 1, str(error)

    def test_rounding_passes_only_with_both_criteria_open_and_stays_a_failure(self):
        code, output = self.exit_code()
        self.assertEqual(code, 0, output)
        for report in json.loads(output):
            if not report["control"]:
                self.assertEqual((report["state"], report["failed"]), ("FAIL", ["surface", "wind"]))
        for options in ((), ("--open", "wind"), ("--open", "surface")):
            self.assertEqual(self.exit_code(options=options)[0], 1)

    def test_an_open_criterion_does_not_hide_a_wrong_wind(self):
        def levels(name, function):
            def change(document):
                for side in ("min", "max"):
                    document["levels"][name][side] = [function(v) for v in document["levels"][name][side]]
            return change

        def samples(name, value, only=None):
            def change(document):
                for index, sample in enumerate(document["samples"]):
                    if only in (None, index):
                        sample[name] = value
            return change

        def exchanged(document):
            document["levels"]["u_m_s"], document["levels"]["v_m_s"] = (document["levels"][n] for n in ("v_m_s", "u_m_s"))
        wrong = {
            "u + 1 m/s": levels("u_m_s", lambda v: v + 1.0), "u + 1e-3 m/s": levels("u_m_s", lambda v: v + 1e-3),
            "u and v exchanged": exchanged, "sign of v": levels("v_m_s", lambda v: -v), "w": levels("w_m_s", lambda _: 1.0),
            "u not a number": levels("u_m_s", lambda _: math.nan), "u infinite": levels("u_m_s", lambda _: math.inf),
            "sampled u": samples("u_m_s", 50.0), "sampled v": samples("v_m_s", 3.0), "sampled w": samples("w_m_s", 1.0),
            "one sampled u": samples("u_m_s", 5.001, only=17), "one infinite u": samples("u_m_s", math.inf, only=17),
        }
        for case in regional.CASES:
            for name, change in wrong.items():
                with self.subTest(case=case, wrong=name):
                    code, output = self.exit_code(change, case)
                    self.assertEqual(code, 1)
                    refused = [r["diagnosis_wind_rounding_80"] for r in json.loads(output) if r["case_id"] == case and not r["control"]]
                    self.assertFalse(refused[0]["accepted"])

    def test_a_missing_or_incomplete_wind_is_refused(self):
        def repeated(document):
            document["samples"].append(document["samples"][0] | {"u_m_s": 5.000000476837158})
        wrong = {
            "no wind": lambda d: d["levels"].pop("u_m_s"), "no level": lambda d: d["levels"]["v_m_s"].update(min=[], max=[]),
            "one level less": lambda d: [d["levels"]["w_m_s"][side].pop() for side in ("min", "max")],
            "no samples": lambda d: d["samples"].clear(), "one sample less": lambda d: d["samples"].pop(),
            "sample without wind": lambda d: d["samples"][4].pop("u_m_s"), "two different samples": repeated,
        }
        for name, change in wrong.items():
            with self.subTest(wrong=name):
                self.assertEqual(self.exit_code(change)[0], 1)

    def test_an_open_criterion_does_not_hide_a_wrong_surface(self):
        def surface(name, function):
            def change(document):
                document["surface"][name].update({side: [function(v) for v in document["surface"][name][side]] for side in ("min", "max")})
            return change
        # The last height is that of the other sublevel that rounding admits in this column.
        for name, function in (("mixing_height_m", lambda v: v + 1.0), ("friction_velocity_m_s", lambda v: v * 1.01),
                               ("convective_velocity_scale_m_s", lambda _: 0.1), ("mixing_height_m", lambda _: 479.7855)):
            self.assertEqual(self.exit_code(surface(name, function))[0], 1, name)

    def test_a_criterion_that_was_not_evaluated_or_has_no_diagnosis_cannot_be_open(self):
        whole = regional.compare
        for missing in ("wind", "surface"):
            with mock.patch.object(regional, "compare", lambda *a: {k: v for k, v in whole(*a).items() if k != missing}):
                code, output = self.exit_code()
            self.assertEqual(code, 1)
            self.assertIn("were evaluated", output)
        for name in ("heights", "nonsense"):
            with self.assertRaises(SystemExit) as end:
                self.exit_code(options=("--open", name))
            self.assertNotEqual(end.exception.code, 0)


@unittest.skipUnless(eccodes and eccodes.codes_get_api_version() == VERSION, f"needs ecCodes {VERSION}")
class Datasets(unittest.TestCase):
    def test_committed_datasets_hold_the_values_of_the_original_files(self):
        with tempfile.TemporaryDirectory() as folder:
            for case in regional.CASES:
                source = Path(folder) / case
                regional.generate_original(case, source)
                report = regional.check(case, DATASETS / case, source)
                self.assertEqual((report["records"], report["failures"]), (392, []), case)

    def test_values_of_another_case_are_refused(self):
        first, second = regional.CASES[:2]
        with tempfile.TemporaryDirectory() as folder:
            source, dataset = Path(folder) / "original", Path(folder) / "dataset"
            regional.generate_original(first, source)
            shutil.copytree(DATASETS / second, dataset)
            failures = {failure["record"] for failure in regional.check(first, dataset, source)["failures"]}
            self.assertIn(("temperature", 37), failures)
            self.assertIn(("surface", 146), failures)
            self.assertNotIn(("u wind", 37), failures)


if __name__ == "__main__":
    unittest.main()
