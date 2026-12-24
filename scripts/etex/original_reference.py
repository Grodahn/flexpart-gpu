#!/usr/bin/env python3
"""Generate and verify the original-only FLEXPART 11.2 reference ETEX-MINI-013-FP112 (#363).

``run`` executes the qualified original and the admitted seed instrument 2 with the corrected
ETEX mini options (340 kg) and the checked-in native ERA5 weather. The runs are one pristine
control, the instrument default, and the identities and repetitions of the seed contract. Each
instrumented run first passes ``seed_qualification.py require-admitted``. No candidate runs.

``verify`` derives every result again from the committed native output. With ``--shared-root`` it
also checks the complete native output, including the particle files that are bound by hash only.

The reference has no paired verdict, no observation metric and no claim of statistical
independence between the identities.
"""

import argparse
from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
for folder in (ROOT / "scripts", ROOT / "scripts/etex"):
    sys.path.insert(0, str(folder))

import release_mass_proof as mass  # noqa: E402
import seed_qualification as seeds  # noqa: E402
from release_mass_proof import digest, require  # noqa: E402

CASE = "ETEX-MINI-013-FP112"
PREDECESSOR = seeds.CASE
SCHEMA = "flexpart-gpu.etex-original-reference.v1"
STATUS = "ETEX_ORIGINAL_REFERENCE_RUN"
INSTRUMENT = 2
ISSUE = 363
PROOF = ROOT / "fixtures/corpus/proofs/etex-original-11.2-v1"
RUNS = "etex/original-reference"
SCOPE = "Original-only ETEX reference. No paired verdict, observation metric or statistical independence."
WINDOW_ENDS = ["19941023190000", "19941023220000", "19941024010000", "19941024040000"]
UNITS = {"release_mass": "kg", "grid_conc": "ng/m3", "grid_conc_per_kg": 1e12}
# The unit closure of the release-mass proof (#392).
MASS_CLOSURE = 1e-3


def planned_runs(contract):
    """One pristine control, the default, and the identities and repetitions of the contract."""
    first = str(contract["repeatability_identity"])
    runs = {"pristine": ("pristine", None), "default": ("default", None)}
    runs.update({str(value): ("identity", str(value)) for value in contract["prescribed_identities"]})
    runs.update({f"{first}-{index}": ("identity", first)
                 for index in range(2, contract["repeatability_repetitions"] + 1)})
    return runs


def admission_receipt(seed):
    """What the receipt of an instrumented run states about its admission."""
    record = seeds.CAMPAIGNS[INSTRUMENT][1]
    return {"command": ["scripts/etex/seed_qualification.py", "require-admitted",
                        "--instrument-version", str(INSTRUMENT), *(["--identity", seed] if seed else [])],
            "decision": "ADMITTED", "record": record.relative_to(ROOT).as_posix(), "record_sha256": digest(record)}


def require_admission(seed):
    """Run the #444 gate as its own process directly before an instrumented original."""
    receipt = admission_receipt(seed)
    gate = subprocess.run([sys.executable, *receipt["command"]], cwd=ROOT, capture_output=True, text=True)
    require(gate.returncode == 0, f"identity {seed or 'default'} is not admitted: {gate.stderr.strip()}")
    require(json.loads(gate.stdout)["decision"] == receipt["decision"], "the admission gate gave no decision")
    return receipt


def require_reference_case():
    """The successor must state the predecessor's physical case with the admitted seed strategy."""
    from oracle_reference import resolve_reference
    from write_oracle_run_manifest import require_successor_case

    require_successor_case(ROOT, CASE, PREDECESSOR, resolve_reference(root=ROOT))


def successor_bindings(report):
    """Bind the evidence to the active reference, instrument 2 and the successor case."""
    from write_oracle_run_manifest import provenance

    require(report["schema"] == SCHEMA and report["case"] == CASE and report["issue"] == ISSUE
            and report["instrument_version"] == INSTRUMENT, "evidence of another case or instrument version")
    require(report["repository"]["worktree_dirty"] is False, "the runs name no clean repository revision")
    bindings = seeds.expected_bindings(report, previous=False)
    identity = provenance.case_manifest_identity(str(seeds.case_manifest(CASE)))
    bindings["etex_case"] = CASE
    bindings["case_sha256"] = {CASE: identity["case_manifest_sha256"]}
    return bindings


def observe_windows(run):
    """Prove that the native values are ng/m3 of a 340 kg release in the declared windows."""
    windows = mass.observe(run["folder"], "raw")["windows"]
    require([window["end"] for window in windows] == WINDOW_ENDS, "unexpected output windows")
    require(all(math.isclose(window["grid_mass_over_1e12"], window["released_mean_mass"], rel_tol=MASS_CLOSURE)
                for window in windows), "grid_conc is not 1e12 times the released mass per cubic metre")
    return windows


