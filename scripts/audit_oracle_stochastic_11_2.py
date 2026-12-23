#!/usr/bin/env python3
"""Audit the finite #323 experiment using actual #318/#53 run receipts."""
import argparse
import copy
import json
from pathlib import Path
import re
import subprocess

import oracle_release_build as release
import oracle_seedable_release as seedable
from oracle_reference import release_pin, require_run_reference
from write_oracle_run_manifest import provenance, validate_runtime_profile, tree_hashes, release_container


def read(path):
    return json.loads(path.read_bytes())


def compare_numbers(baseline, current, path, differences):
    if baseline is None and current is None:
        return
    if isinstance(baseline, bool) or isinstance(current, bool):
        if baseline is not current and baseline != current:
            differences.append({"field": path, "baseline": baseline, "current": current,
                                "abs_diff": None, "rel_diff": None, "kind": "bool"})
        return
    if isinstance(baseline, (int, float)) and isinstance(current, (int, float)):
        b = float(baseline)
        c = float(current)
        if b != c:
            abs_diff = abs(c - b)
            denom = max(abs(b), abs(c))
            rel_diff = abs_diff / denom if denom else None
            differences.append({"field": path, "baseline": baseline, "current": current,
                                "abs_diff": abs_diff, "rel_diff": rel_diff, "kind": "number"})
        return
    if isinstance(baseline, list) and isinstance(current, list):
        if len(baseline) != len(current):
            differences.append({"field": path, "baseline": f"len {len(baseline)}",
                                "current": f"len {len(current)}", "abs_diff": None,
                                "rel_diff": None, "kind": "length"})
            return
        for i, (b, c) in enumerate(zip(baseline, current)):
            compare_numbers(b, c, f"{path}[{i}]", differences)
        return
    if isinstance(baseline, dict) and isinstance(current, dict):
        for key in sorted(set(baseline) | set(current)):
            if key not in baseline:
                differences.append({"field": f"{path}.{key}", "baseline": None,
                                    "current": current[key], "abs_diff": None,
                                    "rel_diff": None, "kind": "added"})
            elif key not in current:
                differences.append({"field": f"{path}.{key}", "baseline": baseline[key],
                                    "current": None, "abs_diff": None,
                                    "rel_diff": None, "kind": "removed"})
            else:
                compare_numbers(baseline[key], current[key], f"{path}.{key}" if path else key, differences)
        return
    if baseline != current:
        differences.append({"field": path, "baseline": baseline, "current": current,
                            "abs_diff": None, "rel_diff": None, "kind": "value"})


def summarize_differences(differences):
    abs_vals = [d["abs_diff"] for d in differences if isinstance(d.get("abs_diff"), (int, float))]
    rel_vals = [d["rel_diff"] for d in differences if isinstance(d.get("rel_diff"), (int, float))]
    return {
        "differing_fields": len(differences),
        "max_abs_diff": max(abs_vals) if abs_vals else None,
        "max_rel_diff": max(rel_vals) if rel_vals else None,
    }


def compare(left, right):
    differences = []
    compare_numbers(left, right, "", differences)
    return {"fields": differences, **summarize_differences(differences)}


def native_view(netcdf):
    result = copy.deepcopy(netcdf)
    history = result["attributes"].pop("history")
    text = bytes.fromhex(history["bytes"]).decode("ascii")
    if not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d [+-]\d{4}  created by .+ on .+", text):
        raise ValueError(f"unrecognized NetCDF history: {text}")
    return result, text


