#!/usr/bin/env python3
"""A scored run of the seed instrument and the input evidence of the pristine original (#151).

The pristine runs are the archived ones of the input evidence. The scored runs are built from them with the committed
identities of #360 and #848, and each control changes one entry of a run that passes.
"""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from corpus import field_evidence, seeded_original  # noqa: E402
import oracle_seedable_release as seedable  # noqa: E402

ROOT, OTHER = seeded_original.ROOT, "0" * 64
CASES = ("PBL-STABLE-004-R2", "PBL-NEUTRAL-005-R2", "PBL-UNSTABLE-006-R2")
CASE = CASES[0]
REFERENCE = field_evidence.oracle_reference.resolve_reference(root=ROOT)
_, DOCUMENTS = seeded_original.registered_sources(ROOT, field_evidence.text_sha256)
PROGRAMS = DOCUMENTS["programs"]


def pristine_run(case_id):
    path = ROOT / f"fixtures/corpus/field-evidence-673-v1/{case_id}/original-run-manifest.json"
    execution, = json.loads(path.read_bytes())["executions"]
    return execution


def scored_run(case_id, identity=1, source=None):
    """What #53 records for a run of the instrument with the same native inputs as ``source``."""
    run = copy.deepcopy(source or pristine_run(case_id))
    registration = json.loads((ROOT / seeded_original.REGISTRATION).read_bytes())
    contract = json.loads((ROOT / seedable.CONTRACT).read_bytes())
    run |= {
        "oracle_kind": seedable.KIND, "oracle_executable_sha256": PROGRAMS["instrument_executable_sha256"],
        "realization": {"requested_identity": identity, "mode": "default" if identity is None else "identity"},
        "oracle_strategy": {
            "id": contract["strategy"], "version": contract["version"], "contract_sha256": PROGRAMS["contract_sha256"],
            "patch_sha256": PROGRAMS["patch_sha256"], "build_sha256": "b" * 64,
            "pristine_executable_sha256": PROGRAMS["pristine_executable_sha256"],
            "applied_state": seedable.requested_state(identity), "requested_env_value": None if identity is None else str(identity)}}
    run["inputs_sha256"] |= {f"{case_id}/instrument/{name}": sha for name, sha in {
        "build.json": "b" * 64, "contract.json": PROGRAMS["contract_sha256"], "patch": PROGRAMS["patch_sha256"],
        "environment_admission.json": registration["sources"]["programs"]["sha256"],
        "admission.json": registration["sources"]["admission"]["sha256"],
        "case_qualification.json": registration["sources"]["qualification"]["sha256"]}.items()}
    return run


def relate(case_id, scored, evidence):
    return seeded_original.relate(case_id, scored, evidence, REFERENCE, field_evidence.text_sha256)


