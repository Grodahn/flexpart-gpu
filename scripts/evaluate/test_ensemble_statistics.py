#!/usr/bin/env python3
"""Analytical samples and fail-closed controls of the ensemble statistics (#58).

``SummaryTest`` builds metric records and gates directly. ``AggregationTest`` runs the public
entry point on synthetic candidate ensembles; no simulation takes part in either.
"""
import copy
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import distributional  # noqa: E402
import ensemble_statistics as statistics  # noqa: E402
import invariants  # noqa: E402
import metrics  # noqa: E402
from corpus import candidate_ensemble, oracle_ensemble, test_candidate_ensemble, test_oracle_ensemble  # noqa: E402
from corpus.ensemble_contract import RECEIPT_ERRORS  # noqa: E402

CONTRACT = statistics.load_contract()
METRICS = distributional.load_contract()
CANDIDATE, ORACLE = statistics.CANDIDATE, statistics.ORACLE
CASE = {"case_id": "SYNTHETIC", "case_manifest_sha256": "c" * 64, "case_schema_version": 2, "manifest_path": "case.json"}
ONE_TO_TEN = [float(value) for value in range(1, 11)]


class FormulaTest(unittest.TestCase):
    def test_t_quantiles_match_the_published_table(self):
        # NIST/SEMATECH e-Handbook, section 1.3.6.7.2, upper critical values.
        for probability, freedom, expected in ((0.975, 1, 12.706), (0.975, 2, 4.303), (0.975, 9, 2.262),
                                               (0.95, 9, 1.833), (0.975, 30, 2.042), (0.99, 100, 2.364)):
            self.assertAlmostEqual(metrics.student_t_quantile(probability, freedom), expected, delta=5.1e-4)
        # Closed forms: tan(pi (p - 1/2)) for one and a rational form for two degrees of freedom.
        self.assertAlmostEqual(metrics.student_t_quantile(0.975, 1), math.tan(math.pi * 0.475), places=9)
        self.assertAlmostEqual(metrics.student_t_quantile(0.9, 2), 0.8 / math.sqrt(2 * 0.9 * 0.1), places=12)
        self.assertEqual(metrics.student_t_quantile(0.5, 3), 0.0)
        self.assertEqual(metrics.student_t_quantile(0.1, 3), -metrics.student_t_quantile(0.9, 3))
        for probability, freedom in ((0.0, 3), (1.0, 3), (0.9, 0), (0.9, float("nan"))):
            with self.assertRaises(ValueError):
                metrics.student_t_quantile(probability, freedom)

    def test_known_sample(self):
        result = metrics.sample_statistics(ONE_TO_TEN, [0.1, 0.5, 0.9], 0.95)
        self.assertEqual((result["n"], result["mean"], result["median"], result["min"], result["max"]),
                         (10, 5.5, 5.5, 1.0, 10.0))
        self.assertAlmostEqual(result["sample_std"], math.sqrt(82.5 / 9), places=14)
        self.assertAlmostEqual(result["standard_error"], math.sqrt(82.5 / 90), places=14)
        for name, expected in (("0.1", 1.9), ("0.5", 5.5), ("0.9", 9.1)):
            self.assertAlmostEqual(result["quantiles"][name], expected, places=14)
        self.assertAlmostEqual(result["confidence_interval"]["upper"] - 5.5, 2.2621571628 * math.sqrt(82.5 / 90),
                               places=9)
        self.assertAlmostEqual(result["confidence_interval"]["lower"] + result["confidence_interval"]["upper"], 11.0)

    def test_order_of_the_values_does_not_matter(self):
        values = [1e16, 1.0, -1e16, 3.0, 0.1]
        self.assertEqual(metrics.sample_statistics(values, [0.5], 0.95),
                         metrics.sample_statistics(sorted(values), [0.5], 0.95))
        self.assertEqual(metrics.sample_statistics(values, [0.5], 0.95)["mean"], 4.1 / 5)

    def test_welch_difference(self):
        # Equal sizes and variances reduce to the two-sample t test with 2n - 2 degrees.
        left = metrics.sample_statistics([value + 2.0 for value in ONE_TO_TEN], [], 0.95)
        right = metrics.sample_statistics(ONE_TO_TEN, [], 0.95)
        result = metrics.welch_difference(left, right, 0.95)
        self.assertAlmostEqual(result["degrees_of_freedom"], 18.0, places=12)
        self.assertEqual(result["mean_difference"], 2.0)
        self.assertAlmostEqual(result["standard_error"], math.sqrt(2 * 82.5 / 90), places=14)
        self.assertAlmostEqual(result["confidence_interval"]["upper"] - 2.0,
                               metrics.student_t_quantile(0.975, 18) * math.sqrt(2 * 82.5 / 90), places=12)
        # Unequal: s^2/n is 1/3 for (0, 1, 2) and 20/3/4 = 5/3 for (0, 2, 4, 6).
        result = metrics.welch_difference(metrics.sample_statistics([0, 1, 2], [], 0.95),
                                          metrics.sample_statistics([0, 2, 4, 6], [], 0.95), 0.95)
        self.assertAlmostEqual(result["standard_error"], math.sqrt(2.0), places=14)
        self.assertAlmostEqual(result["degrees_of_freedom"], 4 / ((1 / 9) / 2 + (25 / 9) / 3), places=12)
        self.assertEqual(result["mean_difference"], -2.0)
        # Tiny spreads do not underflow.
        tiny = metrics.sample_statistics([0.0, 1e-100], [], 0.95)
        self.assertAlmostEqual(metrics.welch_difference(tiny, tiny, 0.95)["degrees_of_freedom"], 2.0, places=12)
        for bad in ([1.0], [1.0, 1.0]):
            with self.assertRaises(ValueError):
                metrics.welch_difference(metrics.sample_statistics(bad, [], 0.95), left, 0.95)

    def test_small_and_degenerate_samples_have_named_limits(self):
        def limits(values, **options):
            result = statistics.scalar_statistics(CONTRACT, values, **options)
            interval = result["statistics"] and result["statistics"]["confidence_interval"]
            return result["status"], result["reason_code"], interval is not None
        self.assertEqual(CONTRACT["_minimum"], 10)
        self.assertEqual(limits(ONE_TO_TEN), ("COMPUTED", None, True))
        self.assertEqual(limits(ONE_TO_TEN[:9]), ("INCONCLUSIVE", "BELOW_MINIMUM_REALIZATIONS", True))
        self.assertEqual(limits([3.0]), ("INCONCLUSIVE", "SINGLE_REALIZATION", False))
        self.assertEqual(limits([3.0] * 10), ("INCONCLUSIVE", "ZERO_VARIANCE", False))
        self.assertEqual(limits([3.0] * 9 + [math.nextafter(3.0, 4.0)]), ("INCONCLUSIVE", "ZERO_VARIANCE", False))
        self.assertEqual(limits([0.0] * 9 + [1e-30]), ("COMPUTED", None, True))
        self.assertEqual(limits([3.0], stochastic=False), ("DETERMINISTIC", "NO_SAMPLING_VARIATION", False))
        self.assertEqual(limits([-179.0, 179.0], longitude=True), ("UNSUPPORTED", "LONGITUDE_WRAP", False))
        with self.assertRaises(ValueError):
            statistics.scalar_statistics(CONTRACT, [1.0, 2.0], stochastic=False)
        for bad in ([], [1.0, float("nan")], [float("inf")]):
            with self.assertRaises(ValueError):
                metrics.sample_statistics(bad, [0.5], 0.95)

    def test_pairs_need_shared_realizations_of_one_generator(self):
        left = {"namespace": "candidate_philox", "values": {"1": 3.0, "2": 5.0, "3": 10.0}}
        right = {"namespace": "candidate_philox", "values": {"3": 7.0, "1": 2.0, "2": 3.0}}
        result = statistics.paired_difference(CONTRACT, left, right)["statistics"]
        self.assertEqual((result["n"], result["mean"], result["sample_std"]), (3, 2.0, 1.0))
        # The same values without the pairing have a much larger uncertainty.
        unpaired = statistics.unpaired_difference(CONTRACT, *(
            statistics.scalar_statistics(CONTRACT, list(side["values"].values())) for side in (left, right)))
        self.assertEqual(unpaired["difference"]["mean_difference"], 2.0)
        self.assertGreater(unpaired["difference"]["standard_error"], 4 * result["standard_error"])
        for other in ({**right, "namespace": "flexpart_oracle_internal"},
                      {**right, "values": {"1": 2.0, "2": 3.0}}, {**right, "values": {}}):
            with self.assertRaises(statistics.PairingError):
                statistics.paired_difference(CONTRACT, left, other)

    def test_changed_contract_is_rejected(self):
        original = json.loads(statistics.DEFAULT_CONTRACT.read_bytes())
        for change in ({"contract_version": 2}, {"confidence_level": 1.0}, {"quantiles": [0.9, 0.1]},
                       {"output_rules": {"x": "UNKNOWN"}}, {"metric_contract": {"id": "other", "version": 1}},
                       {"minimum_realizations": {**original["minimum_realizations"], "version": "v2"}}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as temporary:
                path = Path(temporary) / "contract.json"
                path.write_text(json.dumps({**original, **change}), encoding="utf-8")
                with self.assertRaises(statistics.EnsembleStatisticsError):
                    statistics.load_contract(path)

    def test_every_metric_output_has_a_rule_or_a_unit(self):
        outputs = {name: unit for metric in METRICS["metrics"] for name, unit in metric["outputs"].items()}
        self.assertLessEqual(set(CONTRACT["output_rules"]) | set(CONTRACT["longitude_outputs"]), set(outputs))
        flags = {name for name, unit in outputs.items() if unit in ("bool", "#54 verdict") or "index" in unit
                 or "azimuth" in name}
        self.assertLessEqual(flags, set(CONTRACT["output_rules"]))


class Synthetic:
    """Sides, gates and records of an ensemble with chosen mean heights."""

    def __init__(self, role, heights, repetitions=1):
        self.role = role
        names = [(number, repetition) for number in range(len(heights)) for repetition in range(repetitions)]
        members = [{"member_id": f"m{number}.{repetition}", "requested_identity": number + 1,
                    "philox_key": [number, 0], "philox_counter": [0] * 4} for number, repetition in names]
        self.reports = {member["member_id"]: self.report(member["member_id"], heights[number])
                        for member, (number, _) in zip(members, names)}
        self.side = {**statistics._side(role, statistics.VERIFIED, ""), "index_sha256": "d" * 64,
                     "ensemble_id": "e" * 64, "request": {"case": CASE}, "execution": {},
                     "counts": {"requested": len(members), "completed": len(members), "failed": 0, "missing": 0},
                     "members": [{"member_id": member["member_id"], "identity": statistics.rng_identity(role, member),
                                  "state": "COMPLETED", "execution_id": f"{number:064x}", "run_id": f"{number:064x}",
                                  "failure": None} for number, member in enumerate(members)],
                     "realizations": statistics.group_realizations(role, members)}

    def report(self, name, height):
        realization = {"realization_id": f"{self.role}:{name}", "role": self.role, "invariants": [
            {"invariant_id": "INV-FIELD-FINITE", "verdict": "PASS", "error_id": None, "detail": ""}]}
        gate = invariants.assemble_gate(invariants.load_contract(), {"case_id": CASE["case_id"]}, [realization], [])
        context = distributional.ExtractionContext(METRICS, gate, case_id=CASE["case_id"], verify_hashes=False)
        record = distributional.make_record(
            context, "particle.vertical.mean_height", role=self.role, weighting="particle_count",
            quantity="particle_ensemble", value={"z_m": height, "total_weight": 1000.0},
            time_window={"kind": "end"}, domain={"kind": "particle_ensemble", "active_particles": 1000})
        return {"deterministic_invariants": gate, "distributional_metrics": distributional.build_block(
            context, [record], extraction_scope="synthetic")}

    def record(self, name="m0.0"):
        return self.reports[name]["distributional_metrics"]["records"][0]


def summarize(candidate, oracle, verdict=statistics.EQUIVALENT, stochastic=True):
    equivalence = {"verdict": verdict, "reason": "", "reports": [], "uncovered": []}
    return statistics.build_summary(
        CONTRACT, {CANDIDATE: candidate.side, ORACLE: oracle.side},
        {CANDIDATE: candidate.reports, ORACLE: oracle.reports}, equivalence, stochastic=stochastic)


def scalar(summary, role=None, output="z_m"):
    entries = summary["statistics"][role]["scalars"] if role else summary["comparison"]["scalars"]
    entry, = (entry for entry in entries if entry["output"] == output)
    return entry


class SummaryTest(unittest.TestCase):
    def setUp(self):
        self.candidate = Synthetic(CANDIDATE, [value + 2.0 for value in ONE_TO_TEN])
        self.oracle = Synthetic(ORACLE, ONE_TO_TEN)

    def codes(self, summary):
        return {reason["code"] for reason in summary["state_reasons"]}

    def test_complete_evidence_gives_statistics_and_an_unpaired_difference(self):
        summary = summarize(self.candidate, self.oracle)
        self.assertEqual((summary["state"], summary["state_reasons"]), ("ELIGIBLE", []))
        self.assertEqual(summary["scientific_verdict"], "NO_SCIENTIFIC_VERDICT")
        entry = scalar(summary, CANDIDATE)
        self.assertEqual((entry["metric_id"], entry["definition_version"], entry["unit"], entry["weighting"]),
                         ("particle.vertical.mean_height", 1, "m", "particle_count"))
        self.assertEqual((entry["statistics"]["mean"], entry["values"]), (7.5, [v + 2.0 for v in ONE_TO_TEN]))
        self.assertEqual(scalar(summary, ORACLE)["statistics"]["mean"], 5.5)
        difference = scalar(summary)
        self.assertEqual((difference["status"], difference["unit"]), ("COMPUTED", "m"))
        self.assertEqual(difference["difference"]["mean_difference"], 2.0)
        self.assertAlmostEqual(difference["difference"]["degrees_of_freedom"], 18.0)
        # The weight is the same in every member, so it has no interval.
        constant = scalar(summary, output="total_weight")
        self.assertEqual((constant["status"], constant["reason_code"]), ("INCONCLUSIVE", "ZERO_VARIANCE"))
        self.assertIsNone(constant["difference"]["confidence_interval"])

    def test_equal_seed_numbers_do_not_pair_the_ensembles(self):
        """Reordering one ensemble changes nothing; a seed pairing would change the spread."""
        first = scalar(summarize(self.candidate, self.oracle))["difference"]
        shuffled = Synthetic(ORACLE, ONE_TO_TEN[::-1])
        self.assertEqual(scalar(summarize(self.candidate, shuffled))["difference"], first)
        smaller = summarize(self.candidate, Synthetic(ORACLE, ONE_TO_TEN + [11.0, 12.0]))
        self.assertEqual(smaller["comparison"]["design"], "UNPAIRED")
        self.assertEqual(scalar(smaller)["status"], "COMPUTED")

    def test_equal_input_gives_an_equal_document(self):
        first = summarize(self.candidate, self.oracle)
        second = summarize(Synthetic(CANDIDATE, [v + 2.0 for v in ONE_TO_TEN]), Synthetic(ORACLE, ONE_TO_TEN))
        self.assertEqual(json.dumps(first), json.dumps(second))
        forged = copy.deepcopy(first)
        forged["comparison"]["scalars"][0]["difference"]["mean_difference"] = 9.0
        with self.assertRaisesRegex(statistics.EnsembleStatisticsError, "does not match its id"):
            statistics.validate_summary(forged)

    def test_one_failed_invariant_cannot_be_averaged_away(self):
        for verdict, state in (("FAIL", "FAIL"), ("INTEGRITY_ERROR", "INTEGRITY_ERROR"), ("BLOCKED", "BLOCKED")):
            with self.subTest(verdict):
                candidate = Synthetic(CANDIDATE, ONE_TO_TEN)
                gate = candidate.reports["m3.0"]["deterministic_invariants"]
                gate["realizations"][0]["invariants"][0].update(verdict=verdict, error_id="MASS_DEFICIT")
                summary = summarize(candidate, self.oracle)
                self.assertEqual((summary["state"], summary["comparison"]["status"]), (state, "BLOCKED"))
                self.assertEqual(summary["comparison"]["scalars"], [])
                members = summary["deterministic_invariants"]["members"]
                self.assertEqual(members["candidate:m3.0"]["violations"][0]["error_id"], "MASS_DEFICIT")
                self.assertEqual(members["candidate:m4.0"], {"verdict": "PASS", "violations": []})
                self.assertEqual(summary["statistics"][CANDIDATE]["scalars"] == [], state == "INTEGRITY_ERROR")

    def test_stopped_member_evaluation_is_an_integrity_error(self):
        self.candidate.reports["m2.0"] = {"distributional_metrics": None, "deterministic_invariants":
                                          invariants.integrity_block(invariants.load_contract(), "NONFINITE", "stop")}
        summary = summarize(self.candidate, self.oracle)
        self.assertEqual(summary["state"], "INTEGRITY_ERROR")
        self.assertEqual(summary["deterministic_invariants"]["members"]["candidate:m2.0"]["verdict"], "INTEGRITY_ERROR")

    def test_unproven_input_equivalence_blocks_the_comparison(self):
        for verdict, state in (("INPUT_EQUIVALENCE_NOT_DEMONSTRATED", "BLOCKED"), ("INPUT_MISMATCH", "BLOCKED"),
                               ("INTEGRITY_ERROR", "INTEGRITY_ERROR")):
            summary = summarize(self.candidate, self.oracle, verdict)
            self.assertEqual((summary["state"], summary["comparison"]["scalars"]), (state, []))
        self.assertEqual(self.codes(summary), {"INPUT_EQUIVALENCE_INTEGRITY_ERROR"})

    def test_repetitions_do_not_increase_the_sample(self):
        repeated = Synthetic(ORACLE, [4.0], repetitions=5)
        summary = summarize(self.candidate, repeated)
        entry = scalar(summary, ORACLE)
        self.assertEqual((entry["statistics"]["n"], entry["reason_code"]), (1, "SINGLE_REALIZATION"))
        self.assertEqual(scalar(summary)["status"], "INCONCLUSIVE")
        repeated.record("m0.3")["value"]["z_m"] = 4.5
        summary = summarize(self.candidate, repeated)
        self.assertEqual((summary["state"], self.codes(summary)), ("INTEGRITY_ERROR", {"METRIC_INTEGRITY_ERROR"}))
        self.assertEqual(scalar(summary, ORACLE)["reason_code"], "REPETITIONS_DIFFER")

    def test_deterministic_case_has_a_difference_without_an_interval(self):
        summary = summarize(Synthetic(CANDIDATE, [4.25]), Synthetic(ORACLE, [4.0], repetitions=5), stochastic=False)
        entry = scalar(summary)
        self.assertEqual((entry["status"], entry["difference"]["mean_difference"]), ("DETERMINISTIC", 0.25))
        self.assertIsNone(entry["difference"]["confidence_interval"])

    def test_missing_member_values_stop_the_aggregation(self):
        def missing(record):
            record.update(status="MISSING_EVIDENCE", reason_code="PARTICLE_DUMP_UNAVAILABLE", value=None)

        def undefined(record):
            record.update(status="DEGENERATE", reason_code="ZERO_VARIANCE", value=None)

        def null(record):
            record["value"]["z_m"] = None

        def broken(record):
            record.update(status="INTEGRITY_ERROR", reason_code="NONFINITE_VALUE", value=None)

        def other_window(record):
            record["time_window"] = {"kind": "other"}
        for change, status, reason in ((missing, "BLOCKED", "MEMBER_VALUE_UNAVAILABLE"),
                                       (undefined, "INCONCLUSIVE", "UNDEFINED_IN_MEMBERS"),
                                       (null, "INCONCLUSIVE", "UNDEFINED_IN_MEMBERS"),
                                       (broken, "INTEGRITY_ERROR", "MEMBER_INTEGRITY_ERROR")):
            with self.subTest(change.__name__):
                candidate = Synthetic(CANDIDATE, ONE_TO_TEN)
                change(candidate.record("m9.0"))
                entry = scalar(summarize(candidate, self.oracle), CANDIDATE)
                self.assertEqual((entry["status"], entry["reason_code"], entry["statistics"]), (status, reason, None))
        other_window(self.candidate.record("m9.0"))
        entries = summarize(self.candidate, self.oracle)["statistics"][CANDIDATE]["scalars"]
        self.assertEqual({entry["reason_code"] for entry in entries}, {"MEMBER_VALUE_UNAVAILABLE"})

    def test_duplicate_record_is_an_integrity_error(self):
        records = self.candidate.reports["m0.0"]["distributional_metrics"]["records"]
        records.append(copy.deepcopy(records[0]))
        self.assertEqual(self.codes(summarize(self.candidate, self.oracle)), {"METRIC_INTEGRITY_ERROR"})

    def test_different_quantities_are_not_compared(self):
        for name, report in self.oracle.reports.items():
            self.oracle.record(name)["time_window"] = {"kind": "average"}
        entries = summarize(self.candidate, self.oracle)["comparison"]["scalars"]
        self.assertEqual(len(entries), 4)
        self.assertEqual({(entry["status"], entry["reason_code"]) for entry in entries},
                         {("BLOCKED", "SIDE_UNAVAILABLE")})

    def test_foreign_case_or_contract_is_rejected(self):
        self.oracle.side["request"] = {"case": {**CASE, "case_manifest_sha256": "f" * 64}}
        self.assertEqual(self.codes(summarize(self.candidate, self.oracle)), {"CASE_MISMATCH"})
        self.candidate.reports["m0.0"]["distributional_metrics"]["contract_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "CONTRACT_VERSION_MISMATCH"):
            summarize(self.candidate, self.oracle)

    def test_component_and_periodic_outputs(self):
        record = {"metric_id": "x", "value": {"layer_top_m": [100.0, 250.0], "layer_fraction": [0.25, 0.75],
                                               "major_axis_azimuth_deg": 179.0, "isotropic": False,
                                               "height_m": {"0.5": 7.0}, "z_m": 3.0}}
        self.assertEqual(statistics.scalar_outputs(CONTRACT, record), {
            ("layer_fraction", "layer_top_m=100.0"): 0.25, ("layer_fraction", "layer_top_m=250.0"): 0.75,
            ("major_axis_azimuth_deg", None): 179.0, ("height_m", "0.5"): 7.0, ("z_m", None): 3.0})
        record["value"] = {"layer_fraction": [1.0]}
        with self.assertRaisesRegex(statistics.EnsembleStatisticsError, "no component names"):
            statistics.scalar_outputs(CONTRACT, record)


class AggregationTest(test_candidate_ensemble.EnsembleTestCase):
    """The public entry point on complete synthetic candidate ensembles."""

    @staticmethod
    def particles(output):
        """1000 particles with a member-dependent height and closed mass; no runner metrics."""
        index = output["seed_index"]
        output.update(particle_count=1000, active_particles=1000, particles=[
            {"lon_deg": 10.0 + (n % 10) * 1e-3, "lat_deg": 10.0 + (n % 7) * 1e-3, "z_m": 100.0 + index + n % 5,
             "mass_kg": 1e-3} for n in range(1000)])

    def ensemble(self, **special):
        members = {f"seed_{n:03d}": {"change": self.particles} for n in range(10)}
        for name, options in special.items():
            members[name] = {**members[name], **options}
        return self.run_ensemble(**members)[0]

    @staticmethod
    def runner_check(verdict="CONSISTENT"):
        """The synthetic runner writes no metrics of its own, so their cross-check is replaced."""
        return mock.patch.object(candidate_ensemble.evaluate_case, "_cross_check_runner_metrics",
                                 return_value={"verdict": verdict, "checks": []})

    def aggregate(self, path, verdict="CONSISTENT"):
        with self.runner_check(verdict):
            return statistics.aggregate_ensembles(path, None)

    def test_candidate_ensemble_without_an_original_stays_blocked(self):
        summary = self.aggregate(self.ensemble())
        self.assertEqual(summary["state"], "BLOCKED")
        side = summary["ensembles"][CANDIDATE]
        self.assertEqual((side["evidence_state"], len(side["realizations"])), ("VERIFIED", 10))
        self.assertEqual(side["execution"]["qualification"], "DIAGNOSTIC_NOT_PRODUCTION_FULL_PHYSICS")
        self.assertEqual(side["members"][3]["identity"]["philox_key"], [3737180558, 305419896])
        height, = (entry for entry in summary["statistics"][CANDIDATE]["scalars"]
                   if entry["output"] == "z_m" and entry["weighting"] == "particle_count")
        self.assertAlmostEqual(height["statistics"]["mean"], 106.5, places=9)
        self.assertAlmostEqual(height["statistics"]["sample_std"], math.sqrt(82.5 / 9), places=9)
        self.assertIn("ORACLE_ENSEMBLE_MISSING", {reason["code"] for reason in summary["state_reasons"]})
        self.assertTrue(summary["statistics"][CANDIDATE]["pair_metrics_not_aggregated"])

    def test_incomplete_or_changed_ensembles_are_reported_but_not_used(self):
        def state(summary):
            self.assertEqual(summary["statistics"][CANDIDATE]["scalars"], [])
            return summary["state"], summary["ensembles"][CANDIDATE]["evidence_state"]
        summary = self.aggregate(self.ensemble(seed_004={"exit_code": 1}))
        self.assertEqual(state(summary), ("BLOCKED", "INCOMPLETE"))
        side = summary["ensembles"][CANDIDATE]
        self.assertEqual(side["counts"], {"requested": 10, "completed": 9, "failed": 1, "missing": 0})
        self.assertIn("exited with 1", side["members"][4]["failure"])
        self.assertEqual(len(side["realizations"]), 9)

        subset, _ = self.run_ensemble(leading=2)
        self.assertEqual(state(self.aggregate(subset)), ("BLOCKED", "NOT_THE_DECLARED_ENSEMBLE"))
        self.assertEqual(state(self.aggregate(self.data / "absent.json")), ("BLOCKED", "MISSING"))

        changed = self.ensemble()
        raw = next((changed.parent / "members/seed_002").rglob("seed_002.json"))
        raw.write_bytes(raw.read_bytes() + b" ")
        self.assertEqual(state(self.aggregate(changed)), ("INTEGRITY_ERROR", "INTEGRITY_ERROR"))

    def test_mass_loss_of_one_seed_fails_the_summary(self):
        def lose_mass(output):
            self.particles(output)
            for particle in output["particles"][:100]:
                particle["mass_kg"] = 0.5e-3
        summary = self.aggregate(self.ensemble(seed_007={"change": lose_mass}))
        self.assertEqual(summary["state"], "FAIL")
        gate = summary["deterministic_invariants"]["members"]["candidate:seed_007"]
        self.assertIn(("FAIL", "INV-MASS-CLOSURE"),
                      {(entry["verdict"], entry["invariant_id"]) for entry in gate["violations"]})

    def test_refused_member_evaluation_is_an_integrity_error(self):
        path = self.ensemble()
        for summary in (self.aggregate(path, "DIVERGENT"), statistics.aggregate_ensembles(path, None)):
            self.assertEqual(summary["state"], "INTEGRITY_ERROR")
            self.assertEqual(summary["statistics"][CANDIDATE]["scalars"], [])
            self.assertEqual({gate["verdict"] for gate in summary["deterministic_invariants"]["members"].values()},
                             {"INTEGRITY_ERROR"})

    def test_command_writes_once_and_reports_the_state(self):
        path, output = self.ensemble(), self.data / "summary.json"
        arguments = ["--candidate-index", str(path), "--output", str(output)]
        with self.runner_check(), mock.patch("builtins.print"):
            self.assertEqual(statistics.main(arguments), statistics.EXIT_CODES["BLOCKED"])
            first = output.read_bytes()
            self.assertEqual(statistics.main(arguments), 3)
            self.assertEqual(output.read_bytes(), first)
            output.write_bytes(b"other evidence")
            with self.assertRaises(ValueError):
                statistics.main(arguments)
            with self.assertRaises(SystemExit):
                statistics.main(["--output", str(output)])


class NativeOriginalTest(unittest.TestCase):
    """A retained native FLEXPART 11.2 output, read by the existing #54/#55 path."""

    def test_real_original_records_keep_units_and_windows(self):
        proof = test_oracle_ensemble.NATIVE_PROOF
        receipt = json.loads((proof / "run_manifest.json").read_bytes())
        case, = receipt["cases"]
        side = Synthetic(ORACLE, [0.0], repetitions=5).side
        with tempfile.TemporaryDirectory() as temporary:
            evidence = Path(temporary) / case["case_id"]
            shutil.copytree(proof, evidence)
            report = oracle_ensemble.member_report(statistics.ROOT, {"case": case}, {
                "member_id": "native", "raw": evidence / "raw", "search_root": Path(temporary),
                "run_manifest": evidence / "run_manifest.json", "run": {"receipt": receipt}})
        # Five equal repetitions of a deterministic original are one realization.
        scalars, unavailable, _ = statistics.aggregate_side(
            CONTRACT, side, {member["member_id"]: report for member in side["members"]}, stochastic=False)
        heights = [entry for entry in scalars.values()
                   if entry["metric_id"] == "grid.vertical.mean_height" and entry["statistics"]]
        self.assertEqual(len({json.dumps(entry["time_window"]) for entry in heights}), len(heights))
        self.assertGreater(len(heights), 1)
        for entry in heights:
            self.assertEqual((entry["unit"], entry["status"], entry["statistics"]["n"], entry["quantity"]),
                             ("m", "DETERMINISTIC", 1, "air_concentration"))
        azimuth = {entry["reason_code"] for entry in scalars.values() if entry["output"] == "major_axis_azimuth_deg"}
        self.assertEqual(azimuth, {"AXIAL_DIRECTION"})
        self.assertIn("MISSING_EVIDENCE/PARTICLE_DUMP_UNAVAILABLE",
                      {reason for entry in unavailable for reason in entry["member_reasons"]})


class EquivalenceTest(unittest.TestCase):
    """The rules on #52 reports; the report verification itself belongs to #52."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.sides = {role: Synthetic(role, [1.0, 2.0]).side for role in statistics.ROLES}

    def evaluate(self, pairs, verdict=statistics.EQUIVALENT, verify=None, **changes):
        bindings = []
        for number, (candidate, oracle) in enumerate(pairs):
            (self.folder / f"{number}.json").write_text(json.dumps({"verdict": verdict}), encoding="utf-8")
            bindings.append({"report": f"{number}.json", "run_manifest": "run.json", "expected_run_id": "r",
                             "selection": {"candidate_execution_id": f"{candidate:064x}",
                                           "oracle_execution_id": f"{oracle:064x}"},
                             "oracle_input_dir": "options", "search_roots": ["."], **changes})
        path = self.folder / "bindings.json"
        path.write_text(json.dumps(bindings), encoding="utf-8")
        module = statistics.input_equivalence
        with mock.patch.object(module, "verify_report_binding", side_effect=verify) as self.verify, \
                mock.patch.object(module, "read_equivalent_report"):
            return statistics.ensemble_equivalence(path, self.sides, Path("CASE.json"))

    def test_every_member_needs_a_verified_report(self):
        result = self.evaluate([(0, 0), (1, 1)])
        self.assertEqual((result["verdict"], result["uncovered"]), ("INPUT_EQUIVALENT", []))
        self.assertEqual(self.verify.call_args.kwargs["candidate_execution_id"], f"{1:064x}")
        self.assertEqual(self.verify.call_args.kwargs["expected_run_id"], "r")
        result = self.evaluate([(0, 0), (1, 0)])
        self.assertEqual((result["verdict"], result["uncovered"]),
                         ("INPUT_EQUIVALENCE_NOT_DEMONSTRATED", ["oracle:m1.0"]))
        self.assertEqual(self.evaluate([])["verdict"], "INPUT_EQUIVALENCE_NOT_DEMONSTRATED")
        self.assertEqual(len(statistics.ensemble_equivalence(None, self.sides, None)["uncovered"]), 4)

    def test_other_verdicts_and_foreign_reports_do_not_pass(self):
        for verdict in ("INPUT_MISMATCH", "INPUT_EQUIVALENCE_NOT_DEMONSTRATED"):
            self.assertEqual(self.evaluate([(0, 0), (1, 1)], verdict)["verdict"], verdict)
        self.assertRegex(self.evaluate([(0, 7)])["reason"], "foreign oracle execution")
        for change in ({"extra": 1}, {"report": "absent.json"}):
            self.assertEqual(self.evaluate([(0, 0)], **change)["verdict"], "INTEGRITY_ERROR")

    def test_real_verifier_refuses_an_unbound_report(self):
        (self.folder / "0.json").write_text("{}", encoding="utf-8")
        binding = {"report": "0.json", "run_manifest": "run.json", "expected_run_id": "r", "selection": {
            "candidate_execution_id": f"{0:064x}", "oracle_execution_id": f"{0:064x}"},
            "oracle_input_dir": "options", "search_roots": []}
        (self.folder / "bindings.json").write_text(json.dumps([binding]), encoding="utf-8")
        result = statistics.ensemble_equivalence(self.folder / "bindings.json", self.sides, Path("CASE.json"))
        self.assertEqual((result["verdict"], result["reports"]), ("INTEGRITY_ERROR", []))
        self.assertTrue(issubclass(statistics.input_equivalence.InputEquivalenceError, RECEIPT_ERRORS))


if __name__ == "__main__":
    unittest.main()
