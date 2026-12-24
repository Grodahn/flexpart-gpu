#!/usr/bin/env python3
"""Acceptance record of milestone M1 (#263), derived from the committed evidence.

This tool scores nothing. The verdict of the trajectories is that of
``m1_registered_run.check_published`` (#446) under the registration of #292. The tool runs the
existing verifiers, reads the eight gates of #263 off their evidence and derives one decision.
It adds no tolerance: the only number here is the mass limit that #263 states.

* ``write``  derives the record and writes it.
* ``verify`` derives it again and compares it with the committed record and with
  ``docs/open-findings.json``. Exit code 0 only for PASS, 1 for FAIL, 2 for BLOCKED.
* ``verify --history`` also needs the Git history: the reviewed registration is an ancestor of the
  executed commit, and that commit holds the bound sources.

A gate whose evidence is absent or malformed is BLOCKED. A failed verifier blocks the record.
"""
import argparse
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m1_reference_11_2 as reference  # noqa: E402
import m1_registered_run as runner  # noqa: E402
import m1_registered_score as scoring  # noqa: E402
import m1_registration as registered  # noqa: E402
import rebaseline_m1_11_2 as rebaseline  # noqa: E402

ROOT = runner.ROOT
RECORD = ROOT / "fixtures/etex/m1-acceptance-263-v1/acceptance.json"
FINDINGS = ROOT / "docs/open-findings.json"
SCHEMA = "flexpart-gpu.m1-acceptance.v1"
RUN = "fixtures/etex/m1-validation-446-v1"
REGISTRATION = "fixtures/etex/m1-registration-292-v1"
REFERENCE = "fixtures/etex/m1-reference-11.2-v1"
FIELDS = "fixtures/etex/m1-pinned-logf-424-v1"
SOURCES = "fixtures/etex/reader-envelope-v1/vertical-inputs.json"
MASS_PROOF = "fixtures/corpus/proofs/forward-mass-v2/report.json"
LEDGER_TESTS = "tests/mass_ledger.rs"
LEDGER_DEVICE_TESTS = "src/gpu/meteorology/advection_production_tests.rs"
LEDGER_CONTROLS = {
    LEDGER_TESTS: ("test_mass_ledger_small_local_errors_cannot_cancel_between_species",
                   "test_mass_ledger_small_unobserved_transfers_fail_despite_large_stock"),
    LEDGER_DEVICE_TESTS: ("test_forward_mass_ledger_production",)}
# Relative error of injected = airborne + exits, from the gate "Mass conservation" of #263.
MASS_LIMIT = 1e-4
DATASET = "reanalysis-era5-complete"
MODEL_LEVELS = 137
HISTORICAL_CASE = "M1-ERA5-DET-320"
CLAIM = ("Deterministic regional forward transport on the normal GPU Petterssen path with real ERA5 meteorology "
         "agrees with FLEXPART 11.2 inside the registered configuration of the five cases.")
NOT_CLAIMED = (
    "arbitrary weather, domains, time steps or durations", "boundary conditions that no registered case tests",
    "other GPU adapters", "turbulence and full PBL physics", "deposition, radioactive decay and convection",
    "agreement with ETEX observations", "full FLEXPART 11.2 parity", "performance of a 48 h Europe run",
    "forecast accuracy: the deviations are differences between two programs")

load, digest, require = runner.load, runner.digest, runner.require


def collect():
    """Run the existing verifiers, then load what they verified. Any rejection raises."""
    with contextlib.redirect_stdout(io.StringIO()):
        registration = registered.verify()
        require(runner.main(["verify"]) == 0, "the #446 verifier rejects the published run")
        reference.verify_handoff(ROOT / REFERENCE)
        require(rebaseline.main(["verify", "--fixture", str(ROOT / FIELDS)]) == 0, f"rejected evidence: {FIELDS}")
    run = {name.removesuffix(".json"): load(ROOT / RUN / name) for name in runner.PUBLISHED if name.endswith(".json")}
    return run | {
        "registration": registration, "receipt": load(ROOT / REGISTRATION / "receipt.json"),
        "equivalence": {case["id"]: load(ROOT / REGISTRATION / case["input_equivalence"]["path"]) for case in registration["cases"]},
        "reader": load(ROOT / REFERENCE / "reader/comparison.json"), "sources": load(ROOT / SOURCES),
        "fields": load(ROOT / FIELDS / "summary.json"), "mass_proof": load(ROOT / MASS_PROOF),
        "ledger_controls": {path: (ROOT / path).read_text(encoding="utf-8") for path in LEDGER_CONTROLS}}


