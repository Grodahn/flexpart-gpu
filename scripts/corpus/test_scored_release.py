#!/usr/bin/env python3
"""Release ensembles of a scored pair (#744): which ones the gate accepts, and what it refuses. Offline.

The ensembles of the original are the committed ones. Those of the candidate are drawn with Python and stand for no program.
The runs are synthetic, as in ``test_paired_inputs.py``.
"""
import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / "evaluate")]

from corpus import field_evidence, input_equivalence, oracle_ensemble, paired_inputs  # noqa: E402
import test_paired_inputs as pairs  # noqa: E402
from test_release_distribution import ensemble_text, limited  # noqa: E402

scored, distribution, seeded = field_evidence.scored_release, field_evidence.distribution, field_evidence.scored_release.seeded
ROOT, CASE, FIELD, COUNT = pairs.ROOT, pairs.CASE, field_evidence.REPRESENTATION, pairs.COUNT
CASE_PATH, ORACLE_DIR = pairs.CASE_PATH, ROOT / "fixtures/corpus/fortran" / CASE
RULE = distribution.ensemble.load(distribution.FIXED_PATHS[distribution.RULE])
KEY, COUNTER = RULE["candidate_rules"]["identity"]["key"], RULE["candidate_rules"]["identity"]["base_counter"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_release(target, receipt, receipt_path, state, texts):
    """What ``corpus-run`` writes to ``target`` beside the run with this ``receipt``. ``texts``: registered and scored ensemble."""
    index = receipt["seed_index"]
    document = {"schema": "flexpart-gpu.corpus-release-ensembles.v1", "registration_sha256": seeded.text_sha256(seeded.REGISTRATION),
                **{name: receipt[name] for name in ("case_id", "case_sha256", "seed_index", "execution", "build", "adapter")},
                "run_receipt_sha256": field_evidence.text_sha256(receipt_path), "release_state": state,
                "same_draw": {"particles": state["count"], "sigma_ratio_u_v": [0.5, 0.5], "largest_relative_gap": 1e-7},
                "cells": 15, "releases_per_cell": 65536, "ensembles": {}}
    target.mkdir(parents=True, exist_ok=True)
    for name, text, key in zip(("registered", "scored"), texts, (KEY, [KEY[0] + index, KEY[1]])):
        (target / f"{name}.txt").write_bytes(text.encode())
        document["ensembles"][name] = {"file": f"{name}.txt", "sha256": sha(text.encode()),
                                       "stream": {"key": key, "base_counter": COUNTER, "vertical_substeps": 4}}
    (target / "receipt.json").write_text(json.dumps(document), encoding="utf-8", newline="\n")
    return target


class ScoredReleaseTest(pairs.PairTestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = [ensemble_text(limited, seed=seed) for seed in (744, 745)]
        cls.wide = ensemble_text(lambda generator: 1.02 * limited(generator), seed=746)

    def release(self, member, receipt, folder):
        """The realization 0 repeats the registered key."""
        run = folder / "observation" / CASE
        state = json.loads((run / "resolved_inputs/step_000.json").read_bytes())["release_state"]
        return write_release(folder / "release" / CASE, receipt, run / "run.json", state,
                             (self.texts[0], self.texts[member["seed_index"]]))

    def evidence(self, request):
        def draws(run):
            digest = sha(str(run.run["seed_index"]).encode())
            for document in run.documents:
                document["release_state"]["turbulent_velocity_sha256"] = digest
        return super().evidence(request, draws)

    def pair(self, member=1):
        """One bound pair, whose evidence lies in an own folder and can be changed."""
        if not hasattr(self, "original"):
            self.original, index = self.run_original()
            self.assertEqual(index["state"], "COMPLETE", index)
            self.reports = paired_inputs.write_bindings([self.candidate], self.original, self.data / "pairs", allow_leading_subset=True)
        manifest = json.loads((self.data / f"pairs/{self.name}/seed_00{member}/run_manifest.json").read_bytes())
        self.producers = {execution["role"]: execution for execution in manifest["executions"]}
        self.folder = self.data / "copy"
        shutil.rmtree(self.folder, ignore_errors=True)
        shutil.copytree(self.candidate.parent / f"evidence/seed_00{member}", self.folder)
        self.record = self.folder / f"{CASE}.record.json"

    def path(self, name):
        return self.folder / json.loads(self.record.read_bytes())["artifacts"][name]["path"]

    def bind(self, *names):
        """Give the record the hash of changed files, so that only their content can be refused."""
        record = json.loads(self.record.read_bytes())
        for name in names:
            record["artifacts"][name]["sha256"] = field_evidence.text_sha256(self.path(name))
        self.record.write_text(json.dumps(record), encoding="utf-8")

    def edit(self, name, change):
        document = json.loads(self.path(name).read_bytes())
        change(document)
        self.path(name).write_text(json.dumps(document), encoding="utf-8", newline="\n")
        self.bind(name)

    def found(self, producers=True):
        return field_evidence.evaluate(self.record, CASE_PATH, ORACLE_DIR, self.producers if producers else None)[FIELD]

    def refuse(self, reason, status="integrity_error"):
        found = self.found()
        self.assertEqual(found[0], status, found)
        self.assertIn(reason, found[1])

    def test_scored_pairs_with_a_complete_record_are_equivalent(self):
        self.pair()
        self.assertEqual(len(self.reports), COUNT)
        for number, report in enumerate(self.reports.values()):
            self.assertEqual(report["verdict"], input_equivalence.VERDICT_EQUIVALENT, report["fields"])
            detail, = (field["detail"] for field in report["fields"] if field["field_id"] == FIELD)
            self.assertIn("EQUAL IN DISTRIBUTION, not in bits", detail)
            self.assertIn(f"original with the identity {number + 1}", detail)
            self.assertIn(f"candidate realization {number}", detail)
            for role in ("candidate", "oracle"):
                labels = report["provenance_binding"][role]["artifacts"]
                self.assertLessEqual({f"field_evidence.{name}" for name in (*distribution.ARTIFACTS, *scored.ARTIFACTS)}, set(labels))
        # Without the runs of a pair the gate decides as before, and names no scored run.
        found = self.found(producers=False)
        self.assertEqual(found[0], "equivalent", found)
        self.assertNotIn("scored runs", found[1])

    def test_missing_artifacts_leave_the_pair_open(self):
        self.pair()
        before = self.record.read_bytes()
        for name in scored.ARTIFACTS:
            with self.subTest(name):
                record = json.loads(before)
                del record["artifacts"][name]
                self.record.write_text(json.dumps(record), encoding="utf-8")
                self.refuse(f"the record has no {name}", "not_demonstrated")

    def test_receipt_of_another_program_run_or_state_is_refused(self):
        self.pair()
        before = {path: path.read_bytes() for path in (self.record, self.path(scored.RECEIPT))}
        other = "0" * 64

        def stream(name, **values):
            return lambda d: d["ensembles"][name]["stream"].update(values)
        for reason, change in (
                ("another execution than the run", lambda d: d["execution"].update(executable_sha256=other)),
                ("another execution than the run", lambda d: d["execution"].update(revision="other")),
                ("another execution than the run", lambda d: d["execution"].update(runtime_adapter="other")),
                ("another build than the run", lambda d: d["build"].update(sources_sha256=other)),
                ("another adapter than the run", lambda d: d["adapter"].update(name="other")),
                ("another seed_index than the run", lambda d: d.update(seed_index=0)),
                ("another case_id than the run", lambda d: d.update(case_id="PBL-NEUTRAL-005-R2")),
                ("another case_sha256 than the run", lambda d: d.update(case_sha256=other)),
                ("belongs to another run", lambda d: d.update(run_receipt_sha256=other)),
                ("belongs to another registration", lambda d: d.update(registration_sha256=other)),
                ("names another release state", lambda d: d["release_state"].update(turbulent_velocity_sha256=other)),
                ("not every particle", lambda d: d["same_draw"].update(particles=999)),
                ("another size", lambda d: d.update(releases_per_cell=1000)),
                ("the scored ensemble has another random stream", stream("scored", key=KEY)),
                ("the scored ensemble has another random stream", stream("scored", base_counter=[1, 0, 0, 0])),
                ("the scored ensemble has another random stream", stream("scored", vertical_substeps=2)),
                ("the registered ensemble has another random stream", stream("registered", key=[KEY[0] + 1, KEY[1]])),
                ("names another scored ensemble", lambda d: d["ensembles"]["scored"].update(sha256=other)),
                ("names another registered ensemble", lambda d: d["ensembles"]["registered"].update(sha256=other)),
                ("same_draw", lambda d: d["same_draw"].update(largest_relative_gap=1e-3)),
                ("same_draw", lambda d: d.pop("same_draw"))):
            with self.subTest(reason):
                self.edit(scored.RECEIPT, change)
                self.refuse(reason)
            for path, data in before.items():
                path.write_bytes(data)
        self.edit(distribution.RECORD, lambda d: d["candidate"].update(executable_sha256=other))
        self.refuse("the distribution record names another executable")

    def test_ensemble_that_fails_the_rule_leaves_the_pair_open(self):
        self.pair()
        for text, reason in ((self.wide, "scored candidate: the ensemble does not meet the rule"),
                             (self.texts[1].replace("E 7 65536", "E 7 65535"), "cell 7 has 65535 releases"),
                             (distribution.FIXED_PATHS[distribution.ORIGINAL].read_text(encoding="ascii"), None)):
            with self.subTest(reason):
                self.path(scored.SCORED).write_bytes(text.encode())
                self.edit(scored.RECEIPT, lambda d, text=text: d["ensembles"]["scored"].update(sha256=sha(text.encode())))
                self.bind(scored.SCORED)
                if reason:
                    self.refuse(reason, "not_demonstrated")
                else:
                    # The pristine numbers are another draw than that of the identity 2.
                    self.assertEqual(self.found()[0], "equivalent")
        stored = json.loads(seeded.DOCUMENT.read_bytes())["ensembles"]["2"]["rows"]
        scales = [row for row in self.texts[0].splitlines() if row.startswith("G ")]
        rows = "\n".join([*scales, *(row for row in stored if row[0] != "G")]) + "\n"
        self.path(scored.SCORED).write_bytes(rows.encode())
        self.edit(scored.RECEIPT, lambda d: d["ensembles"]["scored"].update(sha256=sha(rows.encode())))
        self.bind(scored.SCORED)
        self.refuse("both scored ensembles hold the same numbers", "not_demonstrated")

    def test_state_of_the_scored_original_selects_its_ensemble(self):
        self.pair()
        oracle = copy.deepcopy(self.producers["oracle"])
        document = json.loads(seeded.DOCUMENT.read_bytes())
        evidence = field_evidence.Evidence(self.record, CASE_PATH, ORACLE_DIR, self.producers)
        for identity in range(1, 11):
            oracle["realization"]["requested_identity"] = identity
            oracle["oracle_strategy"]["applied_state"] = seeded.seedable.requested_state(identity)
            evidence.producers = {"oracle": oracle}
            name, data = scored.original_ensemble(evidence, field_evidence.bind, field_evidence.show)
            self.assertEqual(name, f"with the identity {identity}")
            row, = (row for row in document["ensembles"][str(identity)]["rows"] if row.startswith("E 1 "))
            self.assertEqual(data["E"][1]["first"], distribution.ensemble.parse_original([row])["E"][1]["first"])
        oracle["oracle_strategy"]["applied_state"] = seeded.seedable.requested_state(9)
        with self.assertRaisesRegex(field_evidence.BindingError, "another random state"):
            scored.original_ensemble(evidence, field_evidence.bind, field_evidence.show)
        oracle["realization"]["requested_identity"] = 11
        with self.assertRaisesRegex(field_evidence.Insufficient, "the identity 11 of the scored original has no release ensemble"):
            scored.original_ensemble(evidence, field_evidence.bind, field_evidence.show)
        for change in (lambda: oracle["realization"].update(requested_identity=None), lambda: oracle.update(oracle_kind="pristine-oracle")):
            change()
            name, data = scored.original_ensemble(evidence, field_evidence.bind, field_evidence.show)
            self.assertEqual(name, "without an identity")
            self.assertEqual(data["E"], distribution.ensemble.read_original(distribution.FIXED_PATHS[distribution.ORIGINAL])["E"])

    def test_record_cannot_bring_another_ensemble_of_the_original(self):
        self.pair()
        (self.folder / "other.json").write_bytes(seeded.DOCUMENT.read_bytes())
        record = json.loads(self.record.read_bytes())
        record["artifacts"][scored.ORIGINALS]["path"] = "other.json"
        self.record.write_text(json.dumps(record), encoding="utf-8")
        self.refuse(f"{scored.ORIGINALS} is not the registered file")
        # The gate also checks the content of the registered file.
        document = json.loads(seeded.DOCUMENT.read_bytes())
        document["instrument"]["oracle_executable_sha256"] = "0" * 64
        (self.folder / "other.json").write_text(json.dumps(document), encoding="utf-8")
        self.bind(scored.ORIGINALS)
        with mock.patch.dict(field_evidence.FIXED_PATHS, {scored.ORIGINALS: self.folder / "other.json"}):
            self.refuse("another instrument_executable_sha256 than the admitted instrument")


class SeededDocumentTest(unittest.TestCase):
    def test_every_identity_has_an_own_ensemble(self):
        found = seeded.check()
        self.assertEqual(list(found), [str(identity) for identity in range(1, 11)])
        document = json.loads(seeded.DOCUMENT.read_bytes())
        first = distribution.ensemble.read_original(distribution.FIXED_PATHS[distribution.ORIGINAL])
        records = [list(first["E"].values())] + [list(distribution.ensemble.parse_original(entry["rows"])["E"].values())
                                                 for entry in document["ensembles"].values()]
        for number, one in enumerate(records):
            for other in records[:number]:
                self.assertFalse(distribution.shared(one, other))

    def test_changed_document_is_refused(self):
        document = json.loads(seeded.DOCUMENT.read_bytes())

        def other(*path):
            def change(d):
                for name in path[:-1]:
                    d = d[name]
                d[path[-1]] = "0" * 64
            return change
        for reason, change in (
                ("another registration", other("registration_sha256")), ("changed after the original runs", other("sources_sha256", next(iter(document["sources_sha256"])))),
                ("a source is missing", lambda d: d["sources_sha256"].popitem()), ("another driver", other("driver_sha256")),
                ("another instrument_executable_sha256", other("instrument", "oracle_executable_sha256")),
                ("another pristine_executable_sha256", other("instrument", "pristine_executable_sha256")),
                ("another pristine_executable_sha256", other("build", "oracle_executable_sha256")),
                ("another contract_sha256", other("instrument", "contract_sha256")), ("another patch_sha256", other("instrument", "patch_sha256")),
                ("another environment", other("reference", "environment")),
                ("not exactly the registered identities", lambda d: d["ensembles"].pop("10")),
                ("identity 3 has another initial state", lambda d: d["ensembles"]["3"].update(applied_state=d["ensembles"]["4"]["applied_state"]))):
            with self.subTest(reason), self.assertRaisesRegex(ValueError, reason):
                changed = copy.deepcopy(document)
                change(changed)
                seeded.check_document(changed)


if __name__ == "__main__":
    unittest.main()
