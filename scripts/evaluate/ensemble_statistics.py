#!/usr/bin/env python3
"""Statistics of candidate (#56) and oracle (#57) ensembles with explicit uncertainty (#58).

One summary reports, for each scalar output of the #55 metrics, the statistics over the
independent realizations of each ensemble and, if every prerequisite holds, the unpaired
difference candidate minus oracle. Formulas, levels and reason codes come from the versioned
contract ``evaluation/ensembles/ensemble-statistics-v1.json``; the formulas themselves are in
``metrics.py``. Member verification stays with #53/#56/#57, input equivalence with #52, the
invariants with #54 and the metric records with #55.

The summary holds no margin and no scientific verdict; #59 owns those. Its ``state`` only says
whether the evidence may be scored.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for entry in (HERE, ROOT / "scripts"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import distributional  # noqa: E402
import invariants  # noqa: E402
import metrics  # noqa: E402
from corpus import candidate_ensemble, input_equivalence, oracle_ensemble  # noqa: E402
from corpus.ensemble_contract import EnsembleError, IncompleteEnsembleError, RECEIPT_ERRORS, provenance  # noqa: E402
from corpus.validation_case_schema import validate_case_document  # noqa: E402

DEFAULT_CONTRACT = ROOT / "evaluation/ensembles/ensemble-statistics-v1.json"
CONTRACT_ID, CONTRACT_VERSION = "flexpart-gpu.ensemble-statistics", 1
SCHEMA = {"id": "flexpart-gpu.ensemble-summary", "version": 1}
SCHEMA_PATH = ROOT / "schemas/ensemble-summary-v1.schema.json"
SCIENTIFIC_VERDICT = "NO_SCIENTIFIC_VERDICT"

CANDIDATE, ORACLE = "candidate", "oracle"
ROLES = {CANDIDATE: candidate_ensemble, ORACLE: oracle_ensemble}
NAMESPACES = {CANDIDATE: distributional.STOCHASTIC_CANDIDATE, ORACLE: distributional.STOCHASTIC_ORACLE}

# Evidence of one ensemble.
VERIFIED, MISSING, INCOMPLETE = "VERIFIED", "MISSING", "INCOMPLETE"
NOT_THE_DECLARED_ENSEMBLE, INTEGRITY_ERROR = "NOT_THE_DECLARED_ENSEMBLE", "INTEGRITY_ERROR"
# State of the summary, worst first.
FAIL, BLOCKED, ELIGIBLE = "FAIL", "BLOCKED", "ELIGIBLE"
STATE_PRECEDENCE = (INTEGRITY_ERROR, FAIL, BLOCKED, ELIGIBLE)
EXIT_CODES = {ELIGIBLE: 0, FAIL: 1, INTEGRITY_ERROR: 2, BLOCKED: 3}
# Status of one statistic, worst first.
COMPUTED, DETERMINISTIC = "COMPUTED", "DETERMINISTIC"
INCONCLUSIVE, UNSUPPORTED = "INCONCLUSIVE", "UNSUPPORTED"
STATISTIC_PRECEDENCE = (INTEGRITY_ERROR, UNSUPPORTED, BLOCKED, INCONCLUSIVE, DETERMINISTIC, COMPUTED)

EQUIVALENT = input_equivalence.VERDICT_EQUIVALENT
NOT_DEMONSTRATED = input_equivalence.VERDICT_NOT_DEMONSTRATED
BINDING_KEYS = {"report", "run_manifest", "expected_run_id", "selection", "oracle_input_dir", "search_roots"}

# A record is compared only within one key; the particle count of a domain may differ.
VARYING_DOMAIN_KEYS = ("active_particles",)


class EnsembleStatisticsError(ValueError):
    """The contract or a request for a statistic is invalid."""


class PairingError(EnsembleStatisticsError):
    """Two samples do not share realizations, so a paired statistic has no meaning."""


# --- Contract ----------------------------------------------------------------------------


def canonical_sha256(document):
    return hashlib.sha256(provenance.canonical_json(document)).hexdigest()


def load_contract(path=DEFAULT_CONTRACT, root=ROOT):
    """Load the statistics contract with the minimum sample size of the policy it refers to."""
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if (document.get("contract_id"), document.get("contract_version")) != (CONTRACT_ID, CONTRACT_VERSION):
        raise EnsembleStatisticsError(f"{path} is not {CONTRACT_ID} v{CONTRACT_VERSION}")
    metric_contract = {"id": distributional.CONTRACT_ID, "version": distributional.CONTRACT_VERSION}
    if document["metric_contract"] != metric_contract:
        raise EnsembleStatisticsError("the statistics contract names another #55 metric contract")
    level, quantiles = document["confidence_level"], document["quantiles"]
    if not 0.0 < level < 1.0 or quantiles != sorted(set(quantiles)) or not all(0 < q < 1 for q in quantiles):
        raise EnsembleStatisticsError("invalid confidence level or quantiles")
    reasons = document["reason_codes"]
    unknown = ({entry["status"] for entry in reasons.values()} - set(STATISTIC_PRECEDENCE)
               | set(document["output_rules"].values()) - set(reasons) - {"NOT_A_QUANTITY", "LAYER_GEOMETRY"})
    if unknown:
        raise EnsembleStatisticsError(f"unknown status or rule: {sorted(unknown)}")
    policy = document["minimum_realizations"]
    thresholds = json.loads((Path(root) / policy["path"]).read_text(encoding="utf-8"))
    minimum = thresholds
    for key in policy["field"].split("."):
        minimum = minimum[key]
    if thresholds["version"] != policy["version"] or type(minimum) is not int or minimum < 2:
        raise EnsembleStatisticsError("the referenced sample-size policy changed or is invalid")
    return {**document, "_minimum": minimum, "_sha256": canonical_sha256(document),
            "_policy_sha256": canonical_sha256(thresholds)}


# --- Statistics of one scalar ------------------------------------------------------------


def _statistic(contract, reason=None, **values):
    status = contract["reason_codes"][reason]["status"] if reason else COMPUTED
    return {"status": status, "reason_code": reason, "statistics": None, **values}


def is_constant(contract, values):
    """A spread within roundoff is no measured spread."""
    low, high = min(values), max(values)
    return high - low <= contract["constant_sample_relative_range"] * max(abs(low), abs(high))


def scalar_statistics(contract, values, *, stochastic=True, longitude=False):
    """Statistics of the values of independent realizations, with the reason for any limit."""
    if longitude and max(values) - min(values) > distributional.MAX_LONGITUDE_SPAN_DEG:
        return _statistic(contract, "LONGITUDE_WRAP")
    statistics = metrics.sample_statistics(values, contract["quantiles"], contract["confidence_level"])
    if not stochastic:
        if len(values) != 1:
            raise EnsembleStatisticsError("a deterministic case has one realization")
        reason = "NO_SAMPLING_VARIATION"
    elif len(values) == 1:
        reason = "SINGLE_REALIZATION"
    elif is_constant(contract, values):
        reason = "ZERO_VARIANCE"
        statistics["confidence_interval"] = None
    else:
        reason = "BELOW_MINIMUM_REALIZATIONS" if len(values) < contract["_minimum"] else None
    return _statistic(contract, reason, statistics=statistics)


def unpaired_difference(contract, candidate, oracle, *, longitude=False):
    """Difference candidate minus oracle of two results of ``scalar_statistics``.

    The realizations of both ensembles are independent samples from separate RNG namespaces.
    The worse status of the two sides is the status of the difference.
    """
    worst = min((candidate, oracle), key=lambda side: STATISTIC_PRECEDENCE.index(side["status"]))
    result = {"status": worst["status"], "reason_code": worst["reason_code"], "difference": None}
    sides = [side["statistics"] for side in (candidate, oracle)]
    if None in sides:
        return result
    if longitude and (max(side["max"] for side in sides) - min(side["min"] for side in sides)
                      > distributional.MAX_LONGITUDE_SPAN_DEG):
        return {"status": UNSUPPORTED, "reason_code": "LONGITUDE_WRAP", "difference": None}
    if None in [side["confidence_interval"] for side in sides]:
        # No spread is known for one side, so the difference has no interval.
        result["difference"] = {"mean_difference": sides[0]["mean"] - sides[1]["mean"], "standard_error": None,
                                "degrees_of_freedom": None, "confidence_interval": None}
    else:
        result["difference"] = metrics.welch_difference(*sides, contract["confidence_level"])
    return result


def paired_difference(contract, left, right):
    """Statistics of ``left - right`` over realizations that both samples really share.

    Each side is ``{"namespace": ..., "values": {identity: value}}``. Only equal RNG
    identities of one namespace are the same realization, for example the same Philox identity
    in two candidate builds. Equal numbers of different namespaces are never a pair.
    """
    if left["namespace"] != right["namespace"]:
        raise PairingError(f"no pairing between {left['namespace']} and {right['namespace']}: "
                           "equal seed numbers of different generators are different realizations")
    if not left["values"] or set(left["values"]) != set(right["values"]):
        raise PairingError("the samples do not hold the same realizations")
    return scalar_statistics(contract, [left["values"][key] - right["values"][key] for key in left["values"]])


# --- Metric records of one ensemble ------------------------------------------------------


def record_key(record):
    """Everything that must agree before two values are the same quantity."""
    domain = {key: value for key, value in (record["aggregation_domain"] or {}).items()
              if key not in VARYING_DOMAIN_KEYS}
    return provenance.canonical_json([record["comparability_key"], record["time_window"], domain]).decode()


def record_identity(record):
    fields = ("metric_id", "definition_version", "classification", "representation", "weighting", "normalization",
              "quantity", "species", "vertical_reference", "parameters", "time_window")
    domain = {key: value for key, value in (record["aggregation_domain"] or {}).items()
              if key not in VARYING_DOMAIN_KEYS}
    return {**{field: record[field] for field in fields}, "aggregation_domain": domain}


def scalar_outputs(contract, record):
    """Split the value of one computed record into ``{(output, component): number or None}``.

    A component is a probability, a fraction or the top of a layer, so equal positions in
    different layer geometries are never the same scalar.
    """
    rules, value, scalars = contract["output_rules"], record["value"], {}
    tops = value.get("layer_top_m")
    for output, content in value.items():
        if rules.get(output) in ("NOT_A_QUANTITY", "LAYER_GEOMETRY"):
            continue
        if isinstance(content, dict):
            parts = content.items()
        elif isinstance(content, list):
            if tops is None or len(tops) != len(content):
                raise EnsembleStatisticsError(f"{record['metric_id']}.{output} has no component names")
            parts = [(f"layer_top_m={top!r}", item) for top, item in zip(tops, content)]
        else:
            parts = [(None, content)]
        for component, number in parts:
            if number is not None and (isinstance(number, bool) or not isinstance(number, (int, float))):
                raise EnsembleStatisticsError(f"{record['metric_id']}.{output} is no number")
            scalars[output, component] = number
    return scalars


def _collapse_repetitions(realizations, records):
    """One record per independent realization, or None if repetitions disagree."""
    result = []
    for members in realizations:
        first, *others = [records.get(member) for member in members]
        if any((other is None) != (first is None) or first is not None and (
                (other["status"], other["value"]) != (first["status"], first["value"])) for other in others):
            return None
        result.append(first)
    return result


def aggregate_record(contract, realizations, records, *, stochastic):
    """Statistics of every scalar of one metric record over the realizations.

    ``realizations`` lists the member ids of each independent realization and ``records`` maps
    a member id to its record. A realization without a value stops the aggregation of the
    metric; the rest is not a complete sample.
    """
    template = next(record for record in records.values())
    computed = [record for record in records.values() if record["status"] == distributional.COMPUTED]
    outputs = {}
    for record in computed:
        outputs.update(dict.fromkeys(scalar_outputs(contract, record)))
    collapsed = _collapse_repetitions(realizations, records)
    statuses = [record["status"] if record else distributional.MISSING_EVIDENCE for record in collapsed or []]
    if collapsed is None:
        reason = "REPETITIONS_DIFFER"
    elif distributional.INTEGRITY_ERROR in statuses:
        reason = "MEMBER_INTEGRITY_ERROR"
    elif set(statuses) - {distributional.COMPUTED, distributional.DEGENERATE}:
        reason = "MEMBER_VALUE_UNAVAILABLE"
    elif distributional.DEGENERATE in statuses:
        reason = "UNDEFINED_IN_MEMBERS"
    else:
        reason = None
    results = []
    for output, component in outputs or {(None, None): None}:
        scalar = {**record_identity(template), "output": output, "component": component,
                  "unit": template["units"].get(output)}
        rule = contract["output_rules"].get(output)
        if reason is not None or rule is not None:
            results.append({**scalar, **_statistic(contract, reason or rule), "values": None})
            continue
        values = [scalar_outputs(contract, record).get((output, component)) for record in collapsed]
        if None in values:
            results.append({**scalar, **_statistic(contract, "UNDEFINED_IN_MEMBERS"), "values": values})
            continue
        results.append({**scalar, **scalar_statistics(
            contract, values, stochastic=stochastic, longitude=output in contract["longitude_outputs"]),
            "values": values})
    return results


def aggregate_side(contract, side, reports, *, stochastic):
    """All statistics of one ensemble, keyed for the comparison.

    ``reports`` maps a member id to its #54/#55 report blocks. Pair metrics belong to one
    candidate/oracle pair. Pairs that share members are not independent, so they are listed
    but never aggregated here.
    """
    grouped, duplicates, pairs = {}, set(), {}
    for member_id, report in reports.items():
        for record in report["distributional_metrics"]["records"]:
            if record["classification"] == "paired":
                pairs.setdefault(record["metric_id"], set()).add(record["status"])
                continue
            group, key = grouped.setdefault(record_key(record), {}), record_key(record)
            if member_id in group and distributional.COMPUTED in (record["status"], group[member_id]["status"]):
                duplicates.add(key)
            group.setdefault(member_id, record)
    realizations = [entry["members"] for entry in side["realizations"]]
    statistics, unavailable = {}, []
    for key, records in sorted(grouped.items()):
        if key in duplicates:
            records = {member: {**record, "status": distributional.INTEGRITY_ERROR, "value": None}
                       for member, record in records.items()}
        results = aggregate_record(contract, realizations, records, stochastic=stochastic)
        if results[0]["output"] is None:
            unavailable.append({**results[0], "member_reasons": sorted(
                {f"{record['status']}/{record['reason_code']}" for record in records.values()})})
        for result in results:
            if result["output"] is not None:
                statistics[key, result["output"], result["component"]] = result
    return statistics, unavailable, {metric: sorted(statuses) for metric, statuses in sorted(pairs.items())}


# --- Evidence of one ensemble ------------------------------------------------------------


def rng_identity(role, member):
    """The realization that a member computed, inside the RNG namespace of its role."""
    if role == ORACLE:
        return {"requested_identity": member["requested_identity"]}
    return {"philox_key": member["philox_key"], "philox_counter": member["philox_counter"]}


def group_realizations(role, members):
    """Group repetitions of one RNG identity: they are one realization, not a larger sample."""
    groups = {}
    for member in members:
        identity = rng_identity(role, member)
        groups.setdefault(json.dumps(identity), {"identity": identity, "members": []})["members"].append(
            member["member_id"])
    return list(groups.values())


def _side(role, state, reason, index=None, index_sha256=None):
    """Describe one ensemble, also when it cannot be used."""
    side = {"role": role, "evidence_state": state, "reason": reason, "index_sha256": index_sha256,
            "rng_namespace": NAMESPACES[role], "ensemble_id": None, "request": None, "execution": None,
            "counts": None, "members": [], "realizations": [], "problems": []}
    if index is None:
        return side
    entries = {entry["member_id"]: entry for entry in index["members"]}
    requested = index["request"]["members"]
    return {**side, "ensemble_id": index["ensemble_id"], "counts": index["counts"], "problems": index["problems"],
            "request": {key: value for key, value in index["request"].items() if key != "members"},
            "execution": index["execution"] if role == CANDIDATE else index["build"],
            "members": [{"member_id": member["member_id"], "identity": rng_identity(role, member),
                         **{key: entries[member["member_id"]][key]
                            for key in ("state", "execution_id", "run_id", "failure")}} for member in requested],
            "realizations": group_realizations(role, [
                member for member in requested if entries[member["member_id"]]["state"] == "COMPLETED"])}


def load_side(role, index_path, project=ROOT):
    """Verify one ensemble with its owner and describe it; return ``(side, verified members)``."""
    if index_path is None or not Path(index_path).is_file():
        return _side(role, MISSING, "no ensemble index supplied" if index_path is None else "index not found"), []
    data = Path(index_path).read_bytes()
    sha256 = provenance.hash_bytes(data)
    try:
        index, members = ROLES[role].load_complete_ensemble(index_path, project, allow_leading_subset=True)
    except IncompleteEnsembleError as error:
        return _side(role, INCOMPLETE, str(error), json.loads(data), sha256), []
    except EnsembleError as error:
        return _side(role, INTEGRITY_ERROR, str(error), None, sha256), []
    if provenance.canonical_json(index) != provenance.canonical_json(json.loads(data)):
        return _side(role, INTEGRITY_ERROR, "the index changed while it was read", None, sha256), []
    if role == CANDIDATE and index["request"]["selection"]["kind"] != "declared":
        selection = index["request"]["selection"]
        return _side(role, NOT_THE_DECLARED_ENSEMBLE, f"only {selection['count']} of "
                     f"{selection['declared_count']} declared members were requested", index, sha256), []
    if role == ORACLE and index["request"].get("leading") is not None:
        return _side(role, NOT_THE_DECLARED_ENSEMBLE, f"only the first {index['request']['leading']} members were "
                     "requested", index, sha256), []
    return _side(role, VERIFIED, "", index, sha256), members


def member_reports(role, side, members, project=ROOT):
    """Evaluate every verified member alone with #54 and #55; a refused member stays visible.

    A report can also be an integrity error outside its #54 block, for example when the runner
    and the evaluator disagree. The block then records it.
    """
    request, reports = side["request"], {}
    for member in members:
        try:
            report = ROLES[role].member_report(project, request, member)
            if (report.get("overall_status") == INTEGRITY_ERROR
                    and report["deterministic_invariants"]["verdict"] != INTEGRITY_ERROR):
                raise invariants.InvariantGateError("EVALUATION_INTEGRITY_ERROR", report["status_detail"])
            reports[member["member_id"]] = report
        except RECEIPT_ERRORS as error:
            block = getattr(error, "block", None) or invariants.integrity_block(
                invariants.load_contract(), getattr(error, "error_id", "EVALUATION_INTEGRITY_ERROR"), str(error))
            reports[member["member_id"]] = {"deterministic_invariants": block, "distributional_metrics": None}
    return reports


# --- Input equivalence -------------------------------------------------------------------


def _verified_report(binding, folder, case_path):
    """Verify one #52 report for one producer pair; return it with the two execution ids."""
    if set(binding) != BINDING_KEYS:
        raise EnsembleStatisticsError(f"a binding needs exactly {sorted(BINDING_KEYS)}")
    data = (folder / binding["report"]).read_bytes()
    report, selection = json.loads(data), binding["selection"]
    executions = {role: selection[f"{role}_execution_id"] for role in ROLES}
    input_equivalence.verify_report_binding(
        report, folder / binding["run_manifest"], case_path=case_path,
        oracle_dir=folder / binding["oracle_input_dir"], selection=selection,
        expected_run_id=binding["expected_run_id"], candidate_execution_id=executions[CANDIDATE],
        oracle_execution_id=executions[ORACLE], search_roots=[folder / name for name in binding["search_roots"]])
    if report["verdict"] == EQUIVALENT:
        input_equivalence.read_equivalent_report(report, expected_case_id=case_path.stem)
    return {"report_sha256": provenance.hash_bytes(data), "verdict": report["verdict"], "executions": executions}


