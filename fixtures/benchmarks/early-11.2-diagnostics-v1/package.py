"""Verify the diagnostic execution artifacts and write compact benchmark evidence."""
import argparse
import csv
import json
from pathlib import Path
import shutil
import statistics
import subprocess

from replay import (
    ARCHIVE, GPU_MANIFEST, ORIGINAL_MANIFEST, ROOT, digest, load, provenance, save,
    tree_hashes,
)
from write_oracle_run_manifest import synthetic_case_binding


def scope(case, files):
    return {f"{case['case_id']}/{name}": digest(path) for name, path in files.items()}


def execution(directory, identity, roles):
    row = load(directory / "receipt.json")
    if row["status"] != "completed":
        return row, None, None, []
    role = roles[row["arm"]]
    artifact_dir = directory.name
    outputs = {}
    if role == "candidate":
        source = ROOT / load(GPU_MANIFEST)["candidate"]["source_snapshot"]
        inputs = {"workload.json": GPU_MANIFEST, "source-column.json": source}
        case = synthetic_case_binding(f"EARLY-V2-GPU-{row['particles']}", {
            name: digest(path) for name, path in inputs.items()
        })
        outputs = {f"{artifact_dir}/{name}": directory / name for name in (
            "candidate.json", "candidate.particles.bin", "process-timing.json",
            "execution.log", "nvidia-smi.csv", "receipt.json"
        )}
        if (row["input_hashes"]["source_column_sha256"] != digest(source)
                or row["report_sha256"] != digest(outputs[f"{artifact_dir}/candidate.json"])
                or row["particle_output_sha256"] != digest(outputs[f"{artifact_dir}/candidate.particles.bin"])):
            raise ValueError(f"{directory.name}: GPU report or output changed")
        binding = {
            "candidate_revision": identity["candidate_revision"],
            "candidate_executable_sha256": identity["candidate_executable_sha256"],
            "candidate_build": provenance.candidate_build_identity(
                identity["candidate_revision"], identity["candidate_executable_sha256"]),
            "runtime_adapter": f"{row['adapter']['name']} / {row['adapter']['backend']} / {row['adapter']['driver_info']}",
        }
    else:
        case_path = ARCHIVE / f"case-{row['particles']}.json"
        case = provenance.case_manifest_identity(case_path)
        case["manifest_path"] = case_path.relative_to(ROOT).as_posix()
        reference = ROOT / "reference/environments" / (identity["original_environment"] + ".json")
        inputs = {"case.json": case_path, "workload.json": ORIGINAL_MANIFEST, "reference.json": reference}
        inputs.update({f"{artifact_dir}/options/{name}": directory / "options" / name
                       for name in row["options"]})
        inputs[f"{artifact_dir}/pathnames"] = directory / "pathnames"
        outputs = {f"{artifact_dir}/output/{name}": directory / "output" / name for name in row["outputs"]}
        outputs.update({f"{artifact_dir}/{name}": directory / name for name in (
            "oracle-summary.json", "process-timing.json", "model-timing.json",
            "execution.log", "decode.log", "runtime-profile.json", "receipt.json",
        )})
        if (tree_hashes(directory / "options") != row["options"]
                or digest(directory / "pathnames") != row["pathnames_sha256"]
                or tree_hashes(directory / "output") != row["outputs"]
                or digest(directory / "oracle-summary.json") != row["decoded_output_sha256"]
                or digest(directory / "execution.log") != row["execution_log_sha256"]):
            raise ValueError(f"{directory.name}: original inputs or outputs changed")
        binding = {
            "oracle_kind": provenance.ORACLE_PRISTINE,
            "oracle_revision": identity["original_revision"],
            "oracle_executable_sha256": identity["original_build"]["oracle_executable_sha256"],
            "oracle_profile": row["runtime_profile"]["execution_profile"],
            "cpu_runtime": identity["original_image"]["image_id"],
        }
    input_hashes = scope(case, inputs)
    if role == "oracle":
        input_hashes.update({f"{case['case_id']}/meteo/{name}": sha
                             for name, sha in identity["original_weather"].items()})
        input_hashes[f"{case['case_id']}/build.json"] = identity["original_build_sha256"]
    record = provenance.build_execution_record(
        role=role, case=case, realization={"repetition": row["repetition"], "warmup": row["warmup"]},
        inputs_sha256=input_hashes, outputs_sha256={name: digest(path) for name, path in outputs.items()}, **binding)
    labeled = [(name, path, role) for name, path in outputs.items()]
    return row, case, record, labeled


