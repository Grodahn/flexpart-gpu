#!/usr/bin/env python3
"""Tests of trajectory_heights.py (#151). No device and no run of the original.

The runs of ``ProcedureTest`` are built from the stored original. They show what the procedure accepts and refuses, and
nothing about the candidate. ``StoredQualificationTest`` reads the real runs of the tool qualification.
"""
import contextlib
import copy
import io
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import unittest.mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trajectory_heights as procedure  # noqa: E402
from test_candidate_export import CASES, Run  # noqa: E402

export, gate, further = procedure.export, procedure.gate, procedure.further
STABLE, NEUTRAL = CASES[:2]
EVIDENCE = procedure.REGISTRATION.parent
# The highest particle that PR #841 found on the MX150, and a height that no original export has.
COVERED, UNCOVERED = 483.8963317871094, 480.0
DIGEST = "{:064x}".format


def sample_of(document, height):
    return next(sample for sample in document["samples"] if sample["height_m"] == height)


def originals(case_id):
    return export.load(procedure.baseline() / f"{case_id}.json")


class Runs:
    """Plain, discovery and observation run of a candidate that reads the words of the original."""

    def __init__(self, root, case_id=STABLE, top=COVERED, seed_index=0):
        self.root, self.case_id, self.top = Path(root), case_id, top
        self.path = self.root / "requests" / f"{case_id}.json"
        self.discovery, self.observation = (self.observed(kind) for kind in ("discovery", "observation"))
        for run in (self.discovery, self.observation):
            run.run["seed_index"] = run.seed["seed_index"] = seed_index
        self.changes = {}

    def observed(self, kind):
        run = Run(self.root / kind / self.case_id, self.case_id)
        for document in run.documents:
            document["particles"]["height_m"][1] = self.top
        steps = len(run.documents)
        run.run |= {"adapter": {"name": "test adapter", "backend": "test", "driver": "1"}, "physics_profile": {"path": "p"},
                    "particle_words_sha256": DIGEST(1), "ledger_sha256": DIGEST(2),
                    "plan": {"resources": [{"name": "particles"}, {"name": "observer_lanes", "bytes": len(kind)}]}}
        run.run["observation"] |= {"step_positions_sha256": [DIGEST(10 + step) for step in range(steps)], "height_request": None}
        return run

    def write_discovery(self):
        folder = self.discovery.write()
        receipt = export.load(folder / "run.json")
        plain = receipt | {"observation": None, "plan": {"resources": [{"name": "particles"}]},
                           "files": {name: digest for name, digest in receipt["files"].items() if name.startswith("seed_")}}
        target = self.root / "plain" / self.case_id
        target.mkdir(parents=True, exist_ok=True)
        (target / "run.json").write_text(json.dumps(plain | self.changes.get("plain", {})), encoding="utf-8")
        return folder

    def sample_requested(self):
        """What a device run does with the request: a sample at every added height, and its entry in the receipt."""
        request, source = export.load(self.path), originals(self.case_id)
        for document in self.observation.documents:
            added = [copy.deepcopy(sample_of(source, height)) for height in request["additional_heights_m"]]
            document["samples"] = sorted(document["samples"] + added, key=lambda sample: sample["height_m"])
        self.observation.run["observation"]["height_request"] = {"sha256": gate.text_sha256(self.path),
                                                                 "additional_heights_m": request["additional_heights_m"]}

    def seed_changed(self):
        self.observation.seed["metrics"] = "other"

    def write(self, change=lambda runs: None, request=lambda document: None):
        """All files. ``change`` acts on the observation run after its samples exist, ``request`` on the request."""
        document = procedure.request_for(self.write_discovery())
        request(document)
        procedure.write(self.path, document)
        self.sample_requested()
        change(self)
        self.observation.write()
        return self.root


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def refuse(self, reason, root, *arguments):
        with self.assertRaisesRegex(ValueError, reason):
            procedure.check([root], *arguments)


