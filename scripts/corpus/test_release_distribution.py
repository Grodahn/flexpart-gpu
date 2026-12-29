#!/usr/bin/env python3
"""Equal distribution of the initial turbulent velocities in the #52 gate (#744). Offline: no device, no original run.

The original ensemble is the committed one of #650. The candidate ensemble is drawn here with Python and stands
for no program. It shows what the check accepts and refuses. No real case has a candidate ensemble yet.
"""

import bisect
import hashlib
from pathlib import Path
import random
import struct
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import field_evidence as checker  # noqa: E402
import input_equivalence as gate  # noqa: E402
import release_distribution as distribution  # noqa: E402
import test_field_evidence as base  # noqa: E402

ensemble = distribution.ensemble
FIELD = checker.REPRESENTATION
NAMES = checker.ARTIFACTS[FIELD] + distribution.ARTIFACTS
REGISTRATION = ensemble.load(distribution.FIXED_PATHS[distribution.RULE])
ORIGINAL_TEXT = distribution.FIXED_PATHS[distribution.ORIGINAL].read_text(encoding="utf-8")
SCALES = [line for line in ORIGINAL_TEXT.splitlines() if line.startswith("G ")]


def words(values, form):
    return " ".join(struct.pack(form, value).hex().upper() for value in values)


def ensemble_text(draw, releases=65536, seed=744):
    """An ensemble in the format of the original driver. ``draw(generator)`` gives one normalized number."""
    generator, bounds = random.Random(seed), ensemble.edges()
    lines, products = list(SCALES), [0.0] * 9
    for cell in range(1, len(SCALES) + 1):
        columns = [[draw(generator) for _ in range(releases)] for _ in range(3)]
        pairs = [[a * b for a, b in zip(columns[i], columns[j])] for i, j in ((0, 1), (0, 2), (1, 2))]
        sums = [*map(sum, columns), *(sum(x * x for x in c) for c in columns), *map(sum, pairs),
                *(sum(x * x for x in p) for p in pairs), *(sum(a * b for a, b in zip(c, c[1:])) for c in columns)]
        lines.append(f"E {cell} {releases} {words([max(map(abs, c)) for c in columns], '>f')} {words(sums, '>d')}")
        for k, column in enumerate(columns, 1):
            counts = [0] * ensemble.CLASSES
            for x in column:
                counts[bisect.bisect_right(bounds, x)] += 1
            lines.append(f"EB {cell} {k} " + " ".join(map(str, counts)))
        # The product with an independent number of the first local step has this normal distribution.
        deviation = ensemble.moments()[0] * releases**0.5
        products = [value + generator.gauss(0, deviation) for value in products]
    return "\n".join([*lines, f"F {words(products, '>d')}"]) + "\n"


