"""Run and audit only the #413 original-execution admission experiment."""
import argparse
import json
from pathlib import Path
import re
import subprocess

from check_environment_impact import ENVIRONMENT, STOCHASTIC_CASES, digest, native, require, set_digest
from oracle_ci_images import locked_image
from oracle_reference import resolve_reference, require_run_reference
from oracle_seedable_release import requested_state
from probe_environment_impact import data_root, write_json
from write_oracle_run_manifest import (ENVIRONMENT_ADMISSION, provenance, release_container,
                                       tree_hashes, validate_runtime_profile)

ROOT = Path(__file__).resolve().parents[1]
PROOFS = ROOT / "fixtures/corpus/proofs"
REPORT = PROOFS / "corpus-stochastic-11.2-v1/report.json"
OUTPUT = PROOFS / "corpus-environment-413-v1/report.json"
WIND = "WIND-UNI-002"
INVALID = ("", "0x1", "-1", "1.5", "81")


def jobs():
    yield WIND, "default", None, "default"
    for seed in range(1, 11):
        yield WIND, "identity", str(seed), str(seed)
    for repeat in range(2, 6):
        yield WIND, "identity", "3", f"3-rep{repeat}"
    for case in sorted(STOCHASTIC_CASES - {WIND}):
        yield case, "default", None, "default"
        yield case, "identity", "1", "1"
    yield "ADV-ANA-001", None, None, "pristine"
    for number, seed in enumerate(INVALID, 1):
        yield WIND, "reject", seed, f"reject-{number}"


def reference(case, mode, seed):
    if mode is None:
        raw = PROOFS / "corpus-11.2-v1/ADV-ANA-001-FP112/raw"
        return tree_hashes(raw), raw
    label = seed if mode == "identity" else "default"
    entry = json.loads(REPORT.read_bytes())["cases"][case]["runs"][label]
    return entry["raw_sha256"], next((data_root() / entry["shared_directory"]).glob("oracle/*/raw"))


def compare_netcdf(logs, label, retained, raw, expected, image):
    names = sorted(name for name in expected if name.endswith(".nc"))
    require(names and all(digest(retained / name) == expected[name] for name in names),
            "retained NetCDF differs from its reference receipt")
    pairs = [[f"/old/{name}", f"/new/{name}"] for name in names]
    write_json(logs / f"{label}.pairs.json", pairs)
    result_path = logs / f"{label}.netcdf.json"
    require(not result_path.exists(), f"refusing to overwrite {result_path}")
    command = release_container(image, [(ROOT, "/repo", True), (retained, "/old", True),
                                         (raw, "/new", True), (logs, "/logs", False)], "/tmp",
                                ["python3", "/repo/scripts/probe_environment_impact.py", "compare-netcdf",
                                 f"/logs/{label}.pairs.json", f"/logs/{result_path.name}"])
    subprocess.run(command, check=True)
    results = json.loads(result_path.read_bytes())
    require(len(results) == len(names), "incomplete NetCDF comparison")
    for name, result in zip(names, results):
        allowed = {"lat_av", "lon_av"} if name.startswith("partoutput_") else set()
        require(set(result["changed_values"]) <= allowed
                and all(v["max_float32_steps"] <= 1 for v in result["changed_values"].values())
                and set(result["changed_attributes"]) <= {"history"}, f"undecided NetCDF change: {name}")
    return dict(zip(names, results))


