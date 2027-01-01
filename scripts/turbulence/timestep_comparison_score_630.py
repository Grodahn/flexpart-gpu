#!/usr/bin/env python3
"""Score the registered #630 R2 comparison from offline exports."""

import argparse
from bisect import bisect_left
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sys
from types import SimpleNamespace

from execution_grouping_825 import WIDTHS, group_maxima

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/evaluate"))

import ensemble_statistics as ensemble
import scientific_verdict as verdict
from ensemble_statistics import distributional as dm, invariants, metrics

SCHEMA = "flexpart-gpu.timestep-comparison-arm.v1"
ADMISSION = "flexpart-gpu.timestep-comparison-admission.v1"
REGISTRATION = ROOT / "docs/research/turbulence-timestep-630-registration.md"
ROUTE_REGISTRATION = ROOT / "fixtures/turbulence/timestep-route-630-v1/registration.json"
REGISTRATION_SHA256 = "28187d662b16847839ed29eaef16cd5e9e453399a7461ed6ed1b7a9b87c6acf5"
ROUTE_SHA256 = "5427724052d45426cfb6ccef35462abe47874b259f60b6af7bc9b8839b0490d1"
CASES = ("PBL-STABLE-004-R2", "PBL-NEUTRAL-005-R2", "PBL-UNSTABLE-006-R2")
FIXED_ROUTE = "timestep-route-630-fixed"
ORIGINAL_ROUTE = "flexpart-11.2-adaptive"
HALVING = (("Baseline", "H300"), ("C", "H60"), ("D", "H20"))
CONSTANT_INNER = (("B", "C"), ("C", "M60"))
MEAN, QUANTILES, LAYERS = dm.PARTICLE_VERTICAL_IDS[:3]
ABOVE = "particle.vertical.fraction_above_mixing_height"
METADATA = "route local_step_s substeps revision executable_sha256 adapter inputs_sha256"
PROOFS = "initialization snapshots_and_boundaries local_and_outer_timing original_layers"
MEAN_FLOOR_M, MEAN_RELATIVE, QUANTILE_RELATIVE, ABOVE_MARGIN, HALVING_RELATIVE = 50, .05, .10, .03, .05
CONFIDENCE_LEVEL = .95
NOT_APPLICABLE = invariants.NOT_APPLICABLE
BLOCKED = invariants.BLOCKED
EXIT_CODES = {**verdict.EXIT_CODES, BLOCKED: 3}


class Refused(ValueError):
    """Malformed or foreign input with no scientific verdict."""


class MissingEvidence(ValueError):
    """A prerequisite is unavailable."""


def require(condition, message):
    if not condition:
        raise Refused(message)


def fields(document, required, optional=""):
    needed = set(required.split())
    allowed = needed | set(optional.split())
    require(isinstance(document, dict), "expected a JSON object")
    require(needed <= document.keys() <= allowed,
            f"missing fields {sorted(needed - document.keys())}; "
            f"unexpected fields {sorted(document.keys() - allowed)}")


def integer(value, expected):
    return type(value) is int and value == expected


def unique_object(items):
    result = dict(items)
    require(len(items) == len(result), "duplicated JSON key")
    return result


def finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def decode(data):
    def reject_constant(value):
        raise Refused(f"nonfinite JSON value: {value}")

    def read_float(value):
        number = float(value)
        require(math.isfinite(number), f"nonfinite JSON value: {value}")
        return number

    return json.loads(data, object_pairs_hook=unique_object, parse_constant=reject_constant,
                      parse_float=read_float)


def is_digest(value, length=64):
    return isinstance(value, str) and re.fullmatch(rf"[0-9a-f]{{{length}}}", value) is not None


def read_reference(folder, reference):
    fields(reference, "path sha256")
    name = reference["path"]
    require(isinstance(name, str) and name and "\\" not in name and ":" not in name,
            "artifact path must be relative with forward slashes")
    path = Path(name)
    require(not path.is_absolute() and ".." not in path.parts, "artifact path escapes its folder")
    path = (folder / path).resolve()
    require(path.is_relative_to(folder.resolve()), "artifact path escapes its folder")
    require(is_digest(reference["sha256"]), "invalid artifact SHA-256")
    try:
        data = path.read_bytes()
    except FileNotFoundError as error:
        raise MissingEvidence(f"missing artifact {path.name}") from error
    require(sha256(data).hexdigest() == reference["sha256"], f"changed artifact {path.name}")
    return path, data