def limited(generator):
    return max(-3.0, min(3.0, generator.gauss(0, 1)))


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class DistributionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.candidate_text = ensemble_text(limited)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.world = base.Constructed(folder.name)
        self.path = self.world.root / f"{distribution.RECORD}.json"
        self.ensemble_path = self.world.root / f"{distribution.CANDIDATE}.txt"
        self.prepare()

    def prepare(self, states=("a" * 64, "b" * 64)):
        """The complete record: two draws of the case and one ensemble for each program."""
        self.world.write()
        for side, state in zip(("original", "candidate"), states):
            path = self.world.root / f"{side}_resolved.json"
            document = base.load(path)
            document["release_state"]["turbulent_velocity_sha256"] = state
            base.store(path, document)
        self.ensemble_path.write_text(self.candidate_text, encoding="ascii", newline="\n")
        release = {side: base.load(self.world.root / f"{side}_resolved.json") for side in ("original", "candidate")}
        reference, execution = self.world.run["oracle"], release["candidate"]["execution"]
        base.store(self.path, distribution.describe(
            base.CASE, checker.text_sha256(self.world.case_path),
            {"program": "FLEXPART", "revision": reference["pinned_commit"], "environment": "resolute-eccodes-2.34.1",
             "executable_sha256": reference["executable_sha256"], "release_state": release["original"]["release_state"],
             "stream": distribution.ORIGINAL_STREAM},
            {"program": "constructed", "revision": execution["revision"], "executable_sha256": "c" * 64,
             "runtime_adapter": execution["runtime_adapter"], "release_state": release["candidate"]["release_state"],
             "stream": distribution.candidate_stream(REGISTRATION)},
            {distribution.ORIGINAL: distribution.FIXED_PATHS[distribution.ORIGINAL], distribution.CANDIDATE: self.ensemble_path}))
        self.bind()

    def bind(self, fields=checker.FIELDS, names=distribution.ARTIFACTS):
        """Write the record for the current artifacts, with the distribution artifacts ``names``."""
        self.world.bind(fields)
        record = base.load(self.world.record_path)
        for name in names:
            path = distribution.FIXED_PATHS.get(name, self.ensemble_path if name == distribution.CANDIDATE else self.path)
            relative = path.relative_to(self.world.root if path.is_relative_to(self.world.root) else checker.ROOT)
            record["artifacts"][name] = {"path": relative.as_posix(), "sha256": checker.text_sha256(path)}
        base.store(self.world.record_path, record)

    def field(self):
        report = self.world.report()
        return next(field for field in report["fields"] if field["field_id"] == FIELD), report

    def refused(self, status, reason):
        field, report = self.field()
        self.assertEqual(field["status"], status, field["detail"])
        self.assertRegex(field["detail"], reason)
        self.assertNotEqual(report["verdict"], gate.VERDICT_EQUIVALENT)
        with self.assertRaises(gate.InputEquivalenceError):
            gate.require_input_equivalent(report)

    def change(self, status, reason, change):
        """Change the distribution record and bind the changed bytes, so only its content can be refused."""
        with self.subTest(reason=reason):
            self.prepare()
            document = base.load(self.path)
            change(document)
            base.store(self.path, document)
            self.bind()
            self.refused(status, reason)

    def replace_ensemble(self, text):
        """Offer another candidate ensemble with the correct hash and the results that were claimed before."""
        self.prepare()
        self.ensemble_path.write_text(text, encoding="ascii", newline="\n")
        document = base.load(self.path)
        document["candidate"]["ensemble_sha256"] = sha(text)
        base.store(self.path, document)
        self.bind()


class AcceptedTest(DistributionTest):
    def test_two_draws_that_meet_the_rule_are_equal_in_distribution(self):
        field, report = self.field()
        self.assertEqual(field["status"], "equivalent", field["detail"])
        self.assertIn("EQUAL IN DISTRIBUTION, not in bits", field["detail"])
        self.assertIn("EQUAL IN DISTRIBUTION, not in bits", gate.render_summary(report))
        self.assertNotIn("same turbulent state", field["detail"])
        with self.assertRaisesRegex(gate.InputEquivalenceError, "without a #53 binding"):
            gate.require_input_equivalent(report)

    def test_the_53_binding_covers_both_ensembles_and_the_rule(self):
        self.assertLessEqual({f"field_evidence.{name}" for name in NAMES}, set(checker.bound_paths(self.world.record_path)))

    def test_without_a_distribution_record_only_equal_bits_count(self):
        self.bind(names=())
        self.refused("not_demonstrated", "start with other turbulent velocities")

    def test_only_the_initial_velocities_change_their_rule(self):
        """Every other field has the same status and text with and without the distribution record."""
        _, after = self.field()
        self.bind(names=())
        _, before = self.field()
        for old, new in zip(before["fields"], after["fields"], strict=True):
            if old["field_id"] not in checker.FIELDS:
                self.assertEqual(old, new)
            elif old["field_id"] != FIELD:
                # The text starts with the hash of the evidence record, which differs.
                self.assertEqual((old["status"], old["detail"].split(": ", 1)[1]), (new["status"], new["detail"].split(": ", 1)[1]))