def applied_release_seed(run, seed):
    """The release generator must have started at -(7 + N); the default keeps -7."""
    strategy = json.loads((run["folder"] / "stochastic_identity.json").read_bytes())
    applied = strategy["applied_state"]["release_idummy"]
    require(applied == seeds.RELEASE_SEED - int(seed or 0), "the applied release seed differs from the identity")
    return applied


def load_reference_run(evidence, label, record, bindings, contract, weather):
    """Load one run and check its receipt, admission and inputs."""
    mode, seed = planned_runs(contract)[label]
    run = seeds.load_run(evidence / label, label, mode, seed, bindings)
    receipt = run["receipt"]["execution_receipt"]
    require(receipt["status"] == STATUS
            and receipt.get("seed_admission") == (None if mode == "pristine" else admission_receipt(seed)),
            f"{label}: the receipt lacks its admission")
    seeds.audit_inputs(label, run, record)
    prepared = {name.removeprefix("meteo/"): sha for name, sha in run["inputs"].items() if name.startswith("meteo/")}
    require(prepared == weather, f"{label}: the prepared weather differs from the admission campaign")
    return run


def load_runs(evidence, record, bindings, contract, weather):
    """Load the exact run set of the contract."""
    planned = planned_runs(contract)
    require({path.name for path in evidence.iterdir()} == {*planned, *(f"{name}.netcdf.json" for name in planned)},
            "missing or unregistered run")
    return {label: load_reference_run(evidence, label, record, bindings, contract, weather) for label in planned}


def require_reproduced(runs, contract, admitted):
    """Every run must repeat the native values of the same run in the #444 campaign."""
    bindings = seeds.expected_bindings(admitted)
    with tempfile.TemporaryDirectory() as folder:
        with zipfile.ZipFile(seeds.CAMPAIGNS[INSTRUMENT][2] / "evidence.zip") as source:
            source.extractall(folder)
        for label, (mode, seed) in planned_runs(contract).items():
            earlier = seeds.load_run(Path(folder) / label, label, mode, seed, bindings)
            require(seeds.logically_equal(runs[label], earlier), f"{label}: differs from the admission campaign")
    return sorted(runs)


def derive(evidence, bindings, admitted):
    """Derive every reported fact from the native output."""
    import oracle_seedable_release as seedable

    contract, _ = seedable.contract(ROOT, bindings["selection"], INSTRUMENT)
    record = json.loads(seeds.CAMPAIGNS[INSTRUMENT][1].read_bytes())
    runs = load_runs(evidence, record, bindings, contract, admitted["weather_sha256"][PREDECESSOR])
    releases = [seeds.observe_release(run, True) for run in runs.values()]
    require(all(release == releases[0] for release in releases), "the resolved release differs between the runs")
    comparison = seeds.compare_series(runs, contract)
    # One pristine control has no repetition; #444 repeats it.
    del comparison["pristine_repeats"]
    require(comparison["default_equals_pristine"] and comparison["same_identity_repeats"]
            and comparison["realizations_distinct"], "the realizations contradict the admission")
    header = releases[0]["native_header"]
    start = datetime.strptime(json.loads(seeds.case_manifest(CASE).read_bytes())["release"]["timing"]["start"],
                              "%Y%m%d%H%M%S")
    planned = planned_runs(contract)
    return {
        "release": {**releases[0], "resolved_start": start.strftime("%Y%m%d%H%M%S"),
                    "resolved_end": (start + timedelta(seconds=header["end_s"])).strftime("%Y%m%d%H%M%S")},
        "native_units": UNITS, "comparison": comparison,
        "reproduces_admission_campaign": require_reproduced(runs, contract, admitted),
        "runs": {label: {
            "requested_identity": seed, "run_manifest_sha256": digest(run["folder"] / "run_manifest.json"),
            "applied_release_seed": None if mode == "pristine" else applied_release_seed(run, seed),
            "windows": observe_windows(run)}
            for (label, run), (mode, seed) in zip(runs.items(), planned.values())},
    }


