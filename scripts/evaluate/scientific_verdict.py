#!/usr/bin/env python3
"""Apply predeclared scientific acceptance rules to an ensemble summary (#59).

The rules belong to the physics issues and to #43. This module reads them by identifier and
version from ``evaluation/acceptance/registry.json``, never writes them and has no default
margin: a case without registered rules has no verdict. Statistics and evidence state come from
the #58 summary. Deterministic gates and stochastic equivalence criteria are separate results.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import distributional  # noqa: E402
import ensemble_statistics as ensembles  # noqa: E402
import invariants  # noqa: E402
import metrics  # noqa: E402
from ensemble_statistics import CANDIDATE, ORACLE, ROOT, canonical_sha256, provenance, validate_case_document  # noqa: E402

REGISTRY = "evaluation/acceptance/registry.json"
REGISTRY_SCHEMA = {"id": "flexpart-gpu.acceptance-rules-registry", "version": 1}
RULES_SCHEMA_PATH = ROOT / "schemas/acceptance-rules-v1.schema.json"
SCHEMA = {"id": "flexpart-gpu.scientific-verdict", "version": 1}
SCHEMA_PATH = ROOT / "schemas/scientific-verdict-v1.schema.json"

INTEGRITY_ERROR, FAIL = "INTEGRITY_ERROR", "FAIL"
INPUT_EQUIVALENCE_NOT_DEMONSTRATED = "INPUT_EQUIVALENCE_NOT_DEMONSTRATED"
BLOCKED_MISSING_EVIDENCE = "BLOCKED_MISSING_EVIDENCE"
INCONCLUSIVE, DIAGNOSTIC, PASS = "INCONCLUSIVE", "DIAGNOSTIC", "PASS"
# Worst first. DIAGNOSTIC replaces a result of the criteria and has no place in this order.
PRECEDENCE = (INTEGRITY_ERROR, FAIL, INPUT_EQUIVALENCE_NOT_DEMONSTRATED, BLOCKED_MISSING_EVIDENCE, INCONCLUSIVE, PASS)
EXIT_CODES = {PASS: 0, FAIL: 1, INTEGRITY_ERROR: 2, BLOCKED_MISSING_EVIDENCE: 3,
              INPUT_EQUIVALENCE_NOT_DEMONSTRATED: 3, INCONCLUSIVE: 4, DIAGNOSTIC: 5}

EVERY_REALIZATION, DETERMINISTIC_DIFFERENCE = "every_realization", "deterministic_difference"
DIFFERENCE, RATIO = "difference_of_means", "ratio_of_means"


class RulesError(ValueError):
    """The rules, their registration or their use on this summary is invalid."""


def worst(verdicts):
    """The worst verdict; nothing evaluated is missing evidence, never PASS."""
    verdicts = set(verdicts)
    return next((verdict for verdict in PRECEDENCE if verdict in verdicts), BLOCKED_MISSING_EVIDENCE)


# --- Rules -------------------------------------------------------------------------------


def registry_entry(registry, rules_id, version):
    """The one entry of an identifier and version, or None."""
    if registry.get("schema") != REGISTRY_SCHEMA:
        raise RulesError("unknown acceptance-rules registry")
    entries = [entry for entry in registry["rules"] if (entry["id"], entry["version"]) == (rules_id, version)]
    if len(entries) > 1:
        raise RulesError(f"{rules_id}@{version} is registered twice")
    return entries[0] if entries else None


def load_rules(rules_id, version, project=ROOT):
    """Return ``(rules, entry)`` of one registration, or None if there is none."""
    entry = registry_entry(json.loads((project / REGISTRY).read_bytes()), rules_id, version)
    if entry is None:
        return None
    rules = json.loads((project / entry["path"]).read_bytes())
    if canonical_sha256(rules) != entry["sha256"]:
        raise RulesError(f"{entry['path']} changed after its registration")
    validate_rules(rules)
    if (rules["id"], rules["version"], rules["owner_issue"]) != (rules_id, version, entry["owner_issue"]):
        raise RulesError(f"{entry['path']} is not {rules_id}@{version} of issue #{entry['owner_issue']}")
    return rules, entry


def validate_rules(rules):
    """Check the schema and that every rule can be passed, failed and named."""
    validate_case_document(rules, source="acceptance rules", schema_path=RULES_SCHEMA_PATH)
    gates, criteria = rules["deterministic_gates"], rules["equivalence_criteria"]
    names = [rule["id"] for rule in gates + criteria]
    if not names or len(names) != len(set(names)):
        raise RulesError("the rules need at least one rule and unique rule ids")
    for gate in gates:
        lower, upper = gate["limits"]["lower"], gate["limits"]["upper"]
        if lower is None and upper is None or None not in (lower, upper) and lower > upper:
            raise RulesError(f"{gate['id']}: the limits exclude nothing or everything")
    for criterion in criteria:
        lower, upper = criterion["margins"]["lower"], criterion["margins"]["upper"]
        agreement = 1.0 if criterion["estimand"] == RATIO else 0.0
        if not lower < agreement < upper or criterion["estimand"] == RATIO and lower <= 0:
            raise RulesError(f"{criterion['id']}: the margins do not enclose exact agreement")
        if not 0.5 < criterion["confidence_level"] < 1.0:
            raise RulesError(f"{criterion['id']}: invalid confidence level")


def predeclaration(entry, revision, project=ROOT):
    """Compare the registration with the one in the tree of the candidate revision.

    Rules that the candidate revision already holds cannot depend on its results. Another
    content under the same identifier and version is a rewritten rule.
    """
    def git(*arguments):
        return subprocess.run(["git", "-C", str(project), *arguments], capture_output=True, check=False)
    if git("cat-file", "-e", f"{revision}^{{commit}}").returncode:
        return "REVISION_UNAVAILABLE"
    shown = git("show", f"{revision}:{REGISTRY}")
    before = registry_entry(json.loads(shown.stdout), entry["id"], entry["version"]) if not shown.returncode else None
    if before is None:
        return "NOT_PREDECLARED"
    return "PREDECLARED" if before == entry else "REWRITTEN"


# --- Evidence ----------------------------------------------------------------------------


def check_summary(summary):
    """Accept a summary only if its statistics and its state follow from its own content."""
    ensembles.validate_summary(summary)
    contract = ensembles.load_contract()
    if summary["contracts"]["statistics"]["sha256"] != contract["_sha256"]:
        raise RulesError("the summary uses another statistics contract")
    for role in (CANDIDATE, ORACLE):
        for entry in summary["statistics"][role]["scalars"]:
            if entry["values"] is None or None in entry["values"]:
                if entry["status"] in (ensembles.COMPUTED, ensembles.DETERMINISTIC):
                    raise RulesError(f"{role} {entry['metric_id']}.{entry['output']} has a status without values")
                continue
            fresh = ensembles.scalar_statistics(contract, entry["values"], stochastic=summary["case"]["stochastic"],
                                                longitude=entry["output"] in contract["longitude_outputs"])
            if {key: entry[key] for key in fresh} != fresh or len(entry["values"]) != len(
                    summary["ensembles"][role]["realizations"]):
                raise RulesError(f"{role} {entry['metric_id']}.{entry['output']} does not follow from its values")
    eligible = (all(side["evidence_state"] == ensembles.VERIFIED for side in summary["ensembles"].values())
                and summary["input_equivalence"]["verdict"] == ensembles.EQUIVALENT
                and summary["deterministic_invariants"]["verdict"] == invariants.PASS
                and all(member["verdict"] == invariants.PASS
                        for member in summary["deterministic_invariants"]["members"].values())
                and not summary["state_reasons"])
    if (summary["state"] == ensembles.ELIGIBLE) != eligible:
        raise RulesError("the summary state contradicts its evidence")


def evidence_reasons(summary):
    """Translate every reason of the #58 state into a verdict of this contract."""
    reasons = []
    for reason in summary["state_reasons"]:
        if reason["code"] in (INPUT_EQUIVALENCE_NOT_DEMONSTRATED, "INPUT_MISMATCH"):
            verdict = INPUT_EQUIVALENCE_NOT_DEMONSTRATED
            if any(side["evidence_state"] != ensembles.VERIFIED for side in summary["ensembles"].values()):
                verdict = BLOCKED_MISSING_EVIDENCE  # Never checked: the missing ensemble is the cause.
        else:
            verdict = {ensembles.INTEGRITY_ERROR: INTEGRITY_ERROR, ensembles.FAIL: FAIL,
                       ensembles.BLOCKED: BLOCKED_MISSING_EVIDENCE}[reason["state"]]
        reasons.append({"verdict": verdict, "code": reason["code"], "detail": reason["detail"]})
    return reasons


