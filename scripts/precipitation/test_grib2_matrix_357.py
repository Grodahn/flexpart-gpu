#!/usr/bin/env python3
"""Checks and negative controls of the GRIB2 compatibility matrix (#357).

Exercised artifacts: fixtures/accumulation/grib2-compatibility-357-v1/,
fixtures/accumulation/grib2-compatibility-matrix-evidence-v1.json and
fixtures/accumulation/grib2-compatibility-matrix-v1.json.
"""

from __future__ import annotations

import copy
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "precipitation"))

import grib2_matrix_357 as matrix  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402

MODERN_CLASS = "fe712-grib2-eccodes-2.34.1"
LEGACY_CLASS = "fe712-grib2-eccodes-2.24.2"


def admissions(decision: dict) -> dict:
    return {(c["producer_class"], c["reader"]): c["admission_11_2"] for c in decision["combinations"]}


class Grib2MatrixReferences(unittest.TestCase):
    def test_grib2_matrix_passes_the_complete_check(self):
        matrix.check()

    def test_grib2_matrix_admits_exactly_the_verified_identities(self):
        self.assertEqual(admissions(matrix.load(ROOT / matrix.DECISION)), {
            ("fe712-grib1", matrix.JAMMY): "ACCEPT", ("fe712-grib1", matrix.MODERN): "ACCEPT",
            (LEGACY_CLASS, matrix.JAMMY): "REJECT", (LEGACY_CLASS, matrix.MODERN): "REJECT",
            (MODERN_CLASS, matrix.JAMMY): "REJECT", (MODERN_CLASS, matrix.MODERN): "ACCEPT"})

    def test_grib2_matrix_audits_nontrivial_snow_depth_and_cloud_cover(self):
        for cell in matrix.load(ROOT / matrix.EVIDENCE)["cells"]:
            for field in ("SD", "TCC"):
                self.assertGreater(cell["summary"][field]["distinct_prepared_values"], 5)

    def test_grib2_matrix_keeps_the_334_and_346_decisions(self):
        decision = matrix.load(ROOT / matrix.DECISION)
        for path, digest in decision["preserved_decisions"].items():
            self.assertEqual(probe.sha256(ROOT / path), digest)
        self.assertEqual(decision["permitted_conversions"], [])