def run_receipt(project, selection, root, case, run_path, expected_kind, seed=None):
    evidence = run_path / "oracle" / case
    receipt = read(evidence / "run_manifest.json")
    require_run_reference(selection, receipt)
    provenance.verify_manifest_integrity(receipt)
    execution, = receipt["executions"]
    runtime = read(evidence / "runtime_profile.json")
    actual_runtime = validate_runtime_profile(selection.manifest_path, runtime["runtime_environment"])
    if runtime != actual_runtime or receipt["execution_receipt"]["runtime"] != runtime:
        raise ValueError("unqualified runtime profile")
    if (execution["oracle_kind"] != expected_kind or receipt["execution_receipt"]["exit_code"] != 0
            or receipt["execution_receipt"]["source_before"] != receipt["execution_receipt"]["source_after"]
            or not receipt["execution_receipt"]["source_before"]["pristine"]
            or receipt["execution_receipt"]["source_before"]["commit"] != selection.pinned_commit):
        raise ValueError("unqualified execution receipt")
    files = tree_hashes(evidence)
    manifest_sha = files.pop("run_manifest.json")
    if execution["outputs_sha256"] != {f"{case}/{name}": sha for name, sha in files.items()}:
        raise ValueError("execution output artifact hashes do not match")
    raw_hashes = tree_hashes(evidence / "raw")
    decoded = read(evidence / "oracle_summary.json")
    if decoded["raw_sha256"] != raw_hashes:
        raise ValueError("summary raw artifact inventory differs")
    log = (evidence / "fortran.log").read_text(encoding="utf-8")
    if "CONGRATULATIONS" not in log or selection.pinned_commit not in log:
        raise ValueError("original completion or revision marker missing")
    if expected_kind == seedable.KIND:
        applied = seedable.verify_applied(log, seed)
        strategy = read(evidence / "stochastic_identity.json")
        contract, patch = seedable.contract(project, selection)
        if (strategy != execution["oracle_strategy"] or strategy != receipt["oracle"]["strategy"]
                or strategy["id"] != contract["strategy"] or strategy["version"] != contract["version"]
                or strategy["patch_sha256"] != release.sha256(patch)
                or strategy["build_sha256"] != receipt["execution_receipt"]["instrument_build_sha256"]
                or strategy["applied_state"] != applied
                or strategy["requested_env_value"] != seed
                or strategy["contract_sha256"] != release.sha256(project / seedable.CONTRACT)):
            raise ValueError("seed identity/strategy receipt differs")
    elif execution["oracle_strategy"] is not None or seedable.INITIAL_STATE_MARKER in log:
        raise ValueError("pristine run has a seedable strategy")
    return {"path": run_path.relative_to(root).as_posix(), "case": case,
            "seed": seed, "manifest_sha256": manifest_sha, "receipt": receipt,
            "raw": raw_hashes, "summary_sha256": files["oracle_summary.json"], "decoded": decoded}


def run_from_log(log, root):
    line = re.findall(r"^.*Oracle execution evidence: (.+)$", log.read_text(), re.MULTILINE)
    if len(line) != 1:
        raise ValueError(f"missing unique execution path: {log}")
    path = Path(line[0].strip()).resolve()
    path.relative_to(root)
    return path


def native_files(project, root, runs, image):
    paths = [f"/runs/{run['path']}/oracle/{run['case']}/raw/{name}"
             for run in runs for name in run["raw"] if name.endswith(".nc")]
    command = release_container(image, [(project, "/repo", True), (root, "/runs", True)],
                                "/repo", ["python3", "/repo/scripts/corpus/inspect_oracle_netcdf.py",
                                          *paths])
    native = json.loads(subprocess.check_output(command))
    if set(paths) != set(native):
        raise ValueError("missing native NetCDF inspection")
    for run in runs:
        run["netcdf"] = {name: native[f"/runs/{run['path']}/oracle/{run['case']}/raw/{name}"]
                        for name in run["raw"] if name.endswith(".nc")}