def ensemble_equivalence(bindings_path, sides, case_path):
    """The #52 state of the whole ensembles.

    One report covers one candidate/oracle execution pair. Such a pair only names the inputs
    that were compared; it is no statistical pairing. The state is ``INPUT_EQUIVALENT`` only if
    every member of both ensembles occurs in a verified, equivalent report.
    """
    result = {"verdict": NOT_DEMONSTRATED, "reason": "no #52 report supplied", "reports": [], "uncovered": []}
    members = {role: {member["execution_id"]: f"{role}:{member['member_id']}" for member in side["members"]}
               for role, side in sides.items()}
    everything = {name for names in members.values() for name in names.values()}
    if bindings_path is None:
        return {**result, "uncovered": sorted(everything)}
    try:
        bindings = json.loads(Path(bindings_path).read_bytes())
        if not isinstance(bindings, list):
            raise EnsembleStatisticsError("the bindings are no list")
        covered = set()
        for binding in bindings:
            report = _verified_report(binding, Path(bindings_path).resolve().parent, case_path)
            for role, execution in report["executions"].items():
                if execution not in members[role]:
                    raise EnsembleStatisticsError(f"a report binds the foreign {role} execution {execution}")
                covered.add(members[role][execution])
            result["reports"].append(report)
    except RECEIPT_ERRORS as error:
        return {**result, "verdict": INTEGRITY_ERROR, "uncovered": sorted(everything),
                "reason": f"#52 report refused: {type(error).__name__}: {error}"}
    result["reports"].sort(key=lambda report: (sorted(report["executions"].items()), report["report_sha256"]))
    result["uncovered"] = sorted(everything - covered)
    verdicts = {report["verdict"] for report in result["reports"]}
    for verdict in (input_equivalence.VERDICT_MISMATCH, NOT_DEMONSTRATED):
        if verdict in verdicts:
            return {**result, "verdict": verdict, "reason": "a verified #52 report has this verdict"}
    if result["uncovered"] or not verdicts:
        return {**result, "reason": "members without a verified #52 report"}
    return {**result, "verdict": EQUIVALENT, "reason": ""}


