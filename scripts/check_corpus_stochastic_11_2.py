#!/usr/bin/env python3
"""Verify the finite original-only #335 campaign and its shared raw artifacts."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sys

import audit_oracle_stochastic_11_2 as qualification
import oracle_release_build as release
import oracle_seedable_release as seedable
from oracle_reference import release_pin
from check_corpus_reference_11_2 import audit_shared_inputs
from corpus.audit_corpus_inputs import audit_reference_successor
from write_oracle_run_manifest import provenance, digest, require_seedable_case

ROOT = Path(__file__).resolve().parents[1]
PROOF = Path("fixtures/corpus/proofs/corpus-stochastic-11.2-v1")
CASES = ("WIND-UNI-002", "WIND-SHEAR-003", "PBL-STABLE-004",
         "PBL-NEUTRAL-005", "PBL-UNSTABLE-006", "DRY-007", "WET-008")
# oracle_seedable_release.py at 9634d1b0, which built the retained campaign instrument.
CAMPAIGN_BUILDER_SHA256 = "dbdafedee67d1b4416be0346dc62acb0b5721fb47f9c6fde151a06c2e122de08"


def labels(contract, repetitions):
    return ["pristine", "default", *map(str, contract["prescribed_identities"]),
            *(f"1-rep{rep}" for rep in range(2, repetitions + 1))]


def expected_seed(label):
    return None if label in ("pristine", "default") else label.split("-")[0]


def verify_realization(root, selection, shared, case, label, directory, archive=None):
    """Check original execution, input and output hashes and exact seed/profile."""
    run_root = shared / "Target/corpus/oracle-releases"
    name = case if label == "pristine" else case + "-FP112"
    seed = expected_seed(label)
    kind = "pristine-oracle" if label == "pristine" else seedable.KIND
    run = qualification.run_receipt(root, selection, run_root, name, directory, kind, seed)
    receipt = run["receipt"]
    execution, = receipt["executions"]
    case_path = root / "fixtures/corpus/cases" / (name + ".json")
    case_identity = provenance.case_manifest_identity(str(case_path))
    case_document = json.loads(case_path.read_bytes())
    summary = run["decoded"]
    expected_files = case_document["integration"]["total_s"] // case_document["output"]["interval_s"]
    expected_mode = {} if label == "pristine" else {
        "requested_identity": int(seed) if seed else None,
        "mode": "identity" if seed else "default",
    }
    if (execution["role"] != "oracle" or execution["case_id"] != name
            or execution["case_manifest_sha256"] != case_identity["case_manifest_sha256"]
            or execution["attribution"] != "VERIFIED"
            or execution["realization"] != expected_mode
            or receipt["execution_receipt"]["reference_manifest_sha256"] != selection.manifest_sha256
            or summary["status"] != "ORACLE_DECODED_NO_PARITY_VERDICT"
            or summary["file_count"] != expected_files
            or len([key for key in run["raw"] if key.startswith("grid_conc_")]) != expected_files):
        raise ValueError(f"{case}/{label}: incompatible realization or incomplete decoded output")
    evidence = directory / "oracle" / name
    if archive is not None and digest(archive) != digest(evidence / "run_manifest.json"):
        raise ValueError(f"{case}/{label}: archived receipt mismatch")
    options = directory / "fortran_run" / name / "options"
    audit_shared_inputs(receipt, options, shared / "Target/oracle-cache/meteo", name + "/")
    fixture = root / "fixtures/corpus/fortran" / case
    for path in fixture.rglob("*"):
        if path.is_file() and path.name not in ("METEO_ARGS.txt", "METEO.txt", "INPUT_DERIVATION.json"):
            if digest(path) != digest(options / path.relative_to(fixture)):
                raise ValueError(f"{case}/{label}: consumed options differ from admitted fixture")
    inputs = execution["inputs_sha256"]
    for path in (fixture / "METEO_ARGS.txt", fixture / "METEO.txt",
                 fixture / "INPUT_DERIVATION.json", root / "scripts/generate_synthetic_grib.py",
                 root / "reference/oracle-meteorology/synthetic-grib-v1.json"):
        key = f"{name}/repository/{path.relative_to(root).as_posix()}"
        if inputs[key] != digest(path):
            raise ValueError(f"{case}/{label}: original input derivation changed")
    if label != "pristine" and case != "WIND-UNI-002":
        if inputs[f"{name}/instrument/admission.json"] != digest(
                root / "docs/corpus-stochastic-admissions-11.2-v1.json"):
            raise ValueError(f"{case}/{label}: case admission receipt mismatch")
    return run


def physical_inputs(run):
    return {key.split("/", 1)[1]: sha for key, sha in qualification.physical_inputs(run).items()}


def verify_build(run, pristine, instrument, pristine_sha, instrument_sha):
    record = run["receipt"]["execution_receipt"]
    execution = run["receipt"]["executions"][0]
    seeded = execution["oracle_kind"] == seedable.KIND
    build = instrument if seeded else pristine
    if (record["build_receipt_sha256"] != pristine_sha
            or record["instrument_build_sha256"] != (instrument_sha if seeded else None)
            or record["source_before"] != pristine["identity"]["source"]
            or execution["oracle_executable_sha256"] != build["oracle_executable_sha256"]
            or execution["cpu_runtime"] != pristine["identity"]["docker_image_id"]
            or record["build_cache_key"] != pristine["identity"]["cache_key"]):
        raise ValueError("execution does not bind qualified pristine/instrument build")


def verify_case(root, selection, shared, case, directories, archive_directory, builds):
    require_seedable_case(root, case, selection)
    input_audit = audit_reference_successor(root, case + "-FP112")
    contract, _ = seedable.contract(root, selection)
    case_json = json.loads((root / "fixtures/corpus/cases" / (case + "-FP112.json")).read_bytes())
    expected = labels(contract, case_json["stochastic"]["oracle_seed"]["repetitions"])
    if set(directories) != set(expected) or len(set(directories.values())) != len(expected):
        raise ValueError(f"{case}: missing, extra or reused run directory")
    runs = {}
    for label in expected:
        archive = archive_directory / case / label / "run_manifest.json"
        runs[label] = verify_realization(root, selection, shared, case, label, directories[label], archive)
        verify_build(runs[label], *builds)
    baseline = runs["pristine"]
    if any(physical_inputs(run) != physical_inputs(baseline) for run in runs.values()):
        raise ValueError(f"{case}: options, forcing or pristine build changed across runs")
    control_labels = ["pristine", "default", "1", *[x for x in expected if "-rep" in x]]
    grids = {}
    for label in ["default", *map(str, contract["prescribed_identities"])]:
        signature = tuple(sorted((name, sha) for name, sha in runs[label]["raw"].items()
                                 if name.startswith("grid_conc_")))
        if not signature:
            raise ValueError(f"{case}: missing concentration output")
        grids.setdefault(signature, []).append(label)
    collisions = [group for group in grids.values() if len(group) > 1]
    inspect_labels = list(dict.fromkeys(control_labels + [label for group in collisions for label in group]))
    qualification.native_files(root, shared / "Target/corpus/oracle-releases",
                               [runs[label] for label in inspect_labels],
                               baseline["receipt"]["executions"][0]["cpu_runtime"])
    if not qualification.differences(baseline, runs["default"])["logical_values_identical"]:
        raise ValueError(f"{case}: seedable default differs from pristine")
    if any(not qualification.differences(runs["1"], runs[label])["logical_values_identical"]
           for label in control_labels if "-rep" in label):
        raise ValueError(f"{case}: same-seed logical repeatability failed")
    for group in collisions:
        for index, left in enumerate(group):
            for right in group[index + 1:]:
                if qualification.differences(runs[left], runs[right])["logical_values_identical"]:
                    raise ValueError(f"{case}: logically indistinguishable realizations {left}, {right}")
    return {"case": case, "successor": case + "-FP112", "status": "GENERATED",
            "input_audit": input_audit, "default_logical_equal": True,
            "seed_1_logical_repetitions_equal": True,
            "distinct_concentration_hash_sets": len(grids),
            "concentration_collision_groups": collisions,
            "distinct_logical_realizations": 1 + len(contract["prescribed_identities"]),
            "runs": {label: {"shared_directory": directories[label].relative_to(shared).as_posix(),
                             "manifest_sha256": runs[label]["manifest_sha256"],
                             "raw_sha256": runs[label]["raw"],
                             "decoded_sha256": runs[label]["summary_sha256"]}
                     for label in expected}}


def builds_for(root, selection, shared, archive_directory):
    pristine_sha = digest(archive_directory / "pristine-build.json")
    instrument_sha = digest(archive_directory / "instrument-build.json")
    pristine = json.loads((archive_directory / "pristine-build.json").read_bytes())
    instrument = json.loads((archive_directory / "instrument-build.json").read_bytes())
    cache = shared / "Target/oracle-cache"
    pristine_dir = cache / "flexpart-11.2" / pristine["identity"]["cache_key"]
    instrument_dir = cache / "flexpart-11.2-seedable" / instrument["cache_key"]
    if (digest(pristine_dir / "build.json") != pristine_sha
            or digest(instrument_dir / "build.json") != instrument_sha
            or pristine["identity"]["oracle_commit"] != selection.pinned_commit
            or instrument["identity"]["oracle_commit"] != selection.pinned_commit
            or instrument["identity"]["pristine_build_sha256"] != pristine_sha
            or not release.valid_release(pristine_dir, pristine["identity"])):
        raise ValueError("qualified build cache missing, stale or wrong revision")
    expected_identity = seedable.instrument_identity(
        root, selection, pristine_dir / "build.json", pristine)
    expected_identity["builder_sha256"] = CAMPAIGN_BUILDER_SHA256
    seedable.validate_instrument(instrument_dir, expected_identity, pristine)
    return pristine, instrument, pristine_sha, instrument_sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shared-root", type=Path, default=os.environ.get("FLEXPART_DATA_ROOT"))
    parser.add_argument("--record-logs", type=Path, help="Record a fresh, complete original campaign")
    args = parser.parse_args()
    require_historical_checkout(ROOT)
    if args.shared_root is None:
        parser.error("FLEXPART_DATA_ROOT is required")
    shared = args.shared_root.resolve()
    selection = release_pin(root=ROOT)
    contract, _ = seedable.contract(ROOT, selection)
    archive = ROOT / PROOF
    report_path = archive / "report.json"
    if args.record_logs:
        if report_path.exists():
            raise ValueError("refusing to overwrite versioned campaign")
        archive.mkdir(parents=True, exist_ok=True)
        run_root = shared / "Target/corpus/oracle-releases"
        directories = {}
        for case in CASES:
            case_json = json.loads((ROOT / "fixtures/corpus/cases" / (case + "-FP112.json")).read_bytes())
            directories[case] = {}
            for label in labels(contract, case_json["stochastic"]["oracle_seed"]["repetitions"]):
                log = args.record_logs / f"{case}-{label}.log"
                directory = qualification.run_from_log(log, run_root)
                directories[case][label] = directory
                name = case if label == "pristine" else case + "-FP112"
                dest = archive / case / label / "run_manifest.json"
                dest.parent.mkdir(parents=True, exist_ok=True)
                source = directory / "oracle" / name / "run_manifest.json"
                if dest.exists() and digest(source) != digest(dest):
                    raise ValueError(f"{case}/{label}: refusing to replace archived receipt")
                if not dest.exists():
                    shutil.copyfile(source, dest)
        first = directories[CASES[0]]["1"]
        status = json.loads((first / "build-status.json").read_bytes())
        shutil.copyfile(status["metadata"], archive / "pristine-build.json")
        receipt = json.loads((archive / CASES[0] / "1/run_manifest.json").read_bytes())
        sha = receipt["execution_receipt"]["instrument_build_sha256"]
        candidates = [p for p in (shared / "Target/oracle-cache/flexpart-11.2-seedable").glob("*/build.json")
                      if digest(p) == sha]
        if len(candidates) != 1:
            raise ValueError("instrument build receipt missing or ambiguous")
        shutil.copyfile(candidates[0], archive / "instrument-build.json")
        report = None
    else:
        report = json.loads(report_path.read_bytes())
        if set(report["cases"]) != set(CASES):
            raise ValueError("stochastic corpus case coverage differs")
        directories = {case: {label: (shared / run["shared_directory"]).resolve()
                              for label, run in entry["runs"].items()}
                       for case, entry in report["cases"].items()}
    observed = audit_campaign(ROOT, selection, shared, archive, directories)
    if report is None:
        report_path.write_bytes((json.dumps(observed, indent=2) + "\n").encode())
    elif report != observed:
        raise ValueError("stale or substituted campaign report")
    print(json.dumps({"state": "PASS", "cases": len(CASES),
                      "scope": "original execution and reference integrity"}))


def audit_campaign(root, selection, shared, archive, directories):
    builds = builds_for(root, selection, shared, archive)
    verify_negative_controls(shared, archive)
    observed = {"schema": "flexpart-gpu.corpus-stochastic-reference.v1",
                "reference_manifest_sha256": selection.manifest_sha256,
                "contract_sha256": digest(root / seedable.CONTRACT),
                "pristine_build_sha256": builds[2], "instrument_build_sha256": builds[3],
                "cases": {}}
    for case in CASES:
        try:
            observed["cases"][case] = verify_case(root, selection, shared, case,
                                                    directories[case], archive, builds)
        except (ValueError, KeyError, OSError) as exc:
            raise ValueError(f"{case}: BLOCKED: {exc}") from exc
    return observed


def verify_negative_controls(shared, archive):
    controls = archive / "controls"
    report = json.loads((controls / "report.json").read_bytes())
    if (report["status"] != "NEGATIVE_CONTROLS_REJECTED"
            or report["requested_out_of_range"] != "81"
            or set(report["shared_directories"]) != {"reject-81", "missing-seed"}):
        raise ValueError("negative control inventory incomplete")
    for label, relative in report["shared_directories"].items():
        directory = (shared / relative).resolve()
        directory.relative_to(shared / "Target/corpus/oracle-releases")
        evidence = directory / "oracle/WIND-UNI-002-FP112"
        if not (evidence / "raw").is_dir() or (evidence / "run_manifest.json").exists():
            raise ValueError(f"{label}: missing negative run or unexpected successful manifest")
        if label == "reject-81":
            rejection = json.loads((evidence / "rejection.json").read_bytes())
            log = (evidence / "fortran.log").read_text()
            if (digest(evidence / "rejection.json") != digest(controls / "rejection.json")
                    or digest(evidence / "fortran.log") != digest(controls / "rejection.log")
                    or rejection["requested"] != "81" or rejection["exit_code"] == 0
                    or rejection["source_before"] != rejection["source_after"]
                    or "FLEXPART_VALIDATION_SEED" not in log or "ERROR STOP" not in log
                    or seedable.INITIAL_STATE_MARKER in log):
                raise ValueError("actual instrument did not reject invalid identity")
        elif ("stochastic successor requires explicit seedable mode" not in
                (controls / "missing-seed.log").read_text()
                or (evidence / "fortran.log").exists()):
            raise ValueError("missing seed mode was not rejected before execution")


def require_historical_checkout(root):
    index = json.loads((root / "fixtures/corpus/corpus.json").read_bytes())
    if index["version"] != 1:
        raise ValueError("#335 requires the pinned historical checkout; see docs/corpus-pbl-retirement.md")


def verify_handoff(root, shared):
    require_historical_checkout(root)
    archive = root / PROOF
    report = json.loads((archive / "report.json").read_bytes())
    if set(report["cases"]) != set(CASES):
        raise ValueError("stochastic corpus case coverage differs")
    directories = {case: {label: (shared / run["shared_directory"]).resolve()
                          for label, run in entry["runs"].items()}
                   for case, entry in report["cases"].items()}
    if report != audit_campaign(root, release_pin(root=root), shared.resolve(),
                                archive, directories):
        raise ValueError("stale or substituted campaign report")
    return report


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError) as exc:
        print(json.dumps({"state": "BLOCKED", "reason": str(exc)}), file=sys.stderr)
        raise SystemExit(1) from exc
