#!/usr/bin/env python3
"""Offline check of the #361 qualification of the modern reference environment.

The record hands ``resolute-eccodes-2.34.1`` over to #327. This check derives its
counts, open families, input classes and identities from the locked receipts, so
the record can neither hide an open obligation nor widen an admission. It executes
nothing and changes no default.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import check_environment_impact as impact
import check_regression_consolidation as consolidation

ROOT = impact.ROOT
RECORD = "docs/environment-qualification-361/qualification.json"
SCHEMA = {"id": "flexpart-gpu.environment-qualification", "version": 1}
OPEN_DECISIONS = {"BLOCKED", "REGENERATE", "REQUIRES_CONTRACT"}
CONTROLS = {"mixed_environment", "wrong_definitions", "missing_artifacts"}
EA_CLASS = "fe712-grib2-eccodes-2.34.1-ea-rrint0"
MIXED_CLASS = "fe712-grib2-eccodes-2.34.1-reader-2.24.2"
RECEIPTS = {"environment_manifest", "image_lock", "reference_pin", "impact_matrix", "impact_probes", "recipes_415",
            "grib2_matrix_357", "build_358", "routes_359", "seed_admission_413", "seed_runs_413",
            "regression_326", "ci_comparison_414"}
STATEMENT = {"parity_claimed", "m1_accepted", "tolerances_changed", "default_reference_changed",
             "flexpart_executed_here", "gpu_executed_here"}
# Closed after the consolidation recorded it as the open owner of a row.
CLOSED_LEDGER_OWNERS = {357}
require, read, digest = impact.require, impact.read, impact.digest


def load_receipts(root, record):
    require(set(record["receipts"]) == RECEIPTS, "a receipt is missing or unknown")
    receipts = {}
    for name, entry in record["receipts"].items():
        path = root / entry["path"]
        require(path.is_file() and digest(path) == entry["sha256"], f"receipt {name} is missing or changed")
        receipts[name] = read(path)
    return receipts


def check_identity(root, record, receipts):
    """The approved identities are those of the locked manifest, images, builds and producer."""
    environment, manifest = record["environment"], receipts["environment_manifest"]
    producer = read(root / "reference/flex-extract.json")
    admission = receipts["seed_admission_413"]
    ids = {environment["id"], manifest["environment"]["id"], receipts["image_lock"]["environment"],
           admission["environment"], receipts["ci_comparison_414"]["environment"]}
    require(ids == {impact.ENVIRONMENT}, "receipts of different environments")
    require(environment["flexpart"] == {"version": manifest["version"], "commit": manifest["pinned_commit"]}
            and manifest["pinned_commit"] == receipts["reference_pin"]["pinned_commit"]
            and environment["flex_extract"] == {"version": producer["version"], "commit": producer["pinned_commit"]}
            and environment["execution_profile"] == manifest["execution_profile"]["id"], "wrong source or profile")
    require(environment["images"] == {name: {key: image[key] for key in ("reference", "config_id")}
                                      for name, image in receipts["image_lock"]["images"].items()}, "wrong image")
    require(environment["pristine_executable_sha256"] == receipts["build_358"]["oracle_executable_sha256"]
            == admission["pristine_executable_sha256"]
            and environment["seed_instrument_executable_sha256"] == admission["instrument_executable_sha256"],
            "wrong executable")


def check_coverage(record, matrix):
    """Every family without an admitted successor is named with its open owner."""
    coverage, summary = record["successor_coverage"], matrix["summary"]
    require({key: coverage[key] for key in summary} == summary, "coverage differs from the impact matrix")
    expected = {entry["family"]: (entry["decision"], entry["owner_issue"])
                for entry in matrix["families"] if entry["decision"] in OPEN_DECISIONS}
    listed = {entry["family"]: (entry["decision"], entry["owner_issue"]) for entry in coverage["not_admitted"]}
    require(listed == expected and len(listed) == len(coverage["not_admitted"])
            and all(entry["effect"] for entry in coverage["not_admitted"]), "open families differ from the impact matrix")
    require(all(item["status"] == "COMPLETED" for item in matrix["follow_ups"]), "a follow-up of #360 is still open")


def check_regression(record, ledger):
    """Verdicts are reused from #326. None is rerun, relabelled or lost."""
    handoff, summary = record["regression_handoff"], ledger["summary"]
    require(handoff["mode"] == "REUSED" and handoff["new_candidate_runs"] == 0 and handoff["reason"]
            and handoff["consolidated_at"] == ledger["candidate_revision"], "reuse is not bound to the consolidation")
    require(handoff["verdicts"] == summary["current_verdicts"]
            and handoff["scientific_status"] == summary["scientific_status"]
            and handoff["migration_regressions"] == summary["remaining_by_class"]["MIGRATION_REGRESSION"] == 0,
            "verdicts differ from the consolidation")
    rows = {consolidation.row_key(row): row for row in ledger["triage"]}
    for update in handoff["owner_updates"]:
        row = rows.get(consolidation.row_key(update))
        require(row and row["verdict"] == update["verdict"] and row["owner_issue"] == update["recorded_owner"]
                and update["owner_issue"] not in CLOSED_LEDGER_OWNERS and update["reason"], "unfounded owner update")
    orphaned = {key for key, row in rows.items() if row["owner_issue"] in CLOSED_LEDGER_OWNERS}
    require({consolidation.row_key(update) for update in handoff["owner_updates"]} == orphaned,
            "a remaining row has no open owner")