def registration():
    design = decode(ROUTE_REGISTRATION.read_bytes())
    require(ensemble.canonical_sha256(design) == ROUTE_SHA256, "changed route registration")
    return design


def check_metadata(metadata, arm, design):
    original = arm == "Original"
    require(metadata["route"] == (ORIGINAL_ROUTE if original else FIXED_ROUTE),
            f"{arm}: foreign route")
    for key in ("local_step_s", "substeps"):
        require(integer(metadata[key], design[key]), f"{arm}: foreign {key}")
    require(is_digest(metadata["revision"], 40), f"{arm}: invalid revision")
    if original:
        require(metadata["revision"] == registration()["reference"]["commit"],
                "Original: foreign revision")
    for key in ("executable_sha256", "inputs_sha256"):
        require(is_digest(metadata[key]), f"{arm}: invalid {key}")
    adapter = metadata["adapter"]
    if original:
        require(adapter is None, "Original: adapter must be null")
    else:
        fields(adapter, "backend name device_id")
        require(all(isinstance(value, str) and value.strip() for value in adapter.values()),
                f"{arm}: incomplete adapter identity")


def check_vector(values, count, label, *, positive=False):
    require(isinstance(values, list) and len(values) == count, f"incomplete {label}")
    require(all(finite_number(value) and (value > 0 if positive else value >= 0)
                for value in values), f"invalid {label}")


def read_snapshots(member, folder, count, times):
    require(("snapshots" in member) != ("snapshots_ref" in member),
            "supply exactly one snapshot source")
    if "snapshots_ref" in member:
        _, data = read_reference(folder, member["snapshots_ref"])
        snapshots = decode(data)
    else:
        snapshots = member["snapshots"]
    require(isinstance(snapshots, list) and len(snapshots) == len(times),
            "missing or extra snapshot time")
    for snapshot, time in zip(snapshots, times, strict=True):
        fields(snapshot, "time_s heights_m masses_kg", "mixing_heights_m")
        require(integer(snapshot["time_s"], time), "missing, duplicate or wrong snapshot time")
        check_vector(snapshot["heights_m"], count, "particle heights")
        check_vector(snapshot["masses_kg"], count, "particle masses")
        if "mixing_heights_m" in snapshot:
            check_vector(snapshot["mixing_heights_m"], count, "particle mixing heights", positive=True)
    return snapshots


def check_layers(layers, times):
    require(isinstance(layers, list) and len(layers) == len(times), "missing original output layers")
    for row, time in zip(layers, times, strict=True):
        fields(row, "time_s tops_m")
        require(integer(row["time_s"], time), "missing or wrong original layer time")
        tops = row["tops_m"]
        require(isinstance(tops, list) and tops, "empty original output layers")
        check_vector(tops, len(tops), "original output layers", positive=True)
        require(sorted(set(tops)) == tops, "original layer tops must strictly increase")


def check_members(document, folder, design, case, times, executions):
    arm = document["arm"]
    check_metadata(document, arm, design)
    if arm == "Original":
        identities = list(range(1, 11))
    else:
        _, members = ensemble.candidate_ensemble.requested_members(case)
        identities = [{key: member[key] for key in ("philox_key", "philox_counter")}
                      for member in members]
    require(len(identities) == 10, "case does not declare ten identities")
    members = document["members"]
    require(isinstance(members, list) and len(members) == 10, f"{arm}: expected ten members")
    for member, identity in zip(members, identities, strict=True):
        fields(member, f"identity execution_id {METADATA}", "snapshots snapshots_ref")
        require(ensemble.canonical_sha256(member["identity"]) == ensemble.canonical_sha256(identity),
                f"{arm}: foreign, duplicate or out-of-order seed")
        execution = member["execution_id"]
        require(is_digest(execution) and execution not in executions, f"{arm}: invalid or reused execution")
        executions.add(execution)
        for key in METADATA.split():
            require(ensemble.canonical_sha256(member[key]) == ensemble.canonical_sha256(document[key]),
                    f"{arm}: member {key} differs from its ensemble")
        member["snapshots"] = read_snapshots(member, folder, case["release"]["particle_count"], times)


