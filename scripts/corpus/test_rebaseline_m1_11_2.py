#!/usr/bin/env python3
"""Integrity and negative controls for the #325 M1 rebaseline against FLEXPART 11.2.

Runs against committed fixtures only (no FLEXPART_DATA_ROOT, no GPU): the
published fixture must verify, the comparison rules must flag an exceedance or a foreign original value, and a
tampered fixture must be rejected.
"""

from collections import Counter
import copy
import csv
import importlib.util
import io
import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import rebaseline_m1_11_2 as rebaseline

NUMPY = importlib.util.find_spec("numpy") is not None
if NUMPY:
    import m1_rebaseline_11_2_compare as compare

# Later reruns beside the #325 fixture: rows outside the unchanged #184/#186/#188 rule.
RERUNS = {
    422: ("m1-json-rounding-422-v1", {"shared_u": 0, "shared_v": 0, "shared_w": 74, "zero_slope_w": 0,
                                      "x_slope_w": 47, "y_slope_w": 54}),
    424: ("m1-pinned-logf-424-v1", {"shared_u": 0, "shared_v": 0, "shared_w": 0, "zero_slope_w": 0,
                                    "x_slope_w": 0, "y_slope_w": 0}),
}
ROWS = {"shared_u": 1656, "shared_v": 1656, "shared_w": 1656, "zero_slope_w": 1656, "x_slope_w": 1632,
        "y_slope_w": 1632}


def prepared_rows(fixture):
    """Rescore the published prepared winds without using their stored verdicts."""
    rows, outside = Counter(), Counter()
    with zipfile.ZipFile(fixture / "comparison/prepared-wind/observations.zip") as archive, \
            archive.open("points.csv") as entry:
        for row in csv.DictReader(io.TextIOWrapper(entry, encoding="utf-8", newline="")):
            if row["quantity"] in ROWS:
                original, candidate = float(row["original"]), float(row["candidate"])
                rows[row["quantity"]] += 1
                outside[row["quantity"]] += not abs(candidate - original) <= (
                    1e-6 + 1e-5 * max(abs(original), abs(candidate)))
    return rows, outside


class HarnessDriverTests(unittest.TestCase):
    def test_rebaseline_passed_tests_counts_libtest_summaries_only(self):
        log = ("test m1::harness ... #325 interleaved output\nok\n"
               "test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out\n"
               "test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 9 filtered out\n")
        self.assertEqual(rebaseline.passed_tests(log), 1)
        self.assertEqual(rebaseline.passed_tests("test x ... ok\n"), 0)
        self.assertEqual(rebaseline.passed_tests("test result: FAILED. 0 passed; 1 failed;\n"), 0)

    def test_rebaseline_harness_inventory_runs_every_surface_once(self):
        names = [name for name, _, _ in rebaseline.HARNESSES]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(names), set(rebaseline.HARNESS_OUTPUTS))
        for name in ("trajectory-288-repeat", "wind-294-repeat"):
            self.assertIn(name, names)


