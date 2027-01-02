#!/usr/bin/env python3
"""Release ensembles of a scored pair (#744): which ones the gate accepts, and what it refuses. Offline.

The ensembles of the original are the committed ones. Those of the candidate are drawn with Python and stand for no program.
The runs are synthetic, as in ``test_paired_inputs.py``.
"""
import copy
import functools
import hashlib
import importlib
import json
from pathlib import Path
import random
import shutil
import struct
import sys
import tempfile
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


# Each realization has its own draw.
SEED = 744


def sha(data):
    return hashlib.sha256(data).hexdigest()


@functools.cache
def cell_of(seed, draw=limited):
    """Velocities of the first cell as words."""
    scale, generator = distribution.ensemble.read_original(distribution.FIXED_PATHS[distribution.ORIGINAL])["G"][1], random.Random(seed)
    return [[words(generator, draw, sigma) for sigma in (scale[5], scale[6], 1.0)] for _ in range(65536)]


def words(generator, draw, sigma):
    return struct.pack(">f", draw(generator) * sigma).hex().upper()


def case_of(cell, count):
    """Velocities of the particles of a case with other sigmas, from the same draw."""
    def scaled(word, factor):
        return struct.pack(">f", struct.unpack(">f", bytes.fromhex(word))[0] * factor).hex().upper()
    return [[scaled(u, 0.7), scaled(v, 1.3), w] for u, v, w in cell[:count]]


@functools.cache
def text_of(seed, draw=limited):
    """A complete ensemble whose first cell holds these velocities."""
    return with_cell(ensemble_text(draw, seed=seed), cell_of(seed, draw))


def with_cell(text, cell):
    record = scored.sums(cell, distribution.ensemble.parse_original(text.splitlines())["G"][1])
    values = [*(record["largest"]), *(value for name in ("first", "second", "pair", "squares", "neighbour") for value in record[name])]
    rows = ["E 1 65536 " + " ".join(struct.pack(">f" if i < 3 else ">d", value).hex().upper() for i, value in enumerate(values)),
            *(f"EB 1 {k} " + " ".join(map(str, bins)) for k, bins in enumerate(record["bins"], 1))]
    kept = [line for line in text.splitlines() if not line.startswith(("E 1 ", "EB 1 "))]
    place = next(i for i, line in enumerate(kept) if line.startswith("E "))
    return "\n".join([*kept[:place], *rows, *kept[place:]]) + "\n"


def draws_text(case, cell):
    return "".join(f"{kind} {' '.join(row)}\n" for kind, rows in (("C", case), ("D", cell)) for row in rows)


def write_release(target, receipt, receipt_path, state, texts):
    """What ``corpus-run`` writes to ``target`` beside the run with this ``receipt``. ``texts``: registered and scored ensemble.

    The draws are those of this realization, as its run released them.
    """
    index = receipt["seed_index"]
    cell = cell_of(SEED + index)
    case = case_of(cell, state["count"])
    draws = draws_text(case, cell).encode()
    document = {"schema": "flexpart-gpu.corpus-release-ensembles.v1", "registration_sha256": seeded.text_sha256(seeded.REGISTRATION),
                **{name: receipt[name] for name in ("case_id", "case_sha256", "seed_index", "execution", "build", "adapter")},
                "run_receipt_sha256": field_evidence.text_sha256(receipt_path), "release_state": state,
                "memory": {"capture_peak_bytes": 1, "run_peak_bytes": 1, "available_bytes": 2},
                "draws": {"file": "draws.txt", "sha256": sha(draws)}, "same_draw": scored.same_draw(case, cell),
                "cells": 15, "releases_per_cell": 65536, "ensembles": {}}
    target.mkdir(parents=True, exist_ok=True)
    (target / "draws.txt").write_bytes(draws)
    for name, text, key in zip(("registered", "scored"), texts, (KEY, [KEY[0] + index, KEY[1]])):
        (target / f"{name}.txt").write_bytes(text.encode())
        document["ensembles"][name] = {"file": f"{name}.txt", "sha256": sha(text.encode()),
                                       "stream": {"key": key, "base_counter": COUNTER, "vertical_substeps": 4}}
    (target / "receipt.json").write_text(json.dumps(document), encoding="utf-8", newline="\n")
    return target


