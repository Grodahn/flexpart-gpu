#!/usr/bin/env python3
"""Input evidence among the inputs of the original, and the documents of its scored pairs (#151, #60).

The runs are synthetic, as in the tests of both ensembles. Their weather is not the qualified one, so that one check of
#848 is replaced here; ``test_revised_oracle_admission.py`` and ``test_seeded_original.py`` cover it.
"""
import argparse
import contextlib
import io
import json
from pathlib import Path
import shutil
import sys
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parents[1] / "evaluate")]

from corpus import ensemble_evidence, field_evidence, oracle_ensemble, paired_inputs  # noqa: E402
import ensemble_statistics as statistics  # noqa: E402
import test_candidate_ensemble as candidates  # noqa: E402
import test_oracle_ensemble as originals  # noqa: E402
import test_seeded_original as seeded  # noqa: E402
import write_oracle_run_manifest as writer  # noqa: E402

ROOT, CASE, COUNT = oracle_ensemble.ROOT, candidates.CANONICAL, 2
CASE_PATH = ROOT / f"fixtures/corpus/cases/{CASE}.json"


class PairTestCase(candidates.EnsembleTestCase):
    """Two candidate members with input evidence and two seeded members of the original."""

    BUILD = candidates.CanonicalEnsembleTest.BUILD
    request = candidates.CanonicalEnsembleTest.request
    start = candidates.CanonicalEnsembleTest.start
    evidence = candidates.CanonicalEnsembleTest.evidence
    release = candidates.CanonicalEnsembleTest.release

    def setUp(self):
        super().setUp()
        self.store = originals.Store(self.data)
        patch = mock.patch.object(oracle_ensemble.revised_oracle_admission, "verify_native_inputs")
        patch.start()
        self.addCleanup(patch.stop)
        folder = self.evidence(self.request())
        request = self.request(evidence=candidates.ensemble.describe_evidence(folder, self.request()))
        self.candidate, index = self.start(request, folder)
        self.assertEqual(index["state"], "COMPLETE", index["members"])
        self.name = self.candidate.parent.name

    def original_request(self, candidates=None, leading=COUNT):
        return oracle_ensemble.resolve_request(ROOT, CASE, "prescribed", candidates or [self.name], leading)

    def execute(self, project, request, member, log, change=lambda arguments: None):
        """One run of the instrument with the inputs that the #53 writer adds."""
        def complete(arguments):
            run = seeded.scored_run(CASE, member["requested_identity"])
            inputs = {name: sha for name, sha in run["inputs_sha256"].items() if "/instrument/" in name}
            del inputs[f"{CASE}/instrument/build.json"]
            environment = "reference/environments/resolute-eccodes-2.34.1.json"
            arguments["inputs_sha256"] |= inputs | {
                f"{CASE}/repository/{environment}": oracle_ensemble.digest(ROOT / environment)} | ensemble_evidence.original_inputs(
                project, CASE, ensemble_evidence.member_records(project, request, member))
            arguments["cpu_runtime"] = run["cpu_runtime"]
            change(arguments)
        return self.store.execute(project, request, member, log, change=complete)

    def run_original(self, change=lambda arguments: None, request=None):
        return oracle_ensemble.run_ensemble(ROOT, request or self.original_request(), None, lambda *arguments: self.execute(
            *arguments, change=change))


