#!/usr/bin/env python3
"""Accept the native particle masses of the deposition-free originals (#564).

    python scripts/corpus/native_mass_closure.py record --on RUN... --off RUN... --output NEW_DIRECTORY
    python scripts/corpus/native_mass_closure.py verify

``record`` needs Docker. It takes one evidence directory of ``run-corpus.sh oracle`` per case with
``MASS`` on, and one with ``MASS`` off (made by a runner from before #564). It verifies the
receipts, evaluates each original with the #54 gate and compares both native outputs.
``verify`` derives every result again from the committed transcripts and run manifests.

This is evidence about the original only. It makes no statement about the candidate or parity.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT / "scripts", ROOT / "scripts/evaluate"):
    sys.path.insert(0, str(folder))

import audit_oracle_stochastic_11_2 as qualification  # noqa: E402
from corpus import oracle_ensemble as ensemble, pbl_history  # noqa: E402
import invariants  # noqa: E402
import io_fortran  # noqa: E402
from write_oracle_run_manifest import decode_particle_mass, digest, provenance  # noqa: E402

SCHEMA = "flexpart-gpu.native-mass-closure-proof.v1"
PROOF = ROOT / "fixtures/corpus/proofs/native-mass-closure-564-v1"
RETAINED = ROOT / "fixtures/corpus/proofs/forward-mass-v2/corrected"
CASES = tuple(f"{name}-FP112" for name in (
    "ADV-ANA-001", "WIND-UNI-002", "WIND-SHEAR-003", "PBL-STABLE-004", "PBL-NEUTRAL-005", "PBL-UNSTABLE-006"))
IDENTITY = 1
TRANSCRIPT, ON, OFF = io_fortran.NATIVE_MASS_FILE, "run_manifest.json", "run_manifest.mass-off.json"
# Files that may differ when only MASS is switched on. The NetCDF values are compared separately.
OUTPUT_ONLY = {"PARTOPTIONS.namelist", "totals.nc"}
MASS_VARIABLE = "m001"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_bytes())


def execution(manifest):
    provenance.verify_manifest_integrity(manifest)
    single, = manifest["executions"]
    return single


def native_outputs(manifest, case):
    prefix = f"{case}/raw/"
    return {name.removeprefix(prefix): sha for name, sha in execution(manifest)["outputs_sha256"].items()
            if name.startswith(prefix)}


def compare_receipts(case, on, off):
    """Prove from both run manifests that only MASS changed and every grid kept its bytes."""
    left, right = execution(on), execution(off)
    for key in ("case_id", "case_manifest_sha256", "oracle_kind", "oracle_revision", "oracle_executable_sha256",
                "cpu_runtime", "realization"):
        require(left[key] == right[key], f"{case}: the control run has another {key}")
    require(left["execution_id"] != right["execution_id"], f"{case}: one execution cannot be its own control")
    consumed = [{name: sha for name, sha in run["inputs_sha256"].items() if "/repository/" not in name}
                for run in (left, right)]
    changed = sorted(name for name in consumed[0].keys() | consumed[1].keys()
                     if consumed[0].get(name) != consumed[1].get(name))
    require(changed == [f"{case}/options/PARTOPTIONS"], f"{case}: other inputs changed: {changed}")
    outputs = native_outputs(on, case), native_outputs(off, case)
    require(outputs[0].keys() == outputs[1].keys(), f"{case}: another set of native files")
    differing = {name for name in outputs[0] if outputs[0][name] != outputs[1][name]}
    require(all(name in OUTPUT_ONLY or name.startswith("partoutput_") for name in differing),
            f"{case}: native output changed: {sorted(differing)}")
    grids = sorted(name for name in outputs[0] if name.startswith("grid_conc_"))
    require(len(grids) == 2, f"{case}: unexpected concentration output")
    return {"changed_inputs": changed, "identical_grid_conc": grids, "differing_native_files": sorted(differing)}


def compare_netcdf(case, on, off):
    """Prove that every native NetCDF value of the control is unchanged, trajectories included."""
    values = {}
    for name in off:
        left, right = on[name]["variables"], off[name]["variables"]
        added = sorted(left.keys() - right.keys())
        require(added == ([MASS_VARIABLE] if name.startswith("partoutput_") else [])
                and not right.keys() - left.keys(), f"{case}: unexpected variables in {name}")
        require(on[name]["dimensions"] == off[name]["dimensions"]
                and all(left[variable] == right[variable] for variable in right), f"{case}: {name} changed")
        if name.startswith("partoutput_"):
            require({"particle", "time", "lon", "lat", "z"} <= right.keys(), f"{case}: no trajectories")
            values = {variable: right[variable]["values_sha256"] for variable in sorted(right)}
    return values


def closure(case_def, transcript, case):
    """Judge one transcript with the unchanged #54 rule."""
    context = invariants._Context(invariants.load_contract(), case_def, None)
    evidence = invariants.gridded_evidence("oracle", case, case_id=case, fields=[], grid=None,
                                           chronology=None, native_mass=transcript)
    for check in (invariants.check_field_finite, invariants.check_field_nonnegative):
        require(check(context, evidence)["verdict"] == invariants.PASS, f"{case}: unusable mass values")
    result = invariants.check_mass_closure(context, evidence)
    return {key: result.get(key) for key in ("verdict", "error_id", "detail", "identity", "residual_relative",
                                             "worst_time_s", "output_times")}