class RefusedTest(DistributionTest):
    def test_the_record_serves_no_other_field(self):
        for field in checker.FIELDS:
            if field != FIELD:
                with self.subTest(field=field):
                    self.bind([field])
                    self.refused("integrity_error", "artifacts that no named field uses")

    def test_a_missing_part(self):
        for name in distribution.ARTIFACTS:
            with self.subTest(name=name):
                self.bind(names=[other for other in distribution.ARTIFACTS if other != name])
                self.refused("not_demonstrated", f"has no {name}")
        for side in ("original", "candidate"):
            self.change("integrity_error", f"required property '{side}'|{side}", lambda d, s=side: d.pop(s))

    def test_another_case_revision_program_or_stream(self):
        for reason, change in (
            ("another case", lambda d: d.update(case_id="PBL-NEUTRAL-005-R2")),
            ("another case", lambda d: d.update(case_sha256="0" * 64)),
            ("another original", lambda d: d["original"].update(revision="0" * 40)),
            ("another original", lambda d: d["original"].update(environment="another-environment")),
            ("another original", lambda d: d["original"].update(executable_sha256="0" * 64)),
            ("another candidate revision", lambda d: d["candidate"].update(revision="other")),
            ("another candidate revision or adapter", lambda d: d["candidate"].update(runtime_adapter="other")),
            ("candidate: another random stream", lambda d: d["candidate"].update(stream=d["original"]["stream"])),
            ("candidate: another random stream", lambda d: d["candidate"]["stream"]["seed"].__setitem__(0, 1)),
            ("original: another random stream", lambda d: d["original"]["stream"].update(seed=[1])),
            ("original: .*another release state", lambda d: d["original"]["release_state"].update(count=999)),
            ("candidate: .*another release state",
             lambda d: d["candidate"]["release_state"].update(turbulent_velocity_sha256="0" * 64)),
        ):
            self.change("integrity_error", reason, change)

    def test_changed_limits(self):
        for key, value in (("family_false_alarm", 1e-6), ("tests", 284), ("particles_per_cell", 1000), ("cells", 1),
                           ("largest_normalized", 9.0), ("registration_sha256", "0" * 64)):
            self.change("integrity_error", "other metrics or limits", lambda d, k=key, v=value: d["rule"].update({k: v}))
        own = self.world.root / "own-rule.json"
        self.prepare()
        own.write_bytes(distribution.FIXED_PATHS[distribution.RULE].read_bytes())
        self.world.edit("record", lambda r: r["artifacts"][distribution.RULE].update(path=own.name))
        self.refused("integrity_error", "not the registered file")

    def test_a_claimed_result_does_not_count(self):
        self.change("integrity_error", "unknown property", lambda d: d.update(status="equivalent"))
        self.change("integrity_error", "candidate: the recorded results", lambda d: d["candidate"]["results"]["smallest_p"].update(p=0.5))
        self.replace_ensemble(ensemble_text(lambda generator: 1.05 * limited(generator)))
        self.refused("integrity_error", "candidate: the recorded results are not those of the ensemble")

    def test_an_ensemble_that_does_not_meet_the_rule(self):
        for reason, draw in (("candidate: the ensemble does not meet the rule", lambda generator: 0.0),
                             ("cells outside the range", lambda generator: 1.05 * limited(generator))):
            with self.subTest(reason=reason):
                self.replace_ensemble(ensemble_text(draw))
                document = base.load(self.path)
                verdict, _ = distribution.results(REGISTRATION, self.ensemble_path, ensemble.read_original(
                    distribution.FIXED_PATHS[distribution.ORIGINAL])["G"], ensemble.require)
                document["candidate"]["results"] = verdict
                base.store(self.path, document)
                self.bind()
                self.refused("not_demonstrated", reason)

    def test_a_smaller_or_incomplete_ensemble(self):
        self.replace_ensemble(ensemble_text(limited, releases=1000))
        self.refused("not_demonstrated", "candidate: cell 1 has 1000 releases instead of 65536")
        lines = self.candidate_text.splitlines()
        for reason, kept in (("not all registered cells", [x for x in lines if x.split()[:2] not in (["E", "15"], ["EB", "15"])]),
                             ("no complete class counts", [x for x in lines if not x.startswith("EB 3 3")]),
                             ("other profiles, heights or sigmas", [x for x in lines if not x.startswith("G 2 ")]),
                             ("first local step are missing", [x for x in lines if not x.startswith("F ")])):
            with self.subTest(reason=reason):
                self.replace_ensemble("\n".join(kept) + "\n")
                self.refused("not_demonstrated", f"candidate: .*{reason}")

    def test_values_that_are_not_finite(self):
        lines = self.candidate_text.splitlines()
        for kind, column, value in (("E", 3, float("nan")), ("E", 6, float("nan")), ("E", 12, float("inf")), ("F", 1, float("nan"))):
            with self.subTest(kind=kind, column=column):
                row = next(i for i, line in enumerate(lines) if line.startswith(f"{kind} "))
                fields = lines[row].split()
                fields[column] = words([value], ">f" if (kind, column) == ("E", 3) else ">d")
                self.replace_ensemble("\n".join([*lines[:row], " ".join(fields), *lines[row + 1:]]) + "\n")
                self.refused("integrity_error", "nonfinite")

    def test_an_ensemble_that_cannot_be_read(self):
        for text in ("", "no ensemble\n", self.candidate_text.replace("E 2 ", "E 1 ", 1)):
            with self.subTest(text=text[:20]):
                self.replace_ensemble(text)
                self.refused("not_demonstrated" if not text else "integrity_error", "candidate|refused")

    def test_wrong_hash_of_an_ensemble(self):
        self.ensemble_path.write_text(self.candidate_text + "\n", encoding="ascii", newline="\n")
        self.refused("integrity_error", "candidate_release_ensemble has another hash")
        self.change("integrity_error", "candidate: the distribution record names another ensemble",
                    lambda d: d["candidate"].update(ensemble_sha256="0" * 64))

    def test_the_same_numbers_on_both_sides(self):
        original = base.load(self.path)["original"]["results"]
        lines = ORIGINAL_TEXT.splitlines()
        for text in (ORIGINAL_TEXT, "\n".join(x for x in lines if x.split()[0] in ("G", "E", "EB", "F")) + "\n"):
            self.replace_ensemble(text)
            document = base.load(self.path)
            document["candidate"]["results"] = original
            base.store(self.path, document)
            self.bind()
            self.refused("not_demonstrated", "both ensembles hold the same numbers")
        self.prepare(states=("a" * 64, "a" * 64))
        self.refused("not_demonstrated", "start with the same numbers")

    def test_a_program_that_starts_at_rest(self):
        rest = hashlib.sha256(bytes(12 * self.world.case["release"]["particle_count"])).hexdigest()
        for side, states in (("candidate", ("a" * 64, rest)), ("original", (rest, "b" * 64))):
            with self.subTest(side=side):
                self.prepare(states=states)
                self.refused("not_demonstrated", f"{side}: all particles start without turbulent velocity")

    def test_a_release_above_the_mixing_height(self):
        evidence = checker.Evidence(self.world.record_path, self.world.case_path, self.world.options)
        evidence.case = {**evidence.case, "release": {**evidence.case["release"], "geometry": {"z_m": 600.0}}}
        with unittest.mock.patch.object(evidence, "original_values", return_value={"h": 500.0}), \
                self.assertRaisesRegex(checker.Insufficient, "release at 600.0 m is above the mixing height"):
            distribution.check(evidence, checker.bind, checker.show)

    def test_the_other_conditions_of_the_field_stay(self):
        self.world.case["representation_differences"]["known_input_equivalence_limitations"] = [
            {"code": "INITIAL_TURBULENT_STATE", "description": "Open."}]
        base.store(self.world.case_path, self.world.case)
        self.prepare()
        self.refused("not_demonstrated", "open limitations: INITIAL_TURBULENT_STATE")


class RealCasesTest(unittest.TestCase):
    def test_no_committed_record_uses_the_rule_and_the_cases_stay_open(self):
        for case in checker.inputs.CASES:
            path = base.RECORDS / case / "record.json"
            self.assertFalse(set(distribution.ARTIFACTS) & set(base.load(path)["artifacts"]))
            report = gate.evaluate_case_file(checker.ROOT / f"fixtures/corpus/cases/{case}.json", field_evidence=path)
            self.assertEqual(report["verdict"], gate.VERDICT_NOT_DEMONSTRATED)
            self.assertEqual(base.statuses(report)[FIELD], "not_demonstrated")


if __name__ == "__main__":
    unittest.main()
