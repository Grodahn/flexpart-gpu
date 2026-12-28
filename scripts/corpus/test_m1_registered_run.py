"""Negative controls of the #446 runner: permit, identity, receipts and incomplete executions.

Evidence levels: synthetic documents for the lock and the reports, and the committed #320 and
#424 observations of the qualification case for both readers. No registered case is executed.
"""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m1_execution_permit as permits  # noqa: E402
import m1_registered_run as runner  # noqa: E402
import m1_registered_score as scoring  # noqa: E402
import m1_registered_synthetic as synthetic  # noqa: E402
from m1_execution_permit import Blocked  # noqa: E402

RAW = permits.REGISTRATION.read_bytes()
DOCUMENT = json.loads(RAW)
IDENTITY = DOCUMENT["execution_identity"]
CASE = DOCUMENT["cases"][0]["id"]
ROOT = runner.ROOT
OBSERVATION_424 = "fixtures/etex/m1-pinned-logf-424-v1/candidate/trajectory-288.json"
SHADERS = [path for path in DOCUMENT["bound_sources"] if path.endswith(".wgsl")]
OBSERVERS = ("m1_paired_production.rs", "m1_registered_cases.rs")
PUBLICATION_SHADER = runner.registered.PUBLICATION_SHADER
PUBLICATION_SOURCE = f"{runner.registered.PUBLICATION_REVISION}:{PUBLICATION_SHADER}"
PUBLICATION_BYTES = runner.registered.git_bytes(
    "--no-replace-objects", "--no-lazy-fetch", "cat-file", "blob", PUBLICATION_SOURCE,
)


def encoded(**changes):
    """A synthetic accepted registration. It is never written to the repository."""
    accepted = {"registration_sha256": "a" * 64}
    return json.dumps(DOCUMENT | {"status": "ACCEPTED", "execution_authorized": True, "acceptance": accepted} | changes).encode()


def changed(document, path, value):
    document = copy.deepcopy(document)
    at = document
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    return document


class PermitTest(unittest.TestCase):
    def test_permit_needs_an_accepted_registration(self):
        permit = permits.create(encoded(), IDENTITY)
        permits.check(encoded(), permit)
        for raw in (encoded(status="AWAITING_MAINTAINER_ACCEPTANCE"), encoded(execution_authorized=False), encoded(acceptance=None),
                    encoded(acceptance={})):
            with self.assertRaisesRegex(Blocked, "no maintainer acceptance"):
                permits.check(raw, permits.create(raw, IDENTITY))

    def test_permit_of_another_registration_or_identity_is_rejected(self):
        raw, permit = encoded(), permits.create(encoded(), IDENTITY)
        for key, value, reason in (
                ("schema", "other", "no admitted"), ("state", "BLOCKED", "no admitted"),
                ("registration_file_sha256", "0" * 64, "another registration"), ("registration_sha256", "0" * 64, "another registration"),
                ("identity", changed(IDENTITY, ("candidate", "backend"), "dx12"), "another execution identity"),
                ("identity", None, "another execution identity")):
            with self.assertRaisesRegex(Blocked, reason):
                permits.check(raw, permit | {key: value})
        with self.assertRaisesRegex(Blocked, "no admitted"):
            permits.check(raw, None)
        # The same permit with a registration that changed afterwards.
        with self.assertRaisesRegex(Blocked, "another registration"):
            permits.check(encoded(issue=293), permit)

    def test_staged_options_must_be_the_registered_ones(self):
        files = {f"options/{name}": value for name, value in
                 (IDENTITY["cases"][CASE]["options_sha256"] | IDENTITY["original"]["ancillary_options_sha256"]).items()}
        permits.check_options(DOCUMENT, CASE, files | {"pathnames": "x"})
        for other in (files | {"options/COMMAND": "0" * 64}, files | {"options/EXTRA": "0" * 64},
                      {name: value for name, value in files.items() if name != "options/RELEASES"}):
            with self.assertRaisesRegex(Blocked, "staged options differ"):
                permits.check_options(DOCUMENT, CASE, other)
        with self.assertRaisesRegex(Blocked, "unregistered case"):
            permits.check_options(DOCUMENT, "M1-ERA5-PREC-292-F", files)

    def test_container_guard_runs_only_the_qualification_case_without_a_permit(self):
        script = [sys.executable, str(ROOT / "scripts/corpus/m1_execution_permit.py")]
        with tempfile.TemporaryDirectory() as folder:
            run = lambda *cases: subprocess.run([*script, folder, *cases], capture_output=True, text=True, check=False)  # noqa: E731
            self.assertEqual(run(permits.QUALIFICATION_CASE).returncode, 0)
            for cases in ((CASE,), (permits.QUALIFICATION_CASE, CASE), ()):
                result = run(*cases)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("BLOCKED", result.stderr)

    def test_original_stage_asks_the_guard_before_the_first_case(self):
        text = (ROOT / "scripts/corpus/m1_reference_11_2_original.sh").read_text(encoding="utf-8")
        stage = text[text.index("stage_cases() {"):]
        self.assertLess(stage.index("m1_execution_permit.py"), stage.index("run_flexpart"))


