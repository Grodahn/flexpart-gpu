#!/usr/bin/env python3
"""Tests of the regional weather of the PBL cases (#520). The first class needs no ecCodes and no device."""
import copy
import math
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest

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

    def test_inverse_steps_give_the_smallest_value_that_is_not_less(self):
        for flux in (-20.0, 0.07999998331069946, -0.010000001639127731, 0.19999998807907104, 120.0, 150.0, 500.0):
            amount = regional.hourly_amount(flux)
            self.assertGreaterEqual(amount / 3600.0, flux * (1 - math.copysign(1e-15, flux)))
            self.assertLess(abs(amount / 3600.0 - flux), abs(flux) * 2.0**-19)
        self.assertEqual(regional.hourly_amount(0.0), 0.0)
        value = regional.log_pressure(101325.0)
        self.assertGreaterEqual(math.exp(value), 101325.0)
        self.assertLess(math.exp(math.nextafter(value, 0.0)), 101325.0)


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
