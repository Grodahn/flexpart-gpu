#!/usr/bin/env python3
"""Synthetic self-tests of the scientific verdict engine (#59).

Every margin here is an invented number for an invented case. The samples have a mean and a
spread that can be checked by hand, so each expected verdict follows from the rule alone.
"""
import copy
import contextlib
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import ensemble_statistics as statistics  # noqa: E402
import invariants  # noqa: E402
import scientific_verdict as verdicts  # noqa: E402
from test_ensemble_statistics import CANDIDATE, CASE, ORACLE, Synthetic, scalar, summarize  # noqa: E402

RULES_ID, RULES_PATH = "SYNTHETIC-RULES", "evaluation/acceptance/synthetic.json"
PRODUCTION = {"qualification": "SYNTHETIC_PRODUCTION", "evidence": "SYNTHETIC_HARDWARE",
              "execution_path": "synthetic", "adapter": "synthetic"}
# Ten values with mean 0 and sample standard deviation 1.
UNIT = [sign * math.sqrt(0.9) for sign in (-1.0, 1.0)] * 5
# Welch with equal sizes and spreads: 18 degrees of freedom, standard error sqrt(2/10).
HALF_WIDTH = 1.7340636 * math.sqrt(0.2)  # t(0.95, 18) of the published tables


def heights(mean, spread=1.0, values=UNIT):
    return [mean + spread * value for value in values]


def make_rules(summary, gates=(), criteria=(), **changes):
    """Rules for the case, the contracts and the mean height of a synthetic summary."""
    return {"schema": {"id": "flexpart-gpu.acceptance-rules", "version": 1}, "id": RULES_ID, "version": 1,
            "owner_issue": 59, "rationale": "Synthetic numbers without a scientific meaning.", "purpose": "scientific",
            "case": {key: CASE[key] for key in ("case_id", "case_manifest_sha256")},
            "contracts": {name: {key: used[key] for key in ("id", "version", "sha256")}
                          for name, used in summary["contracts"].items()},
            "accepted_candidate_evidence": {key: [PRODUCTION[key]] for key in ("qualification", "evidence")},
            "deterministic_gates": list(gates), "equivalence_criteria": list(criteria), **changes}


def selector(summary):
    entry, names = scalar(summary, ORACLE), json.loads(verdicts.RULES_SCHEMA_PATH.read_bytes())
    return {name: entry[name] for name in names["$defs"]["scalar"]["properties"]}


def criterion(summary, lower=-2.0, upper=2.0, estimand=verdicts.DIFFERENCE, **changes):
    return {"id": "MEAN-HEIGHT", "estimand": estimand, "scalar": selector(summary),
            "margins": {"lower": lower, "upper": upper}, "confidence_level": 0.9,
            "minimum_realizations": {CANDIDATE: 10, ORACLE: 10}, "rationale": "synthetic", **changes}


def gate(summary, lower=None, upper=None, role=CANDIDATE, kind=verdicts.EVERY_REALIZATION):
    return {"id": "HEIGHT-LIMIT", "kind": kind, **({"role": role} if kind == verdicts.EVERY_REALIZATION else {}),
            "scalar": selector(summary), "limits": {"lower": lower, "upper": upper}, "rationale": "synthetic"}