def read_arms(paths):
    design = registration()
    times = list(range(design["outer_interval_s"],
                       design["outer_interval_s"] * (design["observed_intervals"] + 1),
                       design["outer_interval_s"]))
    designs = {entry["id"]: entry for entry in design["arms"]}
    require(len(paths) == len(designs), "expected exactly ten arm documents")
    arms, digests, executions = {}, {}, set()
    case_path = case = None
    for path in paths:
        data = path.read_bytes()
        document = decode(data)
        fields(document, f"schema case_id case_sha256 arm {METADATA} output_times_s members",
               "output_layers")
        name, case_id = document["arm"], document["case_id"]
        require(document["schema"] == SCHEMA, "unsupported arm schema")
        require(isinstance(name, str) and name in designs and name not in arms,
                "foreign or duplicate arm")
        require(case_id in CASES, "foreign R2 case")
        if case is None:
            case_path = ROOT / f"fixtures/corpus/cases/{case_id}.json"
            case = decode(case_path.read_bytes())
        require(case_id == case["case_id"] and document["case_sha256"] == ensemble.canonical_sha256(case),
                "arms must use the same registered R2 case and case hash")
        require(ensemble.canonical_sha256(document["output_times_s"]) == ensemble.canonical_sha256(times),
                f"{name}: wrong output times")
        require(("output_layers" in document) == (name == "Original"),
                "time-specific output layers belong to Original")
        if name == "Original":
            check_layers(document["output_layers"], times)
        check_members(document, path.parent, designs[name], case, times, executions)
        arms[name], digests[name] = document, sha256(data).hexdigest()
    require(len({arm["inputs_sha256"] for arm in arms.values()}) == 1, "different normalized inputs")
    for key in ("revision", "adapter"):
        require(len({ensemble.canonical_sha256(arms[name][key]) for name in arms if name != "Original"}) == 1,
                f"fixed arms have different {key}")
    return {name: arms[name] for name in designs}, case_path, case, times, digests


def check_admission(path, arms, case_path, digests):
    if path is None:
        raise MissingEvidence("no R2 admission or execution-bound #52 input equivalence")
    admission = decode(path.read_bytes())
    fields(admission, "schema case_id arm_sha256", "proofs equivalence_bindings mixing_height")
    require(admission["schema"] == ADMISSION and admission["case_id"] == case_path.stem,
            "foreign admission")
    require(admission["arm_sha256"] == digests, "admission binds different arm exports")
    proofs = admission.get("proofs", {})
    require(isinstance(proofs, dict), "admission proofs must be an object")
    missing = set(PROOFS.split()) - proofs.keys()
    if missing:
        raise MissingEvidence(f"missing admission proofs: {', '.join(sorted(missing))}")
    fields(proofs, PROOFS)
    for proof in proofs.values():
        check_proof(path.parent, proof)
    if "equivalence_bindings" not in admission:
        raise MissingEvidence("no execution-bound #52 input equivalence")
    bindings_path, data = read_reference(path.parent, admission["equivalence_bindings"])
    bindings = decode(data)
    require(isinstance(bindings, list), "#52 bindings must be a list")
    for binding in bindings:
        require(isinstance(binding, dict) and binding.keys() == ensemble.BINDING_KEYS,
                "invalid #52 producer binding fields")
        for key in ("report", "run_manifest", "oracle_input_dir"):
            location = binding[key]
            require(isinstance(location, str) and location, f"invalid #52 {key} path")
            if not (bindings_path.parent / location).exists():
                raise MissingEvidence(f"missing #52 {key}: {location}")
    sides = {
        ensemble.CANDIDATE: {"members": [{"execution_id": member["execution_id"],
                                         "member_id": f"{name}/{index}"}
                                        for name, arm in arms.items() if name != "Original"
                                        for index, member in enumerate(arm["members"], 1)]},
        ensemble.ORACLE: {"members": [{"execution_id": member["execution_id"], "member_id": str(index)}
                                     for index, member in enumerate(arms["Original"]["members"], 1)]},
    }
    equivalence = ensemble.ensemble_equivalence(bindings_path, sides, case_path)
    require(bindings_path.read_bytes() == data, "#52 bindings changed during verification")
    if equivalence["verdict"] in (verdict.INTEGRITY_ERROR, ensemble.input_equivalence.VERDICT_MISMATCH):
        raise Refused(f"#52: {equivalence['reason']}")
    if equivalence["verdict"] != ensemble.EQUIVALENT:
        raise MissingEvidence(f"#52: {equivalence['reason']}")
    mixing = admission.get("mixing_height")
    if mixing is None:
        return False, equivalence
    fields(mixing, "boundary_qualification equivalent_mixing_heights")
    try:
        for proof in mixing.values():
            check_proof(path.parent, proof)
    except MissingEvidence:
        return False, equivalence
    qualified = all("mixing_heights_m" in snapshot for arm in arms.values()
                    for member in arm["members"] for snapshot in member["snapshots"])
    return qualified, equivalence