# --- Summary -----------------------------------------------------------------------------


def summary_state(sides, equivalence, gate):
    """The state of the evidence with every reason; the worst reason decides."""
    reasons = []

    def add(state, code, detail):
        reasons.append({"state": state, "code": code, "detail": detail})

    for role, side in sides.items():
        if side["evidence_state"] != VERIFIED:
            add(INTEGRITY_ERROR if side["evidence_state"] == INTEGRITY_ERROR else BLOCKED,
                f"{role.upper()}_ENSEMBLE_{side['evidence_state']}", side["reason"])
    identities = {(side["request"]["case"]["case_id"], side["request"]["case"]["case_manifest_sha256"])
                  for side in sides.values() if side["request"]}
    if len(identities) > 1:
        add(INTEGRITY_ERROR, "CASE_MISMATCH", "the ensembles belong to different case manifests")
    if equivalence["verdict"] != EQUIVALENT:
        broken = equivalence["verdict"] == INTEGRITY_ERROR
        add(INTEGRITY_ERROR if broken else BLOCKED,
            "INPUT_EQUIVALENCE_INTEGRITY_ERROR" if broken else equivalence["verdict"], equivalence["reason"])
    for verdict, state in ((invariants.INTEGRITY_ERROR, INTEGRITY_ERROR), (invariants.FAIL, FAIL),
                           (invariants.BLOCKED, BLOCKED)):
        entries = gate[{invariants.INTEGRITY_ERROR: "integrity_errors", invariants.FAIL: "failed",
                        invariants.BLOCKED: "blocked"}[verdict]]
        if entries:
            add(state, f"INVARIANT_{verdict}", "; ".join(sorted(
                f"{entry['realization_id']} {entry['invariant_id']} [{entry['error_id']}]" for entry in entries)))
    if gate["verdict"] != invariants.PASS and not any(r["code"].startswith("INVARIANT_") for r in reasons):
        add(BLOCKED, "INVARIANT_BLOCKED", f"the invariant aggregate is {gate['verdict']}")
    state = next(state for state in STATE_PRECEDENCE
                 if state == ELIGIBLE or state in {reason["state"] for reason in reasons})
    return state, reasons


