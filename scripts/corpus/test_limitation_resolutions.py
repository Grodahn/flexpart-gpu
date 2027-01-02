#!/usr/bin/env python3
"""Limitations of a revised PBL case against evidence of the canonical route (#520). Offline, with constructed values.

The case is the committed file, byte by byte. The release ensemble is drawn with Python and stands for no program.
"""

import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import canonical_route  # noqa: E402
import field_evidence as checker  # noqa: E402
import input_equivalence as gate  # noqa: E402
import limitation_resolutions as resolutions  # noqa: E402
import release_distribution as distribution  # noqa: E402
import test_field_evidence as base  # noqa: E402
from test_release_distribution import REGISTRATION  # noqa: E402
from test_scored_release import SEED, case_of, cell_of, scored, text_of, write_release  # noqa: E402

FIELD, RULE = checker.REPRESENTATION, resolutions.RULE
# The only case that names all three limitations.
CASE = "PBL-UNSTABLE-006-R2"
COMMITTED = checker.ROOT / f"fixtures/corpus/cases/{CASE}.json"
CODES = ("CONVECTIVE_VELOCITY_SCALE", "DENSITY_GRADIENT_DRIFT", "INITIAL_TURBULENT_STATE")


class RegistrationTest(unittest.TestCase):
    def test_registration_names_the_committed_cases_proofs_and_tests(self):
        document = base.load(resolutions.FIXED_PATHS[RULE])
        self.assertEqual(set(document["cases"]), set(canonical_route.registration()["cases"]))
        for case_id, entry in document["cases"].items():
            path = checker.ROOT / f"fixtures/corpus/cases/{case_id}.json"
            self.assertEqual(entry["case_sha256"], checker.text_sha256(path))
            self.assertEqual(entry["limitations"], [
                item["code"] for item in base.load(path)["representation_differences"]["known_input_equivalence_limitations"]])
            self.assertLessEqual(set(entry["limitations"]), set(document["resolutions"]))
        self.assertEqual(set(resolutions.CONDITIONS) | {"INITIAL_TURBULENT_STATE"}, set(document["resolutions"]))
        self.assertLessEqual(set(distribution.ARTIFACTS), set(document["resolutions"]["INITIAL_TURBULENT_STATE"]["artifacts"]))
        for resolution in document["resolutions"].values():
            # Every resolution is bound to one canonical run.
            self.assertIn(checker.RECEIPT, resolution["artifacts"])
            for proof in resolution["proof"]:
                self.assertEqual(proof["sha256"], checker.text_sha256(checker.ROOT / proof["path"]))
            for name in resolution["tests"]:
                self.assertTrue((checker.ROOT / name).is_file(), name)

    def test_no_committed_record_uses_it(self):
        for path in base.RECORDS.glob("*/record.json"):
            self.assertNotIn(RULE, base.load(path)["artifacts"])