def check_proof(folder, proof):
    fields(proof, "status evidence")
    if proof["status"] != "ADMITTED":
        raise MissingEvidence("required admission proof did not qualify")
    _, data = read_reference(folder, proof["evidence"])
    require(data.strip(), "empty admission proof")


def snapshot_invariants(contract, case, role, realization, snapshot):
    count = len(snapshot["masses_kg"])
    # #54's count check needs aligned component arrays. Only the vertical
    # component and mass are measured by this export.
    evidence = invariants.particle_evidence(
        role, realization, case_id=case["case_id"], particle_count=case["release"]["particle_count"],
        active_particles=count, particles={"z_m": snapshot["heights_m"], "mass_kg": snapshot["masses_kg"],
                                           "lon_deg": [None] * count, "lat_deg": [None] * count})
    result = invariants.evaluate_realization(contract, case, evidence)
    supported = {"INV-FIELD-FINITE", "INV-FIELD-NONNEGATIVE", "INV-PARTICLE-COUNT",
                 "INV-CASE-IDENTITY", "INV-MASS-CLOSURE",
                 *(definition[0] for definition in invariants.DISABLED_CHECKS)}
    return [record for record in result["invariants"] if record["invariant_id"] in supported]


def check_invariants(contract, case, arms):
    issues = []
    for name, arm in arms.items():
        role = invariants.ROLE_ORACLE if name == "Original" else invariants.ROLE_CANDIDATE
        for index, member in enumerate(arm["members"], 1):
            for snapshot in member["snapshots"]:
                for record in snapshot_invariants(contract, case, role, member["execution_id"], snapshot):
                    if record["verdict"] not in (invariants.PASS, NOT_APPLICABLE):
                        issues.append({"arm": name, "member": index, "time_s": snapshot["time_s"],
                                       **record})
    status = invariants.aggregate_verdicts(row["verdict"] for row in issues) if issues else verdict.PASS
    return status, issues


def snapshot_scalars(snapshot, tops, probabilities, mixing):
    heights, masses = snapshot["heights_m"], snapshot["masses_kg"]
    zero = [0.0] * len(heights)
    center = metrics.center_of_mass_particles(zero, zero, heights, masses)
    mean_height, total = center["z_m"], center["total_mass_kg"]
    positive = [(height, mass) for height, mass in zip(heights, masses) if mass > 0]
    quantiles = metrics.weighted_quantiles(*zip(*positive), probabilities)["quantiles"]
    variance = math.fsum((height - mean_height) ** 2 * mass for height, mass in positive) / total
    layers = dm._layer_fractions(heights, masses, tops)
    scalars = {MEAN: mean_height, **{f"{QUANTILES}/{p}": z for p, z in quantiles.items()},
               "vertical_variance": variance, "vertical_standard_deviation": math.sqrt(variance),
               **{f"{LAYERS}/{index}": value for index, value in enumerate(layers["layer_fraction"])},
               f"{LAYERS}/above_top": layers["fraction_above_top"]}
    if mixing:
        above = math.fsum(mass for height, mass, blh in zip(heights, masses, snapshot["mixing_heights_m"])
                          if height > blh)
        # The same summation as above, so that "all particles" is exactly 1.
        scalars[ABOVE] = above / math.fsum(masses)
    require(all(math.isfinite(value) for value in scalars.values()), "nonfinite derived metric")
    return scalars


