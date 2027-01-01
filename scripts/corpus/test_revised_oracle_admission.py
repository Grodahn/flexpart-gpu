"""Check R2 admission without changing the historical or qualification inputs."""

import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from corpus import corpus_selection, oracle_ensemble, pbl_history, revised_oracle_admission
from corpus.ensemble_contract import derive_ensemble_id
from oracle_reference import resolve_reference
from oracle_release_build import sha256
import oracle_seedable_release as seedable

ROOT = oracle_ensemble.ROOT
CASES = ("PBL-STABLE-004-R2", "PBL-NEUTRAL-005-R2", "PBL-UNSTABLE-006-R2")
STABLE = CASES[0]


def change(path, edit):
    document = json.loads(path.read_bytes())
    edit(document)
    path.write_text(json.dumps(document), encoding="utf-8")


class RevisedAdmissionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        selection = resolve_reference(root=ROOT)
        for directory in ("reference", "docker"):
            shutil.copytree(ROOT / directory, self.root / directory)
        for relative in (corpus_selection.INDEX, corpus_selection.CASE_REVISIONS,
                         revised_oracle_admission.ENVIRONMENT_ADMISSION):
            destination = self.root / relative
            destination.parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / relative, destination)
        for case in (*CASES, "WIND-UNI-002"):
            path = Path(f"fixtures/corpus/cases/{case}.json")
            (self.root / path).parent.mkdir(exist_ok=True, parents=True)
            shutil.copyfile(ROOT / path, self.root / path)
            fixture = Path(f"fixtures/corpus/fortran/{case}")
            shutil.copytree(ROOT / fixture, self.root / fixture)
        self.admission = self.root / revised_oracle_admission.ADMISSION
        shutil.copytree((ROOT / revised_oracle_admission.ADMISSION).parent, self.admission.parent)
        self.qualification = self.admission.with_name("qualification.json")
        self.registry = self.root / corpus_selection.CASE_REVISIONS
        self.selection = resolve_reference(root=self.root)
        self.assertEqual(self.selection.manifest_sha256, selection.manifest_sha256)

    def revise_qualification(self, edit):
        change(self.qualification, edit)
        change(self.admission, lambda doc: doc.update(qualification_sha256=sha256(self.qualification)))

    def test_pbl_r2_admits_each_prescribed_revision(self):
        approved, _ = seedable.contract(self.root, self.selection)
        for case in CASES:
            request = oracle_ensemble.resolve_request(self.root, case, "prescribed")
            self.assertEqual(request["oracle_kind"], oracle_ensemble.SEEDABLE)
            self.assertEqual([row["requested_identity"] for row in request["members"]],
                             approved["prescribed_identities"])
            default = oracle_ensemble.resolve_request(self.root, case)
            self.assertEqual(default["oracle_kind"], oracle_ensemble.PRISTINE)
            self.assertEqual([row["requested_identity"] for row in default["members"]], [None])

    def test_pbl_r2_retired_r1_is_rejected(self):
        for case in CASES:
            for retired in (case.removesuffix("-R2"), case.replace("-R2", "-FP112")):
                with self.subTest(case=retired), self.assertRaisesRegex(ValueError, "superseded PBL case"):
                    oracle_ensemble.resolve_request(self.root, retired, "prescribed")

    def test_pbl_r2_rejects_missing_and_ambiguous_revision(self):
        original = self.registry.read_bytes()
        for edit in (lambda doc: doc["case_revisions"].pop(0),
                     lambda doc: doc["case_revisions"].append(doc["case_revisions"][0])):
            change(self.registry, edit)
            with self.assertRaisesRegex(ValueError, "missing or ambiguous scientific case revision"):
                oracle_ensemble.resolve_request(self.root, STABLE, "prescribed")
            self.registry.write_bytes(original)

    def test_pbl_r2_rejects_a_mixed_reference_successor(self):
        change(self.root / corpus_selection.INDEX,
               lambda doc: doc["reference_successors"].append({"id": STABLE}))
        with self.assertRaisesRegex(ValueError, "missing or ambiguous scientific case revision"):
            oracle_ensemble.resolve_request(self.root, STABLE, "prescribed")

    def test_pbl_r2_case_and_fixture_hashes_fail_closed(self):
        for path in (f"fixtures/corpus/cases/{STABLE}.json", f"fixtures/corpus/fortran/{STABLE}/RELEASES"):
            with self.subTest(path=path):
                path = self.root / path
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                with self.assertRaisesRegex(ValueError, "qualified case or Fortran fixture bytes changed"):
                    oracle_ensemble.resolve_request(self.root, STABLE, "prescribed")
                path.write_bytes(original)

    def test_pbl_r2_requires_qualification(self):
        change(self.admission, lambda doc: doc["cases"].pop(STABLE))
        with self.assertRaisesRegex(ValueError, "missing seed qualification"):
            oracle_ensemble.resolve_request(self.root, STABLE, "prescribed")

    def test_pbl_r2_rejects_foreign_environment_and_instrument(self):
        for key in ("docker_image_id", "environment_manifest_sha256", "instrument_executable_sha256"):
            with self.subTest(key=key):
                original = self.qualification.read_bytes()
                self.revise_qualification(lambda doc: doc.update({key: "0" * 64}))
                with self.assertRaisesRegex(ValueError, "foreign seed qualification instrument or environment"):
                    oracle_ensemble.resolve_request(self.root, STABLE, "prescribed")
                self.qualification.write_bytes(original)

    def test_pbl_r2_incomplete_or_duplicate_qualification_fails(self):
        original = self.qualification.read_bytes()
        self.revise_qualification(lambda doc: doc["cases"][STABLE]["runs"].pop("10"))
        with self.assertRaisesRegex(ValueError, "incomplete or unexpected"):
            oracle_ensemble.resolve_request(self.root, STABLE, "prescribed")
        self.qualification.write_bytes(original)

        def duplicate(doc):
            runs = doc["cases"][STABLE]["runs"]
            runs["10"]["grid_sha256"] = runs["9"]["grid_sha256"]
            runs["10"]["particle_values"] = runs["9"]["particle_values"]

        self.revise_qualification(duplicate)
        with self.assertRaisesRegex(ValueError, "duplicate seed qualification realizations"):
            oracle_ensemble.resolve_request(self.root, STABLE, "prescribed")

    def test_pbl_r2_native_input_binding_is_exact(self):
        revision = corpus_selection.oracle_case_revision(
            self.root, corpus_selection.load_index(self.root), STABLE, self.selection.version)
        _, expected, _, _ = revised_oracle_admission.read_admission(self.root, revision, self.selection)
        inputs = {f"{STABLE}/{key}": sha for key, sha in expected.items()}
        revised_oracle_admission.verify_native_inputs(STABLE, expected, inputs)
        metadata_key = f"{STABLE}/meteo/meteo.json"
        inputs[metadata_key] = "1" * 64
        revised_oracle_admission.verify_native_inputs(STABLE, expected, inputs)
        metadata = inputs.pop(metadata_key)
        with self.assertRaisesRegex(ValueError, "unqualified consumed Fortran options or weather"):
            revised_oracle_admission.verify_native_inputs(STABLE, expected, inputs)
        inputs[metadata_key] = metadata
        inputs[f"{STABLE}/meteo/EN2024010100"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "unqualified consumed Fortran options or weather"):
            revised_oracle_admission.verify_native_inputs(STABLE, expected, inputs)

    def test_pbl_r2_historical_git_identities_still_verify(self):
        self.assertGreater(pbl_history.verify(ROOT), 0)

    def test_pbl_r2_canonical_indexes_require_all_unique_members(self):
        indexes = json.loads(self.admission.with_name("ensembles.json").read_bytes())["cases"]
        schema = self.root / "schemas/oracle-ensemble-index-v1.schema.json"
        schema.parent.mkdir()
        shutil.copyfile(ROOT / "schemas/oracle-ensemble-index-v1.schema.json", schema)
        for case in CASES:
            index = indexes[case]["index"]
            oracle_ensemble.check_index(self.root, index)
            for duplicate in (False, True):
                invalid = copy.deepcopy(index)
                removed = invalid["members"].pop()
                if duplicate:
                    invalid["members"].append(dict(removed, member_id=invalid["members"][0]["member_id"]))
                invalid["ensemble_id"] = derive_ensemble_id(invalid)
                with (self.subTest(case=case, duplicate=duplicate),
                      self.assertRaisesRegex(ValueError, "missing, extra, duplicate or reordered")):
                    oracle_ensemble.check_index(self.root, invalid)


if __name__ == "__main__":
    unittest.main()