def case_bytes(case):
    path = f"fixtures/corpus/cases/{case}.json"
    if case.startswith("PBL-") and case in CASES:
        return pbl_history.retired_input(ROOT, path)
    return (ROOT / path).read_bytes()


def case_definition(case):
    return json.loads(case_bytes(case))


def retained_masses(transcript):
    """The 1024 kg proof of #392 in the reader of the evaluator."""
    species, = transcript["species"]
    require(species["unit"] == "kg" and transcript["times_s"] == [1800, 3600]
            and all(len(values) == 1024 and sum(values) == 1024 for values in species["values"]),
            "the retained 1024 kg output is not read correctly")
    return closure(case_definition(CASES[0]), transcript, CASES[0])


def load_runs(paths):
    """Verify the receipts of one evidence directory per case."""
    selection, runs = ensemble.resolve_reference(root=ROOT), {}
    root = ensemble.corpus_root(ROOT) / "oracle-releases"
    for path in paths:
        directory = path.resolve()
        case, = (entry.name for entry in (directory / "oracle").iterdir())
        kind, seed = (ensemble.PRISTINE, None) if case == CASES[0] else (ensemble.SEEDABLE, str(IDENTITY))
        run = qualification.run_receipt(ROOT, selection, root.resolve(), case, directory, kind, seed)
        require(case not in runs, f"{case}: more than one run")
        runs[case] = {**run, "evidence": directory / "oracle" / case}
    require(tuple(sorted(runs)) == tuple(sorted(CASES)), f"expected one run of each case, found {sorted(runs)}")
    return runs


def gate(run):
    """The complete #54 gate of one original with its #53 binding, as #57 evaluates a member."""
    receipt = run["receipt"]
    member = {"member_id": "mass-on", "raw": run["evidence"] / "raw", "search_root": run["evidence"].parent,
              "run_manifest": run["evidence"] / "run_manifest.json", "run": run}
    report = ensemble.member_report(ROOT, {"case": receipt["cases"][0]}, member)["deterministic_invariants"]
    realization, = report["realizations"]
    return {"verdict": report["verdict"], "invariants": {
        record["invariant_id"]: record["verdict"] if record["error_id"] is None
        else f"{record['verdict']} {record['error_id']}" for record in realization["invariants"]}}