def verify_shared(shared_root, report, evidence):
    """The retained output must be complete: all native files, options and prepared weather."""
    from write_oracle_run_manifest import tree_hashes

    campaign = Path(shared_root) / report["shared_directory"]
    require(tree_hashes(campaign / "meteo") == report["weather_sha256"][PREDECESSOR],
            "the retained prepared weather is missing or changed")
    for label in report["observed"]["runs"]:
        retained = tree_hashes(campaign / "evidence" / label)
        require(retained.pop("run_manifest.json", None) == digest(evidence / label / "run_manifest.json"),
                f"{label}: the retained receipt differs from the committed one")
        execution, = json.loads((evidence / label / "run_manifest.json").read_bytes())["executions"]
        require({f"{CASE}/{name}": sha for name, sha in retained.items()} == execution["outputs_sha256"],
                f"{label}: retained native output is missing or changed")
        options = {f"{CASE}/options/{name}": sha
                   for name, sha in tree_hashes(campaign / "runs" / label / "options").items()}
        require(options == {name: sha for name, sha in execution["inputs_sha256"].items()
                            if name.startswith(f"{CASE}/options/")}, f"{label}: retained options changed")


def verify(proof=PROOF, shared_root=None):
    """Check the committed reference; every failure is an error."""
    admitted = seeds.require_admitted(version=INSTRUMENT)
    require_reference_case()
    report = json.loads((proof / "report.json").read_bytes())
    bindings = successor_bindings(report)
    require(report["admission"] == admission_receipt(None)["record_sha256"], "another admission record")
    require(report["weather_sha256"] == {PREDECESSOR: admitted["weather_sha256"][PREDECESSOR]},
            "the prepared weather differs from the admission campaign")
    require(report["evidence_sha256"] == digest(proof / "evidence.zip"), "evidence archive changed")
    with tempfile.TemporaryDirectory() as folder:
        evidence = Path(folder)
        with zipfile.ZipFile(proof / "evidence.zip") as source:
            source.extractall(evidence)
        require(derive(evidence, bindings, admitted) == report["observed"],
                "the committed result differs from the evidence")
        if shared_root is not None:
            verify_shared(shared_root, report, evidence)
    return report


def new_campaign_directory():
    """Create a fresh directory below the shared data root, or below target/ without one."""
    configured = os.environ.get("FLEXPART_DATA_ROOT")
    root, base = (Path(configured), Path("Target") / RUNS) if configured else (ROOT, Path("target") / RUNS)
    require(root.is_absolute(), "FLEXPART_DATA_ROOT must be an absolute path")
    (root / base).mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="run.", dir=root / base))
    return work, work.relative_to(root).as_posix()


def run(build_status, jobs):
    """Execute the campaign in a fresh directory and write its proof."""
    from oracle_reference import resolve_reference
    import oracle_seedable_release as seedable
    from write_oracle_run_manifest import git_state

    require(not git_state(ROOT)["worktree_dirty"], "commit first: the receipts must name a clean revision")
    admitted = seeds.require_admitted(version=INSTRUMENT)
    require_reference_case()
    contract, _ = seedable.contract(ROOT, resolve_reference(root=ROOT), INSTRUMENT)
    work, base = new_campaign_directory()
    print(f"original evidence: {work}", file=sys.stderr, flush=True)
    plan = seeds.Plan(planned_runs(contract), f"{SCOPE} (#{ISSUE})", case=CASE, status=STATUS, base=base,
                      inputs=("scripts/etex/original_reference.py",), gate=require_admission, controls=False)
    record = json.loads(seeds.CAMPAIGNS[INSTRUMENT][1].read_bytes())
    report = seeds.execute(work, build_status, record, jobs, plan)
    del report["call_sites"]
    report.update(schema=SCHEMA, issue=ISSUE, case=CASE, predecessor=PREDECESSOR, scope=SCOPE,
                  shared_directory=base, admission=admission_receipt(None)["record_sha256"],
                  statistical_independence="NOT_DEMONSTRATED")
    report["observed"] = derive(work / "evidence", successor_bindings(report), admitted)
    proof = work / "proof"
    proof.mkdir()
    seeds.write_archive(work / "evidence", proof / "evidence.zip")
    report["evidence_sha256"] = digest(proof / "evidence.zip")
    (proof / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    execute = commands.add_parser("run", help="execute the originals in a fresh directory")
    execute.add_argument("--build-status", type=Path, required=True)
    execute.add_argument("--jobs", type=int, default=1, help="simultaneous single-thread originals")
    check = commands.add_parser("verify", help="derive the committed reference again, offline")
    check.add_argument("--shared-root", type=Path, help="also check the complete retained native output")
    args = parser.parse_args()
    report = run(args.build_status, args.jobs) if args.command == "run" else verify(shared_root=args.shared_root)
    print(json.dumps({"state": "ORIGINAL_REFERENCE_VERIFIED", "case": CASE, "runs": len(report["observed"]["runs"]),
                      "shared_directory": report["shared_directory"], "scope": SCOPE}, indent=1))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, zipfile.BadZipFile) as error:
        print(json.dumps({"state": "BLOCKED", "reason": str(error)}), file=sys.stderr)
        raise SystemExit(1) from error
