"""Fail-closed regressions for the FLEXPART 11.2 settling oracle (#35, #322)."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import settling_oracle as oracle  # noqa: E402


class SettlingOracleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixtures = Path(directory.name)
        for name in oracle.NAMES.values():
            shutil.copy(oracle.FIXTURE_DIR / name, self.fixtures / name)
        patcher = patch.object(oracle, "FIXTURE_DIR", self.fixtures)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_committed_vectors_audit(self):
        oracle.audit()
        self.assertEqual(len(json.loads((self.fixtures / oracle.NAMES["oracle"]).read_bytes())["values"]), 32)

    def test_changed_units_or_domain_fail(self):
        path = self.fixtures / oracle.NAMES["canonical"]
        original = path.read_text()
        for section, value in (("units", "metre"), ("valid_domain", [0.1, 1000.0])):
            document = json.loads(original)
            document[section]["diameter_um"] = value
            path.write_text(json.dumps(document, indent=2, sort_keys=True))
            with self.subTest(section), self.assertRaises(ValueError):
                oracle.audit()

    def test_decoder_rejects_missing_duplicate_malformed_and_nonfinite_rows(self):
        vectors = [{"id": "A"}, {"id": "B"}]
        for raw in (
            b"A -1\n", b"A -1\nA -2\nB -3\n", b"A -1 extra\nB -2\n",
            b"A NaN\nB -2\n", b"A -1\nB 0\n", b"A -1\nB -2\nC -3\n",
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                oracle.decode_outputs(raw, vectors)

    def test_sampling_probe_records_11_2_nearest_column_and_memind(self):
        semantics = json.loads((self.fixtures / oracle.NAMES["sampling"]).read_text())
        self.assertEqual(semantics["conclusion"]["horizontal_sampling"], "nearest_column")
        self.assertEqual(semantics["conclusion"]["memory_slot"], "memind_1")

    def test_changed_raw_output_fails(self):
        path = self.fixtures / oracle.NAMES["raw"]
        path.write_text(path.read_text().replace("E-07", "E-06", 1))
        with self.assertRaises(ValueError):
            oracle.audit()

    def test_foreign_revision_fails(self):
        path = self.fixtures / oracle.NAMES["canonical"]
        document = json.loads(path.read_text())
        document["pinned_flexpart_revision"] = "0" * 40
        path.write_text(json.dumps(document, indent=2, sort_keys=True))
        with self.assertRaises(ValueError):
            oracle.audit()

    def test_receipt_must_cover_the_committed_semantics(self):
        path = self.fixtures / oracle.NAMES["sampling"]
        document = json.loads(path.read_text())
        document["conclusion"]["memory_slot"] = "other"
        path.write_text(json.dumps(document, indent=2, sort_keys=True))
        with self.assertRaises(ValueError):
            oracle.audit()

    def test_sampling_decoder_rejects_incomplete_or_ambiguous_probes(self):
        raw = (self.fixtures / oracle.NAMES["sampling_raw"]).read_text().splitlines()
        references = [line for line in raw if line.startswith("REF")]
        observations = [line for line in raw if line.startswith("OBS")]
        duplicate_value = references[1].rsplit(" ", 1)[0] + " " + references[0].rsplit(" ", 1)[1]
        unmatched = observations[0].rsplit(" ", 1)[0] + " -1.0000000000000000E+00"
        for lines in (["WRONG", *raw[1:]], raw[:-1], [raw[0], *references[1:], *observations],
                      [raw[0], references[0], duplicate_value, *references[2:], *observations],
                      [raw[0], *references, unmatched, *observations[1:]]):
            with self.subTest(lines=lines[:2]), self.assertRaises(ValueError):
                oracle.decode_sampling(("\n".join(lines) + "\n").encode())


if __name__ == "__main__":
    unittest.main()