class SeededOriginalTest(unittest.TestCase):
    def refuse(self, reason, change=lambda run: None, change_evidence=lambda run: None, case_id=CASE):
        scored, evidence = scored_run(CASE), pristine_run(CASE)
        change(scored)
        change_evidence(evidence)
        with self.subTest(reason=reason), self.assertRaisesRegex((ValueError, KeyError), reason):
            relate(case_id, scored, evidence)

    def test_every_qualified_identity_of_every_case_is_related(self):
        for case_id in CASES:
            for identity in (None, *range(1, 11)):
                self.assertIn("seed instrument of this pristine program",
                              relate(case_id, scored_run(case_id, identity), pristine_run(case_id)))

    def test_another_program_is_refused(self):
        self.refuse("another instrument ", lambda run: run.update(oracle_executable_sha256=OTHER))
        self.refuse("another instrument ", lambda run: run.update(oracle_executable_sha256=PROGRAMS["pristine_executable_sha256"]))
        self.refuse("another pristine parent", lambda run: run["oracle_strategy"].update(pristine_executable_sha256=OTHER))
        self.refuse("no seed instrument", lambda run: run.update(oracle_kind="pristine-oracle"))
        for name, value in (("id", "another"), ("version", 2)):
            self.refuse("another strategy", lambda run, name=name, value=value: run["oracle_strategy"].update({name: value}))

    def test_evidence_of_another_program_is_refused(self):
        for program in (OTHER, PROGRAMS["instrument_executable_sha256"]):
            self.refuse("another pristine program of the evidence",
                        change_evidence=lambda run, program=program: run.update(oracle_executable_sha256=program))

    def test_another_instrument_document_environment_or_profile_is_refused(self):
        environment = f"{CASE}/repository/reference/environments/resolute-eccodes-2.34.1.json"
        instrument = f"{CASE}/instrument/"
        for name, key in (("contract", instrument + "contract.json"), ("patch", instrument + "patch"), ("environment", environment),
                          ("programs document", instrument + "environment_admission.json"),
                          ("admission", instrument + "admission.json"),
                          ("qualification", instrument + "case_qualification.json")):
            self.refuse(f"another {name} than registered: .*{OTHER}", lambda run, key=key: run["inputs_sha256"].update({key: OTHER}))
            self.refuse(f"another {name} than registered: .*None", lambda run, key=key: run["inputs_sha256"].pop(key))
        for name in ("contract", "patch"):
            self.refuse(f"another {name} ", lambda run, name=name: run["oracle_strategy"].update({f"{name}_sha256": OTHER}))
        self.refuse("another revision", lambda run: run.update(oracle_revision="0" * 40))
        self.refuse("another container image", lambda run: run.update(cpu_runtime="sha256:other"))
        self.refuse("another execution profile", lambda run: run.update(oracle_profile={"id": "another", "version": 1}))

    def test_another_case_or_case_version_is_refused(self):
        self.refuse("another case ", lambda run: run.update(case_manifest_sha256=OTHER))
        self.refuse("no revised case with an admission", case_id="WIND-UNI-002-FP112")
        # The same run under the name of another admitted case has none of its inputs.
        self.refuse("than registered", case_id=CASES[1])

    def test_other_native_inputs_are_refused_on_both_sides(self):
        for key in ("options/COMMAND", "options/RELEASES", "pathnames"):
            def change(run, key=key):
                self.assertIn(f"{CASE}/{key}", run["inputs_sha256"])
                run["inputs_sha256"][f"{CASE}/{key}"] = OTHER
            self.refuse("unqualified consumed Fortran options or weather", change)
            self.refuse("unqualified consumed Fortran options or weather", change_evidence=change)

    def test_only_a_qualified_identity_with_its_own_state_is_related(self):
        for identity in (11, 80, "3-repeat-2"):
            self.refuse("did not run the identity|unsupported stochastic identity",
                        lambda run, identity=identity: run["realization"].update(requested_identity=identity))
        self.refuse("another initial state", lambda run: run["realization"].update(requested_identity=2))
        self.refuse("another initial state", lambda run: run["oracle_strategy"].update(applied_state=seedable.requested_state(None)))

    def test_changed_registered_document_is_refused(self):
        registration = json.loads((ROOT / seeded_original.REGISTRATION).read_bytes())
        for name, source in registration["sources"].items():
            def digest(path, changed=ROOT / source["path"]):
                return OTHER if path == changed else field_evidence.text_sha256(path)
            with self.subTest(name), self.assertRaisesRegex(seeded_original.RelationError, "is not the registered one"):
                seeded_original.relate(CASE, scored_run(CASE), pristine_run(CASE), REFERENCE, digest)

    def test_case_without_its_qualification_is_refused(self):
        with mock.patch.object(seeded_original.revised_oracle_admission, "read_admission",
                               side_effect=ValueError("missing seed qualification")), \
                self.assertRaisesRegex(ValueError, "missing seed qualification"):
            relate(CASE, scored_run(CASE), pristine_run(CASE))

    def test_qualification_shows_the_equality_that_the_rule_rests_on(self):
        cases = DOCUMENTS["qualification"]["cases"]
        self.assertEqual(set(cases), set(CASES))
        for case_id, entry in cases.items():
            pristine, default = entry["runs"]["pristine"], entry["runs"]["default"]
            self.assertEqual(len(pristine["grid_sha256"]), 2, case_id)
            variables, = pristine["particle_values"].values()
            self.assertEqual(len(variables), 12, case_id)
            for name in ("grid_sha256", "particle_values"):
                self.assertEqual(pristine[name], default[name], (case_id, name))


if __name__ == "__main__":
    unittest.main()
