#!/usr/bin/env python3
"""Offline verification of the retained #324 reference set for #326."""
import argparse
import json
import os
import sys
from pathlib import Path

from oracle_reference import release_pin, require_run_reference
from audit_oracle_stochastic_11_2 import run_receipt as stochastic_receipt
from write_oracle_run_manifest import provenance, digest, tree_hashes, require_successor_case, validate_runtime_profile

sys.path.insert(0, str(Path(__file__).resolve().parent / 'corpus'))
sys.path.insert(0, str(Path(__file__).resolve().parent / 'etex'))
from validation_case_schema import validate_case_document
from generate_fortran_fixtures import set_namelist_key
import original_reference

ROOT = Path(__file__).resolve().parents[1]
HANDOFF = "docs/corpus-reference-11.2-v1.json"
ETEX_FAMILY = "CORPUS-ETEX-MINI-013"
STOCHASTIC_FAMILIES = {"CORPUS-WIND-002-003", "CORPUS-PBL-004-006", "CORPUS-DEPO-007-008"}


def audit_receipt(path, selection, directory, build_path, case_path, raw_name, summary_name, prefix=""):
    """Verify an original-only #53 receipt and the complete native/decoded output set."""
    document = json.loads(path.read_bytes())
    require_run_reference(selection, document)
    provenance.verify_manifest_integrity(document)
    receipt = document["execution_receipt"]
    execution, = document["executions"]
    case = provenance.case_manifest_identity(case_path)
    validate_case_document(json.loads(case_path.read_bytes()), source=case_path)
    if (execution["role"] != "oracle" or execution["oracle_kind"] != "pristine-oracle"
            or execution["case_id"] != case["case_id"]
            or execution["case_manifest_sha256"] != case["case_manifest_sha256"]
            or receipt["exit_code"] != 0
            or receipt["reference_manifest_sha256"] != selection.manifest_sha256
            or receipt["build_receipt_sha256"] != digest(build_path)
            or receipt["source_before"] != receipt["source_after"]
            or not receipt["source_before"]):
        raise ValueError("unverified original execution or missing metadata")
    runtime = receipt["runtime"]
    if runtime != validate_runtime_profile(selection.manifest_path, runtime["runtime_environment"]):
        raise ValueError("unqualified runtime")
    log = (directory / "fortran.log").read_text(encoding="utf-8", errors="replace")
    if "CONGRATULATIONS" not in log or selection.pinned_commit not in log:
        raise ValueError("original completion or revision marker missing")
    build = json.loads(build_path.read_bytes())
    if (build["oracle_executable_sha256"] != execution["oracle_executable_sha256"]
            or build["identity"]["oracle_commit"] != selection.pinned_commit
            or build["identity"]["docker_image_id"] != execution["cpu_runtime"]
            or build["identity"]["source"] != receipt["source_before"]):
        raise ValueError("receipt does not bind the selected original build")
    raw = directory / raw_name
    if not raw.is_dir() or not (raw / "header").is_file() or not (raw / "dates").is_file():
        raise ValueError("native output is incomplete")
    if not list(raw.glob("grid_conc_*")) or not (directory / summary_name).is_file():
        raise ValueError("native concentrations or decoded output missing")
    if json.loads((directory / summary_name).read_bytes())["status"] != "ORACLE_DECODED_NO_PARITY_VERDICT":
        raise ValueError("invalid original decoder status")
    observed = tree_hashes(directory)
    observed = {prefix + name: sha for name, sha in observed.items()
                if name != "run_manifest.json" and name != "pathnames" and not name.startswith("options/")}
    if observed != execution["outputs_sha256"]:
        raise ValueError("missing, stale or substituted original output")
    return document


def audit_mass(mass_directory, case_receipt, selection):
    report_path = mass_directory / "report.json"
    report = json.loads(report_path.read_bytes())
    if (report["schema"] != "flexpart-gpu.forward-release-mass-proof.v2"
            or report["corpus_run_manifest_sha256"] != digest(case_receipt)
            or report["reference_manifest_sha256"] != selection.manifest_sha256
            or report["oracle"] != json.loads(case_receipt.read_bytes())["oracle"]
            or report["mode"] != {"LDIRECT": 1, "IND_SOURCE": 1}
            or report["native_mass_unit"] != "kg"):
        raise ValueError("stale release-mass proof")
    for variant, mass in (("corrected", 1024), ("legacy", 1024000)):
        run = report["runs"][variant]
        directory = mass_directory / variant
        if (run["exit_code"] != 0 or run["native_mass"] != mass
                or run["binary_header_release_mass_kg"] != mass
                or run["observation"]["total_mass_kg"] != mass
                or run["observation"]["particle_count"] != 1024
                or run["observation"]["unit"] != "kg"
                or run["observation"]["mass_per_particle_kg"] != mass / 1024
                or tree_hashes(directory / "output") != run["output_sha256"]
                or digest(directory / "fortran.log") != run["log_sha256"]):
            raise ValueError(f"{variant}: missing or changed release-mass observation")