def executions(data, role, case=None):
    return [row for row in data["run-manifest"]["executions"] if row["role"] == role and case in (None, row["case_id"])]


def case_ids(data):
    return [case["id"] for case in data["registration"]["cases"]]


def every(values):
    """True only for a nonempty sequence of true values: absent evidence is no proof."""
    values = list(values)
    return bool(values) and all(values)


# ------------------------------------------------------------------- gates


def source_identity(data):
    members, reader, prepared = registered.MEMBERS, data["reader"], data["identity"]["prepared"]
    geometry = data["fields"]["surfaces"]["native_geometry"]["quantities"]
    columns = geometry["surface_pressure"]["count"]
    used = {name: sorted({m for row in data["evidence"]["candidate"][name]["queries"] for m in row["members"]}) for name in case_ids(data)}
    return {
        "all requests name ERA5 Complete": every(row["dataset"] == DATASET for row in [*reader["cds_responses"], *data["sources"]["ancillary"]]),
        "original reader check passes for every used analysis": reader["state"] == "PASS" and set(members) <= set(reader["cases"]),
        "analyses are the qualified reader files": prepared["envelope_sha256"] == [reader["cases"][m]["sha256"]["complete.grib"] for m in members],
        "eta-dot preprocessing has the recorded source": every(
            reader["cases"][m]["sha256"]["fort.15"] == data["sources"]["cases"][f"run-{m[6:8]}-{m[8:]}"]["fort.15"] for m in members),
        "every execution consumed these analyses": every(
            row["inputs_sha256"][f"{runner.READER_COPY}/{m}/complete.grib"] == sha
            for row in data["run-manifest"]["executions"] for m, sha in zip(members, prepared["envelope_sha256"], strict=True)),
        "137 levels and 138 interfaces": geometry["center_pressure"]["count"] == MODEL_LEVELS * columns
        and geometry["interface_pressure"]["count"] == (MODEL_LEVELS + 1) * columns
        and every(reader["cases"][m]["slot_comparison"]["interface_a_pa"]["count"] == MODEL_LEVELS + 1 for m in members),
        "winds vary in time": len(set(prepared["candidate_sha256"])) == len(members) and every(len(names) >= 2 for names in used.values()),
    }, {"analyses_of_the_cases": used}


def release_identity(data):
    checks = {name: {row["field_id"]: row for row in report["fields"]} for name, report in data["equivalence"].items()}
    corrected = data["mass_proof"]["runs"]["corrected"]
    lanes = data["registration"]["scope"]["lanes"]
    initial = [(row["grid_xyz"], case["release"]["grid_xyz"]) for case in data["registration"]["cases"] for program in ("original", "candidate")
               for row in data["evidence"][program][case["id"]]["samples"] if (row["step"], row["stage"]) == (1, "current")]
    return {
        "#52 INPUT_EQUIVALENT for every case": every(checks) and every(
            report["verdict"] == "INPUT_EQUIVALENT" and every(row["status"] == "equivalent" for row in report["fields"])
            for report in data["equivalence"].values()) and list(checks) == case_ids(data),
        "original executable proves kg": data["mass_proof"]["native_mass_unit"] == "kg"
        and corrected["observation"]["total_mass_kg"] == corrected["native_mass"] == data["mass_proof"]["inventory_kg"],
        "both programs release 1 kg per particle": every(
            row["mass_kg"] == 1.0 for program in ("original", "candidate") for name in case_ids(data) for row in data["evidence"][program][name]["exports"]),
        "both programs start at the registered point": len(initial) == 2 * lanes * len(checks) and every(a == b for a, b in initial),
        "height reference is AGL on both sides": every(
            (rows["release.vertical_ref"]["candidate"], rows["release.vertical_ref"]["oracle"]["ZKIND"]) == ("agl", 1) for rows in checks.values()),
        "original consumed the registered options": every(
            row["inputs_sha256"][f"inputs/cases/{name}/options/{path}"] == sha for name in case_ids(data) for row in executions(data, "oracle", name)
            for path, sha in data["identity"]["cases"][name]["options_sha256"].items()),
    }, {"mass_kg_per_case": sorted({rows["release.species_inventory"]["candidate"]["quantity_kg"] for rows in checks.values()})}


