#!/usr/bin/env python3
"""Fail-closed controls of the oracle ensemble execution (#57).

The runs in ``Store`` are synthetic: they test request, receipt and index handling only.
``RetainedEnsembleTest`` checks the committed receipts of the real FLEXPART executions.
"""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from corpus import oracle_ensemble as ensemble  # noqa: E402
from write_oracle_run_manifest import tree_hashes, validate_runtime_profile  # noqa: E402

ROOT, provenance, seedable = ensemble.ROOT, ensemble.provenance, ensemble.seedable
STOCHASTIC, DETERMINISTIC = "WIND-UNI-002-FP112", "ADV-ANA-001-FP112"
PROOF = ROOT / "fixtures/corpus/proofs/oracle-ensemble-57-v1"
NATIVE_PROOF = ROOT / "fixtures/corpus/proofs/flexpart-11.2-resolute-eccodes-2.34.1-v1"
CONTRACT = json.loads((ROOT / seedable.CONTRACT).read_bytes())


def write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content if isinstance(content, bytes) else json.dumps(content).encode())
    return path


def rewrite(path, change):
    """Edit one JSON file in place."""
    document = json.loads(path.read_bytes())
    change(document)
    path.write_bytes(json.dumps(document).encode())


class Store:
    """A temporary data root with synthetic runs in the layout of run-corpus.sh."""

    def __init__(self, directory):
        self.data = Path(directory).resolve()
        self.corpus = self.data / "Target/corpus"
        cache = self.data / "Target/oracle-cache"
        environment = ensemble.resolve_reference(root=ROOT).environment
        self.pristine_build = write(cache / "flexpart-11.2/pristine-key/build.json", {"build": "pristine"})
        self.other_build = write(cache / "flexpart-11.2/other-key/build.json", {"build": "other"})
        self.instrument_build = write(cache / "flexpart-11.2-seedable/key/build.json", {"build": "instrument"})
        self.weather = cache / f"meteo-{environment}/key"
        write(self.weather / "meteo.json", {"weather": "synthetic"})
        write(self.weather / "AVAILABLE", b"fields")
        self.executions = []

    def evidence(self, directory, case_id):
        return directory / "oracle" / case_id

    def execute(self, project, request, member, log, *, exit_code=0, change=None, build=None):
        """Write one run like the qualified writer; ``change`` edits the manifest arguments."""
        self.executions.append(member["member_id"])
        case_id, kind = request["case"]["case_id"], request["oracle_kind"]
        parent = self.corpus / "oracle-releases" / ensemble.run_label(request)
        parent.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix="run.", dir=parent))
        log.write_text(f"[INFO]  Oracle execution evidence: {directory.as_posix()}\n", encoding="utf-8")
        if exit_code:
            return exit_code
        run, evidence = directory / "fortran_run" / case_id, self.evidence(directory, case_id)
        fixture = ROOT / "fixtures/corpus/fortran" / case_id.removesuffix("-FP112")
        write(run / "pathnames", b"./options/\n")
        for name in ("COMMAND", "RELEASES", "OUTGRID"):
            write(run / "options" / name, (fixture / name).read_bytes())
        seeded, identity = kind == ensemble.SEEDABLE, member["requested_identity"]
        state = seedable.requested_state(identity)
        marker = (f"{seedable.INITIAL_STATE_MARKER} {state['iseed1'][0]} {state['iseed2'][0]} "
                  f"{state['rannumb_table_idummy']}\n") if seeded else ""
        commit = request["reference"]["pinned_commit"]
        write(evidence / "fortran.log", f"{commit}\n{marker}CONGRATULATIONS {directory.name}\n".encode())
        write(evidence / "raw/grid_conc_20240101003000_001", f"grid of identity {identity}".encode())
        write(evidence / "oracle_summary.json", {"raw_sha256": tree_hashes(evidence / "raw")})
        manifest = ROOT / json.loads(ensemble.resolve_reference(root=ROOT).manifest_path.read_bytes())[
            "base_manifest"]["path"]
        reference = ensemble.resolve_reference(root=ROOT).manifest_path
        runtime = validate_runtime_profile(
            reference, json.loads(manifest.read_bytes())["execution_profile"]["runtime_environment"])
        write(evidence / "runtime_profile.json", runtime)
        build = build or self.pristine_build
        inputs = {f"{case_id}/repository/{path}": ensemble.digest(ROOT / path) for path in (
            request["case"]["manifest_path"], "reference/flexpart-11.2.json",
            f"fixtures/corpus/fortran/{fixture.name}/METEO_ARGS.txt")}
        inputs.update({f"{case_id}/options/{name}": sha for name, sha in tree_hashes(run / "options").items()})
        inputs.update({f"{case_id}/meteo/{name}": sha for name, sha in tree_hashes(self.weather).items()})
        inputs.update({f"{case_id}/pathnames": ensemble.digest(run / "pathnames"),
                       f"{case_id}/build.json": ensemble.digest(build)})
        admission = json.loads((ROOT / ensemble.ENVIRONMENT_ADMISSION).read_bytes())
        strategy, executable = None, admission["pristine_executable_sha256"]
        if seeded:
            executable = admission["instrument_executable_sha256"]
            strategy = {"id": CONTRACT["strategy"], "version": 1,
                        "contract_sha256": ensemble.digest(ROOT / seedable.CONTRACT),
                        "patch_sha256": CONTRACT["validation_patch"]["sha256"],
                        "build_sha256": ensemble.digest(self.instrument_build),
                        "pristine_executable_sha256": admission["pristine_executable_sha256"],
                        "applied_state": state, "requested_env_value": ensemble.seed_spelling(member)}
            write(evidence / "stochastic_identity.json", strategy)
            inputs.update({f"{case_id}/instrument/build.json": strategy["build_sha256"],
                           f"{case_id}/instrument/environment_admission.json":
                               ensemble.digest(ROOT / ensemble.ENVIRONMENT_ADMISSION)})
        arguments = {
            "role": "oracle", "case": request["case"],
            "realization": ensemble.expected_realization(request, member), "oracle_kind": kind,
            "oracle_strategy": strategy, "oracle_revision": commit, "oracle_executable_sha256": executable,
            "oracle_profile": runtime["execution_profile"], "cpu_runtime": "sha256:image", "inputs_sha256": inputs,
            "outputs_sha256": {f"{case_id}/{name}": sha for name, sha in tree_hashes(evidence).items()}}
        if change:
            change(arguments)
        execution = provenance.build_execution_record(**arguments)
        receipt = provenance.create_run_manifest(
            cases=[request["case"]], candidate={}, executions=[execution], runtime={"cpu_runtime": "sha256:image"},
            oracle={"kind": arguments["oracle_kind"], "pinned_commit": arguments["oracle_revision"],
                    "executable_sha256": arguments["oracle_executable_sha256"], "strategy": strategy,
                    "execution_profile": runtime["execution_profile"], "worktree_dirty": False})
        source = {"commit": commit, "pristine": True}
        receipt["execution_receipt"] = {
            "exit_code": 0, "runtime": runtime, "source_before": source, "source_after": source,
            "reference_manifest_sha256": request["reference"]["manifest_sha256"],
            "environment": request["reference"]["environment"], "build_cache_key": build.parent.name,
            "build_receipt_sha256": ensemble.digest(build),
            "instrument_build_sha256": strategy["build_sha256"] if seeded else None}
        write(evidence / "run_manifest.json", receipt)
        return 0


class EnsembleTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = Store(directory.name)
        patches = (mock.patch.dict(os.environ, {"FLEXPART_DATA_ROOT": str(self.store.data)}),
                   mock.patch("sys.stderr", mock.Mock()))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_ensemble(self, case=STOCHASTIC, selection="declared", name=None, **special):
        """Run an ensemble; ``special`` maps a member number to execution options."""
        request = ensemble.resolve_request(ROOT, case, selection)
        order = {member["member_id"]: f"m{number}" for number, member in enumerate(request["members"], 1)}

        def execute(project, request, member, log):
            return self.store.execute(project, request, member, log, **special.get(order[member["member_id"]], {}))
        return ensemble.run_ensemble(ROOT, request, name, execute)

    def assert_rejected(self, path, message):
        with self.assertRaisesRegex(ensemble.EnsembleError, message):
            ensemble.load_complete_ensemble(path)

    def assert_incomplete(self, result, reason):
        """A deviating member leaves a visible, unusable ensemble."""
        path, index = result
        self.assertEqual(index["state"], "INCOMPLETE")
        self.assertRegex(json.dumps([index["problems"], [entry["failure"] for entry in index["members"]]]), reason)
        self.assert_rejected(path, "incomplete")
        return index

    def member_directory(self, index, number=0):
        return self.store.corpus / index["members"][number]["run_directory"]