@unittest.skipUnless(NUMPY, "the comparison module needs numpy")
class SurfaceRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trace = compare.reference_trace()

    def same_point_report(self, perturb=None, original=None):
        queries = []
        for step in range(4):
            for stage in ("current_pbl", "endpoint"):
                row = self.trace[step * 900, 1, stage]
                components = [{"field": field, "gpu_m_s": value, "original_m_s": value}
                              for field, value in zip(("wind_u", "wind_v", "vertical_velocity"),
                                                      row["applied_wind_m_s"], strict=True)]
                queries.append({"position_grid_xy_and_m_agl": compare.replay.grid_xyz(row),
                                "original_target_bounds_m_agl": row["levels"], "components": components})
        if perturb is not None:
            queries[3]["components"][1]["gpu_m_s"] += perturb
        if original is not None:
            queries[0]["components"][0]["original_m_s"] += original
        adapter = {"adapter_class": "hardware_gpu", "name": "test"}
        return {"state": "PASS", "candidate_revision": "0" * 40, "candidate_executable_sha256": "1" * 64,
                "queries": queries, "gpu_execution_evidence": {
                    "execution": {"adapter": adapter, "calculation_path": "wgsl_device"}}}

    def run_same_point(self, report):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "same-point-281.json").write_text(json.dumps(report), encoding="utf-8")
            return compare.compare_same_point(Path(directory), self.trace)

    def test_rebaseline_same_point_exact_winds_pass(self):
        result, _, evidence = self.run_same_point(self.same_point_report())
        self.assertEqual((result["count"], result["outside_policy"], result["exact"]), (24, 0, 24))
        self.assertEqual(evidence["comparison"]["verdict"], "passed")
        self.assertEqual(evidence["oracle"]["revision"], rebaseline.PIN_11_2)

    def test_rebaseline_same_point_exceedance_is_reported_not_hidden(self):
        result, _, evidence = self.run_same_point(self.same_point_report(perturb=1e-3))
        self.assertEqual(result["outside_policy"], 1)
        self.assertEqual(result["first_outside_policy"]["field"], "wind_v")
        self.assertEqual(evidence["comparison"]["verdict"], "failed")

    def test_rebaseline_same_point_rejects_a_foreign_original(self):
        with self.assertRaisesRegex(rebaseline.RebaselineError, "11.2 trace"):
            self.run_same_point(self.same_point_report(original=1e-3))

    def test_rebaseline_same_point_rejects_a_software_adapter(self):
        report = self.same_point_report()
        report["gpu_execution_evidence"]["execution"]["adapter"]["adapter_class"] = "software_gpu"
        with self.assertRaisesRegex(rebaseline.RebaselineError, "hardware"):
            self.run_same_point(report)

    def test_rebaseline_petterssen_x_rejects_a_foreign_increment(self):
        lines = (compare.REFERENCE_FIXTURE / "petterssen-x/update-xy.txt").read_text().splitlines()
        originals = [json.loads(line.split(" ", 1)[1]) for line in lines]
        rows = [{"original": row, "gpu_dx": row["x_after"] - row["x_before"], "scale_only_signed_error": 0.0,
                 "remaining_signed_error": 0.0} for row in originals]
        report = {"state": "PASS", "x_scaling": "stage_local_latitude", "candidate_revision": "0" * 40,
                  "candidate_executable_sha256": "1" * 64, "rows": rows, "gpu_execution_evidence": {
                      "execution": {"adapter": {"adapter_class": "hardware_gpu"}}}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "petterssen-x-286.json")
            path.write_text(json.dumps(report), encoding="utf-8")
            result, _ = compare.compare_petterssen_x(Path(directory))
            self.assertEqual((result["count"], result["outside_policy"]), (8, 0))
            rows[5]["gpu_dx"] += 1e-5
            path.write_text(json.dumps(report), encoding="utf-8")
            result, evidence = compare.compare_petterssen_x(Path(directory))
            self.assertEqual(result["outside_policy"], 1)
            self.assertEqual(evidence["comparison"]["verdict"], "failed")
            rows[5]["original"] = dict(rows[5]["original"], x_after=0.0)
            path.write_text(json.dumps(report), encoding="utf-8")
            with self.assertRaisesRegex(rebaseline.RebaselineError, "update-xy"):
                compare.compare_petterssen_x(Path(directory))