def select_scalar(summary, role, selector):
    """The one scalar that a rule names, or None. A selector with two matches is an error."""
    names = dict(selector)
    unit = names.pop("unit")
    matches = [entry for entry in summary["statistics"][role]["scalars"]
               if all(entry[name] == value for name, value in names.items())]
    if len(matches) > 1:
        raise RulesError(f"{selector['metric_id']}.{selector['output']} names {len(matches)} {role} scalars")
    if matches and matches[0]["unit"] != unit:
        raise RulesError(f"{selector['metric_id']}.{selector['output']}: the unit is {matches[0]['unit']}, not {unit}")
    return matches[0] if matches else None


def crosses_dateline(entries):
    """Longitudes of both sides that are no linear quantity, as in #58."""
    if entries[0]["output"] not in ensembles.load_contract()["longitude_outputs"]:
        return False
    values = [value for entry in entries for value in entry["values"]]
    return max(values) - min(values) > distributional.MAX_LONGITUDE_SPAN_DEG


# --- Deterministic gates -----------------------------------------------------------------


def _outside(value, limits):
    return (limits["lower"] is not None and value < limits["lower"]
            or limits["upper"] is not None and value > limits["upper"])


def evaluate_gate(summary, gate):
    """Compare single values with hard limits. There is no averaging and no uncertainty."""
    def result(verdict, code, observed=None):
        return {"id": gate["id"], "kind": gate["kind"], "verdict": verdict, "code": code, "limits": gate["limits"],
                "observed": observed}
    roles = [gate["role"]] if gate["kind"] == EVERY_REALIZATION else [CANDIDATE, ORACLE]
    entries = [select_scalar(summary, role, gate["scalar"]) for role in roles]
    if any(entry is None or entry["values"] is None or None in entry["values"] for entry in entries):
        return result(BLOCKED_MISSING_EVIDENCE, "SCALAR_UNAVAILABLE")
    if gate["kind"] == EVERY_REALIZATION:
        realizations = summary["ensembles"][gate["role"]]["realizations"]
        violations = [{"members": realization["members"], "value": value}
                      for realization, value in zip(realizations, entries[0]["values"]) if _outside(value, gate["limits"])]
        observed = {"minimum": min(entries[0]["values"]), "maximum": max(entries[0]["values"]), "violations": violations}
        return result(FAIL if violations else PASS, "LIMIT_EXCEEDED" if violations else "WITHIN_LIMITS", observed)
    if summary["case"]["stochastic"]:
        raise RulesError(f"{gate['id']}: a stochastic case has no deterministic difference")
    if crosses_dateline(entries):
        return result(BLOCKED_MISSING_EVIDENCE, "LONGITUDE_WRAP")
    difference = entries[0]["values"][0] - entries[1]["values"][0]
    failed = _outside(difference, gate["limits"])
    return result(FAIL if failed else PASS, "LIMIT_EXCEEDED" if failed else "WITHIN_LIMITS", {"difference": difference})