class VerdictTest(unittest.TestCase):
    """Runs the public entry point on a temporary repository that holds the synthetic rules."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.git("init", "-q")
        self.empty = self.register()

    def git(self, *arguments):
        return subprocess.run(["git", "-C", str(self.project), "-c", "user.name=test", "-c", "user.email=test@invalid",
                               "-c", "commit.gpgsign=false", *arguments], check=True, capture_output=True,
                              text=True).stdout.strip()

    def register(self, rules=None, **entry):
        """Commit a registry with these rules and return the revision."""
        entries = []
        if rules is not None:
            (self.project / RULES_PATH).write_text(json.dumps(rules), encoding="utf-8")
            entries = [{"id": rules["id"], "version": rules["version"], "path": RULES_PATH,
                        "sha256": statistics.canonical_sha256(rules), "owner_issue": rules["owner_issue"], **entry}]
        path = self.project / verdicts.REGISTRY
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema": verdicts.REGISTRY_SCHEMA, "rules": entries}), encoding="utf-8")
        self.git("add", ".")
        self.git("commit", "-q", "--allow-empty", "-m", "rules")
        return self.git("rev-parse", "HEAD")

    @staticmethod
    def summary(candidate, oracle, revision=None, execution=PRODUCTION, **options):
        """Summary of two samples or of two prepared ``Synthetic`` ensembles."""
        sides = [side if isinstance(side, Synthetic) else Synthetic(role, side)
                 for role, side in ((CANDIDATE, candidate), (ORACLE, oracle))]
        sides[0].side["execution"] = execution
        sides[0].side["request"] = {"case": CASE, "build": {"revision": revision}}
        return summarize(*sides, **options)

    def judge(self, candidate, oracle, build, *, execution=PRODUCTION, predeclared=True, **options):
        """Register the rules that ``build`` makes from a summary and judge that summary."""
        draft = self.summary(candidate, oracle, self.empty, execution, **options)
        self.rules = build(draft)
        revision = self.register(self.rules)
        return self.apply(self.summary(candidate, oracle, revision if predeclared else self.empty, execution, **options))

    def apply(self, summary, version=1):
        document = verdicts.apply_rules(summary, RULES_ID, version, self.project)
        verdicts.validate_verdict(document)
        return document

    def codes(self, document):
        return {reason["code"] for reason in document["reasons"]}

    # --- Equivalence -----------------------------------------------------------------

    def equivalence(self, shift, *, lower=-2.0, upper=2.0, spread=1.0, **options):
        return self.judge(heights(100.0 + shift, spread), heights(100.0, spread), lambda summary: make_rules(
            summary, criteria=[criterion(summary, lower, upper)]), **options)

    def test_interval_inside_across_and_outside_of_the_margins(self):
        # The interval is shift +- HALF_WIDTH, so its position relative to +-2 is known.
        for shift, expected, code in (
                (0.0, "PASS", "INTERVAL_WITHIN_MARGINS"), (2.0 - HALF_WIDTH - 1e-4, "PASS", "INTERVAL_WITHIN_MARGINS"),
                (2.0 - HALF_WIDTH + 1e-4, "INCONCLUSIVE", "INTERVAL_CROSSES_MARGIN"),
                (-2.0, "INCONCLUSIVE", "INTERVAL_CROSSES_MARGIN"),
                (2.0 + HALF_WIDTH - 1e-4, "INCONCLUSIVE", "INTERVAL_CROSSES_MARGIN"),
                (2.0 + HALF_WIDTH + 1e-4, "FAIL", "INTERVAL_OUTSIDE_MARGINS"),
                (-2.0 - HALF_WIDTH - 1e-4, "FAIL", "INTERVAL_OUTSIDE_MARGINS")):
            with self.subTest(shift=shift):
                document = self.equivalence(shift)
                result, = document["stochastic"]["criteria"]
                self.assertEqual((document["verdict"], result["verdict"], result["code"]), (expected, expected, code))
                self.assertEqual((document["reasons"], document["deterministic"]["verdict"]), ([], None))
                contrast = result["observed"]["contrasts"]["upper"]
                self.assertAlmostEqual(contrast["upper"], shift + HALF_WIDTH - 2.0, places=6)
                self.assertAlmostEqual(contrast["degrees_of_freedom"], 18.0, places=9)

    def test_significance_is_not_equivalence_and_no_significance_is_not_either(self):
        # Significant (interval without zero) but irrelevant: 1.0 is inside the margins of 2.
        document = self.equivalence(1.0)
        interval = document["stochastic"]["criteria"][0]["observed"]["contrasts"]["upper"]
        self.assertGreater(interval["lower"] + 2.0, 0.0)
        self.assertEqual(document["verdict"], "PASS")
        # Equal means without significance, but far too uncertain for a statement.
        self.assertEqual(self.equivalence(0.0, spread=10.0)["verdict"], "INCONCLUSIVE")

    def test_uncertainty_of_both_ensembles_counts(self):
        for noisy in (CANDIDATE, ORACLE):
            spreads = {CANDIDATE: 0.1, ORACLE: 0.1, noisy: 10.0}
            document = self.judge(heights(100.0, spreads[CANDIDATE]), heights(100.0, spreads[ORACLE]),
                                  lambda summary: make_rules(summary, criteria=[criterion(summary)]))
            self.assertEqual(document["verdict"], "INCONCLUSIVE")
            contrast = document["stochastic"]["criteria"][0]["observed"]["contrasts"]["lower"]
            self.assertAlmostEqual(contrast["standard_error"], math.sqrt((100.0 + 0.01) / 10), places=12)

    def test_the_level_of_the_rule_is_used(self):
        for level, expected in ((0.9, "PASS"), (0.99, "INCONCLUSIVE")):  # t(0.995, 18) = 2.878
            document = self.judge(heights(101.0), heights(100.0), lambda summary: make_rules(
                summary, criteria=[criterion(summary, confidence_level=level)]))
            self.assertEqual(document["verdict"], expected)

    def test_ratio_of_means(self):
        # Contrast candidate - m * 100 with standard error sqrt((1 + m^2) / 10).
        def ratio(mean):
            return self.judge(heights(mean), heights(100.0), lambda summary: make_rules(
                summary, criteria=[criterion(summary, 0.9, 1.1, verdicts.RATIO)]))
        for mean, expected in ((100.0, "PASS"), (110.0, "INCONCLUSIVE"), (112.0, "FAIL"), (88.0, "FAIL"),
                               (109.0, "PASS")):
            with self.subTest(mean=mean):
                document = ratio(mean)
                observed = document["stochastic"]["criteria"][0]["observed"]
                self.assertEqual(document["verdict"], expected)
                self.assertAlmostEqual(observed["ratio"], mean / 100.0, places=12)
                self.assertAlmostEqual(observed["contrasts"]["upper"]["contrast"], mean - 110.0, places=10)
                self.assertAlmostEqual(observed["contrasts"]["upper"]["standard_error"], math.sqrt(2.21 / 10), places=12)

    def test_ratio_needs_a_positive_reference_mean(self):
        document = self.judge(heights(0.1), heights(0.1), lambda summary: make_rules(
            summary, criteria=[criterion(summary, 0.9, 1.1, verdicts.RATIO)]))
        self.assertEqual(document["stochastic"]["criteria"][0]["code"], "REFERENCE_MEAN_NOT_POSITIVE")
        self.assertEqual(document["verdict"], "INCONCLUSIVE")

    def test_small_and_constant_samples_are_inconclusive(self):
        for candidate, code in ((heights(100.0)[:9], "BELOW_MINIMUM_REALIZATIONS"), ([100.0], "SINGLE_REALIZATION"),
                                ([100.0] * 10, "ZERO_VARIANCE")):
            document = self.judge(candidate, heights(100.0), lambda summary: make_rules(
                summary, criteria=[criterion(summary)]))
            self.assertEqual((document["verdict"], document["stochastic"]["criteria"][0]["code"]), ("INCONCLUSIVE", code))
        document = self.judge(heights(100.0), heights(100.0), lambda summary: make_rules(summary, criteria=[
            criterion(summary, minimum_realizations={CANDIDATE: 10, ORACLE: 11})]))
        self.assertEqual((document["verdict"], document["stochastic"]["criteria"][0]["code"]),
                         ("INCONCLUSIVE", "BELOW_DECLARED_REALIZATIONS"))

    def test_missing_scalar_is_missing_evidence(self):
        for field, value in (("output", "z_q50_m"), ("weighting", "mass_kg"), ("definition_version", 99)):
            def build(summary, field=field, value=value):
                rule = criterion(summary)
                return make_rules(summary, criteria=[{**rule, "scalar": {**rule["scalar"], field: value}}])
            document = self.judge(heights(100.0), heights(100.0), build)
            self.assertEqual((document["verdict"], document["stochastic"]["criteria"][0]["code"]),
                             ("BLOCKED_MISSING_EVIDENCE", "SCALAR_UNAVAILABLE"))

    # --- Deterministic gates ---------------------------------------------------------

    def test_gate_judges_every_realization_and_not_the_mean(self):
        outlier = heights(100.0)[:9] + [150.0]
        document = self.judge(outlier, heights(100.0), lambda summary: make_rules(
            summary, gates=[gate(summary, upper=120.0)], criteria=[criterion(summary, -99.0, 99.0)]))
        self.assertEqual(document["verdict"], "FAIL")
        self.assertEqual((document["deterministic"]["verdict"], document["stochastic"]["verdict"]), ("FAIL", "PASS"))
        self.assertEqual(document["deterministic"]["gates"][0]["observed"]["violations"],
                         [{"members": ["m9.0"], "value": 150.0}])

    def test_gate_and_criterion_are_separate_results(self):
        document = self.judge(heights(110.0), heights(100.0), lambda summary: make_rules(
            summary, gates=[gate(summary, lower=0.0)], criteria=[criterion(summary)]))
        self.assertEqual((document["verdict"], document["deterministic"]["verdict"], document["stochastic"]["verdict"]),
                         ("FAIL", "PASS", "FAIL"))

    def test_deterministic_case(self):
        for value, expected in ((100.5, "PASS"), (101.0, "PASS"), (101.5, "FAIL")):
            document = self.judge([value], [100.0], lambda summary: make_rules(summary, gates=[
                gate(summary, -1.0, 1.0, kind=verdicts.DETERMINISTIC_DIFFERENCE)]), stochastic=False)
            self.assertEqual((document["verdict"], document["stochastic"]["verdict"]), (expected, None))
            self.assertEqual(document["deterministic"]["gates"][0]["observed"], {"difference": value - 100.0})

    def test_rules_must_fit_the_kind_of_case(self):
        difference = {"kind": verdicts.DETERMINISTIC_DIFFERENCE, "lower": -1.0, "upper": 1.0}
        for stochastic, build in (
                (True, lambda summary: make_rules(summary, gates=[gate(summary, upper=1e6)])),
                (True, lambda summary: make_rules(summary, gates=[gate(summary, **difference)],
                                                  criteria=[criterion(summary)])),
                (False, lambda summary: make_rules(summary, criteria=[criterion(summary)]))):
            values = heights(100.0) if stochastic else [100.0]
            self.assertEqual(self.judge(values, values, build, stochastic=stochastic)["verdict"], "INTEGRITY_ERROR")

    # --- Evidence --------------------------------------------------------------------

    def passing_rules(self, summary):
        return make_rules(summary, criteria=[criterion(summary)])

    def test_input_equivalence_not_demonstrated(self):
        for verdict in (statistics.NOT_DEMONSTRATED, "INPUT_MISMATCH"):
            document = self.judge(heights(100.0), heights(100.0), self.passing_rules, verdict=verdict)
            self.assertEqual(document["verdict"], "INPUT_EQUIVALENCE_NOT_DEMONSTRATED")
            self.assertEqual((self.codes(document), document["criteria_outcome"]), ({verdict}, None))
            self.assertEqual(document["stochastic"]["criteria"], [])

    def test_missing_ensemble_is_missing_evidence(self):
        oracle = Synthetic(ORACLE, heights(100.0))
        oracle.side, oracle.reports = statistics._side(ORACLE, statistics.MISSING, "no index"), {}
        self.register(self.passing_rules(self.summary(heights(100.0), heights(100.0))))
        document = self.apply(self.summary(heights(100.0), oracle, verdict=statistics.NOT_DEMONSTRATED))
        self.assertEqual(document["verdict"], "BLOCKED_MISSING_EVIDENCE")
        self.assertIn("ORACLE_ENSEMBLE_MISSING", self.codes(document))

    def broken_invariant(self, verdict, error):
        """Equal ensembles, but one member has another #54 result."""
        candidate = Synthetic(CANDIDATE, heights(100.0))
        entry = candidate.reports["m3.0"]["deterministic_invariants"]
        realization = {"realization_id": "candidate:m3.0", "role": CANDIDATE, "invariants": [
            {"invariant_id": "INV-FIELD-FINITE", "verdict": verdict, "error_id": error, "detail": "synthetic"}]}
        entry.update(invariants.assemble_gate(invariants.load_contract(), {"case_id": CASE["case_id"]}, [realization], []))
        self.register(self.passing_rules(self.summary(heights(100.0), heights(100.0))))
        return self.apply(self.summary(candidate, heights(100.0)))

    def test_one_broken_invariant_decides(self):
        for verdict, error, expected in (("FAIL", "SCIENTIFIC_INVARIANT_FAILED", "FAIL"),
                                         ("BLOCKED", "MISSING_EVIDENCE", "BLOCKED_MISSING_EVIDENCE"),
                                         ("INTEGRITY_ERROR", "EVALUATION_INTEGRITY_ERROR", "INTEGRITY_ERROR")):
            with self.subTest(verdict=verdict):
                document = self.broken_invariant(verdict, error)
                self.assertEqual((document["verdict"], self.codes(document)), (expected, {f"INVARIANT_{verdict}"}))
                self.assertIn("m3.0", document["reasons"][0]["detail"])

    def test_changed_summary_is_an_integrity_error(self):
        self.equivalence(0.0)
        original = self.summary(heights(105.0), heights(100.0), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.apply(original)["verdict"], "FAIL")

        def forge(change, renew=True):
            summary = copy.deepcopy(original)
            change(summary)
            if renew:
                summary["summary_id"] = statistics.derive_summary_id(summary)
            return self.apply(summary)
        def mean(summary):
            scalar(summary, CANDIDATE)["statistics"]["mean"] = 100.0
        def equivalence(summary):
            summary["input_equivalence"]["verdict"] = statistics.NOT_DEMONSTRATED
        def member(summary):
            next(iter(summary["deterministic_invariants"]["members"].values()))["verdict"] = "FAIL"
        def contract(summary):
            summary["contracts"]["statistics"]["sha256"] = "0" * 64
        for change, renew in ((mean, False), (mean, True), (equivalence, True), (member, True), (contract, True),
                              (lambda summary: summary.pop("statistics"), True)):
            document = forge(change, renew)
            self.assertEqual((document["verdict"], document["case"], document["criteria_outcome"]),
                             ("INTEGRITY_ERROR", None, None))
        self.assertEqual(self.apply({})["verdict"], "INTEGRITY_ERROR")

    # --- Rules -----------------------------------------------------------------------

    def test_without_registered_rules_there_is_no_verdict(self):
        document = self.apply(self.summary(heights(100.0), heights(100.0), self.empty))
        self.assertEqual((document["verdict"], self.codes(document)),
                         ("BLOCKED_MISSING_EVIDENCE", {"RULES_NOT_REGISTERED"}))
        self.equivalence(0.0)
        self.assertEqual(self.codes(self.apply(self.summary(heights(100.0), heights(100.0), self.empty), version=2)),
                         {"RULES_NOT_REGISTERED"})

    def test_provenance_names_the_rules(self):
        document = self.equivalence(0.0)
        self.assertEqual(document["rules"], {
            "id": RULES_ID, "version": 1, "predeclaration": "PREDECLARED", "registration": {
                "id": RULES_ID, "version": 1, "path": RULES_PATH, "owner_issue": 59,
                "sha256": statistics.canonical_sha256(self.rules)}})
        self.assertEqual(document["scope"], PRODUCTION)

    def test_rewritten_rules_are_refused(self):
        self.assertEqual(self.equivalence(3.0)["verdict"], "FAIL")
        summary = self.summary(heights(103.0), heights(100.0), self.git("rev-parse", "HEAD"))
        relaxed = copy.deepcopy(self.rules)
        relaxed["equivalence_criteria"][0]["margins"] = {"lower": -9.0, "upper": 9.0}
        # Changed file with the old registration.
        (self.project / RULES_PATH).write_text(json.dumps(relaxed), encoding="utf-8")
        self.assertEqual(self.apply(summary)["verdict"], "INTEGRITY_ERROR")
        # Changed file and registration: the candidate revision still knows the old hash.
        self.register(relaxed)
        document = self.apply(summary)
        self.assertEqual(document["verdict"], "INTEGRITY_ERROR")
        self.assertIn("differs from its registration", document["reasons"][0]["detail"])
        # A new version is allowed, but the finished run cannot get a scientific verdict from it.
        self.register({**relaxed, "version": 2})
        document = self.apply(summary, version=2)
        self.assertEqual((document["verdict"], self.codes(document), document["criteria_outcome"]),
                         ("DIAGNOSTIC", {"RULES_NOT_PREDECLARED"}, "PASS"))

    def test_unknown_candidate_revision_cannot_prove_the_predeclaration(self):
        self.equivalence(0.0)
        document = self.apply(self.summary(heights(100.0), heights(100.0), "f" * 40))
        self.assertEqual((document["verdict"], self.codes(document)),
                         ("BLOCKED_MISSING_EVIDENCE", {"PREDECLARATION_NOT_VERIFIABLE"}))
        # The weaker state DIAGNOSTIC does not replace the missing evidence.
        document = self.apply(self.summary(heights(100.0), heights(100.0), "f" * 40, {**PRODUCTION, "evidence": "OTHER"}))
        self.assertEqual((document["verdict"], self.codes(document)),
                         ("BLOCKED_MISSING_EVIDENCE", {"PREDECLARATION_NOT_VERIFIABLE", "CANDIDATE_EVIDENCE"}))

    def test_other_evidence_classes_and_diagnostic_rules_are_diagnostic(self):
        for name in ("qualification", "evidence"):
            document = self.equivalence(0.0, execution={**PRODUCTION, name: "OTHER"})
            self.assertEqual((document["verdict"], self.codes(document), document["criteria_outcome"]),
                             ("DIAGNOSTIC", {f"CANDIDATE_{name.upper()}"}, "PASS"))
        document = self.judge(heights(110.0), heights(100.0), lambda summary: make_rules(
            summary, criteria=[criterion(summary)], purpose="diagnostic"))
        self.assertEqual((document["verdict"], self.codes(document), document["criteria_outcome"]),
                         ("DIAGNOSTIC", {"DIAGNOSTIC_RULES"}, "FAIL"))
        # Diagnostic evidence does not hide a blocked or broken input.
        document = self.equivalence(0.0, execution={**PRODUCTION, "evidence": "OTHER"},
                                    verdict=statistics.NOT_DEMONSTRATED)
        self.assertEqual(document["verdict"], "INPUT_EQUIVALENCE_NOT_DEMONSTRATED")

    def test_rules_of_another_case_or_contract_are_refused(self):
        for field, value in (("case", {"case_id": "OTHER", "case_manifest_sha256": "c" * 64}),
                             ("case", {"case_id": "SYNTHETIC", "case_manifest_sha256": "a" * 64})):
            document = self.judge(heights(100.0), heights(100.0), lambda summary: make_rules(
                summary, criteria=[criterion(summary)], **{field: value}))
            self.assertEqual(document["verdict"], "INTEGRITY_ERROR")
        for name in ("statistics", "metrics", "invariants"):
            def build(summary, name=name):
                rules = self.passing_rules(summary)
                rules["contracts"][name]["sha256"] = "0" * 64
                return rules
            self.assertEqual(self.judge(heights(100.0), heights(100.0), build)["verdict"], "INTEGRITY_ERROR")

    def test_invalid_rules_are_refused(self):
        summary = self.summary(heights(100.0), heights(100.0), self.empty)
        good = criterion(summary)
        verdicts.validate_rules(make_rules(summary, gates=[gate(summary, 0.0, 1.0)], criteria=[good]))
        no_margin = {key: value for key, value in good.items() if key != "margins"}
        for gates, criteria in (
                ([], []), ([], [good, good]), ([gate(summary)], []), ([gate(summary, 2.0, 1.0)], []), ([], [no_margin]),
                ([], [criterion(summary, 0.0, 1.0)]), ([], [criterion(summary, -1.0, 1.0, verdicts.RATIO)]),
                ([], [criterion(summary, 0.9, 0.95, verdicts.RATIO)]), ([], [criterion(summary, confidence_level=0.5)]),
                ([], [criterion(summary, minimum_realizations={CANDIDATE: 1, ORACLE: 10})]),
                ([], [criterion(summary, unknown=1)])):
            with self.assertRaises(ValueError):
                verdicts.validate_rules(make_rules(summary, gates=gates, criteria=criteria))

    def test_wrong_unit_and_double_registration_are_refused(self):
        def build(summary):
            rule = criterion(summary)
            return make_rules(summary, criteria=[{**rule, "scalar": {**rule["scalar"], "unit": "km"}}])
        self.assertEqual(self.judge(heights(100.0), heights(100.0), build)["verdict"], "INTEGRITY_ERROR")
        self.equivalence(0.0)
        path = self.project / verdicts.REGISTRY
        registry = json.loads(path.read_bytes())
        path.write_text(json.dumps({**registry, "rules": registry["rules"] * 2}), encoding="utf-8")
        self.assertEqual(self.apply(self.summary(heights(100.0), heights(100.0), self.empty))["verdict"],
                         "INTEGRITY_ERROR")

    def test_every_summary_reason_has_a_verdict(self):
        summary = self.summary(heights(100.0), heights(100.0), self.empty)
        for state, expected in (("INTEGRITY_ERROR", "INTEGRITY_ERROR"), ("FAIL", "FAIL"),
                                ("BLOCKED", "BLOCKED_MISSING_EVIDENCE")):
            summary["state_reasons"] = [{"state": state, "code": "ANY", "detail": ""}]
            self.assertEqual(verdicts.evidence_reasons(summary)[0]["verdict"], expected)
        self.assertEqual(verdicts.worst([]), "BLOCKED_MISSING_EVIDENCE")
        self.assertEqual(set(verdicts.EXIT_CODES), {*verdicts.PRECEDENCE, "DIAGNOSTIC"})
        self.assertEqual([name for name, code in verdicts.EXIT_CODES.items() if code == 0], ["PASS"])

    def test_dateline_is_no_linear_difference(self):
        entries = [{"output": "lon_deg", "values": [179.9]}, {"output": "lon_deg", "values": [-179.9]}]
        name = statistics.load_contract()["longitude_outputs"][0]
        self.assertTrue(verdicts.crosses_dateline([{**entry, "output": name} for entry in entries]))
        self.assertFalse(verdicts.crosses_dateline([{**entry, "output": "z_m"} for entry in entries]))