class OriginalEvidenceTest(PairTestCase):
    def test_request_names_the_evidence_of_every_member(self):
        request = self.original_request()
        entry, = request["input_evidence"]
        self.assertEqual((entry["ensemble"], [item["member_id"] for item in entry["records"]], request["leading"]),
                         (self.name, ["seed_000", "seed_001"], COUNT))
        self.assertEqual([member["requested_identity"] for member in request["members"]], [1, 2])
        record = self.candidate.parent / f"evidence/seed_001/{CASE}.record.json"
        records = ensemble_evidence.member_records(ROOT, request, request["members"][1])
        self.assertEqual(records, [record])
        self.assertEqual(oracle_ensemble.member_command(request, request["members"][1], records)[-5:],
                         ["--seedable-mode", "identity", "2", "--input-evidence", record.as_posix()])
        # Without candidates the request and its index stay as they were.
        plain = oracle_ensemble.resolve_request(ROOT, CASE, "prescribed")
        self.assertEqual((set(request) - set(plain), oracle_ensemble.index_version(plain)), ({"input_evidence", "leading"}, 1))

    def test_unsuitable_candidates_are_refused(self):
        for names, leading, reason in (([self.name], None, "has 2 members, the original 10"), ([self.name], 1, "has 2 members, the original 1"),
                                       ([self.name] * 2, COUNT, "missing or repeated"), ([], COUNT, "only an ensemble with input evidence"),
                                       ([self.name], 10, "10 leading members"), ([self.name], True, "True leading members")):
            with self.subTest(reason), self.assertRaisesRegex(oracle_ensemble.EnsembleError, reason):
                oracle_ensemble.resolve_request(ROOT, CASE, "prescribed", names, leading)
        without, _ = self.start()
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "has no input evidence"):
            self.original_request([without.parent.name])
        copy = self.candidate.parent.with_name("copy")
        shutil.copytree(self.candidate.parent, copy)
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "copy is a copy of the ensemble"):
            self.original_request(["copy"])
        incomplete, _ = self.start(seed_001={"exit_code": 3})
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "is no complete ensemble"):
            self.original_request([incomplete.parent.name])
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "only a revised case has input evidence"):
            oracle_ensemble.resolve_request(ROOT, originals.STOCHASTIC, "prescribed", [self.name], COUNT)

    def test_ensemble_keeps_the_evidence_apart_from_the_shared_inputs(self):
        path, index = self.run_original()
        self.assertEqual((index["state"], index["schema"]["version"]), ("COMPLETE", 2), index)
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "only the first 2 members"):
            oracle_ensemble.load_complete_ensemble(path)
        _, members = oracle_ensemble.load_complete_ensemble(path, allow_leading_subset=True)
        for number, member in enumerate(members):
            inputs = member["run"]["receipt"]["executions"][0]["inputs_sha256"]
            own = {name for name in inputs if ensemble_evidence.is_member_evidence(name)}
            self.assertEqual({tuple(name.split("/")[:3]) for name in own}, {(self.name, "evidence", f"seed_00{number}")})
            self.assertIn("reference/species-physics/species-024-inert-v1.json", inputs)
        # A changed record of the candidate breaks the original ensemble too.
        record = self.candidate.parent / f"evidence/seed_000/{CASE}.record.json"
        before = record.read_bytes()
        record.write_bytes(before + b" ")
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "another record than requested"):
            ensemble_evidence.member_records(ROOT, index["request"], index["request"]["members"][0])
        with self.assertRaises(oracle_ensemble.EnsembleError):
            oracle_ensemble.load_complete_ensemble(path, allow_leading_subset=True)
        record.write_bytes(before)
        document = json.loads(path.read_bytes())
        document["schema"]["version"] = 1
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "not the version of an index"):
            oracle_ensemble.check_index(ROOT, document)

    def test_run_with_other_evidence_than_requested_is_refused(self):
        prefix = f"{self.name}/evidence/"

        def lacks(arguments):
            del arguments["inputs_sha256"][next(name for name in arguments["inputs_sha256"] if name.startswith(prefix))]

        def differs(arguments):
            arguments["inputs_sha256"][next(name for name in arguments["inputs_sha256"] if name.startswith(prefix))] = "0" * 64

        def adds(arguments):
            arguments["inputs_sha256"]["another/evidence/record.json"] = "0" * 64

        for change in (lacks, differs, adds):
            with self.subTest(change.__name__):
                _, index = self.run_original(change)
                self.assertEqual(index["state"], "INCOMPLETE")
                self.assertIn("other input evidence than requested", index["members"][0]["failure"])

    def test_writer_adds_every_file_that_the_gate_reads(self):
        record = self.candidate.parent / f"evidence/seed_000/{CASE}.record.json"
        found = writer.evidence_inputs(ROOT, argparse.Namespace(case=CASE, input_evidence=[record]))
        needed = ensemble_evidence.original_paths(ROOT, CASE, record)
        self.assertEqual(found, {ensemble_evidence.original_key(ROOT, record, path): oracle_ensemble.digest(path) for path in needed.values()})
        self.assertLessEqual({"case", "species_contract", "oracle_profile", "field_evidence", "field_evidence.step_011"}, set(needed))
        self.assertEqual(writer.evidence_inputs(ROOT, argparse.Namespace(case=CASE, input_evidence=None)), {})
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "not in the evidence of a candidate ensemble"):
            ensemble_evidence.original_inputs(ROOT, CASE, [CASE_PATH])