class RequestTest(unittest.TestCase):
    def test_members_come_from_manifest_and_contract(self):
        declared = json.loads((ROOT / f"fixtures/corpus/cases/{STOCHASTIC}.json").read_bytes())[
            "stochastic"]["oracle_seed"]
        request = ensemble.resolve_request(ROOT, STOCHASTIC)
        self.assertEqual([(m["requested_identity"], m["repetition"]) for m in request["members"]],
                         [(declared["seed"], n + 1) for n in range(declared["repetitions"])])
        self.assertEqual(request["strategy"], {**declared["strategy"], "contract_sha256":
                                               ensemble.digest(ROOT / declared["strategy"]["contract_path"])})
        request = ensemble.resolve_request(ROOT, STOCHASTIC, "prescribed")
        self.assertEqual([m["requested_identity"] for m in request["members"]], CONTRACT["prescribed_identities"])
        request = ensemble.resolve_request(ROOT, DETERMINISTIC, "pristine-repeats")
        self.assertEqual((request["oracle_kind"], request["strategy"], len(request["members"])),
                         ("pristine-oracle", None, CONTRACT["pristine_repeatability"]["minimum_repetitions"]))
        self.assertEqual(len(ensemble.resolve_request(ROOT, DETERMINISTIC)["members"]), 1)

    def test_unsupported_cases_and_selections_are_rejected(self):
        for case, selection, message in (
                ("WIND-UNI-002", "declared", "not bound to the FLEXPART 11.2"),
                ("ETEX-MINI-013-FP112", "declared", "its own runner"),
                ("M1-ERA5-DET-320", "declared", "no unique registered successor"),
                ("NO-SUCH-CASE", "declared", "case manifest missing"),
                ("../cases/" + STOCHASTIC, "declared", "invalid case id"),
                (STOCHASTIC, "pristine-repeats", "no pristine repetitions"),
                (STOCHASTIC, "all", "unknown member selection"),
                (DETERMINISTIC, "prescribed", "requests a seedable identity")):
            with self.subTest(case=case, selection=selection), self.assertRaisesRegex(ValueError, message):
                ensemble.resolve_request(ROOT, case, selection)

    def test_contradictory_declarations_are_rejected(self):
        strategy = {"strategy": CONTRACT["strategy"], "version": 1, "contract_path": seedable.CONTRACT}
        valid = {"kind": ensemble.SEEDABLE, "strategy": strategy, "mode": "requested_identity", "seed": 1,
                 "repetitions": 1}
        self.assertEqual(len(ensemble.requested_members(valid, "declared", CONTRACT, "X")), 1)
        default = {**valid, "mode": "default", "seed": None}
        self.assertEqual(ensemble.requested_members(default, "declared", CONTRACT, "X")[0]["member_id"],
                         "default.repetition-1")
        for change in ({"seed": 0}, {"seed": 81}, {"seed": "01"}, {"seed": None}, {"mode": "default"},
                       {"repetitions": 0}, {"kind": "oracle"}, {"kind": ensemble.PRISTINE}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                ensemble.requested_members({**valid, **change}, "declared", CONTRACT, "X")
        for identities, message in (([1, 2, 1], "duplicate"), ([1, 81], "outside qualified range")):
            with self.assertRaisesRegex(ValueError, message):
                ensemble.requested_members(valid, "prescribed", {**CONTRACT, "prescribed_identities": identities}, "X")

    def test_only_the_approved_runner_options_are_used(self):
        request = ensemble.resolve_request(ROOT, STOCHASTIC, "prescribed")
        self.assertEqual(ensemble.member_command(request, request["members"][2])[-5:],
                         ["oracle", STOCHASTIC, "--seedable-mode", "identity", "3"])
        self.assertEqual(ensemble.member_command(request, {"requested_identity": None})[-2:],
                         ["--seedable-mode", "default"])
        request = ensemble.resolve_request(ROOT, DETERMINISTIC)
        command = ensemble.member_command(request, request["members"][0])
        self.assertTrue(command[-3].endswith("run-corpus.sh"))
        self.assertEqual(command[-2:], ["oracle", DETERMINISTIC])


class ExecutionTest(EnsembleTestCase):
    def test_complete_ensemble_is_attributable_and_never_overwritten(self):
        path, index = self.run_ensemble(selection="prescribed", name="first")
        self.assertEqual((index["state"], index["counts"]["completed"]), ("COMPLETE", 10))
        loaded, members = ensemble.load_complete_ensemble(path)
        self.assertEqual(loaded, index)
        self.assertEqual(len({member["execution_id"] for member in members}), 10)
        self.assertTrue(all(member["raw"].is_dir() and member["run_manifest"].is_file() for member in members))
        self.assertIn("seedable-validation-oracle", path.parts)
        before = path.read_bytes()
        with self.assertRaisesRegex(ensemble.EnsembleError, "refusing to reuse"):
            self.run_ensemble(name="first")
        second, _ = self.run_ensemble()
        self.assertNotEqual(second.parent, path.parent)
        self.assertEqual(path.read_bytes(), before)
        for name in ("../first", "", ".hidden"):
            with self.assertRaisesRegex(ensemble.EnsembleError, "invalid ensemble name"):
                self.run_ensemble(name=name)

    def test_pristine_and_seedable_stay_separate(self):
        path, index = self.run_ensemble(DETERMINISTIC, "pristine-repeats")
        self.assertEqual(index["build"]["oracle_kind"], "pristine-oracle")
        self.assertIsNone(index["build"]["instrument_build_sha256"])
        self.assertIn("pristine-oracle", path.parts)
        self.assertNotIn("seedable", index["members"][0]["run_directory"])
        _, seeded = self.run_ensemble()
        self.assertIn("seedable", seeded["members"][0]["run_directory"])
        request = ensemble.resolve_request(ROOT, STOCHASTIC)
        with self.assertRaisesRegex(ensemble.EnsembleError, "outside the evidence directory"):
            ensemble.verify_member(ROOT, request, request["members"][0], self.member_directory(index))

    def test_failed_execution_is_neither_repeated_nor_replaced(self):
        index = self.assert_incomplete(self.run_ensemble(m2={"exit_code": 7}), "exited with 7")
        self.assertEqual(index["counts"], {"requested": 5, "completed": 4, "failed": 1, "missing": 0})
        self.assertEqual(len(self.store.executions), 5)

    def test_interruption_leaves_missing_members(self):
        request = ensemble.resolve_request(ROOT, STOCHASTIC)

        def execute(project, request, member, log):
            if member["repetition"] == 3:
                raise KeyboardInterrupt
            return self.store.execute(project, request, member, log)
        index = self.assert_incomplete(ensemble.run_ensemble(ROOT, request, None, execute), "not executed")
        self.assertEqual(index["counts"], {"requested": 5, "completed": 2, "failed": 0, "missing": 3})

    def test_deviating_members_make_the_ensemble_incomplete(self):
        def change(**values):
            return {"change": lambda arguments: arguments.update(values)}
        pristine = json.loads((ROOT / ensemble.ENVIRONMENT_ADMISSION).read_bytes())["pristine_executable_sha256"]
        for name, special, reason in (
                ("another reference", change(oracle_revision="0" * 40), "another reference"),
                ("pristine kind", change(oracle_kind="pristine-oracle"), "expected seedable-validation-oracle"),
                ("pristine executable", change(oracle_executable_sha256=pristine), "not the qualified"),
                ("another identity", change(realization={"requested_identity": 2, "mode": "identity"}),
                 "another realization"),
                ("no recorded output", change(outputs_sha256={}), "incomplete oracle attribution"),
                ("another image", change(cpu_runtime="sha256:other"), "container image"),
                ("another build", {"build": self.store.other_build}, "pristine build")):
            with self.subTest(name):
                self.assert_incomplete(self.run_ensemble(m2=special), reason)

    def test_one_run_cannot_serve_two_members(self):
        request = ensemble.resolve_request(ROOT, STOCHASTIC)
        logs = []

        def execute(project, request, member, log):
            if logs:
                shutil.copyfile(logs[0], log)
                return 0
            logs.append(log)
            return self.store.execute(project, request, member, log)
        self.assert_incomplete(ensemble.run_ensemble(ROOT, request, None, execute),
                               "execution identity used by 5 members.*run directory used by 5 members")

    def test_copied_run_directory_is_a_duplicate_execution(self):
        request = ensemble.resolve_request(ROOT, STOCHASTIC)
        runs = []

        def execute(project, request, member, log):
            if not runs:
                self.store.execute(project, request, member, log)
                runs.append(ensemble.qualification.run_from_log(log, self.store.corpus))
                return 0
            copy = runs[0].with_name(f"run.copy{member['repetition']}")
            shutil.copytree(runs[0], copy)
            log.write_text(f"Oracle execution evidence: {copy.as_posix()}\n", encoding="utf-8")
            return 0
        self.assert_incomplete(ensemble.run_ensemble(ROOT, request, None, execute), "execution identity used by 5")


class ConsumerTest(EnsembleTestCase):
    def test_changed_artifacts_are_rejected(self):
        path, index = self.run_ensemble()
        directory = self.member_directory(index)
        evidence = self.store.evidence(directory, STOCHASTIC)
        changes = {
            "native output": (evidence / "raw/grid_conc_20240101003000_001", "output artifact hashes"),
            "process log": (evidence / "fortran.log", "output artifact hashes"),
            "consumed option": (directory / f"fortran_run/{STOCHASTIC}/options/COMMAND", "consumed options"),
            "shared weather": (self.store.weather / "AVAILABLE", "shared weather"),
            "pristine build": (self.store.pristine_build, "pristine build receipt changed"),
            "instrument build": (self.store.instrument_build, "instrument build receipt"),
            "runner log": (path.parent / "logs/identity-1.repetition-1.log", "runner log changed"),
            "run manifest": (evidence / "run_manifest.json", "differs from the index")}
        for name, (target, message) in changes.items():
            with self.subTest(name):
                original = target.read_bytes()
                target.write_bytes(original + b"\n")
                self.assert_rejected(path, message)
                target.write_bytes(original)
        ensemble.load_complete_ensemble(path)
        target = evidence / "raw/grid_conc_20240101003000_001"
        target.unlink()
        self.assert_rejected(path, "output artifact hashes")

    def test_changed_versioned_input_is_rejected(self):
        path, _ = self.run_ensemble()
        actual = ensemble.digest
        with mock.patch.object(ensemble, "digest", side_effect=lambda name: "0" * 64 if str(name).endswith(
                "METEO_ARGS.txt") else actual(name)):
            self.assert_rejected(path, "changed input after execution")

    def test_incomplete_run_manifest_is_rejected(self):
        path, index = self.run_ensemble()
        manifest = self.store.evidence(self.member_directory(index), STOCHASTIC) / "run_manifest.json"
        original = manifest.read_bytes()
        for name, change in (("receipt", lambda d: d.pop("execution_receipt")),
                             ("attribution", lambda d: d.pop("attribution")),
                             ("gap", lambda d: d["attribution"]["missing"].pop()),
                             ("outputs", lambda d: d["executions"][0]["outputs_sha256"].popitem()),
                             ("executions", lambda d: d.update(executions=[])),
                             ("exit code", lambda d: d["execution_receipt"].update(exit_code=1))):
            with self.subTest(name):
                rewrite(manifest, change)
                self.assert_rejected(path, "")
                manifest.write_bytes(original)
        manifest.unlink()
        self.assert_rejected(path, "FileNotFoundError")

    def test_changed_index_is_rejected(self):
        path, _ = self.run_ensemble()
        original = path.read_bytes()

        def drop(index):
            index["members"].pop()
            index["counts"] = ensemble.count_members(index["members"])

        def smaller(index):
            index["request"]["members"].pop()
            drop(index)

        def repeat(index):
            index["members"][1] = dict(index["members"][0])

        def reuse(index):
            index["members"][1] = {**index["members"][0], "member_id": index["members"][1]["member_id"]}

        for name, change, message in (
                ("missing member", drop, "missing, extra, duplicate"),
                ("reduced request", smaller, "differs from the case manifest"),
                ("duplicate member", repeat, "missing, extra, duplicate"),
                ("reused run", reuse, "runner log|inconsistent members"),
                ("foreign kind", lambda i: i["request"].update(oracle_kind="pristine-oracle"), "case manifest"),
                ("foreign build", lambda i: i["build"].update(cpu_runtime="other"), "another build"),
                ("verdict", lambda i: i.update(scientific_verdict="PASS"), "scientific_verdict"),
                ("version", lambda i: i["schema"].update(version=2), "version"),
                ("unknown field", lambda i: i.update(mean=1.0), "mean"),
                ("absolute path", lambda i: i["members"][0].update(run_directory="/tmp/run"), "run_directory"),
                ("false state", lambda i: i["members"][0].update(state="FAILED"), "contradicts")):
            with self.subTest(name):
                def renamed(index, change=change):
                    change(index)
                    index["ensemble_id"] = ensemble.derive_ensemble_id(index)
                rewrite(path, renamed)
                self.assert_rejected(path, message)
                path.write_bytes(original)
        rewrite(path, lambda index: index["counts"].update(requested=6))
        self.assert_rejected(path, "does not match its ensemble id")
        path.write_bytes(original)
        foreign = self.store.corpus / f"oracle-ensembles/pristine-oracle/{STOCHASTIC}/copy/{ensemble.INDEX_NAME}"
        self.assert_rejected(write(foreign, original), "outside the directory of its oracle kind")
        path.unlink()
        self.assert_rejected(path, "FileNotFoundError")


class CharacterizationTest(unittest.TestCase):
    @staticmethod
    def member(identity, repetition, grid):
        run = {"raw": {"grid_conc_1": grid}, "decoded": {"raw_sha256": {"grid_conc_1": grid}, "mass": grid},
               "netcdf": {}}
        return {**ensemble.member_record(ensemble.SEEDABLE, identity, repetition), "run": run}

    def test_equal_identities_must_repeat_and_others_must_differ(self):
        report = ensemble.compare_members([self.member(1, 1, "a"), self.member(1, 2, "a"), self.member(2, 1, "b")])
        self.assertTrue(report["repeated_identities"][0]["logical_values_identical"])
        self.assertEqual(report["distinct_identities"]["indistinguishable_pairs"], [])
        self.assertEqual(report["distinct_identities"]["distinct_concentration_sets"], 2)
        report = ensemble.compare_members([self.member(1, 1, "a"), self.member(1, 2, "c"), self.member(2, 1, "a")])
        self.assertFalse(report["repeated_identities"][0]["logical_values_identical"])
        self.assertEqual(report["distinct_identities"]["indistinguishable_pairs"],
                         [["identity-1.repetition-1", "identity-2.repetition-1"]])

    def test_one_native_original_passes_the_existing_evaluators(self):
        receipt = json.loads((NATIVE_PROOF / "run_manifest.json").read_bytes())
        case_id = receipt["cases"][0]["case_id"]
        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary) / case_id
            shutil.copytree(NATIVE_PROOF, evidence)
            member = {"member_id": "pristine.repetition-1", "raw": evidence / "raw", "search_root": Path(temporary),
                      "run_manifest": evidence / "run_manifest.json", "run": {"receipt": receipt},
                      "execution_id": receipt["executions"][0]["execution_id"]}
            request = {"case": receipt["cases"][0]}
            evaluation = ensemble.evaluate_member(ROOT, request, member)
            self.assertTrue(ensemble.member_is_consumable(member, evaluation))
            self.assertFalse(ensemble.member_is_consumable({**member, "execution_id": "0" * 64}, evaluation))
            evaluation["invariants"]["INV-FIELD-FINITE"] = "FAIL"
            self.assertFalse(ensemble.member_is_consumable(member, evaluation))
            grid = next((evidence / "raw").glob("grid_conc_*"))
            grid.write_bytes(grid.read_bytes() + b"x")
            with self.assertRaises(ValueError):
                ensemble.evaluate_member(ROOT, request, member)