def summaries(contract, arm, layers, probabilities, mixing):
    result = {}
    for index, layer in enumerate(layers):
        seeds = [snapshot_scalars(member["snapshots"][index], layer["tops_m"], probabilities, mixing)
                 for member in arm["members"]]
        result[layer["time_s"]] = {
            key: ensemble.scalar_statistics(contract, [seed[key] for seed in seeds]) for key in seeds[0]}
    return result


def original_layer_width(height, tops):
    index = bisect_left(tops, height)
    if index == len(tops):
        return None
    width = tops[index] - (tops[index - 1] if index else 0)
    if height == tops[index] and index + 1 < len(tops):
        width = min(width, tops[index + 1] - tops[index])
    return width


def interval_verdict(interval, margin, *, strict=False, zero=False):
    if interval is None:
        return verdict.INCONCLUSIVE, "WELCH_INTERVAL_UNAVAILABLE"
    lower, upper = interval["lower"], interval["upper"]
    require(math.isfinite(lower) and math.isfinite(upper), "nonfinite Welch interval")
    if zero:
        return ((verdict.PASS, "EXACT_ZERO_DIFFERENCE") if lower == upper == 0
                else (verdict.INCONCLUSIVE, "ZERO_REFERENCE"))
    if margin is None:
        return verdict.BLOCKED_MISSING_EVIDENCE, "ORIGINAL_LAYER_UNAVAILABLE"
    if strict:
        inside, outside = -margin < lower and upper < margin, upper <= -margin or lower >= margin
    else:
        inside, outside = -margin <= lower and upper <= margin, upper < -margin or lower > margin
    if inside:
        return verdict.PASS, "INTERVAL_WITHIN_MARGINS"
    if outside:
        return verdict.FAIL, "INTERVAL_OUTSIDE_MARGINS"
    return verdict.INCONCLUSIVE, "INTERVAL_CROSSES_MARGIN"


def pooled_particles(arms):
    """Independent equal-mass particles of one ensemble, or None if the masses differ."""
    snapshots = [snapshot for arm in arms.values() for member in arm["members"] for snapshot in member["snapshots"]]
    masses = {mass for snapshot in snapshots for mass in snapshot["masses_kg"]}
    return 10 * len(snapshots[0]["masses_kg"]) if len(masses) == 1 and 0 not in masses else None


def fraction_bounds(side, particles):
    """Seed interval of a particle fraction, or the exact binomial one if no seed differs from 0 or 1."""
    statistics = side["statistics"]
    if statistics["confidence_interval"] is not None:
        return statistics["confidence_interval"]
    if side["reason_code"] != "ZERO_VARIANCE" or statistics["mean"] not in (0, 1) or particles is None:
        return None
    # Clopper-Pearson for 0 of n: the upper end is 1 - (alpha/2)^(1/n).
    reach = -math.expm1(math.log((1 - CONFIDENCE_LEVEL) / 2) / particles)
    return {"lower": 0.0, "upper": reach} if statistics["mean"] == 0 else {"lower": 1 - reach, "upper": 1.0}


def unspread_fraction_interval(left, right, particles):
    """Difference of two fractions if #58 has no interval. Wider than a joint interval, never narrower."""
    sides = [fraction_bounds(side, particles) for side in (left, right)]
    if None in sides:
        return None
    return {"lower": sides[0]["lower"] - sides[1]["upper"], "upper": sides[0]["upper"] - sides[1]["lower"]}