def check_input_classes(record, receipts):
    """Accept exactly what #357 accepts for this reader, plus the EA fields that #360 observed."""
    classes, matrix = record["input_classes"], receipts["grib2_matrix_357"]
    accepted = {(entry["id"], entry["producer_eccodes"], entry["reader_eccodes"]) for entry in classes["accepted"]}
    decided = {(row["producer_class"], row["producer_eccodes"], row["reader_eccodes"])
               for row in matrix["combinations"]
               if row["reader"] == impact.ENVIRONMENT and row["admission_11_2"] == "ACCEPT"}
    require(accepted == decided | {(EA_CLASS, "2.34.1", "2.34.1")}, "accepted classes differ from the receipts")
    require(all(entry["limit"] and entry["receipt"] in receipts for entry in classes["accepted"]),
            "an accepted class has no limit or receipt")
    rejected = {entry["id"] for entry in classes["rejected"]}
    refused = {row["producer_class"] for row in matrix["combinations"]
               if row["reader"] == impact.ENVIRONMENT and row["admission_11_2"] == "REJECT"}
    require(refused | set(matrix["classes_not_decided_here"]) | {MIXED_CLASS} == rejected
            and not rejected & {entry["id"] for entry in classes["accepted"]}, "a rejected class is missing")
    require(all(entry["status"] in ("REJECTED", "BLOCKED", "UNRESOLVED") and entry["reason"] and entry["owner_issue"]
                for entry in classes["rejected"]), "a rejected class has no reason or owner")


def check_ci(root, record, receipts):
    """The retained comparison of the GitHub run equals the committed originals."""
    ci, comparison = record["ci"], receipts["ci_comparison_414"]
    sections = [comparison[name] for name in ("build", "execution", "receipts", "flex_extract")]
    require((root / ci["workflow"]).is_file() and ci["execution"]["conclusion"] == "success"
            and comparison["status"] == "EQUAL" and not any(section["differences"] for section in sections),
            "the CI execution did not reproduce the evidence")
    require(comparison["execution"]["native_sha256"]
            == receipts["impact_probes"]["corpus"]["deterministic"]["pristine"]["native_sha256"]
            and comparison["build"]["oracle_executable_sha256"] == record["environment"]["pristine_executable_sha256"]
            and comparison["receipts"]["verified"]["image"] == record["environment"]["images"]["fortran"]["reference"],
            "the CI comparison belongs to another build")
    runs = [ci["execution"], *ci["negative_controls"]]
    require(len({run["run_id"] for run in runs}) == len(runs)
            and all(run["url"].endswith(f"/actions/runs/{run['run_id']}") for run in runs)
            and ci["execution"]["git_tree_of"] == record["regression_handoff"]["qualified_at"], "wrong CI run identity")
    require({run["control"] for run in ci["negative_controls"]} == {"unknown-digest", "foreign-image"}
            and all(run["conclusion"] == "failure" and run["rejected_by"] for run in ci["negative_controls"]),
            "a CI negative control is missing or did not fail")


def check_selector_controls(root, controls):
    require(set(controls) == CONTROLS and all(controls.values()), "a selector control class is missing")
    for path, name in (test for tests in controls.values() for test in tests):
        require(f"def {name}(" in (root / path).read_text(encoding="utf-8"), f"selector control does not exist: {name}")


def check_record(root, record):
    require(record["schema"] == SCHEMA and record["issue"] == 361 and record["handoff_issue"] == 327
            and record["decision"] == "QUALIFIED_WITH_RESTRICTIONS", "unknown qualification record")
    statement = record["scientific_statement"]
    require(set(statement) == STATEMENT and not any(statement.values()), "the qualification exceeds its claim")
    receipts = load_receipts(root, record)
    check_identity(root, record, receipts)
    check_coverage(record, receipts["impact_matrix"])
    check_regression(record, receipts["regression_326"])
    check_input_classes(record, receipts)
    check_ci(root, record, receipts)
    check_selector_controls(root, record["selector_controls"])


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    record = read(ROOT / RECORD)
    check_record(ROOT, record)
    print(json.dumps({"environment": record["environment"]["id"], "decision": record["decision"],
                      "handoff_issue": record["handoff_issue"],
                      "not_admitted": [entry["family"] for entry in record["successor_coverage"]["not_admitted"]],
                      "regression_status": record["regression_handoff"]["scientific_status"]}, indent=2))


if __name__ == "__main__":
    main()