def vertical_science(data):
    surfaces, receipt = data["fields"]["surfaces"], data["receipt"]
    quantities = [row for name in ("native_geometry", "prepared_wind") for row in surfaces[name]["quantities"].values()]
    points = [surfaces[name] for name in ("initializer", "same_point", "forward", "petterssen_x")]
    return {
        "native geometry, U, V, W and slopes are inside their policies": every(
            surfaces[name]["state"] == "PASS" for name in ("native_geometry", "prepared_wind")) and every(row["outside_policy"] == 0 for row in quantities),
        "shared heights and same-point winds are inside their policies": every(row["state"] == "PASS" and row["outside_policy"] == 0 for row in points),
        "W preprocessing equals the original reader": every(
            data["reader"]["cases"][m]["w_preprocessing"]["outside"] == 0 for m in registered.MEMBERS),
        "wind heights are bit-identical": receipt["original"]["heights_sha256"] == receipt["candidate"]["heights_sha256"]
        == data["identity"]["prepared"]["heights_sha256"],
        "the runs used the fields of the registration": all(
            data["identity"]["prepared"][f"{side}_sha256"] == receipt[side]["prepared_sha256"] for side in ("original", "candidate")),
    }, {"largest_prepared_wind_difference_m_s": receipt["complete_field_difference_m_s"]}


def gpu_execution(data):
    device, runs = data["identity"]["candidate"], executions(data, "candidate")
    return {
        "hardware adapter on Vulkan": (device["adapter_class"], device["backend"]) == ("hardware_gpu", "vulkan"),
        "no software fallback": device["software_fallback_requested"] is False,
        "calculation on the device": device["calculation_path"] == "wgsl_device",
        "deterministic mode with stage-local latitude": (device["mode"], device["x_scaling"]) == ("DeterministicAdvectionOnly", "StageLocalLatitude"),
        "two processes ran every case on one adapter": {(row["case_id"], row["realization"]["process"]) for row in runs}
        == {(name, process) for name in case_ids(data) for process in runner.CANDIDATES}
        and {row["runtime_adapter"] for row in runs} == {data["run-manifest"]["runtime"]["adapter"]},
    }, {"adapter": data["run-manifest"]["runtime"]["adapter"]}


def expected_lanes(case, lanes):
    """Lanes of the scored stages: two per step, and none from the exit on."""
    stop = case["fate"]["exit"]
    stages = 2 * case["steps"] if stop is None else 2 * (stop["step"] - 1) + (stop["stage"] == "corrector")
    return stages * lanes