@unittest.skipUnless(rebaseline.FIXTURE.is_dir(), "the #325 fixture is not published")
class PublishedFixtureTests(unittest.TestCase):
    def test_rebaseline_published_fixture_verifies(self):
        self.assertEqual(rebaseline.verify(mock.Mock(fixture=rebaseline.FIXTURE)), 0)
        summary = rebaseline.load(rebaseline.FIXTURE / "summary.json")
        self.assertEqual(summary["scientific_m1_verdict"], "NOT_ACCEPTED")
        self.assertEqual(summary["reference_pin"], rebaseline.PIN_11_2)

    def tampered(self, edit):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, directory)
        fixture = directory / rebaseline.FIXTURE.name
        shutil.copytree(rebaseline.FIXTURE, fixture)
        edit(fixture)
        return fixture

    def test_rebaseline_verify_rejects_a_changed_comparison(self):
        def edit(fixture):
            path = fixture / "comparison/trajectory-325.json"
            path.write_bytes(path.read_bytes().replace(b'"PASS"', b'"FAIL"', 1))
        with self.assertRaisesRegex(rebaseline.RebaselineError, "artifacts differ"):
            rebaseline.verify(mock.Mock(fixture=self.tampered(edit)))

    def test_rebaseline_verify_rejects_an_upgraded_verdict(self):
        def edit(fixture):
            for name in ("summary.json", "handoff.json"):
                path = fixture / name
                document = json.loads(path.read_text(encoding="utf-8"))
                document["scientific_m1_verdict"] = "ACCEPTED"
                if name == "handoff.json":
                    document["artifacts"]["summary.json"] = rebaseline.digest(fixture / "summary.json")
                path.write_text(json.dumps(document), encoding="utf-8")
            handoff = json.loads((fixture / "handoff.json").read_text(encoding="utf-8"))
            handoff["artifacts"]["summary.json"] = rebaseline.digest(fixture / "summary.json")
            (fixture / "handoff.json").write_text(json.dumps(handoff), encoding="utf-8")
        with self.assertRaisesRegex(rebaseline.RebaselineError, "verdicts disagree"):
            rebaseline.verify(mock.Mock(fixture=self.tampered(edit)))

    def test_rebaseline_verify_rejects_a_report_outside_the_manifest(self):
        def edit(fixture):
            path = fixture / "candidate/same-point-281.json"
            path.write_bytes(path.read_bytes() + b"\n")
            handoff = json.loads((fixture / "handoff.json").read_text(encoding="utf-8"))
            handoff["artifacts"]["candidate/same-point-281.json"] = rebaseline.digest(path)
            (fixture / "handoff.json").write_text(json.dumps(handoff), encoding="utf-8")
        with self.assertRaisesRegex(rebaseline.RebaselineError, "#53 execution output"):
            rebaseline.verify(mock.Mock(fixture=self.tampered(edit)))

    def test_rebaseline_verify_rejects_a_foreign_oracle_record(self):
        def edit(fixture):
            path = fixture / "run-manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["oracle"] = copy.deepcopy(manifest["oracle"]) | {"pinned_commit": "c" * 40}
            path.write_text(json.dumps(manifest), encoding="utf-8")
            handoff = json.loads((fixture / "handoff.json").read_text(encoding="utf-8"))
            handoff["artifacts"]["run-manifest.json"] = rebaseline.digest(path)
            (fixture / "handoff.json").write_text(json.dumps(handoff), encoding="utf-8")
        with self.assertRaises(ValueError):
            rebaseline.verify(mock.Mock(fixture=self.tampered(edit)))

    def test_rebaseline_reruns_keep_original_and_shaders_and_match_their_counts(self):
        def wind(fixture):
            return rebaseline.load(fixture / "comparison/prepared-wind/comparison.json")

        baseline = wind(rebaseline.FIXTURE)
        for issue, (name, expected) in RERUNS.items():
            with self.subTest(issue=issue):
                fixture = rebaseline.FIXTURE.parent / name
                self.assertEqual(rebaseline.verify(mock.Mock(fixture=fixture)), 0)
                self.assertEqual(rebaseline.load(fixture / "handoff.json")["issue"], issue)
                rerun = wind(fixture)
                for member in rebaseline.MEMBERS:
                    original = f"{member}.original.f32"
                    self.assertEqual(rerun["raw_sha256"][original], baseline["raw_sha256"][original])
                self.assertEqual(rerun["candidate"]["shader_sha256"], baseline["candidate"]["shader_sha256"])
                self.assertEqual(rerun["candidate"]["adapter"]["adapter_class"], "hardware_gpu")
                rows, outside = prepared_rows(fixture)
                self.assertEqual(rows, ROWS)
                self.assertEqual({quantity: outside[quantity] for quantity in ROWS}, expected)
                self.assertEqual({q: rerun["statistics"][q]["outside"] for q in ROWS}, expected)


if __name__ == "__main__":
    unittest.main()