def record(on_paths, off_paths, output):
    require(not output.exists(), "refusing to overwrite existing evidence")
    on, off = load_runs(on_paths), load_runs(off_paths)
    image = execution(on[CASES[0]]["receipt"])["cpu_runtime"]
    qualification.native_files(ROOT, (ensemble.corpus_root(ROOT) / "oracle-releases").resolve(),
                               [*on.values(), *off.values()], image)
    retained = decode_particle_mass(ROOT, image, RETAINED, "output")
    report = {"schema": SCHEMA, "scope": "Mass closure of six FLEXPART 11.2 originals; no candidate, no parity.",
              "retained_1024_kg": retained_masses(json.loads(retained)), "cases": {}}
    output.mkdir(parents=True)
    (output / "forward-mass-v2-corrected.json").write_bytes(retained)
    for case in CASES:
        evidence, folder = on[case]["evidence"], output / case
        folder.mkdir()
        transcript = (evidence / TRANSCRIPT).read_bytes()
        (folder / TRANSCRIPT).write_bytes(transcript)
        (folder / ON).write_bytes((evidence / "run_manifest.json").read_bytes())
        (folder / OFF).write_bytes((off[case]["evidence"] / "run_manifest.json").read_bytes())
        report["cases"][case] = {
            "execution_id": execution(on[case]["receipt"])["execution_id"],
            "closure": closure(case_definition(case), json.loads(transcript), case), "gate": gate(on[case]),
            "mass_switch": compare_receipts(case, on[case]["receipt"], off[case]["receipt"]),
            "unchanged_particle_values_sha256": compare_netcdf(case, on[case]["netcdf"], off[case]["netcdf"])}
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    return verify(output)


def verify(directory=PROOF):
    """Derive the retained results again without Docker."""
    report = read(directory / "report.json")
    require(report["schema"] == SCHEMA and tuple(report["cases"]) == CASES, "unknown or incomplete proof")
    transcript = read(directory / "forward-mass-v2-corrected.json")
    native = RETAINED / "output" / transcript["native_file"]
    require(transcript["native_sha256"] == digest(native)
            and transcript["log_sha256"] == digest(RETAINED / "fortran.log"), "another retained 1024 kg output")
    require(retained_masses(transcript) == report["retained_1024_kg"], "the retained result changed")
    for case, result in report["cases"].items():
        folder, definition = directory / case, case_definition(case)
        on, off = read(folder / ON), read(folder / OFF)
        run, content = execution(on), (folder / TRANSCRIPT).read_bytes()
        if case.startswith("PBL-"):
            pbl_history.verify_receipt_inputs(ROOT, [run, execution(off)])
        outputs = run["outputs_sha256"]
        transcript = json.loads(content)
        require(run["execution_id"] == result["execution_id"]
                and run["case_manifest_sha256"] == hashlib.sha256(case_bytes(case)).hexdigest(),
                f"{case}: another execution or case")
        require(outputs[f"{case}/{TRANSCRIPT}"] == hashlib.sha256(content).hexdigest()
                and outputs[f"{case}/raw/{transcript['native_file']}"] == transcript["native_sha256"]
                and outputs[f"{case}/fortran.log"] == transcript["log_sha256"], f"{case}: unbound transcript")
        require(closure(definition, transcript, case) == result["closure"], f"{case}: closure changed")
        require(result["gate"]["invariants"]["INV-MASS-CLOSURE"].split()[0] == result["closure"]["verdict"],
                f"{case}: the gate and the closure disagree")
        require(compare_receipts(case, on, off) == result["mass_switch"], f"{case}: comparison changed")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("record")
    new.add_argument("--on", type=Path, nargs="+", required=True)
    new.add_argument("--off", type=Path, nargs="+", required=True)
    new.add_argument("--output", type=Path, required=True)
    commands.add_parser("verify")
    arguments = parser.parse_args()
    report = record(arguments.on, arguments.off, arguments.output) if arguments.command == "record" else verify()
    for case, result in report["cases"].items():
        open_items = [f"{name}: {verdict}" for name, verdict in result["gate"]["invariants"].items()
                      if verdict not in (invariants.PASS, invariants.NOT_APPLICABLE)]
        print(f"{case}: closure {result['closure']['verdict']} {result['closure']['residual_relative']:+.3e}; "
              f"gate {result['gate']['verdict']} {open_items}")


if __name__ == "__main__":
    main()