# --- Equivalence criteria ----------------------------------------------------------------


def _scaled(statistics, factor):
    return {"n": statistics["n"], "mean": factor * statistics["mean"], "sample_std": factor * statistics["sample_std"]}


def equivalence_intervals(criterion, candidate, oracle):
    """Intervals of ``candidate - oracle - margin`` for the lower and the upper margin.

    A ratio is tested through ``candidate - margin * oracle`` (Hauschke et al. 1999), which
    needs no division by an uncertain mean. Both ensembles enter with their own spread and
    size; Welch-Satterthwaite degrees of freedom apply.
    """
    level, results = criterion["confidence_level"], {}
    for side, margin in criterion["margins"].items():
        if criterion["estimand"] == RATIO:
            contrast = metrics.welch_difference(candidate, _scaled(oracle, margin), level)
            offset = 0.0
        else:
            contrast, offset = metrics.welch_difference(candidate, oracle, level), margin
        interval = contrast["confidence_interval"]
        results[side] = {"margin": margin, "contrast": contrast["mean_difference"] - offset,
                         "lower": interval["lower"] - offset, "upper": interval["upper"] - offset,
                         "standard_error": contrast["standard_error"],
                         "degrees_of_freedom": contrast["degrees_of_freedom"]}
    return results


def evaluate_criterion(summary, criterion):
    """Interval inclusion: only an interval inside the margins shows equivalence.

    An interval outside of one margin shows a difference that matters. An interval across a
    margin shows neither. The distance from zero or its significance plays no role.
    """
    def result(verdict, code, observed=None):
        return {"id": criterion["id"], "estimand": criterion["estimand"], "verdict": verdict, "code": code,
                "margins": criterion["margins"], "confidence_level": criterion["confidence_level"],
                "observed": observed}
    entries = {role: select_scalar(summary, role, criterion["scalar"]) for role in (CANDIDATE, ORACLE)}
    if None in entries.values():
        return result(BLOCKED_MISSING_EVIDENCE, "SCALAR_UNAVAILABLE")
    for entry in entries.values():
        if entry["status"] != ensembles.COMPUTED:
            return result(INCONCLUSIVE if entry["status"] == ensembles.INCONCLUSIVE else BLOCKED_MISSING_EVIDENCE,
                          entry["reason_code"])
    if crosses_dateline(list(entries.values())):
        return result(BLOCKED_MISSING_EVIDENCE, "LONGITUDE_WRAP")
    samples = {role: entry["statistics"] for role, entry in entries.items()}
    sizes = {role: sample["n"] for role, sample in samples.items()}
    if any(sizes[role] < criterion["minimum_realizations"][role] for role in sizes):
        return result(INCONCLUSIVE, "BELOW_DECLARED_REALIZATIONS", {"realizations": sizes})
    candidate, oracle = samples[CANDIDATE], samples[ORACLE]
    observed = {"realizations": sizes, "candidate_mean": candidate["mean"], "oracle_mean": oracle["mean"]}
    if criterion["estimand"] == RATIO:
        half_width = metrics.student_t_quantile(
            0.5 + criterion["confidence_level"] / 2.0, oracle["n"] - 1) * oracle["standard_error"]
        if oracle["mean"] - half_width <= 0.0:
            return result(INCONCLUSIVE, "REFERENCE_MEAN_NOT_POSITIVE", observed)
        observed["ratio"] = candidate["mean"] / oracle["mean"]
    else:
        observed["difference"] = candidate["mean"] - oracle["mean"]
    contrasts = observed["contrasts"] = equivalence_intervals(criterion, candidate, oracle)
    if contrasts["lower"]["lower"] >= 0.0 and contrasts["upper"]["upper"] <= 0.0:
        return result(PASS, "INTERVAL_WITHIN_MARGINS", observed)
    if contrasts["lower"]["upper"] < 0.0 or contrasts["upper"]["lower"] > 0.0:
        return result(FAIL, "INTERVAL_OUTSIDE_MARGINS", observed)
    return result(INCONCLUSIVE, "INTERVAL_CROSSES_MARGIN", observed)