def comparison(contract, left, right, layers, kind, mixing=False, particles=None):
    rows = []
    for layer in layers:
        time, tops = layer["time_s"], layer["tops_m"]
        for metric, reference in right[time].items():
            vertical = metric == MEAN or metric.startswith(f"{QUANTILES}/")
            if not vertical and (metric != ABOVE or kind != "parity"):
                continue
            difference = ensemble.unpaired_difference(contract, left[time][metric], reference)
            row = {"time_s": time, "metric": metric, **difference}
            if kind != "constant_inner":
                mean = reference["statistics"]["mean"]
                width = None
                if kind == "halving":
                    margin = HALVING_RELATIVE * abs(mean)
                elif metric == MEAN:
                    margin = max(MEAN_FLOOR_M, MEAN_RELATIVE * abs(mean))
                elif metric == ABOVE:
                    margin = ABOVE_MARGIN
                else:
                    width = original_layer_width(mean, tops)
                    margin = None if width is None else min(width, QUANTILE_RELATIVE * abs(mean))
                interval = difference["difference"]["confidence_interval"]
                if interval is None and metric == ABOVE:
                    interval = unspread_fraction_interval(left[time][metric], reference, particles)
                    row["binomial_interval"] = interval
                state, reason = interval_verdict(interval, margin, strict=kind == "halving",
                                                 zero=vertical and mean == 0)
                if state == verdict.INCONCLUSIVE and interval is None:
                    reason = difference["reason_code"]
                row.update(verdict=state, reason=reason, margin=margin, original_layer_width_m=width)
            rows.append(row)
        if kind == "parity" and not mixing:
            rows.append({"time_s": time, "metric": ABOVE, "verdict": NOT_APPLICABLE,
                         "reason": "MIXING_HEIGHT_INPUTS_NOT_QUALIFIED_OR_INCOMPLETE"})
    return rows


def row_verdict(rows):
    return verdict.worst(row["verdict"] for row in rows if row["verdict"] != NOT_APPLICABLE)


def score_arms(arms, times, metric_contract, stat_contract, mixing):
    probabilities = metric_contract["_by_id"][QUANTILES]["parameters"]["probabilities"]
    layers = arms["Original"]["output_layers"]
    samples = {name: summaries(stat_contract, arm, layers, probabilities, mixing) for name, arm in arms.items()}
    particles = pooled_particles(arms)
    parity = {name: comparison(stat_contract, values, samples["Original"], layers, "parity", mixing, particles)
              for name, values in samples.items() if name != "Original"}
    halving = [{"coarse": coarse, "fine": fine,
                "rules": comparison(stat_contract, samples[coarse], samples[fine], layers, "halving")}
               for coarse, fine in HALVING]
    for pair in halving:
        pair["verdict"] = row_verdict(pair["rules"])
    contrasts = [{"left": left, "right": right, "status": verdict.DIAGNOSTIC,
                  "differences": comparison(stat_contract, samples[left], samples[right], layers,
                                            "constant_inner")}
                 for left, right in CONSTANT_INNER]
    by_arm = {"Original": {"verdict": NOT_APPLICABLE, "role": "reference",
                           "seed_statistics": samples["Original"]}}
    for name, rows in parity.items():
        own = row_verdict(rows)
        states = [pair["verdict"] for pair in halving if name in (pair["coarse"], pair["fine"])]
        by_arm[name] = {"verdict": verdict.worst([own, *states]), "parity_verdict": own,
                        "rules": rows, "seed_statistics": samples[name]}
    units = {MEAN: "m", QUANTILES: "m", LAYERS: "fraction", ABOVE: "fraction",
             "vertical_variance": "m^2", "vertical_standard_deviation": "m"}
    # The worst arm, so a failed coarse arm is expected here. An architecture is judged by its own entry in "arms".
    return {"verdict": verdict.worst(by_arm[name]["verdict"] for name in parity),
            "arms": by_arm, "halving": halving, "constant_inner": contrasts,
            "output_times_s": times, "output_layers": layers, "units_by_metric_family": units,
            "weighting": dm.WEIGHT_MASS, "vertical_reference": "agl"}


def analytical_work(path, arms, times, digests):
    document = decode(path.read_bytes())
    fields(document, "schema arm_sha256 ledgers")
    require(document["schema"] == "flexpart-gpu.timestep-comparison-work.v1", "unknown work ledger schema")
    require(document["arm_sha256"] == digests, "work ledger binds different arm exports")
    require(isinstance(document["ledgers"], list) and document["ledgers"], "empty work ledger")
    reports = {}
    for ledger in document["ledgers"]:
        fields(ledger, "arm execution_id intervals")
        name, execution = ledger["arm"], ledger["execution_id"]
        require(isinstance(name, str) and name in arms and is_digest(execution) and execution not in reports,
                "foreign or duplicate work ledger")
        arm = arms[name]
        member = next((member for member in arm["members"] if member["execution_id"] == execution), None)
        require(member is not None, "work ledger execution does not belong to arm")
        count = len(member["snapshots"][0]["heights_m"])
        reports[execution] = {"arm": name, **work_totals(ledger["intervals"], arm, times, count)}
    return {"evidence": "analytical", "per_execution": reports}


