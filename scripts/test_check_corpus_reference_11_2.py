"""Negative controls against the retained original execution receipt."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from check_corpus_reference_11_2 import ROOT, audit_receipt, resolve_reference

CASE = ROOT / "fixtures/corpus/cases/ADV-ANA-001-FP112.json"
PROOF = ROOT / "fixtures/corpus/proofs/corpus-11.2-v1"


class ReferenceIntegrityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.evidence = Path(directory.name) / CASE.stem
        shutil.copytree(PROOF / CASE.stem, self.evidence)
        self.receipt = self.evidence / "run_manifest.json"
        self.selection = resolve_reference("target", root=ROOT)

    def verify(self):
        return audit_receipt(self.receipt, self.selection, self.evidence,
                             PROOF / "build.json", CASE, "raw", "oracle_summary.json", CASE.stem + "/")

    def rewrite(self, mutate):
        document = json.loads(self.receipt.read_bytes())
        mutate(document)
        self.receipt.write_text(json.dumps(document), encoding="utf-8")

    def test_retained_original_receipt(self):
        self.verify()

    def test_wrong_revision_rejected(self):
        self.rewrite(lambda document: document["oracle"].update(pinned_commit="0"*40))
        with self.assertRaises(ValueError):
            self.verify()

    def test_missing_execution_metadata_rejected(self):
        self.rewrite(lambda document: document["execution_receipt"].pop("exit_code"))
        with self.assertRaises((ValueError, KeyError)):
            self.verify()

    def test_missing_native_output_rejected(self):
        next((self.evidence / "raw").glob("grid_conc_*")).unlink()
        with self.assertRaises(ValueError):
            self.verify()

    def test_stale_decoded_output_rejected(self):
        summary = self.evidence / "oracle_summary.json"
        summary.write_bytes(summary.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.verify()

    def test_unregistered_native_output_rejected(self):
        (self.evidence / "raw" / "stale").write_bytes(b"old")
        with self.assertRaises(ValueError):
            self.verify()


if __name__ == "__main__":
    unittest.main()