class ProcedureTest(Folder):
    def test_requested_samples_close_the_vertical_check(self):
        report = procedure.check([Runs(self.folder / "runs").write()])["runs"][0]
        self.assertEqual(report["additional_heights_m"], [474.3436279296875, COVERED])
        self.assertEqual((report["required_heights"], report["original_heights_beyond_baseline_m"]), (21, []))
        before, after = (report["gate"][kind] for kind in ("discovery", "observation"))
        self.assertIn("candidate: no sample at 2 of 21 required heights", before[gate.VERTICAL]["detail"])
        self.assertEqual({name: field["status"] for name, field in after.items()},
                         dict.fromkeys(gate.FIELDS, "equivalent") | {gate.REPRESENTATION: "not_demonstrated"})
        self.assertEqual({name for name in gate.FIELDS if before[name]["status"] != after[name]["status"]}, {gate.VERTICAL})
        self.assertFalse(report["is_input_equivalent"])

    def test_record_is_the_evidence_of_the_observation_run(self):
        root = Runs(self.folder / "runs").write()
        (path, fields), = procedure.record([root])
        self.assertEqual(path, root / f"{STABLE}.record.json")
        self.assertEqual({name: status for name, (status, _) in fields.items()},
                         dict.fromkeys(gate.FIELDS, "equivalent") | {gate.REPRESENTATION: "not_demonstrated"})
        artifacts = export.load(path)["artifacts"]
        self.assertEqual(artifacts["candidate_receipt"]["path"], f"observation/{STABLE}/run.json")
        # Runs that the procedure refuses give no record.
        other = Runs(self.folder / "other").write(change=lambda runs: runs.seed_changed())
        with self.assertRaisesRegex(ValueError, "the seed files differ"):
            list(procedure.record([other]))
        self.assertFalse((other / f"{STABLE}.record.json").exists())

    def test_heights_follow_from_the_selector_of_the_gate(self):
        for case_id, top in zip(CASES, (COVERED, 1409.85791015625, 2054.67431640625)):
            with self.subTest(case=case_id):
                runs = Runs(self.folder / case_id, case_id, top)
                request = procedure.request_for(runs.write_discovery())
                source = originals(case_id)
                highest = max(top, source["particles"]["height_m"][1])
                required = gate.required_heights(source["model_heights_m"], 50.0, highest)
                self.assertEqual(request["required_heights_m"], sorted(required))
                self.assertEqual(bool(request["additional_heights_m"]), case_id == STABLE)
                gate.validate(request, procedure.REQUEST_SCHEMA, "request")

    def test_a_case_without_missing_heights_runs_through_the_same_path(self):
        report = procedure.check([Runs(self.folder / "runs", NEUTRAL, 1409.85791015625).write()])["runs"][0]
        self.assertEqual(report["additional_heights_m"], [])
        self.assertEqual(report["gate"]["discovery"], report["gate"]["observation"])

    def test_a_request_of_another_run_is_refused(self):
        controls = {
            "case_id": NEUTRAL, "case_sha256": DIGEST(0), "seed_index": 1, "dataset": {"id": "other", "dataset_sha256": DIGEST(0)},
            "procedure_registration_sha256": DIGEST(0), "export_registration_sha256": DIGEST(0), "adapter": {"name": "another adapter"},
            "required_heights_m": [0.0, 50.0], "additional_heights_m": [COVERED],
        }
        for name, value in controls.items():
            with self.subTest(name=name):
                # The heights stay sampled, so that only the check of the request can find the change.
                runs = Runs(self.folder / name)
                self.refuse(f"another {name} than", runs.write(request=lambda document: document.update({name: value})))
        for name in ("revision", "executable_sha256", "runtime_adapter"):
            with self.subTest(name=name):
                runs = Runs(self.folder / name)
                self.refuse("another execution than", runs.write(request=lambda d: d.update(execution=d["execution"] | {name: DIGEST(0)})))

    def test_a_stale_request_is_refused_by_the_run_that_used_it(self):
        runs, later = Runs(self.folder / "runs"), Runs(self.folder / "later", top=484.1166076660156)
        runs.write()
        later.write()
        shutil.copyfile(runs.path, later.path)
        self.refuse("another discovery than", later.root)
        with self.assertRaisesRegex(export.ExportError, "heights of another request"):
            export.check(later.root / "observation" / STABLE, later.path)

    def test_a_missing_sample_ends_the_check(self):
        def without(runs):
            runs.observation.documents[7]["samples"].pop()
        self.refuse("step_007.json has other sample heights", Runs(self.folder / "candidate").write(without))
        runs = Runs(self.folder / "original", top=UNCOVERED)
        with unittest.mock.patch.object(Runs, "sample_requested", sample_without_original):
            root = runs.write()
        self.refuse(r"the original has no sample at \[472.3954772949219, 480.0\] m", root)

    def test_changed_runs_are_refused(self):
        observed = lambda runs: runs.observation.run["observation"]  # noqa: E731
        controls = {
            "other positions at step 5": lambda r: observed(r)["step_positions_sha256"].__setitem__(5, DIGEST(0)),
            "observation run has no positions": lambda r: observed(r).pop("step_positions_sha256"),
            "differ in particle_words_sha256": lambda r: r.observation.run.update(particle_words_sha256=DIGEST(0)),
            "differ in ledger_sha256": lambda r: r.observation.run.update(ledger_sha256=DIGEST(0)),
            "differ in philox_counters": lambda r: r.observation.run["philox_counters"].__setitem__(3, [9, 9, 9, 9]),
            "seed files differ": lambda r: r.observation.seed.update(metrics=1),
            "the plans differ": lambda r: r.observation.run["plan"]["resources"].append({"name": "particles_2"}),
            "another program, revision or adapter": lambda r: r.observation.run.update(adapter={"name": "other"}),
            "two runs differ in particles": lambda r: [d["particles"]["height_m"].__setitem__(1, 482.0) for d in r.observation.documents],
            "registered sample at 50.0 m differs": lambda r: sample_of(r.observation.documents[4], 50.0).update(u_m_s=5.5),
        }
        for index, (reason, change) in enumerate(controls.items()):
            with self.subTest(reason=reason):
                self.refuse(reason, Runs(self.folder / str(index)).write(change))

        def foreign(runs):
            execution = runs.observation.run["execution"] | {"executable_sha256": DIGEST(0)}
            runs.observation.run["execution"] = execution
            for document in runs.observation.documents:
                document["execution"] = execution
        self.refuse("another program, revision or adapter", Runs(self.folder / "foreign").write(foreign))

    def test_an_observer_that_changes_the_state_is_refused(self):
        for name in ("particle_words_sha256", "ledger_sha256", "philox_counters"):
            with self.subTest(name=name):
                runs = Runs(self.folder / name)
                runs.changes["plain"] = {name: DIGEST(0)}
                self.refuse(f"differ in {name}", runs.write())

    def test_a_plain_run_with_traces_of_an_observer_is_refused(self):
        controls = {"has documents": lambda receipt: receipt["files"].update({"resolved_inputs/step_000.json": DIGEST(0)}),
                    "plans an observer": lambda receipt: receipt["plan"]["resources"].append({"name": "observer_lanes"})}
        for reason, change in controls.items():
            with self.subTest(reason=reason):
                root = Runs(self.folder / reason).write()
                path = root / "plain" / STABLE / "run.json"
                receipt = export.load(path)
                change(receipt)
                path.write_text(json.dumps(receipt), encoding="utf-8")
                self.refuse(f"run without observation {reason}", root)

    def test_a_discovery_run_without_positions_is_refused(self):
        runs = Runs(self.folder / "runs")
        runs.discovery.run["observation"]["step_positions_sha256"] = []
        self.refuse("discovery run has no positions", runs.write())

    def test_evidence_that_the_gate_cannot_bind_is_refused(self):
        root = Runs(self.folder / "runs").write()
        broken = dict.fromkeys(gate.FIELDS, ("integrity_error", "foreign artifact"))
        with unittest.mock.patch.object(gate, "evaluate", lambda *_: broken):
            self.refuse("the gate refuses the evidence of the discovery run.*foreign artifact", root)

    def test_a_changed_sample_is_refused_or_judged(self):
        root = Runs(self.folder / "bytes").write()
        path = root / "observation" / STABLE / "resolved_inputs/step_003.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        sample_of(document, COVERED)["air_density_kg_m3"] = 1.0
        path.write_text(json.dumps(document), encoding="utf-8")
        self.refuse("another hash than in the receipt", root)
        # With true hashes at an added height no comparison is left but the rule of the gate. It decides.
        report = procedure.check([Runs(self.folder / "value").write(
            lambda runs: sample_of(runs.observation.documents[3], COVERED).update(air_density_kg_m3=1.0))])["runs"][0]
        field = report["gate"]["observation"][gate.VERTICAL]
        self.assertEqual((field["status"], field["steps_equivalent"]), ("not_demonstrated", 11))

    def test_an_interpolated_value_is_no_sample(self):
        """The discovery run gets linear values at the missing heights. The rules of the gate would accept them."""
        runs = Runs(self.folder / "runs")
        runs.write()
        request = export.load(runs.path)
        for document in runs.discovery.documents:
            for height in request["additional_heights_m"]:
                document["samples"].append(interpolated(document, height))
        folder = runs.discovery.write()
        with self.assertRaisesRegex(export.ExportError, "other sample heights"):
            export.check(folder)
        self.refuse("other sample heights", runs.root)
        # The same values with an entry that names the request do not turn this run into the other one.
        runs.discovery.run["observation"]["height_request"] = {"sha256": gate.text_sha256(runs.path),
                                                               "additional_heights_m": request["additional_heights_m"]}
        runs.discovery.write()
        self.refuse("heights of a request, which are not registered", runs.root)

    def test_requested_heights_never_pass_as_registered(self):
        root = Runs(self.folder / "runs").write()
        with self.assertRaisesRegex(export.ExportError, "not registered"):
            export.report(root / "observation" / STABLE)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(export.main([str(root / "observation" / STABLE)]), 2)
        self.assertIn("not registered", errors.getvalue())

    def test_an_incomplete_folder_is_refused(self):
        root = Runs(self.folder / "runs").write()
        shutil.rmtree(root / "plain")
        self.refuse("not complete", root)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(procedure.main(["check", str(root)]), 2)
        self.assertIn("refused", errors.getvalue())

    def test_changed_baseline_is_refused(self):
        document = export.load(procedure.REGISTRATION)
        document["baseline"]["original"]["files_sha256"][f"{STABLE}.json"] = DIGEST(0)
        path = self.folder / "registration.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        with unittest.mock.patch.object(procedure, "REGISTRATION", path):
            with self.assertRaisesRegex(export.ExportError, "baseline original has changed"):
                procedure.baseline()


