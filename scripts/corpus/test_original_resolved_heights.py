#!/usr/bin/env python3
"""Offline checks of the further sample heights of the original (#151). No device, no original run.

Every candidate here is constructed from the original (``synthetic_candidate``). It shows what the gate reads and
refuses, and nothing about the candidate program.
"""

import copy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import density_pair  # noqa: E402
import field_evidence as gate  # noqa: E402
import original_resolved_heights as further  # noqa: E402
import original_resolved_inputs as original  # noqa: E402
from test_original_resolved_inputs import evaluate, synthetic_candidate, trace  # noqa: E402

CASE, OTHER = "PBL-STABLE-004-R2", "PBL-NEUTRAL-005-R2"
FOLDER = further.FIXTURE.name
MISSING = dict(zip(further.CASES, ((1, 21), (3, 39), (4, 43))))
REGISTRATION = further.load(further.FIXTURE / "registration.json")


def stored(folder, name):
    return further.load(folder / f"{name}.json")


def candidate(case_id, document):
    return synthetic_candidate(case_id, document, heights=document["model_heights_m"])


class Heights(unittest.TestCase):
    def test_registered_lists_follow_from_the_gate_and_the_first_export(self):
        for case_id, (added, required) in MISSING.items():
            entry, first = REGISTRATION["cases"][case_id], stored(further.FIRST, case_id)
            case, tops = original.inputs.case_document(case_id), [first["particles"]["height_m"][1]]
            self.assertEqual(entry["highest_particles_m"], tops)
            self.assertEqual(further.derive(case, first["model_heights_m"], tops), (entry["required_heights_m"], entry["added_heights_m"]))
            self.assertEqual((len(entry["added_heights_m"]), len(entry["required_heights_m"])), (added, required))

    def test_the_gate_misses_these_heights_in_the_first_export(self):
        for case_id, (added, required) in MISSING.items():
            first = stored(further.FIRST, case_id)
            status, detail = evaluate(case_id, candidate(case_id, first))[gate.VERTICAL]
            self.assertEqual(status, "not_demonstrated")
            self.assertIn(f"original: no sample at {added} of {required} required heights", detail)

    def test_a_run_with_other_heights_is_refused(self):
        case, first = original.inputs.case_document(CASE), stored(further.FIRST, CASE)
        heights, top = first["model_heights_m"], first["particles"]["height_m"][1]
        self.assertEqual(len(further.registered_heights(REGISTRATION, case, heights, top)), 24)
        with self.assertRaisesRegex(ValueError, "other highest particle"):
            further.registered_heights(REGISTRATION, case, heights, top + 1)
        with self.assertRaisesRegex(ValueError, "requires other heights"):
            further.registered_heights(REGISTRATION, case, [z + (k == 3) for k, z in enumerate(heights)], top)
        with self.assertRaisesRegex(ValueError, "above the stored heights"):
            further.derive(case, heights, [top, heights[-1] + 1])

    def test_a_higher_candidate_particle_needs_the_heights_of_the_next_observation(self):
        case, first = original.inputs.case_document(CASE), stored(further.FIRST, CASE)
        top, higher = first["particles"]["height_m"][1], 480.0
        required, added = further.derive(case, first["model_heights_m"], [top, higher])
        self.assertIn(higher, added)
        needed = gate.required_heights(first["model_heights_m"], case["release"]["geometry"]["z_m"], higher)
        self.assertLessEqual(needed, {*required})
        self.assertLessEqual({*REGISTRATION["cases"][CASE]["added_heights_m"]}, {*added})

    def test_only_samples_at_added_heights_leave_the_trace(self):
        with tempfile.TemporaryDirectory() as name:
            path, lines = Path(name) / "trace.txt", trace()
            path.write_bytes(b"".join(lines))
            whole = further.trace_without(path, set())
            self.assertEqual(whole, further.hashlib.sha256(b"".join(lines)).hexdigest())
            kept = [line for line in lines if not (line.startswith(b"630:X") and line.split()[3] == b"45")]
            self.assertEqual(len(lines) - len(kept), 15)
            self.assertEqual(further.trace_without(path, {45.0}), further.hashlib.sha256(b"".join(kept)).hexdigest())