def _member_gates(reports):
    """The #54 result of every member, so that no failure can disappear in a mean."""
    gates = {}
    for name, report in reports.items():
        aggregate = invariants.aggregate_realizations(report["deterministic_invariants"])
        gates[name] = {"verdict": aggregate["verdict"], "violations": [
            {"verdict": verdict, "invariant_id": entry["invariant_id"], "error_id": entry["error_id"],
             "detail": entry["detail"]}
            for verdict, key in ((invariants.INTEGRITY_ERROR, "integrity_errors"), (invariants.FAIL, "failed"),
                                 (invariants.BLOCKED, "blocked")) for entry in aggregate[key]]}
    return gates


def compare_sides(contract, candidate, oracle):
    """Unpaired differences of every scalar that at least one ensemble has."""
    results = []
    for key in sorted({*candidate, *oracle}, key=lambda name: (name[0], name[1], str(name[2]))):
        sides = [candidate.get(key), oracle.get(key)]
        present = next(side for side in sides if side is not None)
        identity = {name: value for name, value in present.items()
                    if name not in ("status", "reason_code", "statistics", "values")}
        if None in sides:
            comparison = {**_statistic(contract, "SIDE_UNAVAILABLE"), "difference": None}
            del comparison["statistics"]
        else:
            comparison = unpaired_difference(contract, *sides,
                                             longitude=key[1] in contract["longitude_outputs"])
        results.append({**identity, **comparison})
    return results