def trajectory_evidence(data):
    document, verdict = data["registration"], data["verdict"]
    permit = digest(ROOT / RUN / "permit.json")
    rows = [axis for case in verdict["cases"] for stage in case["maxima"].values() for axis in stage.values()]
    exits = [(case, case["fate"]["exit"]) for case in document["cases"] if case["fate"]["exit"]]
    queries = lambda program, case: {(row["step"], row["stage"]) for row in data["evidence"][program][case["id"]]["queries"]}  # noqa: E731
    return {
        "accepted registration": document["status"] == "ACCEPTED" and document["acceptance"]["registration_sha256"]
        == registered.registration_hash(document) == verdict["registration_sha256"] == data["permit"]["registration_sha256"],
        "every execution consumed the permit of this registration": every(
            row["inputs_sha256"]["permit.json"] == permit for row in data["run-manifest"]["executions"]),
        "#446 verdict is PASS for all cases": (verdict["gate"], verdict["outcome"]) == ("PASS", "PASS")
        and [case["id"] for case in verdict["cases"]] == case_ids(data) and every(case["outcome"] == "PASS" for case in verdict["cases"]),
        "paired evidence on hardware": verdict["evidence_level"] == scoring.PAIRED,
        "every stage and lane is scored": every(
            case["scored_stage_lanes"] == expected_lanes(entry, document["scope"]["lanes"])
            for case, entry in zip(verdict["cases"], document["cases"], strict=True)),
        "budgets and scientific ceilings hold": every(row["largest_budget_fraction"] <= 1 and row["largest_ceiling_fraction"] <= 1 for row in rows),
        "fates are the registered ones": every(
            case["fate"]["registered"] == entry["fate"]["exit"] for case, entry in zip(verdict["cases"], document["cases"], strict=True)),
        "no wind query after an exit": every(
            max(queries(program, case)) == (stop["step"], "current" if stop["stage"] == "predictor" else "endpoint")
            for case, stop in exits for program in ("original", "candidate")),
        "output projection": verdict["projection"] == "PASS",
    }, {"scored_positions": sum(case["scored_stage_lanes"] for case in verdict["cases"]),
        "largest_budget_fraction": max(row["largest_budget_fraction"] for row in rows)}


def mass_conservation(data):
    injected = data["registration"]["scope"]["lanes"] * data["registration"]["scope"]["mass_kg_per_lane"]
    rows = [row for name in case_ids(data) for row in data["evidence"]["candidate"][name]["mass"]]
    errors = [abs(row["injected_kg"] - row["airborne_kg"] - row["horizontal_exit_kg"]) / injected for row in rows]
    finals = [(case["final_mass_kg"], entry["fate"]["final_mass_kg"]) for case, entry in
              zip(data["verdict"]["cases"], data["registration"]["cases"], strict=True)]
    return {
        "a ledger row after every step": every(
            {row["step"] for row in data["evidence"]["candidate"][case["id"]]["mass"]} >= set(range(1, case["steps"] + 1))
            for case in data["registration"]["cases"]),
        "injected = airborne + exits within the limit": every(error <= MASS_LIMIT for error in errors),
        "the full release is injected": every(row["injected_kg"] == injected for row in rows),
        "no negative and no unnamed stock": every(
            min(row["airborne_kg"], row["horizontal_exit_kg"]) >= 0 and row["other_kg"] == 0 for row in rows),
        "final stock of every case is the registered one": every(
            (got["airborne_kg"], got["horizontal_exit_kg"]) == (want["airborne"], want["horizontal_exit"]) for got, want in finals),
        "small-transfer controls exist": every(
            f"fn {test}(" in data["ledger_controls"][path] for path, tests in LEDGER_CONTROLS.items() for test in tests),
    }, {"limit": MASS_LIMIT, "largest_relative_error": max(errors), "ledger_rows": len(rows)}


def reproduction(data):
    manifest, original = data["run-manifest"], data["identity"]["original"]
    modes = {scoring.PRISTINE, *scoring.REPEAT_MODES}
    return {
        "#53 attribution VERIFIED": manifest["attribution"]["state"] == "VERIFIED" and manifest["attribution"]["missing"] == [],
        "pinned original": (original["revision"], original["environment"]) == (data["registration"]["execution_identity"]["original"]["revision"],
                                                                              manifest["execution_receipt"]["environment"])
        and manifest["oracle"]["executable_sha256"] == original["oracle_executable_sha256"] and manifest["oracle"]["worktree_dirty"] is False,
        "clean candidate commit": manifest["candidate"]["worktree_dirty"] is False and every(
            (row["candidate_revision"], row["candidate_executable_sha256"])
            == (manifest["candidate"]["revision"], manifest["candidate"]["executable_sha256"]) for row in executions(data, "candidate")),
        "all original runs and repeats are recorded": every(
            {row["realization"]["mode"] for role in ("oracle", "validation") for row in executions(data, role, name)} == modes for name in case_ids(data)),
        "repeats of both programs are identical": data["verdict"]["repeatability"] == {"original": True, "candidate": True},
        "every execution has input and output hashes": every(row["inputs_sha256"] and row["outputs_sha256"] for row in manifest["executions"]),
    }, {"run_id": manifest["run_id"], "executions": len(manifest["executions"])}