# --- Verdict -----------------------------------------------------------------------------


def check_applicability(rules, summary):
    """The rules must name exactly this case and the definitions behind the summary."""
    case = summary["case"]
    if case is None or rules["case"] != {key: case[key] for key in rules["case"]}:
        raise RulesError("the rules belong to another case manifest")
    for name in ("statistics", "metrics", "invariants"):
        used = summary["contracts"][name]
        if rules["contracts"][name] != {key: used[key] for key in ("id", "version", "sha256")}:
            raise RulesError(f"the rules were written for another {name} contract")
    if case["stochastic"] != bool(rules["equivalence_criteria"]):
        raise RulesError("a stochastic case needs equivalence criteria, a deterministic case has none")


def diagnostic_reasons(rules, summary, declared):
    """Why a result of the criteria is no scientific verdict."""
    execution, accepted = summary["ensembles"][CANDIDATE]["execution"], rules["accepted_candidate_evidence"]
    reasons = [("CANDIDATE_" + name.upper(), f"the rules do not accept {execution[name]}")
               for name in ("qualification", "evidence") if execution[name] not in accepted[name]]
    if rules["purpose"] == "diagnostic":
        reasons.append(("DIAGNOSTIC_RULES", "the owner declared these rules as diagnostic"))
    if declared == "NOT_PREDECLARED":
        reasons.append(("RULES_NOT_PREDECLARED", "the candidate revision does not hold these rules yet"))
    return [{"verdict": DIAGNOSTIC, "code": code, "detail": detail} for code, detail in reasons]


