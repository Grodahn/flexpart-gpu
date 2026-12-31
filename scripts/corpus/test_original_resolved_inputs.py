#!/usr/bin/env python3
"""Offline checks of the resolved inputs of the original (#151). No device, no original run."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import field_evidence as checker  # noqa: E402
import original_resolved_inputs as original  # noqa: E402

ROOT = original.ROOT
CASE = "PBL-STABLE-004-R2"
RECEIPT = {"observer_executable_sha256": "d" * 64, "cases": {CASE: {"run_manifest_sha256": "e" * 64}}}


def small_case():
    case = original.inputs.case_document(CASE)
    case["release"]["particle_count"] = 2
    case["integration"]["total_s"] = 600
    case["domain"]["wind_heights_m"] = [50, 100]
    return case


def trace():
    """A constructed trace of two particles, two outer steps and 2 x 2 x 3 cells."""
    column = "5 -3 0 1.25 -0.125"
    lines = ["630:G 2 2 3 10 20 0 -90 1 5"] + [f"630:H {k} {z}" for k, z in ((1, 0), (2, 40), (3, 200))]
    for analysis in (1, 2):
        for row in (0, 1):
            for col in (0, 1):
                lines.append(f"630:C {analysis} {col} {row} 0.25 0.5 0 484")
                lines += [f"630:V {analysis} {col} {row} {k} {column}" for k in (1, 2, 3)]
    heights = original.sample_heights(small_case(), [0.0, 40.0, 200.0], 60.0)
    lines += [f"630:X {p} {t} {z:.9g} {column}" for p in range(1, 6) for t in original.SPREAD_TIMES_S for z in heights]
    lines += [f"630:I {j} 0 1 5 50 0.5 0.25 1 0.75 0.75 484" for j in (1, 2)]
    for t in (0, 300):
        lines.append(f"630:M {t} 0 10800 1 2")
        for j in (1, 2):
            lines += [f"630:L {j} {t} 1 50 484 {column}", f"630:F {j} 60", f"630:E {j} {t} 1.0{j} 4.9 55 F"]
    return [line.encode() + b"\n" for line in lines]


def without(tag, lines):
    index = next(k for k, line in enumerate(lines) if line.startswith(b"630:" + tag))
    return lines[:index] + lines[index + 1:]


class Reduction(unittest.TestCase):
    def resolve(self, lines):
        case = small_case()
        with unittest.mock.patch.object(original.inputs, "case_document", lambda _: case):
            return original.resolve(CASE, original.reduce_trace(lines), RECEIPT)

    def test_complete_trace_gives_the_registered_form(self):
        document, beside = self.resolve(trace())
        schema = json.loads(original.SCHEMA.read_text(encoding="utf-8"))
        original.schemas._validate_node(schema, schema, document, "document")
        self.assertEqual(document["surface"]["mixing_height_m"], {"cells": 8, "min": [484.0], "max": [484.0]})
        self.assertEqual(document["particles"]["height_m"], [50.0, 60.0])  # 60 m occurs only inside a local step
        self.assertEqual(document["particles"]["lat_deg"], [8.0, 10.0])
        self.assertEqual([s["height_m"] for s in document["samples"]], [0.0, 20.0, 40.0, 45.0, 50.0, 55.0, 60.0])
        self.assertEqual(beside["local_steps"], 4)

    def test_release_hash_uses_the_velocity_in_metres_per_second(self):
        document, beside = self.resolve(trace())
        self.assertEqual(document["release_state"]["turbulent_velocity_sha256"], original.words_sha256([(0.5, 0.25, 0.75)] * 2))
        self.assertEqual(beside["release_state"]["stored_words_sha256"], original.words_sha256([(0.5, 0.25, 1.0)] * 2))

    def test_incomplete_or_changed_trace_is_refused(self):
        for tag, reason in ((b"C", "missing cells"), (b"V", "missing cells"), (b"H", "missing cells"), (b"I", "missing particles"),
                            (b"E", "missing particles"), (b"M", "missing particles"), (b"X", "other samples"), (b"G", "no grid")):
            with self.subTest(tag=tag), self.assertRaisesRegex(ValueError, reason):
                self.resolve(without(tag, trace()))
        for old, new, reason in ((b"630:L 1 0 1 50 484 5 ", b"630:L 1 0 1 50 484 5.000001 ", "sampler differs"),
                                 (b"630:M 300 0 10800", b"630:M 300 10800 21600", "analyses changes"),
                                 (b"630:V 1 0 0 1 5", b"630:V 1 0 0 1 NaN", "not finite"),
                                 (b"55 F", b"55 T", "left the domain")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                self.resolve([line.replace(old, new) for line in trace()])


class Observation(unittest.TestCase):
    @staticmethod
    def execute(changed):
        """Stand-in for the six runs. ``changed`` names the run that deviates."""
        def run(case, name, context, sampling):
            folder = context["output"] / case / name / "output"
            folder.mkdir(parents=True)
            (folder.parent / "trace.txt").write_bytes(b"".join(trace()))
            if original.RUNS[name][1]:
                (folder / "restart_20240101000500").write_bytes(b"state" if name != changed else b"State")
            return ("other" if name == changed else "trace"), ("other" if name == changed else "particles")
        return run

    def observe(self, changed):
        manifest = {"oracle": {"executable_sha256": "a"}}
        with tempfile.TemporaryDirectory() as folder, \
                unittest.mock.patch.object(original, "execute", self.execute(changed)), \
                unittest.mock.patch.object(original.observer, "archived_inputs", lambda *a: (None, Path("weather"), {}, {}, manifest)), \
                unittest.mock.patch.object(original.observer, "sha", lambda path: path.read_bytes().hex() if path.exists() else "m"):
            context = {"output": Path(folder), "caches": None, "build": {"oracle_executable_sha256": "a"}}
            return original.observe_case(CASE, Path("run.archive"), context)

    def test_a_changed_bit_or_trace_stops_the_observation(self):
        self.assertEqual(self.observe(None)["trace_sha256"], "trace")
        for changed, reason in (("repeat", "traces differ"), ("probe", "sampling changes"), ("control-pristine", "changes the particle state")):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, reason):
                self.observe(changed)


def synthetic_candidate(case_id, document, heights=None):
    """A constructed candidate that mirrors the original. It exists only in tests and proves nothing about the program.

    It stores the wind heights of the case, or with ``heights`` the levels of the original at these heights.
    """
    case, candidate = original.inputs.case_document(case_id), copy.deepcopy(document)
    grid = {key: case["domain"][key] for key in ("nx", "ny", "dx_deg", "dy_deg", "xlon0_deg", "ylat0_deg")}
    stored = heights or case["domain"]["wind_heights_m"]
    candidate.update(side="candidate", grid={**grid, "horizontal_ref": "geographic_lon_lat_degrees"}, model_heights_m=stored)
    candidate["execution"] = {"program": "corpus-run", "revision": "SYNTHETIC-TEST-CANDIDATE", "executable_sha256": "a" * 64, "runtime_adapter": "none",
                              "physics_profile_sha256": checker.text_sha256(ROOT / case["candidate_physics_profile"]["manifest_path"])}
    for field in (*candidate["surface"].values(), *candidate["levels"].values()):
        field["cells"] = grid["nx"] * grid["ny"] * len(candidate["analysis_times_s"])
    if heights is None:
        for field in candidate["levels"].values():
            field["min"] = field["max"] = field["max"][:1] * len(stored)
    for sample in candidate["samples"]:
        sample.update({key: case["wind"][key] for key in checker.WIND})
    return candidate


def evaluate(case_id, candidate, side="original-resolved-151-v1", rules=(), change=lambda record: None):
    """The #673 checker. ``side`` is the folder of the stored original or a changed document, whose own hash is bound then.

    ``change`` edits the record before it is used.
    """
    with tempfile.TemporaryDirectory() as name:
        folder, fixture = Path(name), "fixtures/corpus"
        paths = {"original_run": f"{fixture}/field-evidence-673-v1/{case_id}/original-run-manifest.json",
                 "comparison_rule": "fixtures/turbulence/convective-pbl-63-v1/registration.json"}
        paths |= {rule: checker.FIXED_PATHS[rule].relative_to(ROOT).as_posix() for rule in rules}
        written = {"candidate_resolved": candidate} if candidate else {}
        if isinstance(side, str):
            paths["original_resolved"] = f"{fixture}/{side}/{case_id}.json"
        else:
            written["original_resolved"] = side
        record = checker.make_record(case_id, [checker.DOMAIN, checker.VERTICAL], paths)
        for artifact, document in written.items():
            path = folder / f"{artifact}.json"
            path.write_text(json.dumps(document), encoding="utf-8", newline="\n")
            record["artifacts"][artifact] = {"path": path.name, "sha256": checker.text_sha256(path)}
        change(record)
        (folder / "record.json").write_text(json.dumps(record), encoding="utf-8")
        return checker.evaluate(folder / "record.json", ROOT / f"{fixture}/cases/{case_id}.json", ROOT / f"{fixture}/fortran/{case_id}")


class StoredExports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.documents = original.check()
        cls.observation = original.load(original.FIXTURE / "observation.json")

    def test_receipt_names_the_committed_drivers(self):
        drivers = {path.name: original.inputs.text_sha256(path) for path in original.SOURCES}
        self.assertEqual(self.observation["receipt"]["observer_drivers_sha256"], drivers)

    def test_foreign_or_changed_files_are_refused(self):
        def swap(documents, _):
            documents[CASE] = documents["PBL-NEUTRAL-005-R2"]
        for reason, change in (
            ("other case", swap),
            ("other case", lambda d, o: d[CASE].update(case_sha256="0" * 64)),
            ("other original run", lambda d, o: d[CASE]["execution"].update(run_manifest_sha256="0" * 64)),
            ("other observer", lambda d, o: d[CASE]["execution"].update(observer_executable_sha256="0" * 64)),
            ("other original", lambda d, o: o["receipt"].update(reference_revision="0" * 40)),
            ("missing particle states", lambda d, o: o["receipt"]["cases"][CASE]["restart_files_sha256"].popitem()),
            ("other local steps", lambda d, o: o["cases"][CASE].update(local_steps=1)),
            ("mixing_height_m differs", lambda d, o: d[CASE]["surface"]["mixing_height_m"].update(max=[485.0])),
            ("other u_m_s", lambda d, o: d[CASE]["samples"][3].update(u_m_s=4.9)),
            ("other sample heights", lambda d, o: d[CASE]["samples"].pop()),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                documents, observation = copy.deepcopy(self.documents), copy.deepcopy(self.observation)
                change(documents, observation)
                original.check(documents, observation)

    def test_one_side_alone_demonstrates_nothing(self):
        for case_id in original.inputs.CASES:
            for status, detail in evaluate(case_id, None).values():
                self.assertEqual(status, "not_demonstrated")
                self.assertIn("the record has no candidate_resolved", detail)

    def test_original_side_meets_the_requirements_of_the_checker(self):
        for case_id in original.inputs.CASES:
            for field, (status, detail) in evaluate(case_id, synthetic_candidate(case_id, self.documents[case_id])).items():
                self.assertEqual(status, "equivalent", f"{case_id} {field}: {detail}")


if __name__ == "__main__":
    unittest.main()