def sample_without_original(runs):
    """As ``sample_requested``, at heights that the original lacks. The values are those of the highest original sample."""
    request, last = export.load(runs.path), originals(runs.case_id)["samples"][-1]
    for document in runs.observation.documents:
        added = [last | {"height_m": height} for height in request["additional_heights_m"]]
        document["samples"] = sorted(document["samples"] + added, key=lambda sample: sample["height_m"])
    runs.observation.run["observation"]["height_request"] = {"sha256": gate.text_sha256(runs.path),
                                                             "additional_heights_m": request["additional_heights_m"]}


def interpolated(document, height):
    levels, heights = document["levels"], document["model_heights_m"]
    upper = next(k for k, z in enumerate(heights) if z >= height)
    share = (height - heights[upper - 1]) / (heights[upper] - heights[upper - 1])
    value = lambda field: export.f32(field["min"][upper - 1] + share * (field["min"][upper] - field["min"][upper - 1]))  # noqa: E731
    return {"height_m": height, **{name: value(field) for name, field in levels.items()}}


class OriginalTest(Folder):
    """Derivation and check of a further run of the original. The raw run is a stand-in."""

    def requests(self, *tops):
        return [procedure.request_for(Runs(self.folder / str(top), top=top).write_discovery()) for top in tops]

    def test_the_baseline_is_reused(self):
        self.assertIsNone(procedure.original_registration(self.requests(COVERED, 484.1166076660156)))

    def test_missing_heights_give_one_registration_for_all_requests(self):
        registration = procedure.original_registration(self.requests(COVERED, UNCOVERED, 481.0))
        entry, before = registration["cases"][STABLE], export.load(procedure.baseline() / "registration.json")
        self.assertEqual(entry["highest_particles_m"][-2:], [UNCOVERED, 481.0])
        self.assertEqual(entry["added_since_baseline_m"], [472.3954772949219, 472.8954772949219, UNCOVERED, 481.0])
        self.assertEqual([request["discovery"]["highest_particle_m"] for request in registration["requests"]], [UNCOVERED, 481.0])
        self.assertEqual(entry["above_original_mixing_height_m"], [])
        self.assertEqual(registration["cases"][NEUTRAL]["added_heights_m"], before["cases"][NEUTRAL]["added_heights_m"])
        self.assertLessEqual(before["extends"].items(), registration["extends"].items())
        # The tool that runs the original derives the same lists.
        case, stored = further.original.inputs.case_document(STABLE), originals(STABLE)["model_heights_m"]
        heights = further.registered_heights(registration, case, stored, entry["highest_particles_m"][0])
        self.assertLessEqual({UNCOVERED, 481.0} | samples_of(STABLE), set(heights))

    def test_heights_above_the_layer_are_named(self):
        """The mixing height of the stable case is 484.12 m. Above it neither program reads the density pair for a particle."""
        entry = procedure.original_registration(self.requests(500.0))["cases"][STABLE]
        self.assertEqual(entry["above_original_mixing_height_m"], [500.0])
        self.assertEqual(entry["added_since_baseline_m"], [482.39547729492188, 500.0])

    def test_an_acquired_original_needs_its_raw_run_and_has_to_extend_the_baseline(self):
        with self.assertRaisesRegex(export.ExportError, "needs its raw run"):
            procedure.original_side(self.folder, None, [STABLE])
        registration = procedure.original_registration(self.requests(UNCOVERED))
        for name in registration["extends"]:
            if name.endswith("v3/observation.json"):
                registration["extends"][name] = DIGEST(0)
        folder = self.folder / "further"
        procedure.write(folder / "registration.json", registration)
        procedure.write(folder / "observation.json", {})
        with self.assertRaisesRegex(export.ExportError, "does not extend the baseline"):
            procedure.original_side(folder, self.folder, [STABLE])
        earlier = further.FIXTURE  # v2 is a complete export, but no extension of the baseline
        with self.assertRaisesRegex(export.ExportError, "does not extend the baseline"):
            procedure.original_side(earlier, self.folder, [STABLE])

    def test_an_export_that_does_not_follow_from_its_trace_is_refused(self):
        """The stored v3 files act as an extension of themselves. Each control changes one link of the chain."""
        baseline = procedure.baseline()
        documents, observation = further.check(baseline), export.load(baseline / "observation.json")
        folder, raw = self.folder / "further", self.folder / "raw"
        for name in ("registration.json", "observation.json"):
            procedure.write(folder / name, export.load(baseline / name))
        registration = export.load(folder / "registration.json")
        files = export.load(procedure.REGISTRATION)["baseline"]["original"]["files_sha256"]
        registration["extends"] |= {(baseline / name).relative_to(procedure.ROOT).as_posix(): digest for name, digest in files.items()}
        procedure.write(folder / "registration.json", registration)
        procedure.write(raw / "receipt.json", observation["receipt"])
        trace = raw / STABLE / "observer/trace.txt"
        trace.parent.mkdir(parents=True)
        trace.write_bytes(b"trace")
        digest = observation["receipt"]["cases"][STABLE]["trace_sha256"]

        def outcome(file_digest=digest, rest=digest, changed=None):
            """``changed`` is a height whose sample the trace gives with another density."""
            document = copy.deepcopy(documents[STABLE])
            if changed is not None:
                sample_of(document, changed)["air_density_kg_m3"] = 1.0
            with unittest.mock.patch.object(further, "check", lambda _: documents), \
                    unittest.mock.patch.object(procedure, "file_sha256", lambda _: file_digest), \
                    unittest.mock.patch.object(further, "trace_without", lambda *_: rest), \
                    unittest.mock.patch.object(procedure.original, "reduce_trace", lambda _: None), \
                    unittest.mock.patch.object(procedure.original, "resolve", lambda *_: (document, None)):
                return procedure.original_side(folder, raw, [STABLE])
        self.assertEqual(outcome()[1]["source"], "extension")
        for reason, arguments in {"another trace": {"file_digest": "0"}, "baseline is not reproduced": {"rest": "0"},
                                  "does not follow from its trace": {"changed": COVERED}}.items():
            with self.subTest(reason=reason), self.assertRaisesRegex(export.ExportError, reason):
                outcome(**arguments)
        procedure.write(raw / "receipt.json", observation["receipt"] | {"revision": "0" * 40})
        with self.assertRaisesRegex(export.ExportError, "not that of the original exports"):
            outcome()


