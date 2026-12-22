#!/usr/bin/env python3
"""The ETEX release mass is 340 kg, and a thousandfold error is rejected (#392)."""

import copy
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release_mass_proof as proof  # noqa: E402
import io_gpu  # noqa: E402

ROOT = proof.ROOT
io_fortran = proof.io_fortran


def load_audit():
    """Load the audit without ecCodes and numpy, which the scenario check does not use."""
    spec = importlib.util.spec_from_file_location("audit", ROOT / "scripts/etex/audit_input_equivalence.py")
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, {"eccodes": types.ModuleType("eccodes"), "numpy": types.ModuleType("numpy")}):
        spec.loader.exec_module(module)
    return module


CANDIDATE = {
    "simulation": {"start": "19941023160000", "end": "19941024040000", "dt_seconds": 900},
    "release": {"start": "19941023160000", "end": "19941024034000", "lon": -2.0, "lat": 48.058,
                "z_min": 5.0, "z_max": 15.0, "mass_kg": 340.0, "particle_count": 10000},
    "output": {"interval_seconds": 10800, "sampling_seconds": 900, "nx": 64, "ny": 40,
               "heights_m": [100.0, 500.0, 1000.0, 2000.0, 5000.0]},
    "xlon0_deg": -8.0, "ylat0_deg": 43.0, "dx_deg": 0.25, "dy_deg": 0.25,
}


def write_paired_inputs(folder):
    """Write observations and a candidate that holds the native field as kg per output cell."""
    output = proof.PROOF / "declared/output"
    grid = io_fortran.parse_header_txt(output / "header_txt")
    start, steps = 782928000, []
    for index, stamp in enumerate(io_fortran.read_dates(output / "dates")):
        field = io_fortran.read_grid_conc_txt_format(
            output / f"grid_conc_{stamp}_001", grid["nx"], grid["ny"], grid["nz"])
        mass = []
        for column in range(grid["nx"]):
            for row in range(grid["ny"]):
                bottom = 0.0
                for level, top in enumerate(grid["outheights"]):
                    volume = io_gpu.cell_volume_m3(grid["outlat0"] + (row + 0.5) * grid["dy"],
                                                   grid["dx"], grid["dy"], top - bottom)
                    mass.append(field[column][row][level] / proof.NG_PER_KG * volume)
                    bottom = top
        begin = start + index * grid["interval_s"]
        steps.append({"window_start_epoch_seconds": begin, "epoch_seconds": begin + grid["interval_s"],
                      "samples": 13, "concentration_mass_kg": mass})
    candidate = {"grid": {"nx": grid["nx"], "ny": grid["ny"], "nz": grid["nz"], "dx": grid["dx"], "dy": grid["dy"],
                          "xlon0": grid["outlon0"], "ylat0": grid["outlat0"], "heights_m": grid["outheights"]},
                 "averaging_seconds": 10800, "sampling_seconds": 900, "timesteps": steps}
    observations = {"release": {"mass_kg": 340.0}, "measurements": [{
        "station": 1, "start_time": "1994-10-23 16:00", "end_time": "1994-10-23 19:00",
        "lon": -1.9, "lat": 48.1, "concentration_pg_m3": 100.0}]}
    paths = folder / "observations.json", folder / "candidate.json"
    for path, document in zip(paths, (observations, candidate)):
        path.write_text(json.dumps(document), encoding="utf-8")
    return paths


class StationUnitTest(unittest.TestCase):
    def evaluate(self, folder, run):
        observations, candidate = write_paired_inputs(folder)
        report = folder / "report.json"
        result = subprocess.run(
            [sys.executable, ROOT / "scripts/evaluate/evaluate_case.py", "--case", "etex-mini",
             "--measurements", observations, "--gpu-output", candidate,
             "--fortran-output", proof.PROOF / run / "output",
             "--output", report, "--summary", folder / "summary.txt"],
            capture_output=True, text=True)
        return result, json.loads(report.read_bytes()) if report.is_file() else None

    def test_equal_mass_gives_equal_station_values(self):
        with tempfile.TemporaryDirectory() as temporary:
            _, report = self.evaluate(Path(temporary), "declared")
        self.assertIn("fortran_releases", report["input_sha256"])
        pair = report["etex"]["gpu_vs_fortran_at_stations"]
        self.assertLess(abs(pair["bias_pg_m3"]), 1e-4 * abs(report["etex"]["fortran_vs_observations"]["bias_pg_m3"]))

    def test_historical_native_output_is_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            result, report = self.evaluate(Path(temporary), "historical")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("release of 340000 kg, expected 340 kg", result.stdout + result.stderr + json.dumps(report))
        self.assertFalse(report and report.get("etex"))


class ScenarioAuditTest(unittest.TestCase):
    def audit(self, **changes):
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "options"
            shutil.copytree(proof.CONFIG, config)
            (config / "SPECIES").mkdir()
            shutil.copy(ROOT / "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024", config / "SPECIES")
            for name, (key, value) in changes.items():
                text = (config / name).read_text(encoding="utf-8")
                (config / name).write_text(proof.with_value(text, key, value), encoding="utf-8")
            checks = load_audit().scenario_audit(CANDIDATE, config, {"scenario_abs_tolerance": 1e-5})
        return sorted(name for name, check in checks.items() if check["status"] == "FAIL")

    def test_committed_configuration_has_no_failure(self):
        self.assertEqual(self.audit(), [])

    def test_thousandfold_mass_fails_in_both_directions(self):
        for mass in ("3.4000E+05", "3.4000E-01"):
            with self.subTest(mass=mass):
                self.assertEqual(self.audit(RELEASES=("MASS", mass)), ["release_mass_kg"])

    def test_other_source_unit_mode_fails(self):
        self.assertEqual(self.audit(COMMAND=("IND_SOURCE", "2")), ["fortran_forward_mass_mode"])


class NativeProofTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = json.loads((proof.PROOF / "report.json").read_bytes())

    def test_committed_native_output_proves_kilograms(self):
        proof.check(self.report)

    def test_mini_and_real_profiles_release_the_declared_mass(self):
        for profile in ("mini", "real"):
            text = (ROOT / f"fixtures/etex/{profile}/config/RELEASES").read_text(encoding="utf-8")
            self.assertEqual(text, proof.with_value(text, "MASS", f"{proof.INVENTORY_KG:.4E}"))

    def test_changed_evidence_fails(self):
        for path, value in ((("runs", "declared", "particle_mass", "unit"), "g"),
                            (("runs", "declared", "particle_mass", "maximum"), 34.0),
                            (("runs", "historical", "observation", "released_particles"), 9999),
                            (("executable_sha256",), "0" * 64)):
            report = copy.deepcopy(self.report)
            target = report
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                proof.check(report)

    def test_missing_native_output_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            copied = Path(temporary) / "proof"
            shutil.copytree(proof.PROOF, copied)
            (copied / "declared/output/header_txt_releases").unlink()
            with self.assertRaises(ValueError):
                proof.check(self.report, copied)

    def test_output_reader_rejects_the_historical_release(self):
        self.assertEqual(io_fortran.require_release_mass(proof.PROOF / "declared/output", 340.0), 340.0)
        with self.assertRaisesRegex(ValueError, "release of 340000 kg, expected 340 kg"):
            io_fortran.require_release_mass(proof.PROOF / "historical/output", 340.0)


if __name__ == "__main__":
    unittest.main()