def build_summary(contract, sides, reports, equivalence, *, stochastic):
    """Combine verified evidence into one summary; equal input gives an equal document.

    ``reports`` maps each role to ``{member id: report blocks}``. The statistics of one
    ensemble are descriptive and need no partner. The comparison needs the state ``ELIGIBLE``.
    """
    labelled = {f"{role}:{member_id}": report for role in ROLES for member_id, report in reports[role].items()}
    gate = distributional.collect_for_ensemble(list(labelled.items()))["deterministic_invariants"]
    state, reasons = summary_state(sides, equivalence, gate)
    statistics, unavailable, pairs, usable = {}, {}, {}, state != INTEGRITY_ERROR
    for role, side in sides.items():
        available = usable and side["evidence_state"] == VERIFIED
        statistics[role], unavailable[role], pairs[role] = aggregate_side(
            contract, side, reports[role], stochastic=stochastic) if available else ({}, [], {})
        errors = [entry for entry in (*statistics[role].values(), *unavailable[role])
                  if entry["status"] == INTEGRITY_ERROR]
        if errors:
            state = INTEGRITY_ERROR
            reasons.append({"state": INTEGRITY_ERROR, "code": "METRIC_INTEGRITY_ERROR", "detail": "; ".join(sorted(
                {f"{role} {entry['metric_id']} [{entry['reason_code']}]" for entry in errors}))})
    eligible = state == ELIGIBLE
    summary = {
        "schema": SCHEMA, "summary_id": "", "state": state, "state_reasons": reasons,
        "scientific_verdict": SCIENTIFIC_VERDICT,
        "case": next(({**side["request"]["case"], "stochastic": stochastic}
                      for side in sides.values() if side["request"]), None),
        "contracts": {
            "statistics": {"id": CONTRACT_ID, "version": CONTRACT_VERSION, "sha256": contract["_sha256"],
                           "confidence_level": contract["confidence_level"],
                           "minimum_realizations": contract["_minimum"],
                           "minimum_realizations_policy_sha256": contract["_policy_sha256"]},
            "metrics": _contract_reference(distributional), "invariants": _contract_reference(invariants)},
        "ensembles": sides, "input_equivalence": equivalence,
        "deterministic_invariants": {"verdict": gate["verdict"], "counts": gate["counts"],
                                     "members": _member_gates(labelled)},
        "statistics": {role: {"computed_over": "independent realizations", "scalars": list(statistics[role].values()),
                              "unavailable": unavailable[role], "pair_metrics_not_aggregated": pairs[role]}
                       for role in ROLES},
        "comparison": {
            "design": "UNPAIRED",
            "design_reason": "candidate Philox and FLEXPART seeds are separate number spaces; equal numbers or "
                             "positions are no pair, and distinct identities are assumed independent",
            "status": "COMPUTED" if eligible else "BLOCKED",
            "scalars": compare_sides(contract, statistics[CANDIDATE], statistics[ORACLE]) if eligible else []}}
    summary["summary_id"] = derive_summary_id(summary)
    validate_summary(summary)
    return summary