class RetainedEnsembleTest(unittest.TestCase):
    """The committed indexes and receipts of the real executions."""

    ENSEMBLES = {"declared": (STOCHASTIC, 5), "prescribed": (STOCHASTIC, 10), "pristine-repeats": (DETERMINISTIC, 5)}

    def load(self, selection):
        directory = PROOF / selection
        index = json.loads((directory / ensemble.INDEX_NAME).read_bytes())
        receipts = {entry["member_id"]: json.loads(
            (directory / "members" / f"{entry['member_id']}.json").read_bytes()) for entry in index["members"]}
        return directory, index, receipts

    def test_receipts_match_the_complete_indexes(self):
        for selection, (case, size) in self.ENSEMBLES.items():
            with self.subTest(selection):
                directory, index, receipts = self.load(selection)
                ensemble.check_index(ROOT, index)
                self.assertEqual((index["request"]["case"]["case_id"], index["request"]["selection"],
                                  index["counts"]["completed"]), (case, selection, size))
                self.assertEqual({path.stem for path in (directory / "members").iterdir()}, set(receipts))
                for member, entry in zip(index["request"]["members"], index["members"]):
                    execution = ensemble.check_receipt(ROOT, index["request"], member, receipts[entry["member_id"]])
                    self.assertEqual(execution["execution_id"], entry["execution_id"])
                    self.assertEqual(ensemble.digest(directory / "members" / f"{entry['member_id']}.json"),
                                     entry["run_manifest_sha256"])
                paired = {entry["member_id"]: (receipts[entry["member_id"]], entry["run_directory"])
                          for entry in index["members"]}
                self.assertEqual(ensemble.ensemble_problems(paired), [])
                self.assertEqual(ensemble.build_summary(paired), index["build"])

    def test_characterization_shows_repeats_and_ten_distinct_realizations(self):
        reports = {}
        for selection in self.ENSEMBLES:
            directory, index, _ = self.load(selection)
            report = reports[selection] = json.loads((directory / ensemble.CHARACTERIZATION_NAME).read_bytes())
            self.assertEqual((report["state"], report["ensemble_id"], report["index_sha256"]),
                             ("CHARACTERIZED", index["ensemble_id"], ensemble.digest(directory / ensemble.INDEX_NAME)))
            self.assertEqual([row["bound_execution_id"] for row in report["member_evaluation"]],
                             [entry["execution_id"] for entry in index["members"]])
        for selection in ("declared", "pristine-repeats"):
            group, = reports[selection]["repeated_identities"]
            self.assertTrue(group["logical_values_identical"] and len(group["members"]) == 5)
        distinct = reports["prescribed"]["distinct_identities"]
        self.assertEqual((distinct["identities"], distinct["pairs_compared"], distinct["indistinguishable_pairs"],
                          distinct["distinct_concentration_sets"]), (CONTRACT["prescribed_identities"], 45, [], 10))

    def test_mixed_pristine_and_seedable_receipts_are_rejected(self):
        _, index, seeded = self.load("declared")
        _, _, pristine = self.load("pristine-repeats")
        foreign, own = next(iter(pristine.values())), next(iter(seeded.values()))
        with self.assertRaisesRegex(ValueError, "another case"):
            ensemble.check_receipt(ROOT, index["request"], index["request"]["members"][0], foreign)
        problems = ensemble.ensemble_problems({"a": (own, "run.a"), "b": (foreign, "run.b")})
        for name in ("oracle kind", "oracle executable", "seed strategy", "instrument build"):
            self.assertIn(f"b differs from a: {name}", problems)

    def test_failed_original_execution_is_not_complete(self):
        index = json.loads((PROOF / "failed" / ensemble.INDEX_NAME).read_bytes())
        self.assertEqual(index["counts"], {"requested": 1, "completed": 0, "failed": 1, "missing": 0})
        self.assertEqual(index["members"][0]["log_sha256"],
                         ensemble.digest(PROOF / "failed/pristine.repetition-1.log"))
        with self.assertRaisesRegex(ensemble.EnsembleError, "incomplete"):
            ensemble.check_index(ROOT, index)


if __name__ == "__main__":
    unittest.main()