class StoredExports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.documents = further.check(further.FIXTURE)
        cls.observation = stored(further.FIXTURE, "observation")

    def test_the_first_tool_keeps_its_own_registration(self):
        self.assertEqual((original.FIXTURE, original.sample_heights, original.check),
                         (further.FIRST, further.first_heights, further.first_check))
        original.check()

    def test_changed_exports_are_refused(self):
        added = REGISTRATION["cases"][CASE]["added_heights_m"][0]
        sample = lambda documents, new: next(s for s in documents[CASE]["samples"] if (s["height_m"] == added) == new)  # noqa: E731
        run = lambda observation: observation["receipt"]["cases"][CASE]  # noqa: E731
        for reason, change in (
            ("other case", lambda d, o: d.update({CASE: d[OTHER]})),
            ("other sample heights", lambda d, o: d[CASE]["samples"].remove(sample(d, True))),
            ("sample of the first export", lambda d, o: sample(d, False).update(air_density_kg_m3=1.0)),
            ("other inputs", lambda d, o: d[CASE]["release_state"].update(turbulent_velocity_sha256="0" * 64)),
            ("another registration", lambda d, o: o["receipt"].update(registration_sha256="0" * 64)),
            ("build or observer", lambda d, o: o["receipt"]["observer_drivers_sha256"].update({"observe_timestep.py": "0" * 64})),
            ("earlier trace", lambda d, o: run(o).update(trace_without_added_samples_sha256="0" * 64)),
            ("particle state", lambda d, o: run(o)["restart_files_sha256"].update(dict.fromkeys(run(o)["restart_files_sha256"], "0" * 64))),
            ("particle state", lambda d, o: run(o).update(trace_without_samples_sha256="0" * 64)),
            ("other observations", lambda d, o: o["cases"][CASE].update(steps_above_mixing_height=1)),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                documents, observation = copy.deepcopy(self.documents), copy.deepcopy(self.observation)
                change(documents, observation)
                further.check(further.FIXTURE, documents, observation)

    def test_the_receipt_names_a_complete_revision_and_complete_hashes(self):
        receipt = lambda observation: observation["receipt"]  # noqa: E731
        run = lambda observation: receipt(observation)["cases"][CASE]  # noqa: E731
        fields = [("complete revision", receipt, "revision", 40), ("hash of its registration", receipt, "registration_sha256", 64)]
        fields += [(f"names no {name}", run, name, 64) for name in ("trace_sha256", "trace_without_added_samples_sha256")]
        for reason, place, name, digits in fields:
            value = place(self.observation)[name]
            self.assertEqual(len(value), digits)
            for wrong in (None, value[:-1], value + "0", value + "\n", value.upper().replace("0", "A"), "g" * digits, int("1" * digits)):
                with self.subTest(name=name, wrong=wrong), self.assertRaisesRegex(ValueError, reason):
                    observation = copy.deepcopy(self.observation)
                    place(observation).pop(name) if wrong is None else place(observation).update({name: wrong})
                    further.check(further.FIXTURE, copy.deepcopy(self.documents), observation)

    def test_the_gate_reads_the_complete_original_side(self):
        """With equal bits and with the rounding rule of #760, which also tests the new samples against the original's own levels."""
        for case_id, (_, required) in MISSING.items():
            for rules in ((), (density_pair.RULE,)):
                results = evaluate(case_id, candidate(case_id, self.documents[case_id]), FOLDER, rules)
                for field, (status, detail) in results.items():
                    self.assertEqual(status, "equivalent", f"{case_id} {field}: {detail}")
                self.assertIn(f"agree{'s' if rules else ''} at {required} heights", results[gate.VERTICAL][1])

    def test_the_gate_refuses_a_removed_height_a_swapped_case_and_a_stale_hash(self):
        for case_id in further.CASES:
            document = self.documents[case_id]
            other = OTHER if case_id == CASE else CASE
            for height in REGISTRATION["cases"][case_id]["required_heights_m"]:
                broken = copy.deepcopy(document)
                broken["samples"] = [s for s in broken["samples"] if s["height_m"] != height]
                status, detail = evaluate(case_id, candidate(case_id, document), broken)[gate.VERTICAL]
                self.assertEqual(status, "not_demonstrated")
                self.assertIn("original: no sample at 1 of", detail)

            def swap(record):
                path = f"fixtures/corpus/{FOLDER}/{other}.json"
                record["artifacts"]["original_resolved"] = {"path": path, "sha256": gate.text_sha256(further.ROOT / path)}

            def stale(record):
                record["artifacts"]["original_resolved"]["sha256"] = gate.text_sha256(further.FIRST / f"{case_id}.json")

            for change, reason in ((swap, "original_resolved belongs to another case"), (stale, "original_resolved has another hash")):
                for status, detail in evaluate(case_id, candidate(case_id, document), FOLDER, change=change).values():
                    self.assertEqual(status, "integrity_error")
                    self.assertIn(reason, detail)

    def test_a_higher_candidate_particle_is_not_covered(self):
        higher = candidate(CASE, self.documents[CASE])
        higher["particles"]["height_m"][1] = 480.0
        status, detail = evaluate(CASE, higher, FOLDER)[gate.VERTICAL]
        self.assertEqual(status, "not_demonstrated")
        self.assertIn("original: no sample at 2 of 21 required heights", detail)


if __name__ == "__main__":
    unittest.main()