def scoped_claim(data):
    scope, history = data["registration"]["scope"], data["fields"]
    switches = [next(row for row in report["fields"] if row["field_id"] == "physics_switches")["candidate"] for report in data["equivalence"].values()]
    return {
        "forward deterministic advection only": (scope["direction"], scope["mode"]) == ("forward", "DeterministicAdvectionOnly"),
        "all other physics is off": every(value is False for row in switches for value in row.values()),
        "the excluded envelope is part of the registration": len(data["registration"]["excluded_envelope"]) > 0,
        "the historical case is not scored": history["case_id"] == HISTORICAL_CASE and HISTORICAL_CASE not in case_ids(data)
        and history["scientific_m1_verdict"] == "NOT_ACCEPTED"
        and history["surfaces"]["trajectory"]["policy"] == "DIAGNOSTIC_NO_PREREGISTERED_TOLERANCE",
    }, {"historical_input_equivalence": history["input_equivalence"]["verdict"]}


GATES = {
    "source_identity": (source_identity, (SOURCES, f"{REFERENCE}/reader/comparison.json", f"{RUN}/identity.json", f"{FIELDS}/summary.json")),
    "release_identity": (release_identity, (MASS_PROOF, *(f"{REGISTRATION}/input-equivalence/{name}.json" for name in registered.CASES),
                                            f"{RUN}/evidence.json")),
    "vertical_science": (vertical_science, (f"{FIELDS}/summary.json", f"{REFERENCE}/reader/comparison.json", f"{REGISTRATION}/receipt.json")),
    "gpu_execution": (gpu_execution, (f"{RUN}/identity.json", f"{RUN}/run-manifest.json")),
    "trajectory_evidence": (trajectory_evidence, (f"{REGISTRATION}/registration.json", f"{RUN}/permit.json", f"{RUN}/evidence.json", f"{RUN}/verdict.json")),
    "mass_conservation": (mass_conservation, (f"{RUN}/evidence.json", f"{RUN}/verdict.json")),
    "reproduction": (reproduction, (f"{RUN}/run-manifest.json", f"{RUN}/handoff.json", f"{REFERENCE}/handoff.json")),
    "scoped_claim": (scoped_claim, (f"{REGISTRATION}/registration.json", f"{FIELDS}/summary.json")),
}


def judge(data):
    """State of every gate. Missing or malformed evidence blocks its gate."""
    result = {}
    for name, (gate, paths) in GATES.items():
        try:
            checks, measured = gate(data)
            result[name] = {"state": "PASS" if every(checks.values()) else "FAIL", "checks": checks, "measured": measured}
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, StopIteration) as error:
            result[name] = {"state": "BLOCKED", "reason": repr(error)}
        result[name]["evidence"] = list(paths)
    return result


def decide(gates):
    states = {gate["state"] for gate in gates.values()}
    return "BLOCKED" if "BLOCKED" in states or set(gates) != set(GATES) else "FAIL" if states != {"PASS"} else "PASS"


