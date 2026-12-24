"""Negative controls against the retained original execution receipt."""
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from check_corpus_reference_11_2 import (corpus_families, ROOT, HANDOFF, ETEX_FAMILY, audit_blocked_family,
                                         audit_completion, audit_etex_family, audit_receipt, original_reference,
                                         release_pin)

CASE = ROOT / "fixtures/corpus/cases/ADV-ANA-001-FP112.json"
PROOF = ROOT / "fixtures/corpus/proofs/corpus-11.2-v1"


class ReferenceIntegrityTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.evidence = Path(directory.name) / CASE.stem
        shutil.copytree(PROOF / CASE.stem, self.evidence)
        self.receipt = self.evidence / "run_manifest.json"
        self.selection = release_pin(root=ROOT)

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


class BlockedRoutingTests(unittest.TestCase):
    """Blocked rows must keep a separate owner and the summary must never upgrade them."""

    def setUp(self):
        self.handoff = json.loads((ROOT / HANDOFF).read_bytes())
        self.inventory = corpus_families(ROOT)
        corpus = json.loads((ROOT / "fixtures/corpus/corpus.json").read_bytes())
        self.cases = {case["id"] for case in corpus["cases"]}

    def blocked(self):
        return [family for family in self.handoff["families"] if family["status"] == "BLOCKED"]

    def verify(self, family):
        audit_blocked_family(ROOT, family, self.handoff["issue"], self.cases, self.inventory[family["id"]])

    def test_retained_blocked_rows_are_routed(self):
        expected = {fid for fid, family in self.inventory.items() if family["basis"] == "no 11.2 original"}
        self.assertTrue(expected)
        self.assertEqual({family["id"] for family in self.blocked()}, expected)
        for family in self.blocked():
            self.verify(family)
        audit_completion(self.handoff)

    def test_self_owned_blocker_rejected(self):
        family = self.blocked()[0]
        family["owner_issues"] = [self.handoff["issue"]]
        with self.assertRaises(ValueError):
            self.verify(family)

    def test_missing_owner_rejected(self):
        family = self.blocked()[0]
        family.pop("owner_issues")
        with self.assertRaises(ValueError):
            self.verify(family)

    def test_owner_differing_from_inventory_rejected(self):
        family = self.blocked()[0]
        family["owner_issues"] = [999]
        with self.assertRaises(ValueError):
            self.verify(family)

    def test_changed_blocked_input_rejected(self):
        family = self.blocked()[0]
        name = next(iter(family["physical_input_sha256"]))
        family["physical_input_sha256"][name] = "0" * 64
        with self.assertRaises(ValueError):
            self.verify(family)

    def test_upgraded_completion_rejected(self):
        self.handoff["completion"]["status"] = "COMPLETE"
        with self.assertRaises(ValueError):
            audit_completion(self.handoff)

    def test_blocked_row_reported_generated_rejected(self):
        self.handoff["completion"]["generated"].append(self.blocked()[0]["id"])
        with self.assertRaises(ValueError):
            audit_completion(self.handoff)


class EtexHandoffTests(unittest.TestCase):
    """The ETEX row states the verified original campaign and nothing more."""

    def setUp(self):
        handoff = json.loads((ROOT / HANDOFF).read_bytes())
        self.family = next(entry for entry in handoff["families"] if entry["id"] == ETEX_FAMILY)
        self.report = json.loads((original_reference.PROOF / "report.json").read_bytes())

    def verify(self):
        audit_etex_family(ROOT, self.family, self.report)

    def test_retained_etex_row(self):
        self.verify()
        self.assertEqual(self.family["release"]["resolved"],
                         {"start": "19941023160000", "end": "19941024034500", "mass_kg": 340.0, "particles": 10000})

    def test_changed_facts_rejected(self):
        for section, key, value in (("release", "resolved", {"mass_kg": 340000}),
                                    ("seed_strategy", "version", 1),
                                    ("seed_strategy", "admission_sha256", "0" * 64),
                                    ("seed_strategy", "statistical_independence", "DEMONSTRATED"),
                                    ("output", "native_units", {"grid_conc": "kg/m3"}),
                                    ("physical_input_sha256", "fixtures/corpus/cases/ETEX-MINI-013.json", "0" * 64)):
            with self.subTest(key):
                original = self.family[section]
                self.family[section] = dict(original, **{key: value})
                with self.assertRaisesRegex(ValueError, "differs from the verified"):
                    self.verify()
                self.family[section] = original

    def test_wrong_reference_or_evidence_rejected(self):
        for key in ("environment_manifest_sha256", "report_sha256", "evidence_sha256", "shared_directory"):
            with self.subTest(key):
                original = self.family.pop(key)
                with self.assertRaisesRegex(ValueError, "differs from the verified"):
                    self.verify()
                self.family[key] = original

    def test_missing_limitations_rejected(self):
        del self.family["limitations"]
        with self.assertRaisesRegex(ValueError, "limitations"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