class PairedInputsTest(PairTestCase):
    def setUp(self):
        super().setUp()
        self.original, index = self.run_original()
        self.assertEqual(index["state"], "COMPLETE", index)
        self.folder = self.data / "pairs"

    def write(self, candidate=None, **options):
        return paired_inputs.write_bindings([candidate or self.candidate], self.original, self.folder,
                                            **{"allow_leading_subset": True, **options})

    def sides(self):
        return {role: {"members": json.loads(path.read_bytes())["members"]}
                for role, path in ((statistics.CANDIDATE, self.candidate), (statistics.ORACLE, self.original))}

    def equivalence(self):
        return statistics.ensemble_equivalence(self.folder / paired_inputs.BINDINGS_NAME, self.sides(), CASE_PATH)

    def test_every_pair_is_bound_and_read_by_the_ensemble_statistics(self):
        reports = self.write()
        self.assertEqual(list(reports), [f"{self.name}/seed_00{n} with identity-{n + 1}.repetition-1" for n in range(COUNT)])
        for report in reports.values():
            details = {field["field_id"]: field["detail"] for field in report["fields"]}
            opened = {field["field_id"]: field["status"] for field in report["fields"] if field["status"] != "equivalent"}
            self.assertEqual(opened, {field_evidence.REPRESENTATION: "not_demonstrated"}, details)
            self.assertIn("open limitations: INITIAL_TURBULENT_STATE", details[field_evidence.REPRESENTATION])
            self.assertIn("seed instrument of this pristine program", details[field_evidence.ORACLE])
            self.assertEqual(report["provenance_binding"]["oracle"]["artifacts"]["species_contract"]["sha256"],
                             oracle_ensemble.digest(ROOT / "reference/species-physics/species-024-inert-v1.json"))
        for binding in json.loads((self.folder / paired_inputs.BINDINGS_NAME).read_bytes()):
            self.assertEqual(set(binding), statistics.BINDING_KEYS)
        # Only the record of #744 is missing, so no pair is equivalent, but every document is bound.
        result = self.equivalence()
        self.assertEqual((result["verdict"], result["uncovered"]), ("INPUT_EQUIVALENCE_NOT_DEMONSTRATED", []), result)
        with self.assertRaises(FileExistsError):
            self.write()

    def test_unrelated_original_breaks_the_fields_with_evidence(self):
        self.original, index = self.run_original(lambda arguments: arguments.update(cpu_runtime="sha256:other"))
        self.assertEqual(index["state"], "COMPLETE", index)
        for report in self.write().values():
            broken = {field["field_id"]: field["detail"] for field in report["fields"] if field["status"] == "integrity_error"}
            self.assertEqual(set(broken), set(field_evidence.FIELDS) - {field_evidence.REPRESENTATION})
            self.assertIn("seeded original: the scored original has another container image", broken[field_evidence.ORACLE])
        self.assertEqual(self.equivalence()["verdict"], "INTEGRITY_ERROR")

    def test_changed_consumed_file_breaks_the_binding(self):
        self.write()
        path = self.folder / f"consumed/{CASE}/meteo/AVAILABLE"
        path.write_bytes(path.read_bytes() + b" ")
        self.assertEqual(self.equivalence()["verdict"], "INTEGRITY_ERROR")

    def test_missing_or_changed_source_is_not_collected(self):
        index, members = oracle_ensemble.load_complete_ensemble(self.original, allow_leading_subset=True)
        receipt = members[0]["run"]["receipt"]
        sources = paired_inputs.consumed_sources(ROOT, receipt, index["request"]["reference"])
        self.assertEqual(sources[f"{CASE}/meteo/AVAILABLE"], self.store.weather / "AVAILABLE")
        (self.store.weather / "AVAILABLE").write_bytes(b"changed")
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "AVAILABLE is missing or changed since the run"):
            paired_inputs.consumed_sources(ROOT, receipt, index["request"]["reference"])
        with self.assertRaises(oracle_ensemble.EnsembleError):
            self.write()
        self.assertFalse(self.folder.exists())

    def test_other_ensembles_than_named_by_the_original_are_refused(self):
        other, _ = self.start()
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "the original has the input evidence of"):
            self.write(other)
        with self.assertRaisesRegex(oracle_ensemble.EnsembleError, "only the first 2 members|declared"):
            self.write(allow_leading_subset=False)
        self.assertFalse(self.folder.exists())

    def test_two_candidates_need_one_list_each_for_the_ensemble_statistics(self):
        # The second candidate is another build. It gets new folders for its evidence.
        for name in ("input-evidence", "scratch"):
            (self.data / name).rename(self.data / f"first-{name}")
        self.BUILD = self.BUILD | {"rustc": "another rustc"}
        folder = self.evidence(self.request())
        second, index = self.start(self.request(evidence=candidates.ensemble.describe_evidence(folder, self.request())), folder)
        self.assertEqual(index["state"], "COMPLETE", index["members"])
        self.original, index = self.run_original(request=self.original_request([self.name, second.parent.name]))
        self.assertEqual(index["state"], "COMPLETE", index)
        reports = paired_inputs.write_bindings([self.candidate, second], self.original, self.folder, allow_leading_subset=True)
        self.assertEqual(len(reports), 2 * COUNT)
        found = self.equivalence()
        self.assertEqual(found["verdict"], "INTEGRITY_ERROR")
        self.assertIn("foreign candidate execution", found["reason"])
        for number, self.candidate in enumerate((self.candidate, second)):
            self.folder = self.data / f"pairs-{number}"
            self.write()
            self.assertEqual(self.equivalence()["verdict"], "INPUT_EQUIVALENCE_NOT_DEMONSTRATED")

    def test_exit_code_is_that_of_the_worst_pair(self):
        arguments = ["--candidate", str(self.candidate), "--original", str(self.original), "--allow-leading-subset", "--output"]
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            self.assertEqual(paired_inputs.main([*arguments, str(self.folder)]), 2)
            self.assertEqual(paired_inputs.main([*arguments[:-2], "--output", str(self.data / "other")]), 1)
            gate = paired_inputs.input_equivalence
            for verdicts, code in (((gate.VERDICT_EQUIVALENT,) * 2, 0), ((gate.VERDICT_NOT_DEMONSTRATED, gate.VERDICT_MISMATCH), 3),
                                   ((gate.VERDICT_INTEGRITY_ERROR, gate.VERDICT_NOT_DEMONSTRATED), 4)):
                reports = {str(number): {"verdict": verdict, "fields": []} for number, verdict in enumerate(verdicts)}
                with mock.patch.object(paired_inputs, "write_bindings", return_value=reports):
                    self.assertEqual(paired_inputs.main([*arguments, "unused"]), code)
        self.assertIn("PAIRED_INPUTS_REJECTED", output.getvalue())

    def test_leading_original_is_no_scorable_ensemble(self):
        side, members = statistics.load_side(statistics.ORACLE, self.original)
        self.assertEqual((side["evidence_state"], members), (statistics.NOT_THE_DECLARED_ENSEMBLE, []))


if __name__ == "__main__":
    unittest.main()