def audit_run(logs, case, mode, seed, label, evidence, selection, admission, image):
    successor = f"{case}-FP112"
    record = {"directory": evidence.parent.parent.relative_to(data_root()).as_posix(),
              "case": successor, "mode": mode, "seed": seed, "label": label}
    if mode == "reject":
        receipt = evidence / "rejection.json"
        rejection = json.loads(receipt.read_bytes())
        log = (evidence / "fortran.log").read_text(encoding="utf-8", errors="replace")
        require(rejection["requested"] == seed and rejection["exit_code"] == 1
                and rejection["runtime"] == validate_runtime_profile(selection.manifest_path,
                    json.loads(selection.manifest_path.read_bytes())["execution_profile"]["runtime_environment"])
                and rejection["inputs_sha256"][f"{successor}/instrument/environment_admission.json"] == digest(ROOT / ENVIRONMENT_ADMISSION)
                and rejection["inputs_sha256"][f"{successor}/build.json"] == admission["pristine_build_sha256"]
                and rejection["fortran_log_sha256"] == digest(evidence / "fortran.log")
                and "ERROR STOP" in log and "FLEXPART_VALIDATION_SEED" in log
                and "VALIDATION_RNG_INITIAL_STATE" not in log and not (evidence / "run_manifest.json").exists(),
                "invalid rejection receipt")
        return dict(record, receipt_sha256=digest(receipt), exit_code=rejection["exit_code"],
                    instrument_build_sha256=rejection["build_sha256"], log_sha256=rejection["fortran_log_sha256"])
    receipt = evidence / "run_manifest.json"
    manifest = json.loads(receipt.read_bytes())
    provenance.verify_manifest_integrity(manifest)
    require_run_reference(selection, manifest)
    execution, = manifest["executions"]
    proof = manifest["execution_receipt"]
    require(execution["role"] == "oracle" and proof["exit_code"] == 0
            and proof["build_receipt_sha256"] == admission["pristine_build_sha256"]
            and proof["source_before"] == proof["source_after"]
            and execution["oracle_executable_sha256"] == admission[
                "instrument_executable_sha256" if mode else "pristine_executable_sha256"], "wrong original identity")
    if mode:
        require(execution["oracle_strategy"]["applied_state"] == requested_state(seed)
                and execution["realization"]["mode"] == mode
                and execution["inputs_sha256"][f"{successor}/instrument/environment_admission.json"] == digest(ROOT / ENVIRONMENT_ADMISSION),
                "wrong instrument admission or applied identity")
    else:
        require(execution["oracle_strategy"] is None, "pristine run used an instrument")
    outputs = tree_hashes(evidence)
    outputs.pop("run_manifest.json")
    require(execution["outputs_sha256"] == {f"{successor}/{name}": sha for name, sha in outputs.items()}, "unbound run outputs")
    expected, retained = reference(case, mode, seed)
    raw = tree_hashes(evidence / "raw")
    require(set(raw) == set(expected) and native(raw) == native(expected), f"native bytes differ: {successor}/{label}")
    netcdf = compare_netcdf(logs, f"{case}-{label}", retained, evidence / "raw", expected, image)
    return dict(record, receipt_sha256=digest(receipt), run_id=manifest["run_id"],
                instrument_build_sha256=proof["instrument_build_sha256"], native_set_sha256=set_digest(native(raw)),
                netcdf=netcdf, netcdf_sha256={name: raw[name] for name in netcdf})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", type=Path, required=True)
    parser.add_argument("--bash", default="bash")
    args = parser.parse_args()
    logs = args.logs.resolve()
    logs.mkdir(parents=True, exist_ok=True)
    selection = resolve_reference("target", environment=ENVIRONMENT, root=ROOT)
    admission = json.loads((ROOT / ENVIRONMENT_ADMISSION).read_bytes())
    image = locked_image(ROOT, "fortran", pull=False, environment=ENVIRONMENT)["image_id"]
    runs, rejections = [], []
    for case, mode, seed, label in jobs():
        log = logs / f"{case}-{label}.log"
        if not log.exists():
            command = [args.bash, "scripts/run-corpus.sh", "oracle", f"{case}-FP112", "--reference", "target", "--environment", ENVIRONMENT]
            if mode:
                command += ["--seedable-mode", mode]
            if seed is not None:
                command += [seed]
            with log.open("xb") as stream:
                subprocess.run(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT, check=True)
        transcript = log.read_text(encoding="utf-8", errors="replace")
        matches = re.findall(r"Oracle execution evidence: (.+)", transcript)
        require(len(matches) == 1, f"missing or ambiguous execution path: {log}")
        evidence = Path(matches[0].strip()) / "oracle" / f"{case}-FP112"
        record = audit_run(logs, case, mode, seed, label, evidence, selection, admission, image)
        (rejections if mode == "reject" else runs).append(record)
        print(f"Verified {case}/{label}", flush=True)
    require(len({r["directory"] for r in runs + rejections}) == 33, "duplicate original run")
    require(len(runs) == 28 and len(rejections) == 5, "incomplete experiment")
    require(len({r["instrument_build_sha256"] for r in runs + rejections if r["mode"]}) == 1,
            "instrument build changed across runs")
    write_json(OUTPUT, {"schema": "flexpart-gpu.corpus-environment-413.v1", "environment": ENVIRONMENT,
                        "admission_sha256": digest(ROOT / ENVIRONMENT_ADMISSION), "reference_report_sha256": digest(REPORT),
                        "runs": runs, "rejections": rejections})


if __name__ == "__main__":
    main()
