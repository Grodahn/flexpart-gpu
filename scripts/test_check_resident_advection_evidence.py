#!/usr/bin/env python3
"""Negative audit regressions over fresh required #112 real-driver evidence.

It expects the regular scope and the default configuration. Run after gpu::meteorology::advection_production_tests; absent evidence fails.
"""
import contextlib
import copy
import io
import itertools
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from check_resident_advection_evidence import EXHAUSTIVE_SCENARIOS, REGULAR_SCENARIOS, audit


class ResidentAdvectionEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = Path("target/ci-gate/resident-advection-production")
        cls.report = json.loads((cls.source / "report.json").read_text(encoding="utf-8"))
        cls.supplement = json.loads((cls.source / "interior-deferred-boundary.json").read_text(encoding="utf-8"))
        cls.inputs = {r["input_file"] for r in cls.report["rows"] + cls.supplement["rows"]}

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="resident-advection-audit-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in self.inputs | {"report.json", "interior-deferred-boundary.json"}:
            shutil.copyfile(self.source / name, self.root / name)

    @staticmethod
    def successful(report):
        return next(r for r in report["rows"] if r["failure"] is None and r["active_count"] == 1)

    def reject(self, mutation):
        report = copy.deepcopy(self.report)
        mutation(report)
        (self.root / "report.json").write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaises(AssertionError), contextlib.redirect_stdout(io.StringIO()):
            audit(self.root)

    def test_complete_real_driver_evidence_passes(self):
        with contextlib.redirect_stdout(io.StringIO()):
            audit(self.root)

    def test_pending_active_status_rejected(self):
        self.reject(lambda r: self.successful(r)["status"].__setitem__(1, 1))

    def test_missing_active_status_rejected(self):
        self.reject(lambda r: self.successful(r)["status"].__setitem__(1, 0))

    def test_unknown_status_rejected(self):
        self.reject(lambda r: self.successful(r)["status"].__setitem__(1, 10))

    def test_lane_failure_without_fatal_rejected(self):
        self.reject(lambda r: self.successful(r)["status"].__setitem__(1, 8))

    def test_inactive_tail_status_write_rejected(self):
        self.reject(lambda r: self.successful(r)["status"].__setitem__(2, 2))

    def test_missing_case_rejected(self):
        self.reject(lambda r: r["rows"].pop())

    def test_every_single_missing_case_rejected(self):
        for index in range(len(self.report["rows"])):
            with self.subTest(index=index):
                self.reject(lambda r, index=index: r["rows"].pop(index))

    def test_repeated_case_cannot_replace_a_missing_one(self):
        self.reject(lambda r: r["rows"].__setitem__(-1, copy.deepcopy(r["rows"][0])))

    def test_report_cannot_choose_its_scope(self):
        for scope in ("exhaustive", None):
            self.reject(lambda r, scope=scope: r.__setitem__("scenario_scope", scope))
        with self.assertRaises(AssertionError), contextlib.redirect_stdout(io.StringIO()):
            audit(self.root, exhaustive=True)
        report = {**self.report, "scenario_scope": "exhaustive"}
        (self.root / "report.json").write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaises(AssertionError), contextlib.redirect_stdout(io.StringIO()):
            audit(self.root, exhaustive=True)

    def test_other_configuration_rejected(self):
        for configuration in ({"validation": "1"}, {"compaction": "1"}):
            with self.assertRaises(AssertionError), contextlib.redirect_stdout(io.StringIO()):
                audit(self.root, **configuration)

    def test_regular_scope_keeps_the_required_interactions(self):
        directions, winds, counts, failures = (False, True), (False, True), (1, 3, 130), (None, (0, 0), (1, 1), (2, 1))
        self.assertLess(REGULAR_SCENARIOS, EXHAUSTIVE_SCENARIOS)
        self.assertEqual(len(EXHAUSTIVE_SCENARIOS), 48)
        for direction in directions:
            for count in counts:
                self.assertTrue(any((direction, wind, count, None) in REGULAR_SCENARIOS for wind in winds))
            for failure in failures:
                self.assertTrue(any((direction, wind, 130, failure) in REGULAR_SCENARIOS for wind in winds))
        dimensions = (directions, winds, counts, failures)
        for first, second in itertools.combinations(range(4), 2):
            self.assertEqual({(s[first], s[second]) for s in REGULAR_SCENARIOS},
                             set(itertools.product(dimensions[first], dimensions[second])))

    def test_other_identity_scheme_rejected(self):
        for scheme in ("canonical-json-v1", "canonical-binary-v2", None):
            self.reject(lambda r, scheme=scheme: self.successful(r).__setitem__("source_identity_scheme", scheme))

    def test_stale_revision_rejected(self):
        self.reject(lambda r: r.__setitem__("candidate_revision", "0" * 40))

    def test_null_sample_for_valid_lane_rejected(self):
        self.reject(lambda r: self.successful(r)["sampled_values"].__setitem__(0, None))

    def test_nonfinite_sample_for_valid_lane_rejected(self):
        self.reject(lambda r: self.successful(r)["sampled_values"].__setitem__(0, float("inf")))

    def test_arithmetic_failure_in_success_report_rejected(self):
        self.reject(lambda r: self.successful(r)["status"].__setitem__(-1, 1))

    def test_failed_forward_run_needs_the_refusal_of_the_ledger(self):
        def failed(report, backward):
            return next(r for r in report["rows"] if r["failure"] is not None and r["backward"] is backward)
        self.reject(lambda r: failed(r, False)["status"].__setitem__(-1, 0))
        self.reject(lambda r: failed(r, True)["status"].__setitem__(-1, 2))

    def test_live_particle_of_a_failed_forward_run_rejected(self):
        self.reject(lambda r: next(row for row in r["rows"] if row["failure"] is not None and not row["backward"])
                    .__setitem__("live_particles_after_failure", 1))

    def test_all_failed_lanes_cannot_replace_mixed_failure_proof(self):
        def replace(report):
            row = next(r for r in report["rows"] if r["failure"] == [1, 1] and r["active_count"] == 3)
            row["status"][4 * 131 + 2] = 8
        self.reject(replace)

    def test_preparation_failure_rejects_finite_peer_components(self):
        supplemental = copy.deepcopy(self.supplement)
        failed = next(r for r in supplemental['rows'] if r['variant'] == 'deferred-fatal')
        failed['status'][4] = 0
        (self.root/'interior-deferred-boundary.json').write_text(json.dumps(supplemental),encoding='utf-8')
        with self.assertRaises(AssertionError), contextlib.redirect_stdout(io.StringIO()):
            audit(self.root)

    def test_deferred_fatal_needs_every_refusal(self):
        # The six fatal words, then the bits of the turbulence gate and of the forward ledger.
        for word, value in [(index, 0) for index in range(0, 24, 4)] + [(24, 0), (24, 1), (24, 2)]:
            with self.subTest(word=word, value=value):
                supplemental = copy.deepcopy(self.supplement)
                failed = next(r for r in supplemental["rows"] if r["variant"] == "deferred-fatal")
                self.assertNotEqual(failed["status"][word], value)
                failed["status"][word] = value
                (self.root / "interior-deferred-boundary.json").write_text(json.dumps(supplemental), encoding="utf-8")
                with self.assertRaises(AssertionError), contextlib.redirect_stdout(io.StringIO()):
                    audit(self.root)

    def test_missing_deferred_evidence_rejected(self):
        (self.root / "interior-deferred-boundary.json").unlink()
        with self.assertRaises(FileNotFoundError), contextlib.redirect_stdout(io.StringIO()):
            audit(self.root)


if __name__ == "__main__":
    unittest.main()