def telemetry_stats(table):
    def parsed(row, index):
        try:
            return float(row[index].strip().split()[0])
        except (ValueError, IndexError):
            return None

    with table.open() as stream:
        samples = list(csv.reader(stream))[1:]
    result = {"sample_count": len(samples)}
    for index, field in enumerate(("gpu_utilization_pct", "adapter_memory_used_mib",
                                   "graphics_clock_mhz", "memory_clock_mhz", "temperature_c"), 2):
        values = [value for row in samples if (value := parsed(row, index)) is not None]
        result[field] = {"min": min(values), "max": max(values), "median": statistics.median(values)} if values else None
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    args.raw = args.raw.resolve()
    args.destination.mkdir(parents=True)
    identity = load(args.raw / "identity.json")
    roles = {"gpu": "candidate", "original": "oracle"}
    aggregate = load(args.raw / "aggregate.json")
    cases, records, artifacts, rows = {}, [], [], []
    for receipt in sorted(args.raw.glob("*/receipt.json")):
        row, case, record, labeled = execution(receipt.parent, identity, roles)
        rows.append(row)
        if record:
            cases[case["case_id"]] = case
            records.append(record)
            artifacts.extend(labeled)
        if row["arm"] == "gpu" and (receipt.parent / "nvidia-smi.csv").exists():
            telemetry_name = receipt.parent.name + "-nvidia-smi.csv"
            shutil.copyfile(receipt.parent / "nvidia-smi.csv", args.destination / telemetry_name)
            row["telemetry"] = telemetry_stats(args.destination / telemetry_name)
        for large in ("canonical_identity", "shared_height"):
            if large in row:
                source = row[large]
                row[large] = ({key: source[key] for key in ("source_snapshot_sha256", "geometry_identity", "source_times")}
                              if large == "canonical_identity" else
                              {key: source[key] for key in ("device_heights_m_agl", "status_readback_seconds", "target_identity_sha256",
                                                            "target_status", "selected_column", "transport_top_m_agl")})
    history = load(ORIGINAL_MANIFEST)
    expected = {(arm, count, index) for arm in roles for count in history["particle_counts"]
                for index in range(identity["sample_count"] + 1)}
    actual = {(row["arm"], row["particles"], row["repetition"]) for row in rows}
    if expected != actual or len(rows) != len(expected):
        raise ValueError("incomplete or duplicate attempt receipts")
    oracle_build = identity["original_build"]
    candidate_build = provenance.candidate_build_identity(
        identity["candidate_revision"], identity["candidate_executable_sha256"])
    runtime_adapter = next((record["runtime_adapter"] for record in records if record["role"] == "candidate"), None)
    if any(record["role"] == "candidate" and record["runtime_adapter"] != runtime_adapter for record in records):
        raise ValueError("mixed GPU adapters")
    runtime_image = identity["original_image"]["image_id"]
    manifest = provenance.create_run_manifest(
        cases=list(cases.values()),
        candidate={"revision": identity["candidate_revision"], "build": candidate_build,
                   "executable_sha256": identity["candidate_executable_sha256"], "worktree_dirty": False},
        oracle={"kind": provenance.ORACLE_PRISTINE, "pinned_commit": identity["original_revision"],
                "executable_sha256": oracle_build["oracle_executable_sha256"], "worktree_dirty": False,
                "execution_profile": next((record["oracle_profile"] for record in records
                                           if record["role"] == "oracle"), None)},
        runtime={"adapter": runtime_adapter, "cpu_runtime": runtime_image}, executions=records,
        base="target/issue-199/diagnostics-v1",
        notes=["Separate workload identities. Artifact attribution does not authorize an input-equivalence verdict."])
    path = args.destination / "run-manifest.json"
    provenance.write_run_manifest(manifest, path)
    verification = provenance.verify_artifact_set(path, artifacts, search_roots=[args.raw],
                                                 expected_document=manifest)
    if verification["state"] != provenance.ATTRIBUTION_VERIFIED:
        raise ValueError(f"unverified execution artifacts: {verification['missing']}")
    identity["candidate_compiler"] = subprocess.check_output(["rustc", "-vV"], text=True).splitlines()
    identity["candidate_build_recipe"] = "cargo build --release --locked --offline --bin bench-canonical"
    identity["candidate_release_profile"] = {"opt-level": 3, "lto": "thin", "target": "x86_64-pc-windows-msvc"}
    identity["raw_artifact_set_verification"] = {"state": verification["state"], "count": len(verification["verified"])}
    save(args.destination / "identity.json", identity)
    save(args.destination / "runs.json", {"schema": identity["schema"], "records": rows})
    save(args.destination / "aggregate.json", {"schema": identity["schema"], **aggregate})


if __name__ == "__main__":
    main()
