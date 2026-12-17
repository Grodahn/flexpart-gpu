"""Fail-closed regressions for the FLEXPART 11.2 settling oracle successor (#322)."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import generate_settling_oracle_v2 as oracle  # noqa: E402
import oracle_release_probe as probe  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402


class SettlingOracleV2Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixtures = Path(directory.name)
        for name in oracle.NAMES.values():
            shutil.copy(oracle.FIXTURE_DIR / name, self.fixtures / name)
        patcher = patch.object(oracle, "FIXTURE_DIR", self.fixtures)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_committed_successor_audits(self):
        oracle.audit()

    def test_generator_writes_exactly_the_inventoried_artifacts(self):
        self.assertEqual({f"fixtures/settling/{name}" for name in oracle.NAMES.values()}, {
            "fixtures/settling/canonical-vectors-v2.json", "fixtures/settling/oracle-v2.json",
            "fixtures/settling/oracle-output-v2.txt", "fixtures/settling/sampling-probe-v2.txt",
            "fixtures/settling/sampling-semantics-v2.json", "fixtures/settling/oracle-v2-run-manifest.json",
            "fixtures/settling/oracle-v2-reproducibility.json"})

    def test_regenerated_values_match_the_immutable_11_1_bytes(self):
        self.assertEqual((oracle.legacy.FIXTURE_DIR / "oracle-output-v1.txt").read_bytes(),
                         (self.fixtures / oracle.NAMES["raw"]).read_bytes())

    def test_sampling_probe_records_11_2_nearest_column_and_memind(self):
        semantics = json.loads((self.fixtures / oracle.NAMES["sampling"]).read_text())
        self.assertEqual(semantics["conclusion"]["horizontal_sampling"], "nearest_column")
        self.assertEqual(semantics["conclusion"]["memory_slot"], "memind_1")

    def test_changed_raw_output_fails(self):
        path = self.fixtures / oracle.NAMES["raw"]
        path.write_text(path.read_text().replace("E-07", "E-06", 1))
        with self.assertRaises(ValueError):
            oracle.audit()

    def test_legacy_revision_relabel_fails(self):
        path = self.fixtures / oracle.NAMES["canonical"]
        document = json.loads(path.read_text())
        document["pinned_flexpart_revision"] = resolve_reference("historical", version="11.1", root=oracle.PROJECT_ROOT).pinned_commit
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

    def test_generation_never_overwrites_a_successor(self):
        with self.assertRaises(probe.ProbeError):
            oracle.generate()


if __name__ == "__main__":
    unittest.main()