def samples_of(case_id):
    return {sample["height_m"] for sample in originals(case_id)["samples"]}


class StoredQualificationTest(Folder):
    """The real runs of the stable case at seed index 0. The stored report follows from them again."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.runs = Path(folder.name)
        with zipfile.ZipFile(EVIDENCE / "evidence.zip") as archive:
            archive.extractall(cls.runs)
        cls.stored = export.load(EVIDENCE / "report-seed-0.json")

    def test_stored_runs_give_the_stored_report(self):
        for adapter, highest in (("mx150", COVERED), ("warp", 483.89630126953125)):
            with self.subTest(adapter=adapter):
                run, = procedure.check([self.runs / adapter / "seed-0"])["runs"]
                self.assertIn(run, self.stored["runs"])
                self.assertEqual(run["additional_heights_m"], [474.3436279296875, highest])
                self.assertEqual([run["gate"][kind][gate.VERTICAL]["status"] for kind in ("discovery", "observation")],
                                 ["not_demonstrated", "equivalent"])
                self.assertFalse(run["is_input_equivalent"])

    def test_the_runs_of_two_adapters_do_not_mix(self):
        for name, reason in (("requests", "another execution than"), ("plain", "seed files differ"),
                             ("discovery", "another execution than"), ("observation", "heights of another request")):
            with self.subTest(name=name):
                root = self.folder / name
                shutil.copytree(self.runs / "mx150/seed-0", root)
                shutil.rmtree(root / name)
                shutil.copytree(self.runs / "warp/seed-0" / name, root / name)
                self.refuse(reason, root)

    def test_no_report_names_a_case_input_equivalent(self):
        for name in ("report-seed-0.json", "report-seed-1.json"):
            report = export.load(EVIDENCE / name)
            self.assertEqual(report["scope"], procedure.SCOPE)
            self.assertEqual(report["procedure_registration_sha256"], gate.text_sha256(procedure.REGISTRATION))
            for run in report["runs"]:
                self.assertFalse(run["is_input_equivalent"])
                self.assertEqual(run["gate"]["observation"][gate.REPRESENTATION]["status"], "not_demonstrated")


if __name__ == "__main__":
    unittest.main()