class ResolutionTest(base.ScoredRunTest):
    @classmethod
    def setUpClass(cls):
        cls.ensemble = text_of(SEED)

    def prepare_case(self):
        self.world.case = base.load(COMMITTED)
        self.world.case_path.write_bytes(COMMITTED.read_bytes())
        self.world.write()

    def write_evidence(self, *arguments, without=(), **changes):
        """The evidence of the run, the #744 record for its release state, and the registration."""
        super().write_evidence(*arguments, **changes)
        root, record = self.world.root, base.load(self.world.record_path)
        ensemble = root / f"{distribution.CANDIDATE}.txt"
        ensemble.write_text(self.ensemble, encoding="ascii", newline="\n")
        original, candidate = (base.load(path) for path in (root / "original_resolved.json", self.run_folder / "resolved_inputs/step_000.json"))
        oracle, execution = self.world.run["oracle"], candidate["execution"]
        base.store(root / f"{distribution.RECORD}.json", distribution.describe(
            CASE, checker.text_sha256(self.world.case_path),
            {"program": "FLEXPART", "revision": oracle["pinned_commit"], "environment": "resolute-eccodes-2.34.1",
             "executable_sha256": oracle["executable_sha256"], "release_state": original["release_state"],
             "stream": distribution.ORIGINAL_STREAM},
            {"program": "constructed", "revision": execution["revision"], "executable_sha256": execution["executable_sha256"],
             "runtime_adapter": execution["runtime_adapter"], "release_state": candidate["release_state"],
             "stream": distribution.candidate_stream(REGISTRATION)},
            {distribution.ORIGINAL: distribution.FIXED_PATHS[distribution.ORIGINAL], distribution.CANDIDATE: ensemble}))
        # The run has the registered key, and the original no identity, so the scored ensembles are the registered ones.
        release = write_release(root / "release", self.receipt, self.run_folder / "run.json", candidate["release_state"], (self.ensemble,) * 2)
        paths = {**distribution.FIXED_PATHS, **resolutions.FIXED_PATHS, **scored.FIXED_PATHS, distribution.CANDIDATE: ensemble,
                 scored.SCORED: release / "scored.txt", scored.DRAWS: release / "draws.txt", scored.RECEIPT: release / "receipt.json",
                 distribution.RECORD: root / f"{distribution.RECORD}.json"}
        for name, path in paths.items():
            base_folder = root if path.is_relative_to(root) else checker.ROOT
            record["artifacts"][name] = {"path": path.relative_to(base_folder).as_posix(), "sha256": checker.text_sha256(path)}
        for name in without:
            record["artifacts"].pop(name, None)
        base.store(self.world.record_path, record)

    def setUp(self):
        # Both programs draw, so their start velocities differ.
        original = base.resolved

        def drawn(side, *arguments):
            document = original(side, *arguments)
            state = document["release_state"]
            state["turbulent_velocity_sha256"] = (
                "e" * 64 if side == "original" else scored.state_sha256(case_of(cell_of(SEED), state["count"])))
            return document
        for patch in (mock.patch.object(base, "resolved", drawn), mock.patch.object(base, "CASE", CASE)):
            patch.start()
            self.addCleanup(patch.stop)
        super().setUp()

    def open(self, reason, status="not_demonstrated"):
        """Only this field is open, for this reason, and the pair cannot be scored."""
        report = self.evaluate()
        self.assertEqual(base.statuses(report)[FIELD], status, self.details(report)[FIELD])
        self.assertIn(reason, self.details(report)[FIELD])
        self.assertNotEqual(report["verdict"], gate.VERDICT_EQUIVALENT)
        with self.assertRaises(gate.InputEquivalenceError):
            self.require(report)

    def test_complete_evidence_resolves_the_committed_case(self):
        self.assertEqual(self.world.case_path.read_bytes(), COMMITTED.read_bytes())
        report = self.evaluate()
        self.assertEqual(report["verdict"], gate.VERDICT_EQUIVALENT, self.details(report))
        detail = self.details(report)[FIELD]
        self.assertIn(f"the limitations {', '.join(CODES)} of the diagnostic route are resolved by this record", detail)
        self.assertIn("EQUAL IN DISTRIBUTION, not in bits", detail)
        self.assertIn("the scored runs (original without an identity", detail)
        self.assertEqual(self.require(report), report)
        for role in ("candidate", "oracle"):
            self.assertIn(f"field_evidence.{RULE}", report["provenance_binding"][role]["artifacts"])

    def test_without_the_registration_every_limitation_stays_open(self):
        self.write_evidence(without=(RULE,))
        self.prepare()
        self.open(f"the case names open limitations: {', '.join(CODES)}")

    def test_initial_state_needs_the_complete_744_record(self):
        for names in (distribution.ARTIFACTS, *((name,) for name in distribution.ARTIFACTS)):
            with self.subTest(names=names):
                self.write_evidence(without=names)
                self.prepare()
                self.open(f"open limitations: INITIAL_TURBULENT_STATE (the record lacks {', '.join(sorted(names))})")
        # Equal bits of both programs do not replace it.
        self.world.edit("original_resolved", lambda d: d["release_state"].update(turbulent_velocity_sha256="f" * 64))
        self.write_evidence(without=distribution.ARTIFACTS)
        self.prepare()
        self.open("open limitations: INITIAL_TURBULENT_STATE")

    def test_a_refused_744_record_resolves_nothing(self):
        path = self.world.root / f"{distribution.RECORD}.json"
        document, record = base.load(path), base.load(self.world.record_path)
        document["candidate"]["runtime_adapter"] = "other"
        base.store(path, document)
        record["artifacts"][distribution.RECORD]["sha256"] = checker.text_sha256(path)
        base.store(self.world.record_path, record)
        self.prepare()
        self.open("another candidate revision or adapter", "integrity_error")

    def test_a_record_without_receipt_resolves_nothing(self):
        self.write_evidence(without=(checker.RECEIPT,))
        status, detail = checker.evaluate(self.world.record_path, self.world.case_path, self.world.options)[FIELD]
        self.assertEqual(status, "not_demonstrated")
        for code in CODES:
            self.assertIn(f"{code} (the record lacks {checker.RECEIPT})", detail)

    def test_every_step_has_to_meet_the_condition(self):
        def no_gradient(step, document):
            if step == 7:
                document["samples"][0]["density_gradient_kg_m4"] = 0.0

        def no_scale(step, document):
            if step == 7:
                document["surface"]["convective_velocity_scale_m_s"].update(min=[0.0], max=[0.0])
        for change, code in ((no_gradient, "DENSITY_GRADIENT_DRIFT"), (no_scale, "CONVECTIVE_VELOCITY_SCALE")):
            with self.subTest(code=code):
                self.write_evidence(change_step=change)
                self.prepare()
                self.open(f"step 7: {code} stays open")

    def test_a_resolution_replaces_no_other_field(self):
        def other_density(step, document):
            document["samples"][0]["density_gradient_kg_m4"] *= 1.5
        self.write_evidence(change_step=other_density)
        self.prepare()
        self.open("vertical_coordinate is not demonstrated by this record")

    def with_registration(self, change, reason, status):
        document = json.loads(resolutions.FIXED_PATHS[RULE].read_text(encoding="utf-8"))
        change(document)
        path = self.world.root / "changed.json"
        base.store(path, document)
        with self.subTest(reason=reason), mock.patch.dict(checker.FIXED_PATHS, {RULE: path}), \
                mock.patch.dict(resolutions.FIXED_PATHS, {RULE: path}):
            self.write_evidence()
            self.prepare()
            self.open(reason, status)

    def test_another_case_version_proof_or_unknown_limitation(self):
        case, resolved = (lambda document: document["cases"][CASE]), (lambda document: document["resolutions"])
        for change, reason, status in (
                (lambda d: case(d).update(case_sha256="0" * 64), "registered for another version of the case", "integrity_error"),
                (lambda d: d["cases"].pop(CASE), "registered for another version of the case", "integrity_error"),
                (lambda d: resolved(d)["DENSITY_GRADIENT_DRIFT"]["proof"][0].update(sha256="0" * 64), "is not the registered proof", "integrity_error"),
                (lambda d: resolved(d).pop("DENSITY_GRADIENT_DRIFT"), "DENSITY_GRADIENT_DRIFT (the record lacks a registered resolution)", "not_demonstrated"),
                (lambda d: case(d)["limitations"].remove("DENSITY_GRADIENT_DRIFT"), "DENSITY_GRADIENT_DRIFT (the record lacks a registered resolution)", "not_demonstrated")):
            self.with_registration(change, reason, status)

    def test_a_record_cannot_bring_its_own_registration(self):
        own, record = self.world.root / "own.json", base.load(self.world.record_path)
        own.write_bytes(resolutions.FIXED_PATHS[RULE].read_bytes())
        record["artifacts"][RULE]["path"] = "own.json"
        base.store(self.world.record_path, record)
        self.prepare()
        self.open("limitation_resolutions is not the registered file", "integrity_error")


if __name__ == "__main__":
    unittest.main()