def _contract_reference(module):
    identity = module.contract_identity(module.load_contract())
    return {"id": identity["contract_id"], "version": identity["contract_version"],
            "sha256": identity["contract_sha256"]}


def derive_summary_id(summary):
    """Content identity of a summary."""
    return canonical_sha256({key: value for key, value in summary.items() if key != "summary_id"})


def validate_summary(summary):
    """Check a summary document: schema and content identity. #59 calls this before use."""
    validate_case_document(summary, source="ensemble summary", schema_path=SCHEMA_PATH)
    if summary["summary_id"] != derive_summary_id(summary):
        raise EnsembleStatisticsError("the summary content does not match its id")


def aggregate_ensembles(candidate_index, oracle_index, bindings=None, project=ROOT, contract=None):
    """Verify both ensembles and return their summary. A missing side gives a BLOCKED summary."""
    contract = contract or load_contract()
    loaded = {CANDIDATE: load_side(CANDIDATE, candidate_index, project),
              ORACLE: load_side(ORACLE, oracle_index, project)}
    sides = {role: side for role, (side, _) in loaded.items()}
    reports = {role: member_reports(role, side, members, project) for role, (side, members) in loaded.items()}
    stochastic, case_path = True, None
    verified = [side for side in sides.values() if side["evidence_state"] == VERIFIED]
    if verified:
        case_path = project / verified[0]["request"]["case"]["manifest_path"]
        stochastic = any(json.loads(case_path.read_bytes())["stochastic"].values())
    if len(verified) == len(sides):
        equivalence = ensemble_equivalence(bindings, sides, case_path)
    else:
        equivalence = {"verdict": NOT_DEMONSTRATED, "reason": "not checked without two verified ensembles",
                       "reports": [], "uncovered": []}
    return build_summary(contract, sides, reports, equivalence, stochastic=stochastic)