def audit_shared_inputs(run, options, weather_root, prefix=""):
    """Match the receipt to the exact retained original options and shared weather."""
    inputs = run["executions"][0]["inputs_sha256"]
    expected = {name[len(prefix):]: sha for name, sha in inputs.items()}
    selected = {name[len("options/"):]: sha for name, sha in expected.items() if name.startswith("options/")}
    if not selected or tree_hashes(options) != selected:
        raise ValueError("original consumed options are missing or changed")
    if digest(options.parent / "pathnames") != expected["pathnames"]:
        raise ValueError("original pathnames changed")
    weather = {name[len("meteo/"):]: sha for name, sha in expected.items() if name.startswith("meteo/")}
    matching = [path.parent for path in weather_root.glob("*/meteo.json")
                if digest(path) == weather["meteo.json"]]
    if len(matching) != 1 or tree_hashes(matching[0]) != weather:
        raise ValueError("shared weather is missing or changed")


def audit_benchmark_case(base, case_path, count, options, historical_fixture):
    expected = json.loads(base.read_bytes())
    expected["case_id"] += f"-BENCH-{count}"
    expected["release"]["particle_count"] = count
    expected["release"]["inventory"]["quantity_kg"] = count
    if json.loads(case_path.read_bytes()) != expected:
        raise ValueError("benchmark changed the admitted physical case")
    release = (historical_fixture / "RELEASES").read_text()
    release, _ = set_namelist_key(release, "PARTS", str(count))
    release, _ = set_namelist_key(release, "MASS", f"{count:.4E}")
    if (options / "RELEASES").read_text() != release:
        raise ValueError("benchmark release differs beyond count/inventory")
    for name in ("COMMAND", "OUTGRID", "AGECLASSES", "RECEPTORS", "SPECIES/SPECIES_024"):
        if (options / name).read_bytes() != (historical_fixture / name).read_bytes():
            raise ValueError(f"benchmark changed admitted input {name}")


def corpus_families(root):
    """The corpus families of the inventory; REPEAT-009 is candidate-only and needs no original."""
    inventory = json.loads((root / "docs/reference-inventory.json").read_bytes())
    return {family["id"]: family for family in inventory["families"]
            if family["kind"] != "infrastructure" and family["id"] != "CORPUS-REPEAT-009"
            and family["id"].startswith(("CORPUS-", "ETEX-", "BENCH-"))}


def family_cases(inventory_family):
    """Names of the cases whose manifest or decks belong to the family."""
    return {Path(name).stem for name in inventory_family["paths"]}


def audit_blocked_family(root, family, handoff_issue, existing_cases, inventory_family):
    """A blocked row keeps its exact historical inputs and is routed to a separate open owner.

    The handoff issue cannot own its own blocker: it closes when the handoff is
    complete, which would leave the unsupported path without a responsible issue.
    """
    if not family.get("blocker") or not family.get("unsupported_path"):
        raise ValueError("blocked reference lacks a concrete blocker or unsupported path")
    owners = family.get("owner_issues")
    if (not isinstance(owners, list) or not owners
            or not all(type(owner) is int for owner in owners) or handoff_issue in owners):
        raise ValueError("blocked reference lacks a separate owner issue")
    if (inventory_family["basis"] != "no 11.2 original"
            or {entry["owner"] for entry in inventory_family["open"]} != set(owners)):
        raise ValueError("blocked reference owners differ from the inventory")
    if family["status"] != "BLOCKED":
        return
    expected_cases = existing_cases.intersection(family_cases(inventory_family))
    if set(family["cases"]) != expected_cases or not family["physical_input_sha256"]:
        raise ValueError("blocked case coverage or physical identity is incomplete")
    for name, sha in family["physical_input_sha256"].items():
        if digest(root / name) != sha:
            raise ValueError(f"blocked case predecessor changed: {name}")