def differences(baseline, run):
    raw_diff = sorted(name for name in set(baseline["raw"]) | set(run["raw"])
                      if baseline["raw"].get(name) != run["raw"].get(name))
    decoded = compare(baseline["decoded"], run["decoded"])
    numeric_view = compare({k: v for k, v in baseline["decoded"].items() if k != "raw_sha256"},
                           {k: v for k, v in run["decoded"].items() if k != "raw_sha256"})
    netcdf = {}
    if set(baseline["netcdf"]) != set(run["netcdf"]):
        raise ValueError("NetCDF artifact set changed")
    for name in baseline["netcdf"]:
        left, left_history = native_view(baseline["netcdf"][name])
        right, right_history = native_view(run["netcdf"][name])
        netcdf[name] = {"baseline_history": left_history, "current_history": right_history,
                        "logical_difference": compare(left, right)}
    logical_equal = (all(name in netcdf for name in raw_diff)
                     and not numeric_view["fields"]
                     and not any(item["logical_difference"]["fields"] for item in netcdf.values()))
    return {"raw_differing_files": raw_diff, "decoded": decoded, "decoded_without_raw_hashes": numeric_view,
            "netcdf": netcdf, "byte_identical": not raw_diff and not decoded["fields"],
            "logical_values_identical": logical_equal}