def render_summary(summary):
    """A short text for a person; the JSON document is the result."""
    lines = [f"Ensemble summary {summary['summary_id'][:16]}: {summary['state']} (no scientific verdict)"]
    for role, side in summary["ensembles"].items():
        lines.append(f"{role}: {side['evidence_state']}, members {side['counts']}, "
                     f"{len(side['realizations'])} independent realizations")
        statuses = [entry["status"] for entry in summary["statistics"][role]["scalars"]]
        lines.append(f"  scalars: { {status: statuses.count(status) for status in sorted(set(statuses))} }")
    lines += [f"{reason['state']} {reason['code']}: {reason['detail'][:300]}" for reason in summary["state_reasons"]]
    return "\n".join(lines)


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--candidate-index", type=Path, help="index of a candidate ensemble (#56)")
    parser.add_argument("--oracle-index", type=Path, help="index of an oracle ensemble (#57)")
    parser.add_argument("--input-equivalence", type=Path, help="list of bound #52 reports with their verification context")
    parser.add_argument("--output", type=Path, required=True, help="summary to write; another content is never replaced")
    args = parser.parse_args(arguments)
    if args.candidate_index is None and args.oracle_index is None:
        parser.error("supply at least one ensemble index")
    summary = aggregate_ensembles(args.candidate_index, args.oracle_index, args.input_equivalence)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    provenance.ensure_non_overwriting_write(
        args.output, (json.dumps(summary, indent=2, allow_nan=False) + "\n").encode())
    print(render_summary(summary))
    return EXIT_CODES[summary["state"]]


if __name__ == "__main__":
    sys.exit(main())