class ReleasePairTestCase(pairs.PairTestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = [text_of(SEED + index) for index in range(COUNT + 1)]

    def release(self, member, receipt, folder):
        """The realization 0 repeats the registered key."""
        run = folder / "observation" / CASE
        state = json.loads((run / "resolved_inputs/step_000.json").read_bytes())["release_state"]
        return write_release(folder / "release" / CASE, receipt, run / "run.json", state,
                             (self.texts[0], self.texts[member["seed_index"]]))

    def evidence(self, request):
        def draws(run):
            cell = cell_of(SEED + run.run["seed_index"])
            for document in run.documents:
                state = document["release_state"]
                state["turbulent_velocity_sha256"] = scored.state_sha256(case_of(cell, state["count"]))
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

    def replace(self, text):
        """Another scored ensemble with a matching receipt and record."""
        self.path(scored.SCORED).write_bytes(text.encode())
        self.edit(scored.RECEIPT, lambda d: d["ensembles"]["scored"].update(sha256=sha(text.encode())))
        self.bind(scored.SCORED)

    def draw(self, case, cell, **receipt):
        """Other draws with a matching receipt and record."""
        text = draws_text(case, cell).encode()
        self.path(scored.DRAWS).write_bytes(text)
        self.edit(scored.RECEIPT, lambda d: d.update(draws={"file": "draws.txt", "sha256": sha(text)}, **receipt))
        self.bind(scored.DRAWS)

    def found(self, producers=True):
        return field_evidence.evaluate(self.record, CASE_PATH, ORACLE_DIR, self.producers if producers else None)[FIELD]

    def refuse(self, reason, status="integrity_error"):
        found = self.found()
        self.assertEqual(found[0], status, found)
        self.assertIn(reason, found[1])


class ScoredReleaseTest(ReleasePairTestCase):
    def test_scored_pairs_with_a_complete_record_are_equivalent(self):
        self.pair()
        self.assertEqual(len(self.reports), COUNT)
        for number, report in enumerate(self.reports.values()):
            self.assertEqual(report["verdict"], input_equivalence.VERDICT_EQUIVALENT, report["fields"])
            detail, = (field["detail"] for field in report["fields"] if field["field_id"] == FIELD)
            self.assertIn("EQUAL IN DISTRIBUTION, not in bits", detail)
            self.assertIn(f"original with the identity {number + 1}", detail)
            self.assertIn(f"candidate realization {number}", detail)
            self.assertIn("The 1000 particles of the case are too few to show a small difference", detail)
            self.assertIn("a shift of a mean from 0.22 sigma on only", detail)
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
                ("names other draws", lambda d: d["draws"].update(sha256=other)),
                ("names another comparison", lambda d: d["same_draw"].update(largest_relative_gap=0)),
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
        wide = ensemble_text(lambda generator: 1.02 * limited(generator), seed=746)
        for text, reason in ((with_cell(wide, cell_of(SEED + 1)), "scored candidate: the ensemble does not meet the rule"),
                             (self.texts[1].replace("E 7 65536", "E 7 65535"), "cell 7 has 65535 releases")):
            with self.subTest(reason):
                self.replace(text)
                self.refuse(reason, "not_demonstrated")
        stored = json.loads(seeded.DOCUMENT.read_bytes())["ensembles"]["2"]["rows"]
        scales = [row for row in self.texts[0].splitlines() if row.startswith("G ")]
        rows = "\n".join([*scales, *(row for row in stored if row[0] != "G")]) + "\n"
        self.replace(with_cell(rows, cell_of(SEED + 1)))
        self.refuse("both scored ensembles hold the same numbers", "not_demonstrated")

    def test_scored_ensemble_is_bound_to_the_scored_run(self):
        """Every change has a matching receipt and matching hashes. Only the draws themselves show it."""
        self.pair()
        before = {path: path.read_bytes() for path in self.folder.rglob("*") if path.is_file()}
        own, other = cell_of(SEED + 1), cell_of(SEED + 2)
        case = case_of(own, 1000)
        swapped = [own[1], own[0], *own[2:]]
        later = [*own[:-1], own[-2]]
        for reason, change in (
                # The registered ensemble, and that of a third realization, with the label of this one.
                ("the same numbers, but name two random states", lambda: self.replace(self.texts[0])),
                ("does not hold the draws of its first cell", lambda: self.replace(self.texts[2])),
                # One cell alone is enough to see that both ensembles are not independent.
                ("the same numbers, but name two random states", lambda: self.replace(with_cell(self.texts[0], own))),
                # The draws of the third realization as well.
                ("does not hold the particles that the scored run released",
                 lambda: (self.replace(self.texts[2]), self.draw(case_of(other, 1000), other))),
                ("is another draw than the release of the scored run", lambda: (self.replace(self.texts[2]), self.draw(case, other))),
                ("is another draw than the release of the scored run", lambda: self.draw(case, swapped)),
                # The particles of the case do not reach the last release, but the sums do.
                ("does not hold the draws of its first cell", lambda: self.draw(case, later)),
                ("does not hold the first cell", lambda: self.draw(case, own[:-1])),
                ("does not hold the particles that the scored run released", lambda: self.draw(case[:-1], own)),
                ("unexpected row", lambda: self.draw(case, [[*own[0], "00000000"], *own[1:]]))):
            with self.subTest(reason):
                change()
                self.refuse(reason)
            for path, data in before.items():
                path.write_bytes(data)
        self.assertEqual(self.found()[0], "equivalent")
        self.pair(member=0)
        self.replace(with_cell(self.texts[2], cell_of(SEED)))
        self.refuse("one random state has two ensembles")

    def test_repeated_rows_are_refused(self):
        self.pair()
        zero = "E 1 65536 " + " ".join(["00000000"] * 3 + ["0" * 16] * 15)
        text = self.texts[1]
        for row in ("F " + " ".join(["412E848000000000"] * 9), next(line for line in text.splitlines() if line.startswith("G 3 ")), zero):
            place = f"\n{row.split()[0]} " if row[0] == "F" else "\n" + " ".join(row.split()[:2]) + " "
            with self.subTest(row[:3]):
                self.assertEqual(text.count(place) + text.startswith(place[1:]), 1)
                self.replace(text.replace(place, f"\n{row}{place}", 1))
                self.refuse("repeated row")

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
        # A changed file at the registered place is refused too, whatever it changes.
        document = json.loads(seeded.DOCUMENT.read_bytes())
        document["claim"] += " Changed."
        (self.folder / "other.json").write_text(json.dumps(document), encoding="utf-8")
        self.bind(scored.ORIGINALS)
        with mock.patch.dict(field_evidence.FIXED_PATHS, {scored.ORIGINALS: self.folder / "other.json"}):
            self.refuse("is not the committed document")


class CounterexampleTest(ReleasePairTestCase):
    """False evidence from the review of PR 854, through the whole #52 gate with new #53 bindings."""

    def release(self, member, receipt, folder):
        """Realization 0: a failing row F before the passing one. Realization 1: the registered ensemble with another label."""
        run = folder / "observation" / CASE
        state = json.loads((run / "resolved_inputs/step_000.json").read_bytes())["release_state"]
        passing = self.texts[0]
        hidden = passing.replace("\nF ", "\nF " + " ".join(["412E848000000000"] * 9) + "\nF ")
        return write_release(folder / "release" / CASE, receipt, run / "run.json", state, (passing, [hidden, passing][member["seed_index"]]))

    def test_hidden_row_and_wrong_label_are_refused(self):
        self.pair()
        for report, reason in zip(self.reports.values(), ("repeated row: F", "the same numbers, but name two random states"), strict=True):
            self.assertEqual(report["verdict"], input_equivalence.VERDICT_INTEGRITY_ERROR)
            field, = (field for field in report["fields"] if field["field_id"] == FIELD)
            self.assertIn(reason, field["detail"])


class ExchangedIdentitiesTest(ReleasePairTestCase):
    """The committed document with the rows of the identities 1 and 2 exchanged, through the whole #52 gate."""

    def setUp(self):
        (ROOT / "target").mkdir(exist_ok=True)
        folder = tempfile.TemporaryDirectory(dir=ROOT / "target")
        self.addCleanup(folder.cleanup)
        document = json.loads(seeded.DOCUMENT.read_bytes())
        one, two = (document["ensembles"][name] for name in "12")
        one["rows"], two["rows"] = two["rows"], one["rows"]
        seeded.check_document(document)  # Its own entries show nothing.
        path = Path(folder.name) / "exchanged.json"
        path.write_text(json.dumps(document), encoding="utf-8")
        # The gate loads the modules by their short names.
        gate = importlib.import_module("field_evidence")
        for paths in (scored.FIXED_PATHS, field_evidence.FIXED_PATHS, gate.FIXED_PATHS):
            patch = mock.patch.dict(paths, {scored.ORIGINALS: path})
            patch.start()
            self.addCleanup(patch.stop)
        super().setUp()

    def test_exchanged_identities_of_the_original_are_refused(self):
        self.pair()
        for report in self.reports.values():
            self.assertEqual(report["verdict"], input_equivalence.VERDICT_INTEGRITY_ERROR)
            field, = (field for field in report["fields"] if field["field_id"] == FIELD)
            self.assertIn(f"{scored.ORIGINALS} is not the committed document", field["detail"])


class SameDrawTest(unittest.TestCase):
    """The rules of ``same_draw`` in ``src/bin/corpus-run/release_ensemble.rs``."""

    def test_only_the_same_draw_is_accepted(self):
        cell = cell_of(SEED)[:100]
        case = case_of(cell, 10)
        found = scored.same_draw(case, cell)
        self.assertEqual(found["particles"], 10)
        for ratio, factor in zip(found["sigma_ratio_u_v"], (0.7, 1.3)):
            self.assertAlmostEqual(ratio, factor, places=6)

        def moved(particle, component, bits):
            changed = copy.deepcopy(case)
            changed[particle][component] = f"{int(changed[particle][component], 16) + bits:08X}"
            return changed
        for name, other in (("one bit of w", moved(3, 2, 1)), ("u", moved(4, 0, 200)), ("v", moved(5, 1, 200)), ("order", case[::-1]),
                            ("at rest", [["00000000"] * 3] * 10), ("nobody", []), ("too many", cell + cell[:1]),
                            ("opposite", [[f"{int(u, 16) ^ 1 << 31:08X}", v, w] for u, v, w in case])):
            with self.subTest(name):
                self.assertIsNone(scored.same_draw(other, cell))
        self.assertIsNotNone(scored.same_draw(moved(4, 0, 1), cell))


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