def physical_inputs(run):
    inputs = run["receipt"]["executions"][0]["inputs_sha256"]
    return {key: value for key, value in inputs.items()
            if "/options/" in key or "/meteo/" in key or key.endswith("/pathnames")
            or key.endswith("/build.json") and "/instrument/" not in key}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    selection = release_pin(root=project)
    data, _ = seedable.contract(project, selection)
    root = (release.shared_cache(project).parent / "corpus" / "oracle-releases").resolve()
    pristine = {}
    instrument = {}
    for case in data["pristine_repeatability"]["cases"]:
        pristine[case] = [run_receipt(project, selection, root, case,
                           run_from_log(args.logs / f"{case}-{rep}.log", root), "pristine-oracle")
                          for rep in range(1, 6)]
    case = "WIND-UNI-002"
    labels = ["default", *[f"{i}-1" for i in data["prescribed_identities"]],
              *[f"3-{rep}" for rep in range(2, 6)]]
    for label in labels:
        seed = None if label == "default" else label.split("-")[0]
        instrument[label] = run_receipt(project, selection, root, case,
                            run_from_log(args.logs / f"seed-{label}.log", root), seedable.KIND, seed)
    all_pristine = [run for runs in pristine.values() for run in runs]
    all_instrument = list(instrument.values())
    all_runs = all_pristine + all_instrument
    if len({run["path"] for run in all_runs}) != len(all_runs):
        raise ValueError("duplicate execution path")
    image, = {run["receipt"]["runtime"]["cpu_runtime"] for run in all_runs}
    pristine_exe, = {run["receipt"]["oracle"]["executable_sha256"] for run in all_pristine}
    instrument_exe, = {run["receipt"]["oracle"]["executable_sha256"] for run in all_instrument}
    if pristine_exe == instrument_exe:
        raise ValueError("instrument mislabeled as pristine")
    pristine_build_sha, = {run["receipt"]["execution_receipt"]["build_receipt_sha256"] for run in all_runs}
    instrument_build_sha, = {run["receipt"]["oracle"]["strategy"]["build_sha256"] for run in all_instrument}
    for owner in [*pristine.values(), all_instrument + pristine[case]]:
        if any(physical_inputs(run) != physical_inputs(owner[0]) for run in owner):
            raise ValueError("different consumed options, meteorology or parent build")
    build_status = read(root / all_pristine[0]["path"] / "build-status.json")
    pristine_path = Path(build_status["metadata"])
    pristine_build = read(pristine_path)
    if release.sha256(pristine_path) != pristine_build_sha or not release.valid_release(
            pristine_path.parent, pristine_build["identity"]):
        raise ValueError("pristine cache does not match experiment")
    candidates = [p for p in (release.shared_cache(project) / "flexpart-11.2-seedable").glob("*/build.json")
                  if release.sha256(p) == instrument_build_sha]
    instrument_path, = candidates
    instrument_record = read(instrument_path)
    expected = seedable.instrument_identity(project, selection, pristine_path, pristine_build)
    seedable.validate_instrument(instrument_path.parent, expected, pristine_build)
    if (instrument_record["oracle_executable_sha256"] != instrument_exe
            or pristine_build["oracle_executable_sha256"] != pristine_exe
            or instrument_record["identity"]["pristine_build_sha256"] != pristine_build_sha):
        raise ValueError("build receipt identity differs")
    native_files(project, root, all_runs, image)
    repeatability = {case: [differences(runs[0], run) for run in runs] for case, runs in pristine.items()}
    default = differences(pristine[case][0], instrument["default"])
    same = [differences(instrument["3-1"], instrument[f"3-{rep}"]) for rep in range(1, 6)]
    distinct = {str(i): differences(pristine[case][0], instrument[f"{i}-1"])
                for i in data["prescribed_identities"]}
    grids = [{name: sha for name, sha in run["raw"].items() if name.startswith("grid_conc_")}
             for run in [instrument["default"], *[instrument[f"{i}-1"] for i in data["prescribed_identities"]]]]
    if (not all(grids) or len({json.dumps(grid, sort_keys=True) for grid in grids}) != len(grids)
            or not all(item["logical_values_identical"] for group in repeatability.values() for item in group)
            or not default["logical_values_identical"]
            or not all(item["logical_values_identical"] for item in same)
            or not all(item["decoded_without_raw_hashes"]["fields"] for item in distinct.values())):
        raise ValueError("required repeatable or distinct original outputs not demonstrated")
    invalid = ["0", "81", "abc", "01", " 1", "1 ", "", "-1", "+1", "1000000001"]
    rejected = []
    for index, value in enumerate(invalid, 1):
        path = run_from_log(args.logs / f"reject-{index}.log", root)
        evidence = path / "oracle" / case
        record = read(evidence / "rejection.json")
        log = (evidence / "fortran.log").read_text()
        if (record["requested"] != value or not record["exit_code"]
                or record["build_sha256"] != instrument_build_sha
                or record["runtime"] != all_instrument[0]["receipt"]["execution_receipt"]["runtime"]
                or record["source_before"] != record["source_after"]
                or record["source_after"] != pristine_build["source_after"]
                or record["fortran_log_sha256"] != release.sha256(evidence / "fortran.log")
                or "ERROR STOP" not in log or "FLEXPART_VALIDATION_SEED" not in log
                or seedable.INITIAL_STATE_MARKER in log):
            raise ValueError("invalid identity rejection evidence differs")
        rejected.append({"path": path.relative_to(root).as_posix(), **record})
    report = {"schema": "flexpart-11.2-stochastic-qualification-v1", "issue": 323,
              "reference": selection.pinned_commit, "contract_sha256": release.sha256(project / seedable.CONTRACT),
              "audit_script_sha256": release.sha256(Path(__file__)),
              "netcdf_reader_sha256": release.sha256(project / "scripts/corpus/inspect_oracle_netcdf.py"),
              "pristine_rng_external_identity": "unavailable",
              "pristine_build": pristine_build, "instrument_build": instrument_record,
              "pristine_repeatability": repeatability, "default_equivalence": default,
              "same_seed_repeatability": same, "distinct_seed_differences": distinct,
              "distinct_initial_state_table_sha256": seedable.state_proof(),
              "invalid_identity_rejections": rejected, "runs": all_runs,
              "verdict": "STOCHASTIC_EXECUTION_IDENTITY_QUALIFIED",
              "scientific_verdict": "NO_STATISTICAL_INDEPENDENCE_OR_PARITY_VERDICT"}
    # Store per-run attribution, raw inventory and all comparison differences.
    # Native logical inspection is retained as a complete external audit artifact.
    native = {run["path"]: run.pop("netcdf") for run in all_runs}
    for run in all_runs:
        run.pop("decoded")
    native_file = args.output.with_name("native-netcdf.json")
    provenance.ensure_non_overwriting_write(native_file, (json.dumps(native, indent=2) + "\n").encode())
    report["netcdf_inspection_sha256"] = release.sha256(native_file)
    provenance.ensure_non_overwriting_write(args.output, (json.dumps(report, indent=2) + "\n").encode())
    print(report["verdict"], args.output)


if __name__ == "__main__":
    main()