class Grib2MatrixNegativeControls(unittest.TestCase):
    """Each control damages a copy of the raw files or a document."""

    def setUp(self):
        self.temporary = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.temporary, ignore_errors=True)
        self.root = self.temporary / "family"
        shutil.copytree(ROOT / matrix.FAMILY, self.root)

    def reject(self) -> None:
        with self.assertRaises((ValueError, OSError)):
            matrix.check_documents(self.root, ROOT / matrix.EVIDENCE, ROOT / matrix.DECISION)

    def run_file(self, reader: str, variant: str, suffix: str, folder: str = "runs") -> Path:
        return self.root / "readers" / reader / folder / "issue-211" / variant / f"EN23110112-{suffix}"

    def scale_cp(self, reader: str, variant: str, factor: float) -> None:
        """Rescale CP in both harness outputs, as a hidden conversion would."""
        for name in matrix.SETS:
            for file in matrix.FILES:
                directory = self.root / "readers" / reader / "runs" / name / variant
                for driver, tag, column in (("cp", "NODE", 5), ("field", "VALUE", 5)):
                    path = directory / f"{file}-{driver}-output.txt"
                    lines = []
                    for line in path.read_text().splitlines():
                        parts = line.split()
                        if parts[0] == tag and (driver == "cp" or parts[1] == "CP"):
                            parts[column] = repr(float(parts[column]) * factor)
                        lines.append(" ".join(parts))
                    path.write_text("\n".join(lines) + "\n")

    def test_grib2_matrix_factor_1000_error_is_rejected(self):
        self.scale_cp(matrix.MODERN, "grib2-eccodes-2.34.1", 1000.0)
        cell = next(c for c in matrix.derive(self.root)["cells"]
                    if c["producer_class"] == MODERN_CLASS and c["reader"] == matrix.MODERN)
        self.assertEqual(cell["verdict"], "INCORRECT_AS_PREPARED")
        self.assertEqual(cell["summary"]["CP"]["powers_of_1000"], [1])
        self.assertEqual(matrix.combination(cell)["admission_11_2"], "REJECT")
        self.reject()

    def test_grib2_matrix_rescaled_legacy_evidence_is_rejected(self):
        self.scale_cp(matrix.JAMMY, "grib2-eccodes-2.24.2", 0.001)
        self.reject()

    def test_grib2_matrix_mixed_producer_file_is_rejected(self):
        folder = self.root / "shared/prepared/issue-211"
        shutil.copyfile(folder / "grib2-eccodes-2.34.1/EN23110112.grib",
                        folder / "grib2-eccodes-2.24.2/EN23110112.grib")
        with self.assertRaisesRegex(ValueError, "not the output of its producer"):
            matrix.derive(self.root)

    def test_grib2_matrix_relabelled_producer_is_rejected(self):
        producer = self.root / "shared/producer"
        shutil.copyfile(producer / "grib2-eccodes-2.24.2/issue-211.json",
                        producer / "grib2-eccodes-2.34.1/issue-211.json")
        with self.assertRaisesRegex(ValueError, "another ecCodes release"):
            matrix.derive(self.root)

    def test_grib2_matrix_mixed_reader_identity_is_rejected(self):
        for source, target in ((matrix.JAMMY, matrix.MODERN), (matrix.MODERN, matrix.JAMMY)):
            with self.assertRaises(ValueError):
                probe.verify_family(ROOT / matrix.FAMILY / "readers" / source,
                                    environment=matrix.READERS[target])
        shared = self.root / "shared"
        shutil.copyfile(shared / f"decoded-{matrix.JAMMY}.json", shared / f"decoded-{matrix.MODERN}.json")
        with self.assertRaisesRegex(ValueError, "another ecCodes release"):
            matrix.derive(self.root)

    def test_grib2_matrix_missing_or_stale_output_is_rejected(self):
        path = self.run_file(matrix.MODERN, "grib2-eccodes-2.34.1", "field-output.txt")
        text = path.read_text()
        path.unlink()
        with self.assertRaisesRegex(ValueError, "contradicts its output"):
            matrix.derive(self.root)
        path.write_text("\n".join(line for line in text.splitlines() if not line.startswith("VALUE SD")))
        with self.assertRaisesRegex(ValueError, "audited field is missing"):
            matrix.derive(self.root)

    def test_grib2_matrix_output_of_a_stopped_reader_is_rejected(self):
        source = self.run_file(matrix.MODERN, "grib2-eccodes-2.34.1", "field-output.txt")
        shutil.copyfile(source, self.run_file(matrix.JAMMY, "grib2-eccodes-2.34.1", "field-output.txt"))
        with self.assertRaisesRegex(ValueError, "contradicts its output"):
            matrix.derive(self.root)

    def test_grib2_matrix_crashed_reader_is_not_a_compatibility_result(self):
        self.run_file(matrix.JAMMY, "grib2-eccodes-2.34.1", "field-reader.log").write_text("Segmentation fault\n")
        with self.assertRaisesRegex(ValueError, "without its precipitation stop"):
            matrix.derive(self.root)

    def test_grib2_matrix_lost_snow_depth_is_not_admitted(self):
        for name in matrix.SETS:
            for file in matrix.FILES:
                path = (self.root / "readers" / matrix.MODERN / "runs" / name / "grib2-eccodes-2.34.1"
                        / f"{file}-field-output.txt")
                lines = [" ".join([*line.split()[:5], repr(matrix.NOT_STORED)]) if line.startswith("VALUE SD ")
                         else line for line in path.read_text().splitlines()]
                path.write_text("\n".join(lines) + "\n")
        cell = next(c for c in matrix.derive(self.root)["cells"]
                    if c["producer_class"] == MODERN_CLASS and c["reader"] == matrix.MODERN)
        self.assertEqual(matrix.combination(cell)["admission_11_2"], "REJECT")

    def test_grib2_matrix_admitted_rejected_class_is_rejected(self):
        decision = matrix.load(ROOT / matrix.DECISION)
        mutations = []
        for index, record in enumerate(decision["combinations"]):
            if record["admission_11_2"] == "REJECT":
                mutated = copy.deepcopy(decision)
                mutated["combinations"][index]["admission_11_2"] = "ACCEPT"
                mutations.append(mutated)
        mutated = copy.deepcopy(decision)
        mutated["permitted_conversions"] = ["CP / 1000"]
        mutations.append(mutated)
        self.assertEqual(len(mutations), 4)
        for mutated in mutations:
            path = self.temporary / "decision.json"
            probe.write_json(path, mutated)
            with self.assertRaisesRegex(ValueError, "decision differs"):
                matrix.check_documents(self.root, ROOT / matrix.EVIDENCE, path)

    def test_grib2_matrix_falsified_upstream_result_is_rejected(self):
        path = self.root / "shared/upstream-regression/jammy/jammy-native/exit.txt"
        path.write_text("0\n")
        with self.assertRaisesRegex(ValueError, "contradicts its report"):
            matrix.derive(self.root)


if __name__ == "__main__":
    unittest.main()
