#!/usr/bin/env python3
"""Tests of candidate_export.py (#520, #151). No device. The runs here are built from the stored original."""
import contextlib
import copy
import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import unittest.mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import candidate_export as export  # noqa: E402
import r2_vertical_sampling  # noqa: E402

gate, ROOT = export.gate, export.ROOT
EVIDENCE = export.REGISTRATION.parent
CASES = ("PBL-STABLE-004-R2", "PBL-NEUTRAL-005-R2", "PBL-UNSTABLE-006-R2")
EXECUTION = {"program": "corpus-run", "revision": "abc123", "executable_sha256": "a" * 64, "runtime_adapter": "test adapter"}


def next_word(value):
    return struct.unpack("<f", struct.pack("<i", struct.unpack("<i", struct.pack("<f", value))[0] + 1))[0]


class Run:
    """A complete folder of a candidate that reads the words of the original at every height."""

    def __init__(self, folder, case_id):
        self.folder, registered = Path(folder), export.registration()
        case, entry = export.load(ROOT / f"fixtures/corpus/cases/{case_id}.json"), registered["cases"][case_id]
        original = export.load(ROOT / f"fixtures/corpus/original-resolved-151-v2/{case_id}.json")
        profile = case["candidate_physics_profile"]["manifest_path"]
        execution = EXECUTION | {"physics_profile_sha256": gate.text_sha256(ROOT / profile)}
        domain, count, steps = case["domain"], case["release"]["particle_count"], case["integration"]["steps"]
        grid = {key: domain[key] for key in ("nx", "ny", "dx_deg", "dy_deg", "xlon0_deg", "ylat0_deg")}
        grid = {key: value if isinstance(value, int) else export.f32(value) for key, value in grid.items()}
        document = copy.deepcopy(original) | {"side": "candidate", "execution": execution,
                                              "grid": grid | {"horizontal_ref": domain["horizontal_ref"]}}
        for field in (*document["surface"].values(), *document["levels"].values()):
            field["cells"] = domain["nx"] * domain["ny"] * 2
        at = {sample["height_m"]: sample for sample in original["samples"]}
        document["samples"] = [at[height] for height in entry["sample_heights_m"]]
        document["particles"] = {"count": count, "lon_deg": [10.0, 10.25], "lat_deg": [9.75, 10.0], "height_m": [0.5, 400.0]}
        document["release_state"]["turbulent_velocity_sha256"] = hashlib.sha256(bytes(12 * count)).hexdigest()
        self.documents = [copy.deepcopy(document) for _ in range(steps)]
        self.seed = {"case_id": case_id, "seed_index": 0, "execution_path": "canonical-forward-timestep",
                     "candidate_revision": execution["revision"], "adapter": execution["runtime_adapter"],
                     "active_particles": count, "budget_status": "closed"}
        steps_of_case = {"timestep_s": case["integration"]["dt_s"], "steps": steps, "vertical_substeps": 4}
        build = {"sources_sha256": "b" * 64, "profile": "release", "opt_level": "3", "target": "test", "features": ["eccodes"],
                 "rustflags": "", "rustc": "rustc test"}
        self.run = {"schema": "flexpart-gpu.corpus-canonical-run.v2", "case_id": case_id, "case_sha256": entry["case_sha256"], "seed_index": 0,
                    "execution_path": "canonical-forward-timestep", "execution": execution,
                    "registration_sha256": gate.text_sha256(export.REGISTRATION),
                    "dataset": {"id": entry["dataset_id"], "dataset_sha256": entry["dataset_sha256"]},
                    "build": build, "integration": steps_of_case, "adapter": {"name": "test adapter"}, "physics_profile": {"path": "p"},
                    "route_registration_sha256": gate.text_sha256(export.route.REGISTRATION), "plan": {"resources": []},
                    "particle_words_sha256": "d" * 64, "ledger_sha256": "e" * 64, "philox_counters": [[step, 0, 0, 0] for step in range(steps + 1)],
                    "observation": {"steps": [{"step": step, "time_s": step * 300, "particles": count} for step in range(steps)]}}

    def first_version(self):
        """The same run with the receipt of version 1, which named neither build nor integration."""
        for name in ("build", "integration", "route_registration_sha256"):
            del self.run[name]
        self.run |= {"schema": export.FIRST_RECEIPT_SCHEMA, "transport_steps": len(self.documents)}
        return self

    def write(self):
        """All files, with their true hashes, so that only the content can be refused."""
        files = {"seed_000.json": self.seed}
        files |= {f"resolved_inputs/step_{step:03}.json": item for step, item in enumerate(self.documents)}
        (self.folder / "resolved_inputs").mkdir(parents=True, exist_ok=True)
        self.run["files"] = {}
        for name, content in files.items():
            data = json.dumps(content).encode()
            (self.folder / name).write_bytes(data)
            self.run["files"][name] = hashlib.sha256(data).hexdigest()
        (self.folder / "run.json").write_text(json.dumps(self.run), encoding="utf-8")
        return self.folder


class CandidateExportTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def new(self, name="run", case_id=CASES[0]):
        return Run(self.folder / name, case_id)

    def test_registered_heights_are_those_that_the_gate_requires(self):
        for case_id, entry in export.registration()["cases"].items():
            original = export.load(ROOT / f"fixtures/corpus/original-resolved-151-v2/{case_id}.json")
            required = gate.required_heights(original["model_heights_m"], 50.0, entry["original_top_m"])
            self.assertEqual(entry["sample_heights_m"], sorted(required))
            self.assertEqual(entry["original_top_m"], original["particles"]["height_m"][1])

    def test_the_words_of_the_original_leave_only_the_representation_open(self):
        for case_id in CASES:
            with self.subTest(case=case_id):
                result = export.report(self.new(case_id, case_id).write())
                statuses = {field: item["status"] for field, item in result["fields"].items()}
                self.assertEqual(statuses, dict.fromkeys(gate.FIELDS, "equivalent") | {gate.REPRESENTATION: "not_demonstrated"},
                                 result["fields"])
                self.assertIn("open limitations", result["fields"][gate.REPRESENTATION]["detail"])
                self.assertFalse(result["is_input_equivalent"])

    def test_one_step_with_another_value_decides_the_field(self):
        run = self.new()
        sample = next(sample for sample in run.documents[7]["samples"] if sample["height_m"] == 50.0)
        sample["u_m_s"] = export.f32(sample["u_m_s"] * (1 + 1e-5))
        result = export.report(run.write())
        self.assertEqual(result["different_documents"], 2)
        for field in (gate.CANDIDATE, gate.VERTICAL):
            self.assertEqual((result["fields"][field]["status"], result["fields"][field]["steps_equivalent"]), ("not_demonstrated", 11))
        self.assertEqual(result["fields"][gate.DOMAIN]["status"], "equivalent")

    def test_a_higher_particle_leaves_the_vertical_check_open(self):
        run = self.new()
        for document in run.documents:
            document["particles"]["height_m"][1] = 470.0
        result = export.report(run.write())["fields"]
        self.assertEqual(result[gate.VERTICAL]["status"], "not_demonstrated")
        self.assertRegex(result[gate.VERTICAL]["detail"], "no sample at")
        self.assertEqual(result[gate.CANDIDATE]["status"], "equivalent")

    def test_an_incomplete_or_foreign_export_is_refused(self):
        def each(change):
            return lambda run: [change(document) for document in run.documents]
        controls = {
            "no registered canonical run": lambda r: r.run.update(case_id="WIND-UNI-002"),
            "names neither build nor integration": lambda r: r.run.update(schema="flexpart-gpu.corpus-canonical-run.v3"),
            "other fields: .'build'.": lambda r: r.run.pop("build"),
            "the build is not identified": lambda r: r.run["build"].update(sources_sha256=""),
            "needs a release build": lambda r: r.run["build"].update(profile="debug"),
            "another integration than the case": lambda r: r.run["integration"].update(steps=11),
            "another registration of the route": lambda r: r.run.update(route_registration_sha256="0" * 64),
            "another version of the case": lambda r: r.run.update(case_sha256="0" * 64),
            "another dataset": lambda r: r.run["dataset"].update(dataset_sha256="0" * 64),
            "another registration": lambda r: r.run.update(registration_sha256="0" * 64),
            "another route": lambda r: r.run.update(execution_path="legacy-diagnostic-timestep"),
            "not identified": lambda r: r.run["execution"].update(revision=""),
            "one document for each step": lambda r: r.documents.pop(),
            "the seed file belongs": lambda r: r.seed.update(adapter="another adapter"),
            "lost particles": lambda r: r.seed.update(active_particles=999),
            "another number of steps": lambda r: r.run["philox_counters"].pop(),
            "not every step was observed": lambda r: r.run["observation"]["steps"][3].update(particles=999),
            "step_004.json belongs to another execution": lambda r: r.documents[4]["execution"].update(executable_sha256="b" * 64),
            "step_000.json belongs to another case": each(lambda d: d.update(case_id=CASES[1])),
            "other sample heights": lambda r: r.documents[2]["samples"].pop(),
            "not binary32": lambda r: r.documents[5]["samples"][1].update(u_m_s=5.1),
            "more than the samples": lambda r: r.documents[6]["surface"]["mixing_height_m"].update(max=[500.0]),
        }
        for index, (reason, change) in enumerate(controls.items()):
            with self.subTest(reason=reason):
                run = self.new(f"control-{index}")
                change(run)
                with self.assertRaisesRegex(export.ExportError, reason):
                    export.check(run.write())
        folder = self.new("bytes").write()
        path = folder / "resolved_inputs/step_001.json"
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(export.ExportError, "another hash than in the receipt"):
            export.check(folder)
        (folder / "resolved_inputs/step_012.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(export.ExportError, "other files than the receipt names"):
            export.check(folder)
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(export.main([str(self.folder / "missing")]), 2)
        self.assertIn("export refused", errors.getvalue())

    def test_first_receipts_stay_readable_and_are_no_evidence_of_a_scored_run(self):
        run = self.new().first_version()
        folder = run.write()
        before, after = export.report(folder), export.report(self.new("second").write())
        self.assertEqual(before["fields"], after["fields"])
        with self.assertRaisesRegex(export.ExportError, "version 1 is no input evidence"):
            export.write_record(folder, self.folder / "record.json")
        # Its own rules still hold.
        for index, (reason, change) in enumerate((
                ("no canonical run", {"case_id": "WIND-UNI-002"}), ("another version of the case", {"case_sha256": "0" * 64}),
                ("another route", {"execution_path": "legacy-diagnostic-timestep"}), ("another number of steps", {"transport_steps": 11}))):
            other = self.new(f"first-{index}").first_version()
            other.run |= change
            with self.assertRaisesRegex(export.ExportError, reason):
                export.check(other.write())

    def test_record_binds_the_complete_run(self):
        folder, target = self.new().write(), self.folder / "record.json"
        export.write_record(folder, target)
        fixtures = ROOT / "fixtures/corpus"
        judge = lambda: gate.evaluate(target, fixtures / f"cases/{CASES[0]}.json", fixtures / f"fortran/{CASES[0]}")  # noqa: E731
        self.assertEqual({field: status for field, (status, _) in judge().items()},
                         dict.fromkeys(gate.FIELDS, "equivalent") | {gate.REPRESENTATION: "not_demonstrated"})
        labels = set(gate.bound_paths(target))
        self.assertLessEqual({"field_evidence.candidate_receipt", "field_evidence.candidate_resolved", "field_evidence.step_011"}, labels)
        with self.assertRaisesRegex(export.ExportError, "exists"):
            export.write_record(folder, target)
        with self.assertRaisesRegex(export.ExportError, "neither below the record nor in the repository"):
            export.write_record(folder, self.folder / "run/other/record.json")
        (folder / "resolved_inputs/step_009.json").write_text("{}", encoding="utf-8")
        self.assertEqual(judge()[gate.VERTICAL][0], "integrity_error")
        self.assertIn("step_009.json is missing or has another hash", judge()[gate.VERTICAL][1])

    def test_changed_rule_file_is_refused(self):
        document = export.registration()
        document["bound_rules"]["fixtures/corpus/surface-wind-rules-151-v1/wind-registration.json"] = "0" * 64
        path = self.folder / "registration.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        with unittest.mock.patch.object(export, "REGISTRATION", path):
            with self.assertRaisesRegex(export.ExportError, "another rule"):
                export.registration()

    def test_a_changed_run_is_not_passive(self):
        run = self.new("observed")
        run.run |= {"plan": {"resources": [{"name": "particles"}, {"name": "observer_winds"}]}, "ledger_sha256": "c" * 64}
        observed = run.write()
        plain = self.folder / "plain"
        plain.mkdir()
        same = copy.deepcopy(run.run) | {"observation": None, "plan": {"resources": [{"name": "particles"}]},
                                         "files": {"seed_000.json": run.run["files"]["seed_000.json"]}}

        def compare(**changes):
            (plain / "run.json").write_text(json.dumps(same | changes), encoding="utf-8")
            export.require_passive(observed, plain)
        compare()
        for reason, changes in {"seed files differ": {"files": {"seed_000.json": "0" * 64}}, "differ in ledger_sha256": {"ledger_sha256": "0" * 64},
                                "differ in philox_counters": {"philox_counters": []}, "the plans differ": {"plan": {"resources": []}},
                                "with and one without": {"observation": {"steps": []}}}.items():
            with self.subTest(reason=reason), self.assertRaisesRegex(export.ExportError, reason):
                compare(**changes)


class StoredEvidenceTest(unittest.TestCase):
    """The real exports of both adapters. The reports follow from them again."""

    def test_stored_exports_give_the_stored_reports(self):
        revisions = set()
        with tempfile.TemporaryDirectory() as folder, zipfile.ZipFile(EVIDENCE / "evidence.zip") as archive:
            archive.extractall(folder)
            for adapter in ("mx150", "warp"):
                root, stored = Path(folder) / adapter, export.load(EVIDENCE / f"report-{adapter}.json")
                self.assertEqual(stored["registration_sha256"], gate.text_sha256(export.REGISTRATION))
                self.assertEqual([run["case_id"] for run in stored["runs"]], list(CASES))
                for run in stored["runs"]:
                    with self.subTest(adapter=adapter, case=run["case_id"]):
                        self.assertEqual(export.report(root / "observed" / run["case_id"]), run)
                        export.require_passive(*(root / kind / run["case_id"] for kind in ("observed", "plain")))
                        self.assertFalse(run["is_input_equivalent"])
                        revisions.add((run["execution"]["revision"], run["execution"]["executable_sha256"]))
        self.assertEqual(len(revisions), 1, "both adapters used one executable")

    def test_v3_original_sampling_gives_the_stored_comparison(self):
        stored = r2_vertical_sampling.load(r2_vertical_sampling.REPORT)
        self.assertEqual(r2_vertical_sampling.compare(raw_run=None), stored)


if __name__ == "__main__":
    unittest.main()
