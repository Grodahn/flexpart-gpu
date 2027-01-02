#!/usr/bin/env python3
"""The registration of the canonical corpus route agrees with the files that it names, and comparisons follow it (#520)."""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import canonical_route as route  # noqa: E402
import compare_corpus  # noqa: E402
import corpus_selection  # noqa: E402

STABLE = "PBL-STABLE-004-R2"


class RegistrationTest(unittest.TestCase):
    def test_registration_names_the_present_cases_and_datasets(self):
        document = route.registration()
        revised = [case for case in corpus_selection.synthetic_cases(corpus_selection.load_index()) if case.startswith("PBL-")]
        self.assertCountEqual(document["cases"], revised)
        for case_id, entry in document["cases"].items():
            with self.subTest(case=case_id):
                self.assertEqual(entry["case_sha256"], route.text_sha256(route.ROOT / f"fixtures/corpus/cases/{case_id}.json"))
                dataset = json.loads(route.dataset_path(case_id).read_text(encoding="utf-8"))
                self.assertEqual(entry["dataset"]["dataset_sha256"], dataset["dataset_sha256"])
                self.assertEqual(corpus_selection.build_features(case_id), "eccodes")
        self.assertEqual(corpus_selection.build_features("WIND-UNI-002"), "")
        route.require_route("WIND-UNI-002", ["legacy-diagnostic-timestep"])

    def test_an_unknown_route_is_not_the_registered_one(self):
        name = route.registration()["route"]["execution_path"]
        route.require_route(STABLE, [name, name])
        for paths in ([name, "legacy-diagnostic-timestep"], [None], [name.upper()]):
            with self.subTest(paths=paths), self.assertRaisesRegex(route.RouteError, f"{STABLE} is compared only on the route {name}"):
                route.require_route(STABLE, paths)


class SameRunTest(unittest.TestCase):
    def test_every_entry_is_compared_and_none_may_be_missing(self):
        execution = {"revision": "abc", "executable_sha256": "e", "runtime_adapter": "card"}
        run = {"case_id": STABLE, "seed_index": 3, "execution": execution, "files": {"seed_003.json": "f"},
               **{name: f"this {name}" for name in route.ROUTE_FIELDS}}
        scored = {"case_id": STABLE, "realization": {"seed_index": 3}, "candidate_revision": "abc", "candidate_executable_sha256": "e",
                  "runtime_adapter": "card", "outputs_sha256": {f"{STABLE}/seed_003.json": "f"}}
        route.require_same_run(run, scored | {"candidate_route": route.route_record(run)})
        # The case too: #52 refuses a record of another case before it reads evidence, so only this test reaches the entry.
        entries = {"case": "case_id", "realization": "realization", "revision": "candidate_revision",
                   "executable": "candidate_executable_sha256", "adapter": "runtime_adapter", "result": "outputs_sha256"}
        other = {"realization": {"seed_index": 4}, "outputs_sha256": {f"{STABLE}/seed_003.json": "0"}}
        for name, key in entries.items():
            for value, reason in ((other.get(key, "other"), f"belongs to another {name}"), (None, f"names no {name}")):
                with self.subTest(name=name, value=value), self.assertRaisesRegex(route.RouteError, reason):
                    route.require_same_run(run, scored | {"candidate_route": route.route_record(run), key: value})
        for name in route.ROUTE_FIELDS:
            with self.subTest(name=name), self.assertRaisesRegex(route.RouteError, f"belongs to another {name.replace('_', ' ')}"):
                route.require_same_run(run, scored | {"candidate_route": route.route_record(run) | {name: "other"}})


class ComparisonTest(unittest.TestCase):
    def compare(self, execution_path):
        """Run the comparison of one seed with an original up to the reading of its summary."""
        class Reached(Exception):
            pass
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            seed = folder / "candidate" / STABLE / "seed_000.json"
            seed.parent.mkdir(parents=True)
            seed.write_text(json.dumps({"case_id": STABLE, "seed_index": 0, "execution_path": execution_path}), encoding="utf-8")
            command = ["compare", "--candidate-dir", str(folder / "candidate"), "--oracle-dir", str(folder), "--case", STABLE,
                       "--output", str(folder / "report.json")]
            with mock.patch.object(compare_corpus, "load_oracle_summaries", return_value={STABLE: {}}), \
                    mock.patch.object(compare_corpus, "verify_release_inventory"), \
                    mock.patch.object(compare_corpus, "describe_seed"), mock.patch.object(compare_corpus, "ensemble_stats"), \
                    mock.patch.object(compare_corpus, "candidate_process_budget"), \
                    mock.patch.object(compare_corpus, "sha256", side_effect=lambda path: self.summary_is_read(path, Reached)), \
                    mock.patch.object(sys, "argv", command), contextlib.redirect_stdout(io.StringIO()):
                try:
                    compare_corpus.main()
                except Reached:
                    return "reached"
        return "finished"

    @staticmethod
    def summary_is_read(path, reached):
        if Path(path).name == "oracle_summary.json":
            raise reached
        return "0" * 64

    def test_comparison_refuses_another_route(self):
        self.assertEqual(self.compare("canonical-forward-timestep"), "reached")
        for path in ("legacy-diagnostic-timestep", None):
            with self.subTest(path=path), self.assertRaisesRegex(SystemExit, "comparison refused: .* compared only on the route"):
                self.compare(path)


if __name__ == "__main__":
    unittest.main()
