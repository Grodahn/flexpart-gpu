"""Equal distribution of the initial turbulent velocities of two programs (#744).

The original draws u, v and w once for each particle. Two independent draws never have equal bits. By the
maintainer decision of 2026-12-29 they count as equal if both meet the rule that #650 registered. This module
judges a record (``schemas/release-distribution-v1.schema.json``) for ``field_evidence.py``, and only for the
initial turbulent velocities. Requirements: docs/input-field-evidence.md.

Recomputed: every test and the range rule of both sides, from the sums and class counts of each ensemble.
Verified by hash only: these sums and counts. The single numbers of an ensemble are not stored.
"""

import copy
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / name) for name in ("turbulence", "")]

import release_ensemble as ensemble  # noqa: E402

SCHEMA_ID = "flexpart-gpu.release-distribution.v1"
SCHEMA = ROOT / "schemas/release-distribution-v1.schema.json"
RECORD = "release_distribution"
RULE, RECEIPT = "release_rule", "original_release_receipt"
ORIGINAL, CANDIDATE = "original_release_ensemble", "candidate_release_ensemble"
ARTIFACTS = (RECORD, RULE, RECEIPT, ORIGINAL, CANDIDATE)
# A record cannot bring another rule or another original ensemble.
FIXED_PATHS = {RULE: ensemble.FIXTURE / "registration.json", RECEIPT: ensemble.FIXTURE / "oracle.json",
               ORIGINAL: ensemble.FIXTURE / "output.txt"}
RULE_SHA256 = "f61d8979549847b07c1deda0c876a83bd898b633eb54ebc004b3278216ebb9b2"
# FLEXPART.f90:191,227-234 fills the number table with this seed.
ORIGINAL_STREAM = {"generator": "random_mod::gasdev1", "seed": [-320]}


def rule(registration):
    """The limits that a record has to name."""
    return {"registration_sha256": RULE_SHA256, "tests": registration["tests"]["count"],
            "family_false_alarm": registration["tests"]["family_false_alarm"], "cells": len(ensemble.cells(registration)),
            "particles_per_cell": registration["ensemble"]["particles_per_cell"],
            "largest_normalized": ensemble.LIMIT * (1 + 1e-4)}


def candidate_stream(registration):
    identity = registration["candidate_rules"]["identity"]
    return {"generator": "philox4x32-10", "seed": [*identity["key"], *identity["base_counter"]]}


def results(registration, path, scales, require):
    """Verdict of the registered rule for one ensemble, and its records. ``scales`` are the cells of the original."""
    return judge(registration, ensemble.read_original(path), scales, require)


def judge(registration, data, scales, require):
    """:func:`results` of an ensemble that is already read."""
    limits = rule(registration)
    require(list(data["E"]) == list(range(1, limits["cells"] + 1)), "not all registered cells are present")
    records = list(data["E"].values())
    for cell, record in data["E"].items():
        require(record["n"] == limits["particles_per_cell"],
                f"cell {cell} has {record['n']} releases instead of {limits['particles_per_cell']}")
        require(len(record["bins"]) == len(ensemble.COMPONENTS), f"cell {cell} has no complete class counts")
    require(data["G"] == scales, "the cells have other profiles, heights or sigmas than the original")
    require(len(data.get("F", [])) == len(ensemble.COMPONENTS)**2, "the products with the first local step are missing")
    return ensemble.judge(registration, records, data["F"]), records


def shared(first, second):
    """Whether one component of one cell holds the same draw on both sides, also in another place."""
    draws = [{(record["first"][k], record["second"][k], tuple(record["bins"][k])) for record in records for k in range(3)}
             for records in (first, second)]
    return bool(draws[0] & draws[1])


def describe(case_id, case_sha256, original, candidate, paths):
    """The record for two existing ensembles. ``original`` and ``candidate`` hold the identity of each side."""
    registration = ensemble.load(FIXED_PATHS[RULE])
    scales = ensemble.read_original(FIXED_PATHS[ORIGINAL])["G"]
    document = {"schema": SCHEMA_ID, "case_id": case_id, "case_sha256": case_sha256, "rule": rule(registration)}
    for side, identity, name in (("original", original, ORIGINAL), ("candidate", candidate, CANDIDATE)):
        verdict, _ = results(registration, paths[name], scales, ensemble.require)
        data = Path(paths[name]).read_bytes().replace(b"\r\n", b"\n")
        document[side] = {**identity, "ensemble_sha256": hashlib.sha256(data).hexdigest(), "results": verdict}
    return document