def record(data):
    """The acceptance document. Every value comes from verified evidence."""
    gates, manifest, original = judge(data), data["run-manifest"], data["identity"]["original"]
    paths = sorted({path for _, evidence in GATES.values() for path in evidence})
    document = {
        "schema": SCHEMA, "issue": 263, "decision": decide(gates), "claim": CLAIM, "not_claimed": list(NOT_CLAIMED),
        "authoritative_verdict": {"path": f"{RUN}/verdict.json", "gate": data["verdict"]["gate"], "verifier": "scripts/corpus/m1_registered_run.py"},
        "gates": gates,
        "cases": [{"id": case["id"], "outcome": case["outcome"], "exit": case["fate"]["registered"], "final_mass_kg": case["final_mass_kg"],
                   "largest_error_m": [max(abs(stage[axis]["signed_error_m"]) for stage in case["maxima"].values()) for axis in scoring.AXES],
                   "largest_budget_fraction": max(row["largest_budget_fraction"] for stage in case["maxima"].values() for row in stage.values())}
                  for case in data["verdict"]["cases"]],
        "identities": {
            "registration_sha256": data["verdict"]["registration_sha256"], "acceptance": data["registration"]["acceptance"]["url"],
            "candidate": {key: manifest["candidate"][key] for key in ("revision", "executable_sha256")},
            "original": {"revision": original["revision"], "environment": original["environment"],
                         "executable_sha256": original["oracle_executable_sha256"]},
            "adapter": manifest["runtime"]["adapter"], "adapter_of_the_field_probe": data["receipt"]["candidate"]["adapter"],
            "run_id": manifest["run_id"]},
        "excluded_envelope": data["registration"]["excluded_envelope"],
        "historical_case": {"id": HISTORICAL_CASE, "input_equivalence": data["fields"]["input_equivalence"]["verdict"],
                            "trajectory": data["fields"]["surfaces"]["trajectory"]["policy"]},
        "evidence_sha256": {path: registered.source_hash(path) for path in paths}}
    return json.loads(json.dumps(document))


def check_statement(document, findings):
    """The status document must not say more or less than the record."""
    statement = findings["statement"]
    require(statement["m1_accepted"] is (document["decision"] == "PASS"), "docs/open-findings.json disagrees with the M1 decision")
    require(statement["m1_acceptance_record"] == RECORD.relative_to(ROOT).as_posix(), "docs/open-findings.json names another M1 record")
    equivalence = {"registered_cases": "INPUT_EQUIVALENT", HISTORICAL_CASE: document["historical_case"]["input_equivalence"]}
    require(statement["m1_input_equivalence"] == equivalence, "docs/open-findings.json states another M1 input equivalence")


def check_history(data):
    """The accepted text is older than the executed commit, and that commit holds the bound sources."""
    document, revision = data["registration"], data["run-manifest"]["candidate"]["revision"]
    registered.check_reviewed_revision(document)
    for older, newer in ((document["acceptance"]["reviewed_revision"], revision), (revision, "HEAD")):
        registered.git("merge-base", "--is-ancestor", older, newer)
    changed = [path for path, sha in document["bound_sources"].items()
               if registered.sha256(registered.git_bytes("show", f"{revision}:{path}").replace(b"\r\n", b"\n")) != sha]
    require(not changed, f"the executed commit holds other bound sources: {changed}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("write")
    commands.add_parser("verify").add_argument("--history", action="store_true", help="also check the Git history (no shallow clone)")
    args = parser.parse_args(argv)
    try:
        data = collect()
        document = record(data)
        if args.command == "write":
            RECORD.parent.mkdir(parents=True, exist_ok=True)
            RECORD.write_bytes(registered.encode(document))
        else:
            registered.same(load(RECORD), document, "acceptance")
            check_statement(document, load(FINDINGS))
            if args.history:
                check_history(data)
    except (ValueError, KeyError, TypeError, IndexError, OSError, subprocess.CalledProcessError) as error:
        print(json.dumps({"state": "BLOCKED", "reason": str(error)}), file=sys.stderr)
        return 2
    print(json.dumps({"decision": document["decision"], "gates": {name: gate["state"] for name, gate in document["gates"].items()}}))
    return {"PASS": 0, "FAIL": 1}.get(document["decision"], 2)


if __name__ == "__main__":
    sys.exit(main())