class CommandTest(unittest.TestCase):
    """The command line on the real registry, which must not contain a synthetic rule."""

    def run_main(self, *arguments):
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            return verdicts.main([str(argument) for argument in arguments]), out.getvalue()

    def test_command(self):
        with tempfile.TemporaryDirectory() as temporary:
            source, output = Path(temporary) / "summary.json", Path(temporary) / "new/verdict.json"
            source.write_text(json.dumps(VerdictTest.summary(heights(1.0), heights(1.0))), encoding="utf-8")
            code, text = self.run_main("--summary", source, "--rules", "SYNTHETIC-RULES@1", "--output", output)
            self.assertEqual(code, 3)
            self.assertIn("RULES_NOT_REGISTERED", text)
            data = output.read_bytes()
            self.assertEqual(self.run_main("--summary", source, "--rules", "SYNTHETIC-RULES@1", "--output", output)[0], 3)
            self.assertEqual(output.read_bytes(), data)
            # Another result does not replace the file, and no error uses the exit code of FAIL.
            self.assertEqual(self.run_main("--summary", source, "--rules", "OTHER@1", "--output", output)[0], 2)
            self.assertEqual(output.read_bytes(), data)
            source.write_text("{", encoding="utf-8")
            self.assertEqual(self.run_main("--summary", source, "--rules", "OTHER@1", "--output", output)[0], 2)

    def test_committed_registry_is_valid(self):
        registry = json.loads((verdicts.ROOT / verdicts.REGISTRY).read_bytes())
        self.assertEqual(registry["schema"], verdicts.REGISTRY_SCHEMA)
        for entry in registry["rules"]:
            verdicts.load_rules(entry["id"], entry["version"])
        registered = {(verdicts.ROOT / entry["path"]).name for entry in registry["rules"]}
        present = {path.name for path in (verdicts.ROOT / verdicts.REGISTRY).parent.glob("*.json")}
        self.assertEqual(present, registered | {"registry.json"})


if __name__ == "__main__":
    unittest.main()