def smallest_shift(registration, count):
    """Shift of a mean, in sigma, that one test of the rule finds with probability 0.99 in ``count`` releases."""
    smaller = copy.deepcopy(registration)
    smaller["ensemble"]["particles_per_cell"] = count
    return ensemble.detectable(smaller)["one_cell"]["mean_in_sigma"]


def check(evidence, bind, show):
    """Return what both ensembles show, or raise through ``bind`` (identity) or ``show`` (evidence)."""
    document = evidence.artifact(RECORD)
    registration, receipt = evidence.artifact(RULE), evidence.artifact(RECEIPT)
    paths = {name: evidence.file(name) for name in (ORIGINAL, CANDIDATE)}
    hashes = {name: evidence.record["artifacts"][name]["sha256"] for name in (RULE, ORIGINAL, CANDIDATE)}
    bind((document["case_id"], document["case_sha256"]) == (evidence.case_id, evidence.case_sha256),
         "the distribution record belongs to another case")
    bind(hashes[RULE] == RULE_SHA256 and document["rule"] == rule(registration),
         "the distribution record names other metrics or limits than #650 registered")
    original, candidate = document["original"], document["candidate"]

    # Identity of both programs. The ensemble of the original links the objects of the pristine build.
    bind((original["revision"], original["environment"]) == (evidence.reference.pinned_commit, evidence.reference.environment)
         and original["executable_sha256"] == evidence.original_run()["oracle"]["executable_sha256"]
         == receipt["view"]["build"]["oracle_executable_sha256"], "the distribution record names another original")
    execution = evidence.resolved("candidate")["execution"]
    bind((candidate["revision"], candidate["runtime_adapter"]) == (execution["revision"], execution["runtime_adapter"]),
         "the distribution record names another candidate revision or adapter")
    for side, stream in (("original", ORIGINAL_STREAM), ("candidate", candidate_stream(registration))):
        bind(document[side]["stream"] == stream, f"{side}: another random stream than registered")

    # The case itself: complete, not at rest, and two draws.
    count = evidence.case["release"]["particle_count"]
    at_rest = hashlib.sha256(bytes(12 * count)).hexdigest()
    states = []
    for side in ("original", "candidate"):
        state = document[side]["release_state"]
        bind(state == evidence.resolved(side)["release_state"], f"{side}: the distribution record names another release state")
        show(state["turbulent_velocity_sha256"] != at_rest, f"{side}: all particles start without turbulent velocity")
        states.append(state["turbulent_velocity_sha256"])
    show(states[0] != states[1], "both programs start with the same numbers, so these are not two draws")
    height, layer = evidence.case["release"]["geometry"]["z_m"], evidence.original_values()["h"]
    show(height <= layer, f"the release at {height} m is above the mixing height {layer} m, which the rule does not cover")

    # The ensembles. The complete offline check of #650 covers the receipt and the report of the original.
    ensemble.check()
    scales = ensemble.read_original(paths[ORIGINAL])["G"]
    records, smallest = [], []
    for side, name in (("original", ORIGINAL), ("candidate", CANDIDATE)):
        bind(document[side]["ensemble_sha256"] == hashes[name], f"{side}: the distribution record names another ensemble")
        verdict, data = results(registration, paths[name], scales, lambda ok, text, side=side: show(ok, f"{side}: {text}"))
        bind(ensemble.agree(document[side]["results"], verdict), f"{side}: the recorded results are not those of the ensemble")
        show(ensemble.passes(verdict), f"{side}: the ensemble does not meet the rule: {len(verdict['failed'])} of {verdict['tests']} "
             f"tests failed, {len(verdict['cells_outside_range'])} cells outside the range")
        records.append(data)
        smallest.append(f"{verdict['smallest_p']['p']:.2g}")
    show(hashes[ORIGINAL] != hashes[CANDIDATE] and not shared(*records), "both ensembles hold the same numbers")
    limits = document["rule"]
    return (f"the initial turbulent velocities are EQUAL IN DISTRIBUTION, not in bits: both ensembles meet the rule of #650 "
            f"({limits['tests']} tests, {limits['cells']} cells with {limits['particles_per_cell']} releases each, smallest p "
            f"{smallest[0]} for the original and {smallest[1]} for the candidate). This concerns the release of both programs. The {count} "
            f"particles of the case are too few to show a small difference: at this size a test of the rule finds a shift of a mean "
            f"from {smallest_shift(registration, count):.2g} sigma on only")