def apply_rules(summary, rules_id, version, project=ROOT):
    """Return the verdict document of one summary under one registered set of rules."""
    reasons, gates, criteria, registration, declared, downgrade = [], [], [], None, None, []
    trusted = None
    try:
        check_summary(summary)
        trusted = summary
        reasons = evidence_reasons(summary)
        loaded = load_rules(rules_id, version, project)
        if loaded is None:
            reasons.append({"verdict": BLOCKED_MISSING_EVIDENCE, "code": "RULES_NOT_REGISTERED",
                            "detail": f"no rules {rules_id}@{version} in {REGISTRY}"})
        else:
            rules, registration = loaded
            if summary["case"] is not None:
                check_applicability(rules, summary)
            if summary["state"] == ensembles.ELIGIBLE:
                revision = summary["ensembles"][CANDIDATE]["request"]["build"]["revision"]
                declared = predeclaration(registration, revision, project)
                if declared == "REWRITTEN":
                    raise RulesError(f"{rules_id}@{version} differs from its registration in {revision}")
                if declared == "REVISION_UNAVAILABLE":
                    reasons.append({"verdict": BLOCKED_MISSING_EVIDENCE, "code": "PREDECLARATION_NOT_VERIFIABLE",
                                    "detail": f"the candidate revision {revision} is not in this repository"})
                gates = [evaluate_gate(summary, gate) for gate in rules["deterministic_gates"]]
                criteria = [evaluate_criterion(summary, criterion) for criterion in rules["equivalence_criteria"]]
                downgrade = diagnostic_reasons(rules, summary, declared)
    except (ValueError, KeyError, TypeError, OSError) as error:
        gates, criteria, downgrade = [], [], []
        reasons.append({"verdict": INTEGRITY_ERROR, "code": "EVIDENCE_OR_RULES_REFUSED",
                        "detail": f"{type(error).__name__}: {error}"})
    results = gates + criteria
    outcome = worst([result["verdict"] for result in results]) if results else None
    verdict = worst([reason["verdict"] for reason in reasons] + ([outcome] if outcome else []))
    if downgrade and not reasons:
        verdict, reasons = DIAGNOSTIC, downgrade
    else:
        reasons = reasons + downgrade
    execution = (trusted["ensembles"][CANDIDATE]["execution"] if trusted else None) or {}
    document = {
        "schema": SCHEMA, "verdict_id": "", "verdict": verdict, "reasons": reasons,
        "case": trusted and trusted["case"],
        "summary": {"summary_id": trusted and trusted["summary_id"], "sha256": canonical_sha256(summary)},
        "scope": {key: execution.get(key) for key in ("qualification", "evidence", "execution_path", "adapter")},
        "rules": {"id": rules_id, "version": version, "registration": registration, "predeclaration": declared},
        "deterministic": {"invariants": trusted and trusted["deterministic_invariants"]["verdict"],
                          "verdict": worst([gate["verdict"] for gate in gates]) if gates else None, "gates": gates},
        "stochastic": {"verdict": worst([entry["verdict"] for entry in criteria]) if criteria else None,
                       "criteria": criteria},
        "criteria_outcome": outcome}
    document["verdict_id"] = derive_verdict_id(document)
    validate_verdict(document)
    return document


def derive_verdict_id(document):
    """Content identity of a verdict."""
    return canonical_sha256({key: value for key, value in document.items() if key != "verdict_id"})


def validate_verdict(document):
    """Check a verdict document: schema and content identity. Consumers call this before use."""
    validate_case_document(document, source="scientific verdict", schema_path=SCHEMA_PATH)
    if document["verdict_id"] != derive_verdict_id(document):
        raise RulesError("the verdict content does not match its id")


def render(document):
    """A short text for a person; the JSON document is the result."""
    lines = [f"{document['verdict']}: rules {document['rules']['id']}@{document['rules']['version']}, "
             f"summary {str(document['summary']['summary_id'])[:16]}"]
    lines += [f"  {reason['verdict']} {reason['code']}: {reason['detail'][:300]}" for reason in document["reasons"]]
    lines += [f"  {result['id']}: {result['verdict']} {result['code']}"
              for result in document["deterministic"]["gates"] + document["stochastic"]["criteria"]]
    return "\n".join(lines)


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--summary", type=Path, required=True, help="ensemble summary (#58)")
    parser.add_argument("--rules", required=True, help="registered rules as ID@VERSION")
    parser.add_argument("--output", type=Path, required=True, help="verdict to write; another content is never replaced")
    args = parser.parse_args(arguments)
    rules_id, separator, version = args.rules.rpartition("@")
    if not separator or not version.isdigit():
        parser.error("--rules needs ID@VERSION")
    try:
        document = apply_rules(json.loads(args.summary.read_bytes()), rules_id, int(version))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        provenance.ensure_non_overwriting_write(
            args.output, (json.dumps(document, indent=2, allow_nan=False) + "\n").encode())
    except (ValueError, OSError) as error:  # An uncaught error would exit with the code of FAIL.
        print(f"{INTEGRITY_ERROR}: no verdict written: {error}", file=sys.stderr)
        return EXIT_CODES[INTEGRITY_ERROR]
    print(render(document))
    return EXIT_CODES[document["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