def audit_completion(handoff):
    """The completion summary must restate the family states exactly, never upgrade one."""
    completion = handoff.get("completion")
    if completion is None:
        raise ValueError("handoff lacks its completion summary")
    families = handoff["families"]
    expected = {
        "generated": sorted(f["id"] for f in families if f["status"] == "GENERATED"),
        "unchanged": sorted(f["id"] for f in families if f["status"] == "UNCHANGED"),
        "blocked": {f["id"]: f["owner_issues"] for f in families if f["status"] == "BLOCKED"},
    }
    if any(completion.get(key) != value for key, value in expected.items()):
        raise ValueError("completion summary differs from the family states")
    if {f["status"] for f in families} - {"GENERATED", "UNCHANGED", "BLOCKED"}:
        raise ValueError("handoff contains an unrouted family state")
    status = "COMPLETE_WITH_BLOCKED" if expected["blocked"] else "COMPLETE"
    if completion.get("status") != status or not completion.get("consumer_rule"):
        raise ValueError("invalid completion status")


def audit_deterministic_reference(root, selection, handoff):
    """Verify the retained deterministic successor; return its case, receipt, build and run."""
    entry = next(family for family in handoff["families"] if family["id"] == "CORPUS-ADV-001")
    if entry["status"] != "GENERATED":
        raise ValueError("deterministic original is not generated")
    case = root / entry["case_manifest"]
    require_successor_case(root, case.stem, entry["predecessor"], selection)
    receipt = root / entry["run_manifest"]
    build = root / entry["build_receipt"]
    run = audit_receipt(receipt, selection, receipt.parent, build, case, "raw",
                        "oracle_summary.json", case.stem + "/")
    return entry, case, receipt, build, run


def etex_handoff(root, report):
    """The facts that the handoff must state, derived from the verified original campaign."""
    case = json.loads((root / f"fixtures/corpus/cases/{report['case']}.json").read_bytes())
    seed, release, observed = case["stochastic"]["oracle_seed"], case["release"], report["observed"]
    predecessor = f"fixtures/corpus/cases/{report['predecessor']}.json"
    proof = original_reference.PROOF.relative_to(original_reference.ROOT).as_posix()
    admission = original_reference.admission_receipt(None)
    return {
        "id": ETEX_FAMILY, "status": "GENERATED", "cases": [report["predecessor"]],
        "predecessor": report["predecessor"], "successor": report["case"],
        "case_manifest": f"fixtures/corpus/cases/{report['case']}.json",
        "physical_input_sha256": {predecessor: digest(root / predecessor)},
        "environment": report["environment"], "environment_manifest_sha256": report["reference_manifest_sha256"],
        "report": f"{proof}/report.json", "report_sha256": digest(root / proof / "report.json"),
        "evidence_sha256": report["evidence_sha256"], "shared_directory": report["shared_directory"],
        "seed_strategy": {
            "strategy": seed["strategy"]["strategy"], "version": seed["strategy"]["version"],
            "admission": admission["record"], "admission_sha256": admission["record_sha256"],
            "identities": sorted({int(run["requested_identity"]) for run in observed["runs"].values()
                                  if run["requested_identity"]}),
            "repeated_identity": seed["seed"], "repetitions": seed["repetitions"],
            "statistical_independence": report["statistical_independence"]},
        "release": {
            "declared": {"start": release["timing"]["start"], "end": release["timing"]["end"],
                         "mass_kg": release["inventory"]["quantity_kg"], "particles": release["particle_count"]},
            "resolved": {"start": observed["release"]["resolved_start"], "end": observed["release"]["resolved_end"],
                         "mass_kg": observed["release"]["native_header"]["mass_kg"],
                         "particles": observed["release"]["native_header"]["particles"]}},
        "output": {"native_units": observed["native_units"], "averaging_s": case["output"]["averaging_window_s"],
                   "sampling_s": case["output"]["sampling_interval_s"],
                   "window_ends": [window["end"] for window in observed["runs"]["pristine"]["windows"]]},
    }


def audit_etex_family(root, family, report):
    """The ETEX row must state exactly the verified campaign, its limits and the open paired work."""
    stated = {key: value for key, value in family.items() if key not in {"limitations", "open_paired_work"}}
    if stated != etex_handoff(root, report):
        raise ValueError("ETEX handoff differs from the verified original campaign")
    if not family.get("limitations") or not family.get("open_paired_work"):
        raise ValueError("ETEX handoff lacks its limitations or the open paired work")


