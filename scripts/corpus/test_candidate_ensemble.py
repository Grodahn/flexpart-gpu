#!/usr/bin/env python3
"""Fail-closed controls of the candidate ensemble execution (#56).

``Runner`` is synthetic: it tests request, receipt and index handling only.
``RetainedEnsembleTest`` checks the committed receipts of the real corpus-run executions.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from corpus import candidate_ensemble as ensemble  # noqa: E402
from corpus import ensemble_contract as contract  # noqa: E402
from corpus.input_equivalence import equivalence_input_paths  # noqa: E402

ROOT, provenance = ensemble.ROOT, ensemble.provenance
STOCHASTIC, DETERMINISTIC = "WIND-UNI-002-FP112", "ADV-ANA-001-FP112"
CANONICAL = "PBL-STABLE-004-R2"
PROOF = ROOT / "fixtures/corpus/proofs/candidate-ensemble-56-v1"
REVISION = "a" * 40
SOFTWARE = {"class": "software", "backend": "vulkan"}
ADAPTER = "llvmpipe (synthetic) backend=Vulkan type=Cpu"


def rewrite(path, change):
    """Edit one JSON file in place."""
    document = json.loads(path.read_bytes())
    change(document)
    path.write_bytes(json.dumps(document).encode())


class Runner:
    """Writes corpus-run files without a simulation."""

    def __init__(self, directory):
        self.executable = Path(directory) / "build/corpus-run"
        self.executable.parent.mkdir()
        self.executable.write_bytes(b"synthetic executable")
        self.build = {"revision": REVISION, "executable_sha256": ensemble.digest(self.executable)}
        self.executions = []

    def execute(self, project, request, member, directory, log, *, exit_code=0, change=None, after=None,
                receipt_change=None):
        """Write one member; ``change`` edits the output and ``after`` the finished directory."""
        self.executions.append(member["member_id"])
        log.write_text(f"synthetic {member['member_id']}\n", encoding="utf-8")
        if exit_code:
            return exit_code
        path = ensemble.raw_output(request, member, directory)
        path.parent.mkdir()
        identity = ensemble.NO_IDENTITY if member["philox_key"] is None else member
        output = {"case_id": request["case"]["case_id"], "execution_path": "legacy-diagnostic-timestep",
                  "seed_index": member["seed_index"], **{key: identity[key] for key in ensemble.NO_IDENTITY},
                  "logical_particle_rng_addressing": "logical_population_v1", "adapter": ADAPTER,
                  "is_software_adapter": True, "candidate_revision": REVISION, "particle_count": 1,
                  "active_particles": 1, "metrics": {}, "deposited_dry_kg": 0.0, "deposited_wet_kg": 0.0,
                  "particles": [{"lon_deg": identity["philox_key"][0] / 1e8, "lat_deg": 0.0, "z_m": 1.0,
                                 "mass_kg": 1.0}]}
        if "route" in request:
            output["execution_path"] = request["route"]["execution_path"]
        if change:
            change(output)
        path.write_text(json.dumps(output), encoding="utf-8")
        if "route" in request:
            receipt = dict.fromkeys(ensemble.canonical_route.RECEIPT_FIELDS) | request["route"] | {
                "schema": "flexpart-gpu.corpus-canonical-run.v2", "case_id": output["case_id"],
                "case_sha256": ensemble.field_evidence.text_sha256(ROOT / request["case"]["manifest_path"]),
                "seed_index": member["seed_index"], "files": {path.name: ensemble.digest(path)},
                "execution": {"program": "corpus-run", **self.build, "runtime_adapter": ADAPTER, "physics_profile_sha256": "p"}}
            if receipt_change:
                receipt_change(receipt)
            path.with_name("run.json").write_text(json.dumps(receipt), encoding="utf-8")
        if after:
            after(directory)
        return 0


class EnsembleTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.data = Path(directory.name).resolve()
        self.runner = Runner(self.data)
        self.checkout = mock.Mock(return_value=(REVISION, False))
        for patch in (mock.patch.dict(os.environ, {"FLEXPART_DATA_ROOT": str(self.data)}),
                      mock.patch.object(ensemble, "candidate_revision", self.checkout),
                      mock.patch("sys.stderr", mock.Mock())):
            patch.start()
            self.addCleanup(patch.stop)

    def request(self, case=STOCHASTIC, leading=None, policy=SOFTWARE):
        return ensemble.resolve_request(ROOT, case, adapter_policy=policy, build=self.runner.build, leading=leading)

    def run_ensemble(self, case=STOCHASTIC, leading=None, name=None, policy=SOFTWARE, **special):
        """Run an ensemble; ``special`` maps a member id to execution options."""
        def execute(project, request, member, directory, log):
            return self.runner.execute(project, request, member, directory, log,
                                       **special.get(member["member_id"], {}))
        return ensemble.run_ensemble(ROOT, self.request(case, leading, policy), self.runner.executable, name, execute)

    def assert_rejected(self, path, message, **options):
        with self.assertRaisesRegex(ensemble.EnsembleError, message):
            ensemble.load_complete_ensemble(path, **options)

    def assert_incomplete(self, result, reason):
        """A deviating member leaves a visible, unusable ensemble."""
        path, index = result
        self.assertEqual(index["state"], "INCOMPLETE")
        self.assertRegex(json.dumps([index["problems"], [entry["failure"] for entry in index["members"]]]), reason)
        self.assert_rejected(path, "incomplete")
        return index


class RequestTest(EnsembleTestCase):
    def test_members_follow_the_declared_philox_derivation(self):
        declared = json.loads((ROOT / f"fixtures/corpus/cases/{STOCHASTIC}.json").read_bytes())[
            "stochastic"]["candidate_philox"]
        request = self.request()
        self.assertEqual(request["selection"], {"kind": "declared", "count": 10, "declared_count": 10})
        self.assertEqual((declared["count"], declared["derivation"]), (10, "wrapping_add_key0_v1"))
        first, second = declared["base_key"]
        self.assertEqual([(m["philox_key"], m["philox_counter"]) for m in request["members"]],
                         [([(first + n) % 2**32, second], declared["base_counter"]) for n in range(10)])
        # Pinned values: a changed derivation or base identity must not pass unnoticed.
        self.assertEqual([m["philox_key"] for m in request["members"]][::9],
                         [[3737180555, 305419896], [3737180564, 305419896]])

    def test_deterministic_case_has_one_member_without_identity(self):
        request = self.request(DETERMINISTIC)
        self.assertEqual(request["members"], [
            {"member_id": "seed_000", "seed_index": 0, "philox_key": None, "philox_counter": None}])
        self.assertIsNone(request["philox_derivation"])

    def test_leading_subset_is_named_and_never_larger_than_the_declaration(self):
        self.assertEqual(self.request(leading=3)["selection"],
                         {"kind": "leading-subset", "count": 3, "declared_count": 10})
        self.assertEqual(self.request(leading=10), self.request())
        for count in (0, -1, 11, True):
            with self.subTest(count=count), self.assertRaisesRegex(ensemble.EnsembleError, "declares 10"):
                self.request(leading=count)

    def test_unsupported_requests_are_rejected(self):
        for case, message in (("WIND-UNI-002", "not bound to the FLEXPART 11.2"), ("REPEAT-009", "not bound to"),
                              ("NO-SUCH-CASE", "case manifest missing"),
                              ("../cases/" + STOCHASTIC, "invalid case id")):
            with self.subTest(case=case), self.assertRaisesRegex(ValueError, message):
                self.request(case)
        with self.assertRaisesRegex(ensemble.EnsembleError, "unknown adapter class"):
            self.request(policy={"class": "any", "backend": None})

    def test_adapter_policy_has_no_default(self):
        with self.assertRaises(SystemExit):
            ensemble.main(["run", "--case", STOCHASTIC])

    def test_changed_checkout_is_not_built(self):
        self.checkout.return_value = (REVISION, True)
        with mock.patch.object(ensemble.subprocess, "run") as run, self.assertRaisesRegex(
                ensemble.EnsembleError, "local changes"):
            ensemble.candidate_build(ROOT)
        run.assert_not_called()

    def test_consumed_inputs_cover_the_equivalence_inputs(self):
        for case in (STOCHASTIC, DETERMINISTIC):
            path = ROOT / f"fixtures/corpus/cases/{case}.json"
            paths = equivalence_input_paths(path, json.loads(path.read_bytes()), ROOT)["candidate"]
            needed = {entry.relative_to(ROOT).as_posix() for entry in paths.values()}
            self.assertEqual(len(needed), 3)
            self.assertLessEqual(needed, set(ensemble.consumed_inputs(ROOT, self.request(case))))


class ExecutionTest(EnsembleTestCase):
    def test_complete_ensemble_is_attributable_and_never_overwritten(self):
        path, index = self.run_ensemble(name="first")
        self.assertEqual((index["state"], index["counts"]["completed"]), ("COMPLETE", 10))
        self.assertEqual(index["execution"]["evidence"], "SOFTWARE_WGSL_NOT_HARDWARE_EVIDENCE")
        self.assertEqual(index["execution"]["qualification"], "DIAGNOSTIC_NOT_PRODUCTION_FULL_PHYSICS")
        loaded, members = ensemble.load_complete_ensemble(path)
        self.assertEqual(loaded, index)
        for key in ("execution_id", "run_id", "raw", "run_manifest"):
            self.assertEqual(len({member[key] for member in members}), 10)
        before = {entry: entry.read_bytes() for entry in path.parent.rglob("*") if entry.is_file()}
        with self.assertRaisesRegex(ensemble.EnsembleError, "refusing to reuse"):
            self.run_ensemble(name="first")
        second, _ = self.run_ensemble()
        self.assertNotEqual(second.parent, path.parent)
        self.assertEqual({entry: entry.read_bytes() for entry in before}, before)
        for name in ("../first", "", ".hidden"):
            with self.assertRaisesRegex(ensemble.EnsembleError, "invalid ensemble name"):
                self.run_ensemble(name=name)

    def test_leading_subset_needs_consent_and_differs_from_an_incomplete_ensemble(self):
        path, index = self.run_ensemble(leading=2)
        self.assertEqual((index["state"], index["counts"]["requested"]), ("COMPLETE", 2))
        self.assert_rejected(path, "only 2 of 10 declared members were requested")
        self.assertEqual(len(ensemble.load_complete_ensemble(path, allow_leading_subset=True)[1]), 2)
        path, index = self.run_ensemble(seed_009={"exit_code": 1})
        self.assertEqual(index["request"]["selection"]["kind"], "declared")
        self.assert_rejected(path, "incomplete", allow_leading_subset=True)

    def test_failed_execution_is_neither_repeated_nor_replaced(self):
        index = self.assert_incomplete(self.run_ensemble(seed_001={"exit_code": 7}), "exited with 7")
        self.assertEqual(index["counts"], {"requested": 10, "completed": 9, "failed": 1, "missing": 0})
        self.assertEqual(len(self.runner.executions), 10)

    def test_ensemble_without_any_finished_member_is_indexed(self):
        result = self.run_ensemble(DETERMINISTIC, seed_000={"exit_code": 1})
        self.assertIsNone(self.assert_incomplete(result, "exited with 1")["execution"])

    def test_interruption_leaves_missing_members(self):
        def execute(project, request, member, directory, log):
            if member["seed_index"] == 2:
                raise KeyboardInterrupt
            return self.runner.execute(project, request, member, directory, log)
        index = self.assert_incomplete(
            ensemble.run_ensemble(ROOT, self.request(), self.runner.executable, None, execute), "not executed")
        self.assertEqual(index["counts"], {"requested": 10, "completed": 2, "failed": 0, "missing": 8})

    def test_deviating_members_make_the_ensemble_incomplete(self):
        def output(**values):
            return {"change": lambda data: data.update(values)}
        for name, special, reason in (
                ("wrong case", output(case_id=DETERMINISTIC), "another case"),
                ("changed key", output(philox_key=[1, 2]), "another random identity"),
                ("changed counter", output(philox_counter=[1, 0, 0, 0]), "another random identity"),
                ("wrong index", output(seed_index=2), "another random identity"),
                ("wrong revision", output(candidate_revision="b" * 40), "another candidate revision"),
                ("hardware adapter", output(is_software_adapter=False), "violates the declared policy"),
                ("other backend", output(adapter="llvmpipe backend=Gl type=Cpu"), "violates the declared policy"),
                ("other adapter", output(adapter="lavapipe backend=Vulkan type=Cpu"), "differs from seed_000: adapter"),
                ("unknown route", output(execution_path="production"), "unknown execution path"),
                ("other route", output(execution_path="isolated-advection-kernel"), "execution path"),
                ("other addressing", output(logical_particle_rng_addressing=None), "particle addressing"),
                ("no output", {"after": lambda directory: shutil.rmtree(directory / STOCHASTIC)}, "FileNotFoundError"),
                ("extra file", {"after": lambda directory: (directory / "extra").write_text("")}, "other files")):
            with self.subTest(name):
                self.assert_incomplete(self.run_ensemble(leading=2, seed_001=special), reason)

    def test_changed_checkout_or_executable_fails_the_member(self):
        self.checkout.side_effect = [(REVISION, False), (REVISION, True), ("b" * 40, False)]
        index = self.assert_incomplete(self.run_ensemble(leading=3), "checkout changed")
        self.assertEqual(index["counts"]["failed"], 2)
        self.checkout.side_effect = None

        def replace(directory):
            (directory.parents[1] / "bin" / ensemble.EXECUTABLE).write_bytes(b"other build")
        self.assert_incomplete(self.run_ensemble(leading=2, seed_001={"after": replace}), "executable changed")

    def test_undeclared_executable_is_not_started(self):
        request = self.request()
        self.runner.executable.write_bytes(b"other build")
        with self.assertRaisesRegex(ensemble.EnsembleError, "not the declared candidate build"):
            ensemble.run_ensemble(ROOT, request, self.runner.executable, None, self.runner.execute)
        self.assertEqual(self.runner.executions, [])

    def test_member_process_sees_only_the_declared_adapter_policy(self):
        request = self.request(policy={"class": "hardware", "backend": None})
        log = self.data / "log"
        with mock.patch.dict(os.environ, {"WGPU_FORCE_FALLBACK_ADAPTER": "1", "WGPU_BACKEND": "gl"}), \
                mock.patch.object(ensemble.subprocess, "run", return_value=mock.Mock(returncode=0)) as run:
            ensemble.execute_member(ROOT, request, request["members"][3], self.data / "e/members/seed_003", log)
        environment = run.call_args.kwargs["env"]
        self.assertEqual({name: environment.get(name) for name in (
            "FLEXPART_GPU_SOFTWARE", "WGPU_FORCE_FALLBACK_ADAPTER", "WGPU_BACKEND")},
            {"FLEXPART_GPU_SOFTWARE": "0", "WGPU_FORCE_FALLBACK_ADAPTER": None, "WGPU_BACKEND": None})
        self.assertEqual(run.call_args.args[0][1:5], ["--case", STOCHASTIC, "--seed-index", "3"])

    def test_software_run_cannot_satisfy_the_hardware_policy(self):
        self.assert_incomplete(self.run_ensemble(leading=1, policy={"class": "hardware", "backend": None}),
                               "violates the declared policy")


class ConsumerTest(EnsembleTestCase):
    def setUp(self):
        super().setUp()
        self.path, self.index = self.run_ensemble()
        self.members = self.path.parent / "members"

    def test_changed_artifacts_are_rejected(self):
        first = self.members / "seed_000"
        for name, target, message in (
                ("output", first / STOCHASTIC / "seed_000.json", "hash"),
                ("run manifest", first / "run_manifest.json", "differs from the index"),
                ("runner log", self.path.parent / "logs/seed_000.log", "runner log changed"),
                ("executable", self.path.parent / "bin" / ensemble.EXECUTABLE, "executable changed")):
            with self.subTest(name):
                original = target.read_bytes()
                target.write_bytes(original + b"\n")
                self.assert_rejected(self.path, message)
                target.unlink()
                self.assert_rejected(self.path, "")
                target.write_bytes(original)
        rewrite(self.path.parent / "request.json", lambda request: request["members"].pop())
        self.assert_rejected(self.path, "recorded request changed")

    def test_changed_versioned_input_is_rejected(self):
        actual = ensemble.digest
        with mock.patch.object(ensemble, "digest", side_effect=lambda name: "0" * 64 if str(name).endswith(
                "corpus.json") else actual(name)):
            self.assert_rejected(self.path, "changed input after execution")

    def test_substituted_run_manifest_is_rejected(self):
        """A valid receipt of another member, ensemble or build cannot stand in for a member."""
        target = self.members / "seed_000/run_manifest.json"
        original = target.read_bytes()

        def reference(manifest):
            """Point the index at the substituted receipt, as a careful forgery would."""
            def change(index):
                receipt = json.loads(manifest)
                index["members"][0].update(run_manifest_sha256=provenance.hash_bytes(manifest),
                                           run_id=receipt["run_id"],
                                           execution_id=receipt["executions"][0]["execution_id"])
                index["ensemble_id"] = contract.derive_ensemble_id(index)
            rewrite(self.path, change)

        def altered(**values):
            """Rebuild a self-consistent receipt with another binding."""
            receipt = json.loads(original)
            execution, = receipt["executions"]
            arguments = {"role": "candidate", "case": receipt["cases"][0], "realization": execution["realization"],
                         "candidate_revision": execution["candidate_revision"],
                         "candidate_build": execution["candidate_build"],
                         "candidate_executable_sha256": execution["candidate_executable_sha256"],
                         "runtime_adapter": execution["runtime_adapter"],
                         "inputs_sha256": execution["inputs_sha256"], "outputs_sha256": execution["outputs_sha256"],
                         **values}
            candidate = {**receipt["candidate"], "build": arguments["candidate_build"],
                         "executable_sha256": arguments["candidate_executable_sha256"]}
            changed = provenance.create_run_manifest(
                cases=[arguments["case"]], candidate=candidate, oracle=receipt["oracle"],
                runtime={"adapter": arguments["runtime_adapter"]},
                executions=[provenance.build_execution_record(**arguments)])
            changed["execution_receipt"] = receipt["execution_receipt"]
            return json.dumps(changed).encode()

        _, other = self.run_ensemble(DETERMINISTIC)
        foreign = contract.corpus_root(ROOT) / other["members"][0]["run_directory"] / "run_manifest.json"
        other_case = provenance.case_manifest_identity(ROOT / f"fixtures/corpus/cases/{DETERMINISTIC}.json")
        other_case["manifest_path"] = f"fixtures/corpus/cases/{DETERMINISTIC}.json"
        execution, = json.loads(original)["executions"]
        for name, manifest, message in (
                ("another member", (self.members / "seed_001/run_manifest.json").read_bytes(), "another realization"),
                ("another ensemble", foreign.read_bytes(), "another case"),
                ("another case", altered(case=other_case), "another case"),
                ("another build", altered(candidate_executable_sha256="0" * 64,
                                          candidate_build=provenance.candidate_build_identity(REVISION, "0" * 64)),
                 "another candidate build"),
                ("another adapter", altered(runtime_adapter="other backend=Vulkan"), "contradicts the output"),
                ("changed identity", altered(realization={**execution["realization"], "philox_key": [1, 2]}),
                 "another realization"),
                ("fewer inputs", altered(inputs_sha256=dict(list(execution["inputs_sha256"].items())[1:])),
                 "changed input"),
                ("no output", altered(outputs_sha256={}), "incomplete candidate attribution")):
            with self.subTest(name):
                index = self.path.read_bytes()
                target.write_bytes(manifest)
                self.assert_rejected(self.path, "")
                reference(manifest)
                self.assert_rejected(self.path, message)
                target.write_bytes(original)
                self.path.write_bytes(index)
        ensemble.load_complete_ensemble(self.path)

    def test_incomplete_run_manifest_is_rejected(self):
        manifest = self.members / "seed_000/run_manifest.json"
        original = manifest.read_bytes()
        for name, change in (("receipt", lambda d: d.pop("execution_receipt")),
                             ("attribution", lambda d: d.pop("attribution")),
                             ("gap", lambda d: d["attribution"]["missing"].pop()),
                             ("executions", lambda d: d.update(executions=[])),
                             ("process", lambda d: d["execution_receipt"].update(arguments=[])),
                             ("qualification", lambda d: d["execution_receipt"].update(qualification="PRODUCTION")),
                             ("policy", lambda d: d["execution_receipt"].update(adapter_environment={})),
                             ("exit code", lambda d: d["execution_receipt"].update(exit_code=1))):
            with self.subTest(name):
                rewrite(manifest, change)
                self.assert_rejected(self.path, "")
                request = self.index["request"]
                with self.assertRaises(ensemble.RECEIPT_ERRORS):
                    ensemble.verify_member(ROOT, request, request["members"][0], manifest.parent)
                manifest.write_bytes(original)

    def test_changed_index_is_rejected(self):
        original = self.path.read_bytes()

        def drop(index):
            index["members"].pop()
            index["counts"] = contract.count_members(index["members"])

        def smaller(index):
            index["request"]["members"].pop()
            drop(index)

        def subset(index):
            index["request"]["selection"].update(kind="leading-subset", count=9)
            smaller(index)

        def reuse(index):
            index["members"][1] = {**index["members"][0], "member_id": "seed_001"}

        def member(number, **values):
            return lambda index: index["members"][number].update(values)

        for name, change, message in (
                ("missing member", drop, "missing, extra, duplicate"),
                ("reduced request", smaller, "differs from the case manifest"),
                ("hidden subset", subset, "only 9 of 10 declared"),
                ("duplicate member", lambda i: i["members"].__setitem__(1, dict(i["members"][0])),
                 "missing, extra, duplicate"),
                ("reused run", reuse, "foreign run directory"),
                ("changed identity", lambda i: i["request"]["members"][0].update(philox_key=[1, 2]), "case manifest"),
                ("foreign case", lambda i: i["request"]["case"].update(case_id=DETERMINISTIC), "case manifest"),
                ("foreign build", lambda i: i["request"]["build"].update(revision="b" * 40), "request changed"),
                ("foreign policy", lambda i: i["request"]["adapter_policy"].update({"class": "hardware"}),
                 "request changed"),
                ("hardware claim", lambda i: i["execution"].update(evidence="HARDWARE_WGSL"), "another execution"),
                ("foreign execution id", member(0, execution_id="0" * 64), "differs from the index"),
                ("no execution", lambda i: i.update(execution=None), "another execution"),
                ("missing field", lambda i: i.pop("problems"), "problems"),
                ("verdict", lambda i: i.update(scientific_verdict="PASS"), "scientific_verdict"),
                ("version", lambda i: i["schema"].update(version=2), "version"),
                ("unknown field", lambda i: i.update(mean=1.0), "mean"),
                ("absolute path", member(0, run_directory="/tmp/run"), "run_directory"),
                ("other name", lambda i: i.update(ensemble_name="other"), "outside the directory"),
                ("false state", member(0, state="FAILED"), "contradicts")):
            with self.subTest(name):
                def renamed(index, change=change):
                    change(index)
                    index["ensemble_id"] = contract.derive_ensemble_id(index)
                rewrite(self.path, renamed)
                self.assert_rejected(self.path, message)
                self.path.write_bytes(original)
        rewrite(self.path, lambda index: index["counts"].update(requested=11))
        self.assert_rejected(self.path, "does not match its ensemble id")
        self.path.write_bytes(original)
        copy = self.path.parent.with_name("copy")
        shutil.copytree(self.path.parent, copy)
        self.assert_rejected(copy / contract.INDEX_NAME, "outside the directory")
        self.path.unlink()
        self.assert_rejected(self.path, "FileNotFoundError")

    def test_repetition_is_exact_and_deviations_stay_visible(self):
        repeated, _ = self.run_ensemble(name="again")
        report = ensemble.compare_ensembles(self.path, repeated)
        self.assertEqual(report["state"], "REPEATED")
        written = repeated.parent / f"repetition-of.{self.index['ensemble_name']}.json"
        written.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(provenance.ProvenanceError, "refusing to overwrite"):
            ensemble.compare_ensembles(self.path, repeated)
        with self.assertRaisesRegex(ensemble.EnsembleError, "no repetition of itself"):
            ensemble.compare_ensembles(self.path, self.path)
        deviating, _ = self.run_ensemble(
            seed_004={"change": lambda data: data["particles"][0].update(z_m=1.0000001)})
        report = ensemble.compare_ensembles(self.path, deviating)
        self.assertEqual(report["state"], "DEVIATED")
        self.assertEqual([row["member_id"] for row in report["members"] if row["first_difference"]], ["seed_004"])
        subset, _ = self.run_ensemble(leading=2)
        with self.assertRaisesRegex(ensemble.EnsembleError, "differ in their request"):
            ensemble.compare_ensembles(self.path, subset)

    def test_equal_output_of_distinct_identities_is_reported(self):
        path, _ = self.run_ensemble(leading=3, seed_001={"change": lambda data: data["particles"][0].update(
            lon_deg=self.index["request"]["members"][0]["philox_key"][0] / 1e8)})
        _, members = ensemble.load_complete_ensemble(path, allow_leading_subset=True)
        self.assertEqual(ensemble.compare_members(members)["distinct_identity_pairs"],
                         {"compared": 3, "indistinguishable": [["seed_000", "seed_001"]]})


class CanonicalEnsembleTest(EnsembleTestCase):
    """The revised PBL cases: canonical route only, with its build and the evidence of each realization (#520)."""

    BUILD = {"sources_sha256": "b" * 64, "profile": "release", "opt_level": "3", "target": "test", "features": ["eccodes"],
             "rustflags": "", "rustc": "rustc test"}

    def request(self, case=CANONICAL, leading=2, policy=SOFTWARE, evidence=None, **identity):
        return ensemble.resolve_request(ROOT, case, adapter_policy=policy, build=self.runner.build, leading=leading,
                                        identity=self.BUILD | identity, evidence=evidence)

    def start(self, request=None, folder=None, **special):
        def execute(project, request, member, directory, log):
            return self.runner.execute(project, request, member, directory, log, **special.get(member["member_id"], {}))
        return ensemble.run_ensemble(ROOT, request or self.request(), self.runner.executable, None, execute, evidence=folder)

    def release(self, member, receipt, folder):
        """Release ensembles of this run below ``folder``, or None for a record without them."""

    def evidence(self, request, change=lambda run: None):
        """A canonical run with exported inputs for each member, whose results are those of ``Runner``."""
        from test_candidate_export import Run, export
        folder, scratch = self.data / "input-evidence", self.data / "scratch"
        for member in request["members"]:
            (scratch / member["member_id"]).mkdir(parents=True)
            self.runner.execute(ROOT, request, member, scratch / member["member_id"], scratch / f"{member['member_id']}.log")
            result = ensemble.raw_output(request, member, scratch / member["member_id"])
            run = Run(folder / member["member_id"] / "observation" / CANONICAL, CANONICAL)
            names = {"revision": REVISION, "executable_sha256": self.runner.build["executable_sha256"], "runtime_adapter": ADAPTER}
            for document in (run.run, *run.documents):
                document["execution"] |= names
            run.run |= {"seed_index": member["seed_index"], "build": self.BUILD}
            change(run)
            path = run.write()
            receipt = json.loads((path / "run.json").read_bytes())
            (path / "seed_000.json").unlink()
            del receipt["files"]["seed_000.json"]
            shutil.copyfile(result, path / result.name)
            receipt["files"][result.name] = ensemble.digest(result)
            (path / "run.json").write_text(json.dumps(receipt), encoding="utf-8")
            export.write_record(path, ensemble.record_path(folder, request, member), None,
                                self.release(member, receipt, folder / member["member_id"]))
        return folder

    def test_ensemble_names_its_route_and_build(self):
        request = self.request(leading=None)
        self.assertEqual((request["selection"]["count"], request["route"]["execution_path"]), (10, "canonical-forward-timestep"))
        self.assertEqual(request["route"]["integration"], {"timestep_s": 300.0, "steps": 12, "vertical_substeps": 4})
        path, index = self.start()
        self.assertEqual((index["state"], index["schema"]["version"]), ("COMPLETE", 2))
        self.assertEqual(index["execution"]["qualification"], "CANONICAL_PRODUCTION_ROUTE_INPUTS_NOT_JUDGED")
        _, members = ensemble.load_complete_ensemble(path, allow_leading_subset=True)
        execution = members[0]["receipt"]["executions"][0]
        self.assertEqual(execution["candidate_route"], request["route"])
        other = request | {"route": request["route"] | {"execution_path": "legacy-diagnostic-timestep"}}
        with self.assertRaisesRegex(ensemble.EnsembleError, "the run manifest names another route"):
            ensemble.check_receipt(other, request["members"][0], members[0]["receipt"])
        inputs = execution["inputs_sha256"]
        for name in ("fixtures/corpus/canonical-route-520-v1/registration.json",
                     f"fixtures/corpus/regional-weather-520-v1/{CANONICAL}/dataset.json"):
            self.assertIn(name, inputs)
        self.assertTrue(any("/members/" in name for name in inputs))

    def test_member_of_another_route_or_build_is_refused(self):
        def receipt(**values):
            return {"receipt_change": lambda document: document.update(values)}
        route = self.request()["route"]
        for special, reason in (
                ({"change": lambda data: data.update(execution_path="legacy-diagnostic-timestep")}, "unknown execution path: 'legacy-diagnostic-timestep' for PBL-STABLE"),
                ({"change": lambda data: data.pop("execution_path")}, "KeyError"),
                (receipt(schema="flexpart-gpu.corpus-canonical-run.v1"), "names neither build nor integration"),
                (receipt(execution_path="legacy-diagnostic-timestep"), "another route"),
                (receipt(build=self.BUILD | {"sources_sha256": "c" * 64}), "another route, dataset, build"),
                (receipt(dataset={"id": "other", "dataset_sha256": "0"}), "another dataset"),
                (receipt(integration=route["integration"] | {"timestep_s": 150.0}), "another integration"),
                (receipt(seed_index=0), "belongs to another execution"),
                (receipt(files={"seed_001.json": "0" * 64}), "names another output"),
                ({"after": lambda directory: (directory / CANONICAL / "run.json").unlink()}, "run.json")):
            with self.subTest(reason=reason):
                self.assert_incomplete(self.start(seed_001=special), reason)

    def test_request_cannot_leave_the_route(self):
        path, _ = self.start()
        def old(index):
            index["schema"]["version"] = 1
            del index["request"]["route"], index["request"]["evidence"]
            index["execution"] |= {"execution_path": "legacy-diagnostic-timestep", "qualification": "DIAGNOSTIC_NOT_PRODUCTION_FULL_PHYSICS"}
            index["ensemble_id"] = contract.derive_ensemble_id(index)
        rewrite(path, old)
        self.assert_rejected(path, "the index request differs from the case manifest", allow_leading_subset=True)
        with self.assertRaisesRegex(ensemble.EnsembleError, "belongs to the canonical route"):
            ensemble.resolve_request(ROOT, STOCHASTIC, adapter_policy=SOFTWARE, build=self.runner.build, evidence=[])

    def test_member_stays_valid_after_a_change_of_the_corpus_index(self):
        """Its former index has to be registered, and every output of the canonical run keeps its hash."""
        path, _ = self.start()
        former, consumed = (ROOT / ensemble.pbl_history.INDEX).read_bytes(), ensemble.consumed_inputs
        changed = mock.patch.object(ensemble, "consumed_inputs", lambda project, request: consumed(project, request) | {
            ensemble.pbl_history.INDEX: "0" * 64})

        def registered(root, expected):
            self.assertEqual(expected, hashlib.sha256(former).hexdigest())
            return former
        with changed:
            self.assert_rejected(path, "unrecognized historical binding", allow_leading_subset=True)
            with mock.patch.object(ensemble.pbl_history, "historical_index", registered):
                _, members = ensemble.load_complete_ensemble(path, allow_leading_subset=True)
                self.assertEqual(len(members), 2)
                for name in ("run.json", "seed_001.json"):
                    output = path.parent / f"members/seed_001/{CANONICAL}/{name}"
                    before = output.read_bytes()
                    output.write_bytes(before + b" ")
                    self.assert_rejected(path, "historical member output hash mismatch", allow_leading_subset=True)
                    output.write_bytes(before)
                ensemble.load_complete_ensemble(path, allow_leading_subset=True)

    def test_evidence_of_every_member_is_bound_before_the_run(self):
        folder = self.evidence(self.request())
        described = ensemble.describe_evidence(folder, self.request())
        request = self.request(evidence=described)
        path, index = self.start(request, folder)
        self.assertEqual(index["state"], "COMPLETE", index["members"])
        # The ensemble keeps its evidence. Each member has its own, and the shared inputs stay equal.
        shutil.rmtree(folder)
        _, members = ensemble.load_complete_ensemble(path, allow_leading_subset=True)
        for member in members:
            inputs = member["receipt"]["executions"][0]["inputs_sha256"]
            own = [name for name in inputs if name.startswith("evidence/")]
            self.assertEqual({name.split("/")[1] for name in own}, {member["member_id"]})
            # Record, receipt and the documents of twelve steps.
            self.assertEqual(len(own), 14)
            case = ROOT / f"fixtures/corpus/cases/{CANONICAL}.json"
            record = ensemble.record_path(path.parent / "evidence", request, member)
            needed = equivalence_input_paths(case, json.loads(case.read_bytes()), ROOT / f"fixtures/corpus/fortran/{CANONICAL}",
                                             field_evidence=record)["candidate"]
            self.assertLessEqual({provenance.digest(entry) for entry in needed.values()}, set(inputs.values()))
        record = ensemble.record_path(path.parent / "evidence", request, request["members"][1])
        before = record.read_bytes()
        record.write_bytes(before + b" ")
        self.assert_rejected(path, "the input evidence is another one than requested", allow_leading_subset=True)
        record.write_bytes(before)
        step = path.parent / f"evidence/seed_001/observation/{CANONICAL}/resolved_inputs/step_005.json"
        step.write_bytes(step.read_bytes() + b" ")
        self.assert_rejected(path, "step_005.json is missing or has another hash", allow_leading_subset=True)

    def test_evidence_of_another_build_or_realization_is_refused_before_the_run(self):
        folder = self.evidence(self.request())
        for request, reason in ((self.request(sources_sha256="c" * 64), "another build or route"),
                                (self.request() | {"build": {"revision": "b" * 40, "executable_sha256": "0" * 64}}, "another build or route")):
            with self.assertRaisesRegex(ensemble.EnsembleError, reason):
                ensemble.describe_evidence(folder, request)
        with self.assertRaisesRegex(ensemble.EnsembleError, "does not cover exactly"):
            self.request(evidence=ensemble.describe_evidence(folder, self.request(leading=1)))
        with self.assertRaises(ValueError):
            ensemble.describe_evidence(folder, self.request(leading=3))
        first, second = (folder / name for name in ("seed_000", "seed_001"))
        shutil.rmtree(second)
        shutil.copytree(first, second)
        with self.assertRaisesRegex(ensemble.EnsembleError, "another case or realization"):
            ensemble.describe_evidence(folder, self.request())

    def test_member_with_another_result_than_its_evidence_fails(self):
        folder = self.evidence(self.request())
        request = self.request(evidence=ensemble.describe_evidence(folder, self.request()))
        self.assert_incomplete(self.start(request, folder, seed_001={"change": lambda data: data["particles"][0].update(z_m=2.0)}),
                               "the evidence belongs to another result")

    def test_program_from_other_sources_is_refused(self):
        build, stated = self.runner.build, {**self.runner.build, "build": self.BUILD}
        for answer, reason in (((1, "", "built from another version"), "no build of this checkout: built from another version"),
                               ((0, json.dumps(stated | {"revision": "c" * 40}), ""), "another revision or executable")):
            process = mock.Mock(returncode=answer[0], stdout=answer[1], stderr=answer[2])
            with mock.patch.object(ensemble.subprocess, "run", return_value=process), self.assertRaisesRegex(
                    ensemble.EnsembleError, reason):
                ensemble.build_identity(ROOT, self.runner.executable, build)
        process = mock.Mock(returncode=0, stdout=json.dumps(stated), stderr="")
        with mock.patch.object(ensemble.subprocess, "run", return_value=process):
            self.assertEqual(ensemble.build_identity(ROOT, self.runner.executable, build), self.BUILD)


class RetainedEnsembleTest(unittest.TestCase):
    """The committed indexes and receipts of the real executions."""

    ENSEMBLES = {"declared": (STOCHASTIC, "declared", 10), "repeated": (STOCHASTIC, "declared", 10),
                 "leading-subset": (STOCHASTIC, "leading-subset", 2), "deterministic": (DETERMINISTIC, "declared", 1)}

    def load(self, name):
        directory = PROOF / name
        index = json.loads((directory / contract.INDEX_NAME).read_bytes())
        receipts = {entry["member_id"]: json.loads(
            (directory / "members" / f"{entry['member_id']}.json").read_bytes()) for entry in index["members"]}
        return directory, index, receipts

    def test_receipts_match_the_complete_indexes(self):
        for name, (case, selection, size) in self.ENSEMBLES.items():
            with self.subTest(name):
                directory, index, receipts = self.load(name)
                ensemble.check_index(ROOT, index)
                self.assertEqual((index["request"]["case"]["case_id"], index["request"]["selection"]["kind"],
                                  index["counts"]["completed"]), (case, selection, size))
                self.assertEqual({path.stem for path in (directory / "members").iterdir()}, set(receipts))
                for member, entry in zip(index["request"]["members"], index["members"]):
                    execution = ensemble.check_receipt(index["request"], member, receipts[entry["member_id"]])
                    self.assertEqual(execution["execution_id"], entry["execution_id"])
                    self.assertEqual(ensemble.digest(directory / "members" / f"{entry['member_id']}.json"),
                                     entry["run_manifest_sha256"])
                paired = {entry["member_id"]: (receipts[entry["member_id"]], entry["run_directory"])
                          for entry in index["members"]}
                self.assertEqual(contract.member_problems(paired, ensemble.shared_identity), [])
                self.assertEqual(ensemble.execution_summary(index["request"], paired), index["execution"])
                self.assertEqual(index["execution"]["evidence"], "SOFTWARE_WGSL_NOT_HARDWARE_EVIDENCE")

    def test_characterization_shows_ten_distinct_consumable_realizations(self):
        for name, pairs in (("declared", 45), ("leading-subset", 1), ("deterministic", 0)):
            directory, index, _ = self.load(name)
            report = json.loads((directory / ensemble.CHARACTERIZATION_NAME).read_bytes())
            self.assertEqual((report["state"], report["ensemble_id"], report["index_sha256"]),
                             ("CHARACTERIZED", index["ensemble_id"], ensemble.digest(directory / contract.INDEX_NAME)))
            self.assertEqual(report["distinct_identity_pairs"], {"compared": pairs, "indistinguishable": []})
            self.assertTrue(all(map(ensemble.member_is_consumable, index["members"], report["member_evaluation"])))

    def test_repeated_ensemble_has_the_same_executions(self):
        (first_path, first, _), (second_path, second, _) = self.load("declared"), self.load("repeated")
        report = json.loads((second_path / f"repetition-of.{first['ensemble_name']}.json").read_bytes())
        self.assertEqual((report["state"], [row["index_sha256"] for row in report["ensembles"]]), (
            "REPEATED", [ensemble.digest(path / contract.INDEX_NAME) for path in (first_path, second_path)]))
        self.assertEqual(first["request"], second["request"])
        self.assertNotEqual(first["ensemble_id"], second["ensemble_id"])
        identities = [entry["execution_id"] for entry in first["members"]]
        self.assertEqual(identities, [entry["execution_id"] for entry in second["members"]])
        self.assertEqual(len(set(identities)), 10)

    def test_real_raw_member_is_consumed_alone(self):
        """The retained output passes the hash check, the #54 gate and the #55 extraction again."""
        directory, index, _ = self.load("declared")
        request, member = index["request"], index["request"]["members"][0]
        raw = PROOF / "raw/seed_000.json"
        ensemble.check_output(ROOT, request, member, raw)
        with tempfile.TemporaryDirectory() as temporary:
            target = ensemble.raw_output(request, member, Path(temporary))
            target.parent.mkdir()
            shutil.copyfile(raw, target)
            shutil.copyfile(directory / "members/seed_000.json", Path(temporary) / "run_manifest.json")
            ensemble.verify_member(ROOT, request, member, Path(temporary))
            entry = {**index["members"][0], "raw": target, "run_manifest": Path(temporary) / "run_manifest.json"}
            evaluation = ensemble.evaluate_member(ROOT, request, entry)
        self.assertTrue(ensemble.member_is_consumable(entry, evaluation), evaluation)

    def test_refused_adapter_is_not_complete(self):
        index = json.loads((PROOF / "failed" / contract.INDEX_NAME).read_bytes())
        self.assertEqual(index["counts"], {"requested": 1, "completed": 0, "failed": 1, "missing": 0})
        self.assertIn("violates the declared policy", index["members"][0]["failure"])
        self.assertEqual(index["members"][0]["log_sha256"], ensemble.digest(PROOF / "failed/seed_000.log"))
        with self.assertRaisesRegex(ensemble.EnsembleError, "incomplete"):
            ensemble.check_index(ROOT, index)


if __name__ == "__main__":
    unittest.main()