def work_totals(intervals, arm, times, count):
    require(isinstance(intervals, list) and len(intervals) == len(times), "incomplete work intervals")
    # A local step of a fixed arm lasts min(local step, remaining time). The original takes whole seconds.
    most_steps = math.ceil(300 / (arm["local_step_s"] or 1))
    steps = substeps = 0
    padding = dict.fromkeys(WIDTHS, 0)
    for interval, time in zip(intervals, times, strict=True):
        fields(interval, "time_s lanes")
        require(integer(interval["time_s"], time), "wrong work interval")
        lanes = interval["lanes"]
        require(isinstance(lanes, list) and len(lanes) == count, "incomplete work lanes")
        lane_work = {}
        for index, lane in enumerate(lanes):
            fields(lane, "elapsed_s local_steps substeps")
            local = lane["local_steps"]
            require(integer(lane["elapsed_s"], 300) and type(local) is int and 0 <= local <= most_steps,
                    "invalid lane chronology")
            require(integer(lane["substeps"], local * arm["substeps"]), "invalid lane substep count")
            steps += local
            lane_work[index] = SimpleNamespace(substeps=lane["substeps"])
        useful = sum(lane.substeps for lane in lane_work.values())
        substeps += useful
        for width in WIDTHS:
            padding[width] += width * sum(group_maxima(list(lane_work), lane_work, width)) - useful
    return {"local_steps_per_particle_hour": steps / count,
            "substeps_per_particle_hour": substeps / count,
            "padding_per_particle_hour": {width: value / count for width, value in padding.items()}}


def score(paths, admission=None, work=None):
    """Return one offline score or a fail-closed state for a collection of exports."""
    header = {"schema": "flexpart-gpu.timestep-comparison-score.v1", "issues": [630, 64]}
    try:
        arms, case_path, case, times, digests = read_arms(paths)
        require(sha256(REGISTRATION.read_text(encoding="utf-8").encode()).hexdigest() == REGISTRATION_SHA256,
                "changed comparison registration")
        header.update(case_id=case_path.stem, arm_sha256=digests, registration_sha256=REGISTRATION_SHA256)
        mixing, equivalence = check_admission(admission, arms, case_path, digests)
        header["input_equivalence"] = equivalence
        invariant_contract = invariants.load_contract()
        status, issues = check_invariants(invariant_contract, case, arms)
        header["snapshot_invariants"] = {"verdict": status, "issues": issues}
        if status != verdict.PASS:
            return {**header, "verdict": status, "reason": "snapshot invariants did not pass"}
        metric_contract = dm.load_contract()
        stat_contract = ensemble.load_contract()
        require(stat_contract["confidence_level"] == CONFIDENCE_LEVEL and stat_contract["_minimum"] == 10,
                "changed ensemble limits")
        header["contracts"] = {"metrics": dm.contract_identity(metric_contract),
                               "invariants": invariants.contract_identity(invariant_contract),
                               "statistics_sha256": stat_contract["_sha256"]}
        if work is not None:
            header["work"] = analytical_work(work, arms, times, digests)
        return {**header, **score_arms(arms, times, metric_contract, stat_contract, mixing)}
    except (MissingEvidence, FileNotFoundError) as error:
        return {**header, "verdict": BLOCKED, "reason": str(error)}
    except (OSError, ValueError, ArithmeticError, TypeError, KeyError) as error:
        return {**header, "verdict": verdict.INTEGRITY_ERROR, "reason": str(error)}


def main(argv=None):
    """Write the score as JSON and return the verdict exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arms", type=Path, nargs=10)
    parser.add_argument("--admission", type=Path)
    parser.add_argument("--work", type=Path)
    args = parser.parse_args(argv)
    result = score(args.arms, args.admission, args.work)
    try:
        output = json.dumps(result, indent=2, allow_nan=False)
    except ValueError as error:
        result = {"verdict": verdict.INTEGRITY_ERROR, "reason": str(error)}
        output = json.dumps(result)
    print(output)
    return EXIT_CODES[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
