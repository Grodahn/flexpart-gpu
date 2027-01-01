"""Scoped negative controls for the #335 original-only handoff."""
import dataclasses
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import check_corpus_stochastic_11_2 as checks
import oracle_seedable_release as seedable
from oracle_reference import release_pin
from write_oracle_run_manifest import require_seedable_case, require_successor_case
from corpus.audit_corpus_inputs import audit_reference_successor
from corpus.corpus_selection import load_index


class StochasticHandoffTests(unittest.TestCase):
    def setUp(self):
        self.selection = release_pin(root=checks.ROOT)
        self.shared = Path(os.environ["FLEXPART_DATA_ROOT"])
        self.proof = checks.ROOT / checks.PROOF

    def test_exact_successor_inputs_and_admission(self):
        index = load_index(checks.ROOT)
        for case in checks.CASES:
            if case in index["superseded_cases"]:
                with self.assertRaisesRegex(ValueError, "superseded PBL case"):
                    require_seedable_case(checks.ROOT, case, self.selection)
                with self.assertRaisesRegex(ValueError, "superseded PBL case"):
                    audit_reference_successor(checks.ROOT, case + "-FP112")
                continue
            require_seedable_case(checks.ROOT, case, self.selection)
            self.assertEqual(audit_reference_successor(checks.ROOT, case + "-FP112")["state"],
                             "ORIGINAL_INPUTS_PRESERVED")

    def test_unqualified_case_and_range_rejected(self):
        with self.assertRaises(ValueError):
            require_seedable_case(checks.ROOT, "REPEAT-009", self.selection)
        for value in ("0", "81", "", "01"):
            with self.assertRaises(ValueError):
                seedable.requested_state(value)

    def test_missing_profile_and_changed_physical_inputs_rejected(self):
        case = "WIND-UNI-002"
        successor = case + "-FP112"
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for name in (seedable.CONTRACT, "reference/flexpart-11.2-seedable.patch",
                         "reference/flexpart-11.2.json", "reference/flexpart-selection.json",
                         "fixtures/corpus/corpus.json",
                         f"fixtures/corpus/cases/{case}.json",
                         f"fixtures/corpus/cases/{successor}.json"):
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(checks.ROOT / name, dest)
            shutil.copytree(checks.ROOT / "fixtures/corpus/fortran" / case,
                            root / "fixtures/corpus/fortran" / case)
            selection = dataclasses.replace(self.selection, manifest_path=root / "reference/flexpart-11.2.json")
            path = root / "fixtures/corpus/cases" / (successor + ".json")
            original = json.loads(path.read_bytes())
            require_successor_case(root, successor, case, selection)
            for mutate in (lambda obj: obj.pop("execution_profile"),
                           lambda obj: obj["stochastic"].update(oracle_seed=None),
                           lambda obj: obj["release"].update(particle_count=1)):
                changed = json.loads(json.dumps(original))
                mutate(changed)
                path.write_text(json.dumps(changed), encoding="utf-8")
                with self.assertRaises(ValueError):
                    require_successor_case(root, successor, case, selection)

    def test_wrong_revision_stale_and_missing_outputs_rejected(self):
        case = "WIND-UNI-002"
        name = case + "-FP112"
        report = json.loads((self.proof / "report.json").read_bytes())
        source = self.shared / report["cases"][case]["runs"]["1"]["shared_directory"]
        with tempfile.TemporaryDirectory() as temp:
            shared = Path(temp)
            directory = shared / "Target/corpus/oracle-releases/run.test"
            evidence = directory / "oracle" / name
            shutil.copytree(source / "oracle" / name, evidence)
            manifest = evidence / "run_manifest.json"
            original = manifest.read_bytes()
            summary = evidence / "oracle_summary.json"
            original_summary = summary.read_bytes()
            changed = json.loads(original)
            changed["oracle"]["pinned_commit"] = "0" * 40
            manifest.write_bytes(json.dumps(changed).encode())
            with self.assertRaises(ValueError):
                checks.verify_realization(checks.ROOT, self.selection, shared, case, "1", directory)
            manifest.write_bytes(original)
            summary.write_bytes(original_summary + b" ")
            with self.assertRaises(ValueError):
                checks.verify_realization(checks.ROOT, self.selection, shared, case, "1", directory)
            summary.write_bytes(original_summary)
            grid = next((evidence / "raw").glob("grid_conc_*"))
            grid.unlink()
            with self.assertRaises(ValueError):
                checks.verify_realization(checks.ROOT, self.selection, shared, case, "1", directory)

    def test_missing_consumed_options_rejected(self):
        case = "WIND-UNI-002"
        name = case + "-FP112"
        report = json.loads((self.proof / "report.json").read_bytes())
        source = self.shared / report["cases"][case]["runs"]["1"]["shared_directory"]
        receipt = json.loads((source / "oracle" / name / "run_manifest.json").read_bytes())
        with tempfile.TemporaryDirectory() as temp:
            options = Path(temp) / "options"
            shutil.copytree(source / "fortran_run" / name / "options", options)
            shutil.copyfile(source / "fortran_run" / name / "pathnames", options.parent / "pathnames")
            # Missing weather must fail even when options and pathnames are valid.
            with self.assertRaises(ValueError):
                checks.audit_shared_inputs(receipt, options, Path(temp) / "missing-weather", name + "/")
            (options / "RELEASES").unlink()
            with self.assertRaises(ValueError):
                checks.audit_shared_inputs(receipt, options,
                                           self.shared / "Target/oracle-cache/meteo", name + "/")


if __name__ == "__main__":
    unittest.main()
