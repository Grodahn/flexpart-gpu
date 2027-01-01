"""Synthetic controls for the offline #630 scorer."""

import copy
import functools
import json
import math
import operator
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import timestep_comparison_score_630 as tool


TIMES = list(range(300, 3601, 300))
JITTER = [-.009, -.007, -.005, -.003, -.001, .001, .003, .005, .007, .009]
Q50 = f"{tool.QUANTILES}/0.5"


def write(path, document):
    path.write_text(json.dumps(document, allow_nan=True), encoding="utf-8")
    return {"path": path.name, "sha256": tool.sha256(path.read_bytes()).hexdigest()}


class StatisticalRules(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = tool.ensemble.load_contract()

    def rule(self, metric, reference, shift, kind="parity", tops=None, spread=1):
        time = 300
        layers = [{"time_s": time, "tops_m": tops or [100, 1000, 4000]}]
        left, right = [{time: {metric: tool.ensemble.scalar_statistics(
            self.contract, [center + spread * jitter for jitter in JITTER])}}
            for center in (reference + shift, reference)]
        return tool.comparison(self.contract, left, right, layers, kind, mixing=True)[0]

    def bracket(self, metric, center, margin, kind="parity", tops=None, epsilon=.02):
        for sign in (-1, 1):
            with self.subTest(metric=metric, center=center, margin=margin, sign=sign):
                inside = self.rule(metric, center, sign * (margin - epsilon), kind, tops, spread=.001)
                outside = self.rule(metric, center, sign * (margin + epsilon), kind, tops, spread=.001)
                self.assertAlmostEqual(inside["margin"], margin)
                self.assertEqual(inside["verdict"], "PASS")
                self.assertEqual(outside["verdict"], "FAIL")

    def test_equal_ensembles_pass_with_measured_spread(self):
        self.assertEqual(self.rule(tool.MEAN, 200, 0)["verdict"], "PASS")
        self.assertEqual(self.rule(Q50, 200, 0)["verdict"], "PASS")

    def test_mean_floor_and_relative_margin(self):
        self.bracket(tool.MEAN, 200, 50)
        self.bracket(tool.MEAN, 2000, 100)

    def test_quantile_uses_both_bounds_and_narrower_layer_at_edge(self):
        self.bracket(Q50, 200, 20)
        self.bracket(Q50, 2000, 10, tops=[1990, 2000, 2500])
        self.bracket(Q50, 2000, 10, tops=[1500, 2000, 2010])
        self.assertEqual(self.rule(Q50, 200, 0, tops=[150])["verdict"], "BLOCKED_MISSING_EVIDENCE")

    def test_above_blh_percentage_point_margin(self):
        self.bracket(tool.ABOVE, .5, .03, epsilon=.00002)

    def test_halving_uses_finer_mean_and_quantile_and_strict_edge(self):
        for metric in (tool.MEAN, Q50):
            self.bracket(metric, 200, 10, kind="halving")
        self.assertEqual(tool.interval_verdict({"lower": 9, "upper": 10}, 10)[0], "PASS")
        self.assertEqual(tool.interval_verdict({"lower": 9, "upper": 10}, 10, strict=True)[0], "INCONCLUSIVE")
        self.assertEqual(tool.interval_verdict({"lower": 10, "upper": 11}, 10, strict=True)[0], "FAIL")

    def test_wide_uncertainty_can_cross_margin(self):
        row = self.rule(tool.MEAN, 250, 40, spread=4000)
        self.assertEqual(row["verdict"], "INCONCLUSIVE")
        self.assertEqual(row["difference"]["confidence_interval"]["level"], .95)

    def test_zero_and_constant_samples(self):
        self.assertEqual(self.rule(Q50, 0, 0)["verdict"], "INCONCLUSIVE")
        self.assertEqual(self.rule(tool.MEAN, 0, 25)["reason"], "ZERO_REFERENCE")
        row = self.rule(tool.MEAN, 200, 0, spread=0)
        self.assertEqual((row["verdict"], row["reason"]), ("INCONCLUSIVE", "ZERO_VARIANCE"))
        self.assertEqual(tool.interval_verdict({"lower": 0, "upper": 0}, 0, zero=True)[0], "PASS")

    def above(self, left, right, particles=10000):
        sides = [{300: {tool.ABOVE: tool.ensemble.scalar_statistics(self.contract, values)}} for values in (left, right)]
        return tool.comparison(self.contract, *sides, [{"time_s": 300, "tops_m": [100, 1000]}], "parity",
                               mixing=True, particles=particles)[0]

    def test_fraction_without_spread_has_the_binomial_interval(self):
        none, every = [0.0] * 10, [1.0] * 10
        row = self.above(none, none)
        self.assertEqual(row["verdict"], "PASS")
        # At the Clopper-Pearson end, no hit in 10000 draws has the probability 2.5%.
        self.assertAlmostEqual((1 - row["binomial_interval"]["upper"]) ** 10000, .025, places=9)
        self.assertEqual(self.above(every, every)["verdict"], "PASS")
        self.assertEqual(self.above(every, none)["verdict"], "FAIL")
        few = [0.0] * 9 + [.001]
        self.assertEqual([self.above(few, none)["verdict"], self.above(none, few)["verdict"]], ["PASS", "PASS"])
        many = [.05 + .001 * jitter for jitter in JITTER]
        self.assertEqual([self.above(many, none)["verdict"], self.above(none, many)["verdict"]], ["FAIL", "FAIL"])

    def test_fraction_without_spread_stays_open_without_enough_evidence(self):
        none = [0.0] * 10
        self.assertEqual(self.above(none, none, particles=None)["verdict"], "INCONCLUSIVE")
        self.assertEqual(self.above(none, none, particles=100)["verdict"], "INCONCLUSIVE")
        self.assertEqual(self.above([.5] * 10, [.5] * 10)["verdict"], "INCONCLUSIVE")

    def test_pooled_particles_need_equal_masses(self):
        arm = lambda masses: {"x": {"members": [{"snapshots": [{"masses_kg": masses}]}]}}
        self.assertEqual(tool.pooled_particles(arm([.1, .1])), 20)
        self.assertIsNone(tool.pooled_particles(arm([.1, .2])))

    def test_every_particle_above_is_exactly_one_from_snapshot_to_rule(self):
        for count, mass in ((500, .002), (1000, .001)):
            snapshot = {"heights_m": [300.] * count, "masses_kg": [mass] * count, "mixing_heights_m": [200.] * count}
            # sum() rounds at every step before Python 3.12. Every version has to see that total here.
            total = functools.reduce(operator.add, snapshot["masses_kg"])
            self.assertNotEqual(total, math.fsum(snapshot["masses_kg"]))
            with patch.object(tool.metrics, "center_of_mass_particles",
                              return_value={"z_m": 300., "total_mass_kg": total}):
                fraction = tool.snapshot_scalars(snapshot, [150, 500], [.5], True)[tool.ABOVE]
            self.assertEqual(fraction, 1)
            self.assertEqual(self.above([fraction] * 10, [fraction] * 10, 10 * count)["verdict"], "PASS")

    def test_work_is_bounded_by_the_local_step_of_the_arm(self):
        for step, most in ((300, 1), (60, 5), (10, 30), (0, 300)):
            arm = {"local_step_s": step, "substeps": 4}
            def total(local):
                lanes = [{"elapsed_s": 300, "local_steps": local, "substeps": 4 * local}]
                return tool.work_totals([{"time_s": 300, "lanes": lanes}], arm, [300], 1)
            self.assertEqual(total(most)["local_steps_per_particle_hour"], most)
            self.assertEqual(total(0)["substeps_per_particle_hour"], 0)
            with self.assertRaises(tool.Refused):
                total(most + 1)

    def test_actual_weighted_metrics_and_diagnostic_units(self):
        snapshot = {"heights_m": [0, 100, 300], "masses_kg": [0, 3, 1],
                    "mixing_heights_m": [10, 100, 200]}
        values = tool.snapshot_scalars(snapshot, [150, 300], [.5], True)
        self.assertEqual(values[tool.MEAN], 150)
        self.assertEqual(values[Q50], 100)
        self.assertEqual(values[tool.ABOVE], .25)
        self.assertEqual(values[f"{tool.LAYERS}/0"], .75)
        self.assertEqual(values[f"{tool.LAYERS}/above_top"], .25)
        self.assertEqual(values["vertical_variance"], 7500)
        self.assertAlmostEqual(values["vertical_standard_deviation"], 7500 ** .5)

    def test_every_time_and_all_contrasts(self):
        layers = [{"time_s": time, "tops_m": [150, 500]} for time in TIMES]
        arms = {}
        for name in (entry["id"] for entry in tool.registration()["arms"]):
            arms[name] = {"members": [{"snapshots": [
                {"heights_m": [200 + jitter + (11 if name == "D" and time == 3600 else 0)],
                 "masses_kg": [1]} for time in TIMES]} for jitter in JITTER]}
        arms["Original"]["output_layers"] = layers
        # A late, narrow original layer alone makes a late quantile rule fail.
        layers[-1]["tops_m"] = [199, 205, 500]
        report = tool.score_arms(arms, TIMES, tool.dm.load_contract(), self.contract, False)
        self.assertEqual(report["verdict"], "FAIL")
        self.assertEqual(report["arms"]["D"]["parity_verdict"], "FAIL")
        self.assertEqual(report["arms"]["D"]["rules"][-2]["margin"], 6)
        self.assertEqual(report["arms"]["D"]["rules"][-1]["verdict"], "NOT_APPLICABLE")
        self.assertEqual(report["arms"]["H20"]["parity_verdict"], "PASS")
        self.assertEqual(report["arms"]["H20"]["verdict"], "FAIL")
        self.assertEqual([(p["coarse"], p["fine"], p["verdict"]) for p in report["halving"]],
                         [("Baseline", "H300", "PASS"), ("C", "H60", "PASS"), ("D", "H20", "FAIL")])
        expected = {tool.MEAN, tool.ABOVE, *(f"{tool.QUANTILES}/{q}"
                     for q in (.05, .1, .25, .5, .75, .9, .95))}
        for time in TIMES:
            self.assertEqual({r["metric"] for r in report["arms"]["C"]["rules"] if r["time_s"] == time}, expected)
            for pair in report["halving"]:
                self.assertEqual({r["metric"] for r in pair["rules"] if r["time_s"] == time}, expected - {tool.ABOVE})
        self.assertEqual([(row["left"], row["right"]) for row in report["constant_inner"]],
                         [("B", "C"), ("C", "M60")])
        self.assertTrue(all("verdict" not in row for pair in report["constant_inner"]
                            for row in pair["differences"]))


class ExportValidation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.case_id = "PBL-NEUTRAL-005-R2"
        self.case_path = tool.ROOT / f"fixtures/corpus/cases/{self.case_id}.json"
        self.case = tool.decode(self.case_path.read_bytes())
        self.count = self.case["release"]["particle_count"]
        _, requested = tool.ensemble.candidate_ensemble.requested_members(self.case)
        refs = [write(self.folder / f"snap-{i}.json", self.snapshots(jitter))
                for i, jitter in enumerate(JITTER)]
        self.documents = {}
        for design in tool.registration()["arms"]:
            name, original = design["id"], design["id"] == "Original"
            metadata = {
                "route": tool.ORIGINAL_ROUTE if original else tool.FIXED_ROUTE,
                "local_step_s": design["local_step_s"], "substeps": design["substeps"],
                "revision": tool.registration()["reference"]["commit"] if original else "a" * 40,
                "adapter": None if original else {"name": "synthetic", "backend": "test", "device_id": "test"},
                "executable_sha256": ("b" if original else "c") * 64, "inputs_sha256": "d" * 64,
            }
            members = []
            for i, request in enumerate(requested):
                identity = i + 1 if original else {key: request[key] for key in ("philox_key", "philox_counter")}
                members.append({"identity": identity, "execution_id": tool.sha256(f"{name}/{i}".encode()).hexdigest(),
                                "snapshots_ref": refs[i], **copy.deepcopy(metadata)})
            document = {"schema": tool.SCHEMA, "arm": name, "case_id": self.case_id,
                        "case_sha256": tool.ensemble.canonical_sha256(self.case), "output_times_s": TIMES.copy(),
                        "members": members, **metadata}
            if original:
                document["output_layers"] = [{"time_s": time, "tops_m": [100, 150, 500]} for time in TIMES]
            self.documents[name] = document

    def snapshots(self, jitter):
        return [{"time_s": time, "heights_m": [200 + jitter] * self.count,
                 "masses_kg": [1 / self.count] * self.count,
                 "mixing_heights_m": [200] * self.count} for time in TIMES]

    def export(self):
        paths = []
        digests = {}
        for name, document in self.documents.items():
            path = self.folder / f"{name}.json"
            digests[name] = write(path, document)["sha256"]
            paths.append(path)
        return paths, digests

    def admission(self, digests):
        path = self.folder / "admission.json"
        proof = {"status": "ADMITTED", "evidence": write(self.folder / "synthetic-proof.json", {"test": True})}
        original = self.documents["Original"]["members"]
        report = write(self.folder / "unbound-52.json", {"test": True})
        bindings = [{"report": report["path"], "run_manifest": report["path"],
                     "expected_run_id": "f" * 64, "oracle_input_dir": ".", "search_roots": [],
                     "selection": {"candidate_execution_id": member["execution_id"],
                                   "oracle_execution_id": original[i]["execution_id"]}}
                    for name, doc in self.documents.items() if name != "Original"
                    for i, member in enumerate(doc["members"])]
        receipt = {"schema": tool.ADMISSION, "case_id": self.case_id, "arm_sha256": digests,
                   "proofs": {name: proof for name in tool.PROOFS.split()},
                   "equivalence_bindings": write(self.folder / "bindings.json", bindings),
                   "mixing_height": {"boundary_qualification": proof, "equivalent_mixing_heights": proof}}
        write(path, receipt)
        return path, receipt

    @staticmethod
    def verified(binding, folder, case_path):
        """Stand in for #52/#53 artifact replay. #58 still checks complete coverage."""
        return {"report_sha256": "e" * 64, "verdict": tool.ensemble.EQUIVALENT,
                "executions": {role: binding["selection"][f"{role}_execution_id"] for role in tool.ensemble.ROLES}}

    def assert_refused(self, paths, reason, *, admission=None):
        result = tool.score(paths, admission)
        self.assertEqual(result["verdict"], "INTEGRITY_ERROR", result)
        self.assertIn(reason, result["reason"])
        self.assertNotIn("arms", result)

    def test_complete_equal_exports_and_analytical_work(self):
        paths, digests = self.export()
        admission, _ = self.admission(digests)
        work = self.folder / "work.json"
        write(work, {"schema": "flexpart-gpu.timestep-comparison-work.v1", "arm_sha256": digests,
                     "ledgers": [{"arm": "Baseline", "execution_id": self.documents["Baseline"]["members"][0]["execution_id"],
                                  "intervals": [{"time_s": time, "lanes": [
                                      {"elapsed_s": 300, "local_steps": 1, "substeps": 4}
                                  ] * self.count} for time in TIMES]}]})
        with patch.object(tool.ensemble, "_verified_report", self.verified):
            result = tool.score(paths, admission, work)
        self.assertEqual(result["verdict"], "INCONCLUSIVE", result.get("reason"))
        self.assertEqual(result["arms"]["Baseline"]["rules"][0]["verdict"], "PASS")
        # Equal above-BLH fractions with high independent seed uncertainty do not pass.
        self.assertEqual(result["arms"]["Baseline"]["rules"][8]["verdict"], "INCONCLUSIVE")
        self.assertEqual(result["work"]["evidence"], "analytical")
        ledger, = result["work"]["per_execution"].values()
        self.assertEqual(ledger["local_steps_per_particle_hour"], 12)
        self.assertEqual(ledger["substeps_per_particle_hour"], 48)
        self.assertEqual(ledger["padding_per_particle_hour"], {32: (512 - self.count) * 48 / self.count,
                                                             64: (512 - self.count) * 48 / self.count})
        output = json.dumps(result, allow_nan=False).lower()
        for term in ('"ranking"', '"recommendation"', '"speed"', '"fastest"', '"throughput"'):
            self.assertNotIn(term, output)

    def test_missing_or_unproven_equivalence_is_blocked(self):
        paths, digests = self.export()
        admission, receipt = self.admission(digests)
        with patch.object(tool, "read_snapshots", return_value=[]):
            self.assertEqual(tool.score(paths)["verdict"], "BLOCKED")
            verdict = tool.score(paths, admission)
            self.assertEqual(verdict["verdict"], "INTEGRITY_ERROR")  # malformed producer bindings
            bindings = tool.decode((self.folder / "bindings.json").read_bytes())[1:]
            receipt["equivalence_bindings"] = write(self.folder / "bindings.json", bindings)
            write(admission, receipt)
            with patch.object(tool.ensemble, "_verified_report", self.verified):
                verdict = tool.score(paths, admission)
                self.assertEqual(verdict["verdict"], "BLOCKED")
                self.assertIn("without a verified", verdict["reason"])
            bindings[0]["report"] = "missing-report.json"
            receipt["equivalence_bindings"] = write(self.folder / "bindings.json", bindings)
            write(admission, receipt)
            verdict = tool.score(paths, admission)
            self.assertEqual(verdict["verdict"], "BLOCKED")
            self.assertIn("missing #52 report", verdict["reason"])
            del receipt["equivalence_bindings"]
            write(admission, receipt)
            self.assertEqual(tool.score(paths, admission)["verdict"], "BLOCKED")

    def test_mixing_scope_must_qualify(self):
        paths, digests = self.export()
        admission, receipt = self.admission(digests)
        arms, *_ = tool.read_arms(paths)
        receipt["mixing_height"] = copy.deepcopy(receipt["mixing_height"])
        receipt["mixing_height"]["boundary_qualification"]["status"] = "FAILED"
        write(admission, receipt)
        with patch.object(tool.ensemble, "_verified_report", self.verified):
            mixing, _ = tool.check_admission(admission, arms, self.case_path, digests)
        self.assertFalse(mixing)

    def test_rejects_foreign_or_missing_arm_documents(self):
        paths, _ = self.export()
        self.assert_refused(paths[:-1], "ten arm documents")
        with patch.object(tool, "read_snapshots", return_value=[]):
            self.assert_refused([paths[0], paths[0], *paths[2:]], "foreign or duplicate arm")
            self.documents["Baseline"]["arm"] = "Fast"
            paths, _ = self.export()
            self.assert_refused(paths, "foreign or duplicate arm")

    def test_rejects_registration_and_provenance_drift(self):
        changes = (
            ("case_id", "PBL-NEUTRAL-005", "foreign R2 case"),
            ("case_sha256", "9" * 64, "case hash"),
            ("output_times_s", TIMES[:-1], "wrong output times"),
            ("local_step_s", 150, "foreign local_step_s"),
            ("substeps", 2, "foreign substeps"),
            ("route", "corpus-run", "foreign route"),
            ("limits", {"mean_m": 51}, "unexpected fields"),
        )
        baseline = self.documents["Baseline"]
        for key, value, reason in changes:
            with self.subTest(key=key):
                self.documents["Baseline"] = {**baseline, key: value}
                paths, _ = self.export()
                self.assert_refused(paths, reason)
        self.documents["Baseline"] = baseline
        for key, value in (("revision", "9" * 40), ("adapter", {}), ("route", "other"),
                           ("local_step_s", 150), ("substeps", 2),
                           ("executable_sha256", "9" * 64), ("inputs_sha256", "9" * 64)):
            with self.subTest(member_key=key), patch.object(tool, "read_snapshots", return_value=[]):
                member = baseline["members"][1]
                old = member[key]
                member[key] = value
                paths, _ = self.export()
                self.assert_refused(paths, f"member {key}")
                member[key] = old
        with patch.object(tool, "read_snapshots", return_value=[]):
            baseline["inputs_sha256"] = "9" * 64
            for member in baseline["members"]:
                member["inputs_sha256"] = "9" * 64
            paths, _ = self.export()
            self.assert_refused(paths, "different normalized inputs")

    def test_rejects_seed_duplication_count_and_execution_reuse(self):
        baseline = self.documents["Baseline"]
        members = baseline["members"]
        variants = [(members[:-1], "ten members"),
                    ([members[0], {**members[1], "identity": members[0]["identity"]}, *members[2:]],
                     "duplicate or out-of-order seed"),
                    ([members[0], {**members[1], "execution_id": members[0]["execution_id"]}, *members[2:]],
                     "reused execution")]
        with patch.object(tool, "read_snapshots", return_value=[]):
            for variant, message in variants:
                baseline["members"] = variant
                paths, _ = self.export()
                self.assert_refused(paths, message)

    def test_rejects_incomplete_nonfinite_and_changed_snapshots(self):
        member = self.documents["Baseline"]["members"][0]
        reference = member.pop("snapshots_ref")
        member["snapshots"] = self.snapshots(0)[:-1]
        paths, _ = self.export()
        self.assert_refused(paths, "snapshot time")
        member["snapshots"] = self.snapshots(0)
        member["snapshots"][0]["heights_m"][0] = float("nan")
        paths, _ = self.export()
        self.assert_refused(paths, "nonfinite")
        del member["snapshots"]
        member["snapshots_ref"] = {**reference, "sha256": "0" * 64}
        paths, _ = self.export()
        self.assert_refused(paths, "changed artifact")

    def test_one_seed_mass_failure_blocks_all_scientific_rows(self):
        snapshot = self.snapshots(0)[0]
        snapshot["masses_kg"] = [.8 / self.count] * self.count
        records = tool.snapshot_invariants(tool.invariants.load_contract(), self.case,
                                           tool.invariants.ROLE_ORACLE, "synthetic", snapshot)
        self.assertEqual(tool.invariants.aggregate_verdicts(record["verdict"] for record in records), "FAIL")
        self.assertIn("INV-MASS-CLOSURE", {record["invariant_id"] for record in records if record["verdict"] == "FAIL"})


if __name__ == "__main__":
    unittest.main()