class LockTest(unittest.TestCase):
    """``admit`` and ``execute`` stay closed. The synthetic run directory holds no result."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.run_dir = Path(folder.name)
        runner.write_json(self.run_dir / "identity.json", IDENTITY)
        receipt = {"qualification": False, "candidate_source": {"revision": "0" * 40, "dirty": False}}
        patch = mock.patch.object(runner, "staged", return_value=receipt)
        patch.start()
        self.addCleanup(patch.stop)
        self.programs = [mock.patch.object(runner, name).start() for name in ("original_stage", "candidate_process", "decode")]
        self.addCleanup(mock.patch.stopall)

    def assert_locked(self, *argv):
        with mock.patch("builtins.print") as output:
            self.assertEqual(runner.main([*argv, "--run", str(self.run_dir)]), 2)
        for program in self.programs:
            program.assert_not_called()
        return json.loads(output.call_args.args[0])["reason"]

    def test_verifier_rejection_leaves_no_permit(self):
        for reason in ("changed bound sources: ['x']", "BLOCKED: no maintainer acceptance", "another execution identity: ['identity.x']"):
            with mock.patch.object(runner.registered, "verify", side_effect=ValueError(reason)) as verify:
                self.assertEqual(self.assert_locked("admit"), reason)
            verify.assert_called_once_with(for_execution=True, identity=IDENTITY)
            self.assertFalse((self.run_dir / "permit.json").exists())

    def test_verifier_that_passes_cannot_replace_the_acceptance(self):
        raw = encoded(status="AWAITING_MAINTAINER_ACCEPTANCE", execution_authorized=False, acceptance=None)
        path = self.run_dir / "registration.json"
        path.write_bytes(raw)
        with mock.patch.object(runner.registered, "verify"), mock.patch.object(permits, "REGISTRATION", path):
            self.assertIn("no maintainer acceptance", self.assert_locked("admit"))
        self.assertFalse((self.run_dir / "permit.json").exists())

    def test_execute_needs_a_permit_and_verifies_again(self):
        self.assertEqual(self.assert_locked("execute"), "no execution permit")
        path = self.run_dir / "registration.json"
        path.write_bytes(encoded())
        runner.write_json(self.run_dir / "permit.json", permits.create(encoded(), IDENTITY))
        with mock.patch.object(permits, "REGISTRATION", path), \
                mock.patch.object(runner.registered, "verify", side_effect=ValueError("changed bound sources: ['x']")):
            self.assertIn("changed bound sources", self.assert_locked("execute"))

    def test_execute_rejects_a_permit_for_another_observed_identity(self):
        path = self.run_dir / "registration.json"
        path.write_bytes(encoded())
        runner.write_json(self.run_dir / "permit.json", permits.create(encoded(), IDENTITY))
        (self.run_dir / "identity.json").write_text(json.dumps(changed(IDENTITY, ("original", "revision"), "0" * 40)))
        with mock.patch.object(permits, "REGISTRATION", path), mock.patch.object(runner.registered, "verify"):
            self.assertIn("another observed identity", self.assert_locked("execute"))

    def test_verifier_of_the_registration_rejects_every_wrong_identity(self):
        binding = runner.registered.binding
        binding.admit(IDENTITY, copy.deepcopy(IDENTITY))
        for path, value in ((("original", "oracle_executable_sha256"), "0" * 64), (("candidate", "adapter_class"), "software_wgsl"),
                            (("candidate", "software_fallback_requested"), True), (("prepared", "envelope_sha256"), ["0" * 64] * 3),
                            (("prepared", "candidate_sha256"), []), (("cases", CASE, "options_sha256", "COMMAND"), "0" * 64),
                            (("cases", CASE, "steps"), 5)):
            with self.assertRaisesRegex(ValueError, "another execution identity"):
                binding.admit(IDENTITY, changed(IDENTITY, path, value))
        with self.assertRaisesRegex(ValueError, "no observed execution identity"):
            binding.admit(IDENTITY, None)


class StageTest(unittest.TestCase):
    def test_changed_staged_file_or_recipe_is_stale(self):
        with tempfile.TemporaryDirectory() as folder:
            run = Path(folder)
            for name, text in (("inputs/cases/x/options/COMMAND", "a"), ("recipe/r.py", "b")):
                (run / name).parent.mkdir(parents=True)
                (run / name).write_text(text)
            receipt = {"inputs_sha256": runner.files_below(run / "inputs"), "recipe_sha256": runner.files_below(run / "recipe"),
                       "registration_file_sha256": runner.digest(permits.REGISTRATION), "qualification": True, "images": {}}
            runner.write_json(run / "inputs/stage.json", receipt)
            with mock.patch.object(runner, "RECIPE", ()):
                self.assertEqual(runner.staged(run), receipt)
                (run / "inputs/cases/x/options/COMMAND").write_text("changed")
                with self.assertRaisesRegex(Blocked, "staged inputs changed"):
                    runner.staged(run)
                (run / "inputs/cases/x/options/COMMAND").write_text("a")
                (run / "recipe/r.py").write_text("changed")
                with self.assertRaisesRegex(Blocked, "staged inputs changed"):
                    runner.staged(run)

    def test_rendered_cases_have_the_registered_option_hashes(self):
        for name in runner.registered.CASES:
            case = runner.registered.case_id(name)
            manifest = runner.load(runner.registered.CASE_DIR / f"{case}.json")
            options = {key: permits.sha256(text.encode()) for key, text in runner.registered.run_options(name, manifest).items()}
            self.assertEqual(options, IDENTITY["cases"][case]["options_sha256"])


def stage_report_sources(checkout):
    """Supply actual artifacts for the synthetic report and manifest checks."""
    for path in [*SHADERS, *(f"src/gpu/meteorology/{name}" for name in OBSERVERS),
                 *(record["manifest"]["path"] for record in DOCUMENT["cases"])]:
        target = checkout / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(PUBLICATION_BYTES if path == PUBLICATION_SHADER else (ROOT / path).read_bytes())


def registered_sources():
    """A checkout that still holds every bound source. The real one has changed since the execution (#505)."""
    return mock.patch.object(runner.registered, "source_hash", side_effect=DOCUMENT["bound_sources"].__getitem__)


class ReportTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.checkout = Path(folder.name)
        stage_report_sources(self.checkout)
        checkout = mock.patch.object(runner, "ROOT", self.checkout)
        checkout.start()
        self.addCleanup(checkout.stop)

    def report(self):
        report = {
            "schema": scoring.OBSERVATION_SCHEMA, "registration_file_sha256": "r", "candidate_executable_sha256": "e",
            "shader_sha256": {Path(path).stem: runner.digest(self.checkout / path) for path in SHADERS},
            "observer_sha256": {name: runner.digest(self.checkout / "src/gpu/meteorology" / name) for name in OBSERVERS},
            # The adapter record of a real run, so that its field names are the observed ones.
            "adapter": runner.load(ROOT / OBSERVATION_424)["adapter"]}
        return report, {"executable_sha256": "e"}

    def test_report_is_bound_to_registration_executable_and_sources(self):
        report, process = self.report()
        with registered_sources():
            runner.check_report(report, process, "r")
        fewer = {name: value for name, value in list(report["shader_sha256"].items())[1:]}
        for other, reason in ((report | {"schema": "x"}, "unknown candidate report"), (report | {"registration_file_sha256": "x"}, "another registration"),
                              (report | {"candidate_executable_sha256": "x"}, "another candidate executable"),
                              (report | {"shader_sha256": fewer}, "another set of shaders"),
                              (report | {"shader_sha256": report["shader_sha256"] | {"advection_corrector": "0" * 64}}, "was built from another"),
                              (report | {"observer_sha256": {"m1_registered_cases.rs": "0" * 64}}, "was built from another")):
            with registered_sources(), self.assertRaisesRegex(Blocked, reason):
                runner.check_report(other, process, "r")

    def test_report_from_a_changed_bound_shader_is_rejected(self):
        report, process = self.report()
        changed_shader = "src/shaders/forward_mass_ledger.wgsl"
        hashes = DOCUMENT["bound_sources"] | {changed_shader: "0" * 64}
        with mock.patch.object(runner.registered, "source_hash", side_effect=hashes.get), \
                self.assertRaisesRegex(Blocked, f"changed bound shader {changed_shader}"):
            runner.check_report(report, process, "r")

    def test_report_verifier_rejects_missing_live_shader(self):
        report, process = self.report()
        (self.checkout / PUBLICATION_SHADER).unlink()
        with registered_sources():
            with self.assertRaisesRegex(FileNotFoundError, "forward_mass_commit"):
                runner.check_report(report, process, "r")

    def test_software_or_other_backend_is_no_hardware_evidence(self):
        report, _ = self.report()
        self.assertEqual(runner.adapter_label(report), "NVIDIA GeForce MX150/Vulkan")
        for key, value in (("adapter_class", "software_wgsl"), ("backend", "dx12"), ("software_fallback_requested", True)):
            with self.assertRaisesRegex(Blocked, "no hardware Vulkan adapter"):
                runner.adapter_label(changed(report, ("adapter", key), value))

    def test_timeout_and_incomplete_execution_give_blocked_cases(self):
        lanes = DOCUMENT["scope"]["lanes"]
        first, second = DOCUMENT["cases"][:2]
        report = {"state": "BLOCKED", "blocked_reason": "GPU_TIMEOUT", "units": {**scoring.UNITS, "time": "epoch_s"},
                  "cases": {first["id"]: synthetic.observation(first, lanes),
                            second["id"]: synthetic.observation(second, lanes) | {"state": "BLOCKED"}}}
        paths = runner.candidate_paths(DOCUMENT, report)
        self.assertIn("samples", paths[first["id"]])
        for case in DOCUMENT["cases"][1:]:
            self.assertIsInstance(paths[case["id"]], Blocked)
            self.assertIn("GPU_TIMEOUT", str(paths[case["id"]]))
        verdict = scoring.score(DOCUMENT, paths, paths, {"original": True, "candidate": False}, scoring.SYNTHETIC, "synthetic")
        self.assertEqual((verdict["gate"], verdict["outcome"]), ("BLOCKED", "BLOCKED"))

    def test_missing_original_gives_blocked_cases(self):
        paths = runner.original_paths(Path("absent"), DOCUMENT, {"cases": {}, "sha256": {}, "units": {}})
        self.assertTrue(all(isinstance(path, Blocked) for path in paths.values()))

    def test_blocked_evidence_survives_publication(self):
        evidence = runner.portable({"original": {CASE: Blocked("reason")}, "candidate": {CASE: Blocked("reason")},
                                    "repeats": {"original": True, "candidate": True}})
        verdict = runner.verdict_of(DOCUMENT, {"registration_sha256": "s"}, evidence)
        self.assertEqual(verdict["gate"], "BLOCKED")
        self.assertIn("| BLOCKED | original: reason |", runner.render(verdict, DOCUMENT))

    def test_verify_without_published_evidence_is_no_pass(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch("builtins.print"):
            self.assertEqual(runner.main(["verify", "--fixture", folder]), 2)


class CompleteRunTest(unittest.TestCase):
    """``compare``, ``publish`` and ``verify`` on a complete SYNTHETIC run directory below a temporary data root."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name).resolve()
        self.run_dir, self.fixture = root / "Target/run", root / "fixture"
        self.checkout = root / "checkout"
        stage_report_sources(self.checkout)
        registration = root / "registration.json"
        registration.write_bytes(encoded())
        self.write_run(root)
        for patch in (mock.patch.object(permits, "REGISTRATION", registration), mock.patch.object(runner.registered, "verify"),
                      mock.patch.object(runner, "ROOT", self.checkout), registered_sources(),
                      mock.patch.object(runner, "staged", return_value=runner.load(self.run_dir / "inputs/stage.json")),
                      mock.patch.object(runner, "observe_identity", return_value=IDENTITY),
                      mock.patch.object(scoring, "PAIRED", scoring.SYNTHETIC), mock.patch.object(runner, "print", create=True),
                      mock.patch.dict("os.environ", {"FLEXPART_DATA_ROOT": str(root)})):
            patch.start()
            self.addCleanup(patch.stop)

    def write_run(self, root):
        run, lanes = self.run_dir, DOCUMENT["scope"]["lanes"]
        def text(name, value="synthetic"):
            path = run / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8", newline="\n")
            return runner.digest(path)
        executable = text("candidate-build/flexpart_gpu_tests.exe")
        for member in runner.registered.MEMBERS:
            # A real run holds a copy of each file, so its name alone is ambiguous.
            text(f"../../{runner.READER}/{member}/complete.grib", member)
            text(f"field-probe/fields/readers/{member}/complete.grib", member)
        text("original/observation-executable.sha256", "b" * 64 + "  FLEXPART\n")
        cases = {}
        for record in DOCUMENT["cases"]:
            name = record["id"]
            cases[name] = {"options/COMMAND": text(f"inputs/cases/{name}/options/COMMAND")}
            for mode in (scoring.PRISTINE, *scoring.REPEAT_MODES):
                text(f"original/cases/{name}/{mode}/output/partoutput_x.nc", f"{name} {mode}")
                text(f"original/cases/{name}/{mode}/gdb.log", f"{name} {mode}")
        text("field-probe/fields/output/x.prepared.f32")
        envelopes = {m: runner.digest(run / f"../../{runner.READER}/{m}/complete.grib") for m in runner.registered.MEMBERS}
        runner.write_json(run / "original/execution.json", {
            "revision": DOCUMENT["execution_identity"]["original"]["revision"], "oracle_executable_sha256": "a" * 64,
            "build_receipt_sha256": "c" * 64, "docker_image_id": "sha256:synthetic", "envelope_sha256": envelopes, "cases": cases})
        decoded = {"cases": {record["id"]: synthetic.original_modes(record, lanes) for record in DOCUMENT["cases"]},
                   "units": synthetic.UNITS, "sha256": {path.removeprefix("original/cases/"): value for path, value in
                                                        runner.executed_files(run).items()}}
        runner.write_json(run / runner.DECODED, decoded)
        runner.write_json(run / "inputs/stage.json", {
            "candidate_source": {"revision": "d" * 40, "dirty": False}, "qualification": False, "images": {},
            "recipe_sha256": {"r.py": text("recipe/r.py")}})
        runner.write_json(run / "identity.json", IDENTITY)
        runner.write_json(run / "permit.json", permits.create(encoded(), IDENTITY))
        report, _ = ReportTest.report(self)
        report |= {"mode": "TRAJECTORIES", "state": "COMPLETE", "permit_sha256": runner.digest(run / "permit.json"),
                   "registration_file_sha256": permits.sha256(encoded()), "candidate_executable_sha256": executable,
                   "units": {**scoring.UNITS, "time": "epoch_s"}, "target": {"identity": "synthetic"},
                   "cases": {record["id"]: synthetic.observation(record, lanes) for record in DOCUMENT["cases"]}}
        for name in runner.CANDIDATES:
            runner.write_json(run / name / "observation.json", report)
            runner.write_json(run / name / "process.json", {"executable_sha256": executable})
        self.seal()

    def seal(self):
        (self.run_dir / "execution.json").unlink(missing_ok=True)
        runner.write_json(self.run_dir / "execution.json", {"outputs_sha256": runner.executed_files(self.run_dir)})

    def rewrite(self, name, change):
        document = runner.load(self.run_dir / name)
        change(document)
        (self.run_dir / name).write_text(json.dumps(document), encoding="utf-8")

    def call(self, *argv):
        with mock.patch.object(scoring, "candidate_repeats", side_effect=lambda a, b: a["cases"] == b["cases"]):
            return runner.main([*argv])

    def test_changed_meteorology_is_never_scored(self):
        (self.run_dir / f"../../{runner.READER}/{runner.registered.MEMBERS[1]}/complete.grib").write_text("other", encoding="utf-8")
        self.assertEqual(self.call("compare", "--run", str(self.run_dir)), 2)
        self.assertFalse((self.run_dir / "score").exists())

    def test_complete_run_is_scored_published_and_verified(self):
        self.assertEqual(self.call("compare", "--run", str(self.run_dir)), 0)
        verdict = runner.load(self.run_dir / "score/verdict.json")
        self.assertEqual((verdict["gate"], verdict["evidence_level"]), ("PASS", scoring.SYNTHETIC))
        manifest = runner.load(self.run_dir / "score/run-manifest.json")
        self.assertEqual((manifest["attribution"]["state"], len(manifest["executions"])), ("VERIFIED", 5 * (5 + 2)))
        self.assertEqual(self.call("publish", "--run", str(self.run_dir), "--fixture", str(self.fixture)), 0)
        self.assertEqual(self.call("verify", "--fixture", str(self.fixture)), 0)
        # An edited verdict fails, also with a renewed artifact list.
        for name, old, new in (("verdict.json", '"gate": "PASS"', '"gate": "FAIL"'), ("report.md", "**PASS**", "**FAIL**"),
                               ("evidence.json", '"original": true', '"original": false')):
            text = (self.fixture / name).read_text(encoding="utf-8")
            self.assertIn(old, text)
            (self.fixture / name).write_text(text.replace(old, new), encoding="utf-8", newline="\n")
            self.assertEqual(self.call("verify", "--fixture", str(self.fixture)), 2)
            handoff = runner.load(self.fixture / "handoff.json")
            handoff["artifacts"][name] = runner.digest(self.fixture / name)
            (self.fixture / "handoff.json").write_text(json.dumps(handoff), encoding="utf-8")
            self.assertEqual(self.call("verify", "--fixture", str(self.fixture)), 2)
            (self.fixture / name).write_text(text, encoding="utf-8", newline="\n")
            handoff["artifacts"][name] = runner.digest(self.fixture / name)
            (self.fixture / "handoff.json").write_text(json.dumps(handoff), encoding="utf-8")

    def test_output_that_changed_after_the_execution_is_never_scored(self):
        case = DOCUMENT["cases"][0]["id"]
        (self.run_dir / f"original/cases/{case}/trace/gdb.log").write_text("substituted")
        self.assertEqual(self.call("compare", "--run", str(self.run_dir)), 2)
        self.assertFalse((self.run_dir / "score").exists())
        # Sealed again, the decoded file still names the old bytes.
        self.seal()
        self.assertEqual(self.call("compare", "--run", str(self.run_dir)), 1)
        blocked, *others = runner.load(self.run_dir / "score/verdict.json")["cases"]
        self.assertEqual(blocked["outcome"], "BLOCKED")
        self.assertIn("changed original output", blocked["reason"])
        self.assertEqual({row["outcome"] for row in others}, {"PASS"})

    def test_timeout_of_one_process_blocks_the_verdict(self):
        def stop(report):
            report.update(state="BLOCKED", blocked_reason="GPU_TIMEOUT")
            report["cases"][DOCUMENT["cases"][-1]["id"]]["state"] = "BLOCKED"
        self.rewrite("candidate/observation.json", stop)
        self.seal()
        self.assertEqual(self.call("compare", "--run", str(self.run_dir)), 1)
        verdict = runner.load(self.run_dir / "score/verdict.json")
        self.assertEqual((verdict["gate"], verdict["repeatability"]["candidate"]), ("BLOCKED", False))
        self.assertIn("GPU_TIMEOUT", verdict["cases"][-1]["reason"])

    def test_missing_original_blocks_every_case(self):
        (self.run_dir / runner.DECODED).unlink()
        self.seal()
        self.assertEqual(self.call("compare", "--run", str(self.run_dir)), 1)
        verdict = runner.load(self.run_dir / "score/verdict.json")
        self.assertEqual({case["outcome"] for case in verdict["cases"]}, {"BLOCKED"})

    def test_process_with_another_permit_or_identity_is_not_scored(self):
        self.rewrite("candidate/observation.json", lambda report: report.update(permit_sha256="0" * 64))
        self.seal()
        self.assertEqual(self.call("compare", "--run", str(self.run_dir)), 2)
        self.rewrite("candidate/observation.json", lambda report: report.update(permit_sha256=runner.digest(self.run_dir / "permit.json")))
        self.seal()
        with mock.patch.object(runner, "observe_identity", return_value=changed(IDENTITY, ("prepared", "heights_sha256"), "0" * 64)):
            self.assertEqual(self.call("compare", "--run", str(self.run_dir)), 2)
        self.assertFalse((self.run_dir / "score").exists())


class HistoricalEvidenceTest(unittest.TestCase):
    """Both readers on committed observations of M1-ERA5-DET-320. It has no registered limit, so nothing is scored."""

    RECORD = {"release": {"epoch_s": 782955000}, "lanes": 16, "steps": 4}

    def test_committed_production_observation_is_read_completely(self):
        observation = runner.load(ROOT / OBSERVATION_424)
        path = scoring.normalize_candidate(self.RECORD, observation | {"state": "COMPLETE", "exports": []}, {**scoring.UNITS, "time": "epoch_s"})
        self.assertEqual([len(path[key]) for key in ("samples", "queries", "exits", "mass")], [192, 128, 0, 5])

    def test_committed_original_trace_is_read_completely(self):
        trace = [json.loads(line) for line in (runner.reference.FIXTURE / "trajectory/frozen-trace.txt").read_text().splitlines()]
        # #320 had no exit observer. Its endpoint query is at the placed predictor.
        trace += [{"itime": row["itime"], "ipart": row["ipart"], "stage": "predictor_placed", "position": row["position"], "nstop": False}
                  for row in trace if row["stage"] == "endpoint"]
        units = {"time": "seconds since 1994-10-23 23:30", "lon": "degrees_east", "lat": "degrees_north", "z": "meters", "m001": "kg"}
        native = {"units": units, "particles": list(range(1, 17)), "times_s": [], "rows": []}
        path = scoring.normalize_original(self.RECORD, {"trace": {"trace": trace}, "pristine": {"native": native}}, synthetic.UNITS)
        self.assertEqual([len(path[key]) for key in ("samples", "queries", "exits")], [192, 128, 0])


class PublishedVerdictTest(unittest.TestCase):
    def test_published_verdict_follows_from_the_published_evidence(self):
        with mock.patch.object(runner, "print", create=True), mock.patch.dict("os.environ"):
            os.environ.pop("FLEXPART_DATA_ROOT", None)
            self.assertEqual(runner.main(["verify"]), 0)
        verdict = runner.load(runner.FIXTURE / "verdict.json")
        self.assertEqual((verdict["gate"], verdict["evidence_level"]), ("PASS", scoring.PAIRED))


if __name__ == "__main__":
    unittest.main()