def audit(root, shared_root=None):
    if json.loads((root / "fixtures/corpus/corpus.json").read_bytes())["version"] != 1:
        raise ValueError("#324 requires the pinned historical checkout; see docs/corpus-pbl-retirement.md")
    selection = release_pin(root=root)
    handoff = json.loads((root / HANDOFF).read_bytes())
    inventory_families = corpus_families(root)
    expected = set(inventory_families)
    families = handoff["families"]
    if {entry["id"] for entry in families} != expected or len(families) != len(expected):
        raise ValueError("handoff does not cover the finite #319 work list")
    if handoff["reference"] != selection.version or handoff["reference_manifest_sha256"] != selection.manifest_sha256:
        raise ValueError("wrong reference selected in handoff")
    corpus = json.loads((root / "fixtures/corpus/corpus.json").read_bytes())
    existing_cases = {case["id"] for case in corpus["cases"]}
    for family in families:
        if family["status"] in {"BLOCKED", "DEFERRED"}:
            audit_blocked_family(root, family, handoff["issue"], existing_cases,
                                 inventory_families[family["id"]])
    audit_completion(handoff)
    ready = []
    for family in families:
        for qualified in family.get("qualified_cases", []):
            contract_path = root / qualified["contract"]
            report_path = root / qualified["qualification_report"]
            contract = json.loads(contract_path.read_bytes())
            report = json.loads(report_path.read_bytes())
            if (digest(contract_path) != qualified["contract_sha256"]
                    or digest(report_path) != qualified["qualification_report_sha256"]
                    or report["contract_sha256"] != qualified["contract_sha256"]
                    or qualified["case"] not in family["cases"]
                    or qualified["prescribed_identities"] != contract["prescribed_identities"]):
                raise ValueError("stochastic qualification handoff mismatch")
            runs = [record for record in report["runs"]
                    if record["case"] == qualified["case"] and record["seed"] is not None]
            identities = {int(record["seed"]) for record in runs}
            if identities != set(qualified["prescribed_identities"]):
                raise ValueError("qualified identities missing or unexpected")
            if shared_root is not None:
                run_root = shared_root / "Target/corpus/oracle-releases"
                for record in runs:
                    observed = stochastic_receipt(root, selection, run_root, record["case"],
                                                  run_root / record["path"], "seedable-validation-oracle",
                                                  record["seed"])
                    if (observed["manifest_sha256"] != record["manifest_sha256"]
                            or observed["summary_sha256"] != record["summary_sha256"]
                            or observed["raw"] != record["raw"]):
                        raise ValueError("retained stochastic qualification receipt changed")
            ready.append(qualified["case"])
    stochastic_families = [family for family in families if "stochastic_report" in family]
    if {family["id"] for family in stochastic_families} != STOCHASTIC_FAMILIES:
        raise ValueError("missing stochastic case family handoff")
    if stochastic_families:
        from check_corpus_stochastic_11_2 import verify_handoff
        if shared_root is None:
            raise ValueError("shared stochastic native outputs are mandatory; set FLEXPART_DATA_ROOT")
        campaign = verify_handoff(root, shared_root)
        covered = set()
        for family in stochastic_families:
            if (family["status"] != "GENERATED"
                    or digest(root / family["stochastic_report"]) != family["stochastic_report_sha256"]):
                raise ValueError("invalid stochastic corpus handoff")
            expected_cases = existing_cases.intersection(family_cases(inventory_families[family["id"]]))
            successors = family["successors"]
            if set(family["cases"]) != expected_cases or {entry["case"] for entry in successors} != expected_cases:
                raise ValueError("incomplete stochastic successor coverage")
            for name, sha in family["physical_input_sha256"].items():
                if digest(root / name) != sha:
                    raise ValueError("historical stochastic case changed")
            for entry in successors:
                case = entry["case"]
                if (entry["case_manifest"] != f"fixtures/corpus/cases/{campaign['cases'][case]['successor']}.json"
                        or digest(root / entry["seed_1_run_manifest"]) != campaign["cases"][case]["runs"]["1"]["manifest_sha256"]):
                    raise ValueError("stochastic successor receipt differs from campaign")
                covered.add(case)
        if covered != set(campaign["cases"]):
            raise ValueError("stochastic report has incomplete handoff coverage")
    etex = next(entry for entry in families if entry["id"] == ETEX_FAMILY)
    audit_etex_family(root, etex, original_reference.verify(shared_root=shared_root))
    observations = next(entry for entry in families if entry["id"] == "ETEX-OBS")
    for name, sha in observations["sha256"].items():
        if digest(root / name) != sha:
            raise ValueError("independent ETEX observation changed")
    species_entry = next(entry for entry in families if entry["id"] == "CORPUS-SPECIES")
    species = json.loads((root / species_entry["report"]).read_bytes())
    if species["reference_sha256"] != selection.manifest_sha256:
        raise ValueError("wrong species source reference")
    for entry in species["species"]:
        if digest(root / entry["historical_fixture"]) != entry["historical_fixture_sha256"]:
            raise ValueError("historical species input changed")
        if shared_root is not None:
            upstream = shared_root / "Target/oracle-cache/sources/flexpart-11.2" / entry["upstream_path"]
            if digest(upstream) != entry["upstream_11_2_sha256"]:
                raise ValueError("qualified upstream species source changed")
    deterministic, case, receipt, build, run = audit_deterministic_reference(root, selection, handoff)
    if shared_root is not None:
        original = shared_root / deterministic["shared_directory"]
        if digest(original / "oracle" / case.stem / "run_manifest.json") != digest(receipt):
            raise ValueError("shared deterministic receipt differs from the archived one")
        audit_shared_inputs(run, original / "fortran_run" / case.stem / "options",
                            shared_root / "Target/oracle-cache/meteo", case.stem + "/")
    mass = next(entry for entry in families if entry["id"] == "CORPUS-MASS-PROOF")
    audit_mass((root / mass["report"]).parent, receipt, selection)
    benchmark = next(entry for entry in families if entry["id"] == "BENCH-EARLY-V2")
    if benchmark["status"] == "GENERATED":
        if shared_root is None:
            raise ValueError("shared benchmark native outputs are mandatory; set FLEXPART_DATA_ROOT")
        folder = shared_root / benchmark["shared_directory"]
        report = json.loads((root / benchmark["report"]).read_bytes())
        workload = json.loads((root / benchmark["workload"]).read_bytes())
        predecessor = root / workload["predecessor"]["manifest"]
        legacy = json.loads(predecessor.read_bytes())
        if (workload["predecessor"]["sha256"] != digest(predecessor)
                or workload["particle_counts"] != legacy["particle_counts"]
                or workload["repetitions"] != legacy["repetitions"]
                or workload["case"] != deterministic["case_manifest"]):
            raise ValueError("unregistered benchmark workload")
        expected_runs = {(count, index) for count in workload["particle_counts"]
                         for index in range(1, workload["repetitions"]+1)}
        records = report["records"]
        if (not report["complete"] or len(records) != len(expected_runs)
                or {(record["particles"], record["repetition"]) for record in records} != expected_runs
                or report["workload_sha256"] != digest(root / benchmark["workload"])
                or report["scientific_verdict"] != "ORACLE_ONLY" or report["speedup"] is not None
                or report["reference"] != selection.version
                or report["build_sha256"] != digest(folder / "build.json")):
            raise ValueError("missing or inconsistent benchmark campaign")
        for record in records:
            receipt_path = folder / record["receipt"]
            archived = root / benchmark["receipts"] / record["receipt"]
            if digest(receipt_path) != record["receipt_sha256"] or digest(archived) != record["receipt_sha256"]:
                raise ValueError("benchmark receipt hash differs")
            benchmark_case = folder / f"case-{record['particles']}.json"
            if digest(benchmark_case) != digest(root / benchmark["receipts"] / benchmark_case.name):
                raise ValueError("shared benchmark case differs from archived case")
            benchmark_run = audit_receipt(receipt_path, selection, receipt_path.parent, folder / "build.json",
                                          benchmark_case, "output", "oracle-summary.json")
            options = receipt_path.parent / "options"
            audit_benchmark_case(case, benchmark_case, record["particles"], options,
                                 root / "fixtures/corpus/fortran" / deterministic["predecessor"])
            audit_shared_inputs(benchmark_run, options, shared_root / "Target/oracle-cache/meteo")
    return {"state": "PASS", "families": len(families),
            "blocked": [entry["id"] for entry in families if entry["status"] == "BLOCKED"],
            "blocked_owners": handoff["completion"]["blocked"],
            "ready_for_successor": ready, "scope": "reference integrity only"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shared-root", type=Path, default=os.environ.get("FLEXPART_DATA_ROOT"))
    args = parser.parse_args()
    print(json.dumps(audit(ROOT, args.shared_root), sort_keys=True))
