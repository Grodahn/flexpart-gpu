#!/usr/bin/env python3
"""Compare a fresh modern-environment run with the committed evidence (#414).

``images`` pulls both locked images and checks their toolchain identity.
``compare`` checks the FLEXPART 11.2 build, the original ADV-ANA-001 run and the
flex_extract ``darain`` route of one runner against #358, #359 and #360. Every
difference is reported before the command fails; there is no tolerance. This is
original execution evidence only, not candidate parity.
"""

import argparse
import json
from pathlib import Path
import shutil
import sys

import oracle_environment as environment
from oracle_ci_images import locked_image
from oracle_environment import ROOT, differences, sha256, write_json
from oracle_reference import resolve_reference

CASE = "ADV-ANA-001"
PROBES = ROOT / "docs/environment-impact-360/probes.json"
DARAIN = ROOT / "fixtures/accumulation/precipitation-darain-oracle-v1.json"


def load(path: Path) -> dict:
    return json.loads(path.read_bytes())


def fortran_proof(selection) -> Path:
    return ROOT / f"fixtures/corpus/proofs/flexpart-11.2-{selection.environment}-v1"


def flex_extract_proof(selection) -> Path:
    return ROOT / f"fixtures/corpus/proofs/flex-extract-7.1.2-{selection.environment}-v1"


def pull_images(selection) -> dict:
    """Pull by digest and compare each toolchain with its qualification receipt."""
    manifest = environment.environment_manifest(selection)
    images = {}
    for name, proof in (("fortran", fortran_proof(selection)), ("flex_extract", flex_extract_proof(selection))):
        image = locked_image(ROOT, name, pull=True, environment=selection.environment)
        changed = differences(load(proof / "environment.json")["identity"],
                              environment.inspect_image(image["image_id"], manifest))
        environment.require(not changed, f"{name} toolchain differs from its receipt: {changed}")
        images[name] = image
    return {"environment": selection.environment, "images": images}


def compare_build(selection, evidence: Path) -> dict:
    """All compiled products and linked libraries against the #358 build receipt."""
    expected, observed = load(fortran_proof(selection) / "build.json"), load(evidence / "build.json")
    fields = ("source_before", "source_after", "artifacts_sha256", "oracle_executable_sha256", "linked_libraries")
    return {
        "expected_products": len(expected["artifacts_sha256"]),
        "oracle_executable_sha256": observed["oracle_executable_sha256"],
        "differences": differences({"disposition": "REBUILT", **{key: expected[key] for key in fields}},
                                   {"disposition": load(evidence / "build-status.json")["status"],
                                    **{key: observed[key] for key in fields}}),
    }


def compare_execution(selection, evidence: Path) -> dict:
    """Native bytes against #360, generated weather and options against #358."""
    run = evidence / CASE
    native = {path.name: sha256(path) for path in (run / "raw").iterdir()}
    inputs = {name: load(directory / "run_manifest.json")["artifacts"]["inputs"]
              for name, directory in (("expected", fortran_proof(selection)), ("observed", run))}
    consumed = {name: {key: digest for key, digest in values.items()
                       if key.startswith((f"{CASE}/options/", f"{CASE}/meteo/")) and not key.endswith("/meteo.json")}
                for name, values in inputs.items()}
    # NetCDF files carry their creation time, so only their presence is compared.
    expected_netcdf = sorted(path.name for path in (fortran_proof(selection) / "raw").glob("*.nc"))
    netcdf = {name: digest for name, digest in native.items() if name.endswith(".nc")}
    return {
        "native_sha256": {name: digest for name, digest in native.items() if name not in netcdf},
        "netcdf_sha256_not_compared": netcdf,
        "differences": differences(
            {"native": load(PROBES)["corpus"]["deterministic"]["pristine"]["native_sha256"],
             "netcdf_files": expected_netcdf, "inputs": consumed["expected"]},
            {"native": {name: digest for name, digest in native.items() if name not in netcdf},
             "netcdf_files": sorted(netcdf), "inputs": consumed["observed"]}),
    }


def verify_receipts(selection, evidence: Path) -> dict:
    """Apply the unchanged #358 verifier to this run's own receipts."""
    run = evidence / CASE
    for name in ("build.json", "environment.json"):
        shutil.copyfile(evidence / name, run / name)
    write_json(run / "comparison-318.json", environment.compare_historical(run))
    try:
        return {"verified": environment.verify(run, selection), "differences": []}
    except (environment.OracleEnvironmentError, ValueError) as error:
        return {"differences": [str(error)]}


def compare_flex_extract(selection, evidence: Path) -> dict:
    """The darain route against the #207 oracle and the #359 receipt."""
    result = load(evidence / "flex-extract/precipitation/result.json")
    receipt = load(flex_extract_proof(selection) / "run.json")["stages"]["precipitation"]
    oracle = load(DARAIN)

    def view(stage):
        # The #266 ERA5 rain needs archived inputs that are not in the repository.
        precipitation = {key: value for key, value in stage["precipitation"].items() if key != "era5_rain"}
        # RRINT 1 never calls darain. Its trace includes rr_grib_dummy.grb, which flex_extract copies from
        # the first input in directory order, so this hash depends on the file system. flux_sha256 covers its result.
        precipitation["variants_sha256"] = {
            key: value for key, value in precipitation["variants_sha256"].items() if key != "rrint1"}
        return {"precipitation": precipitation,
                "calc_etadot_sha256": stage["build"]["executable_sha256"],
                **{key: stage[key] for key in ("checkout", "runtime", "stage", "toolchain")}}

    sections = {key: result["precipitation"][key] for key in ("genuine", "direct")}
    return {
        "darain_calls": result["precipitation"]["calls"]["rrint0"]["darain"],
        "rrint1_trace_sha256_not_compared": result["precipitation"]["variants_sha256"]["rrint1"],
        "differences": differences({"oracle-207": {key: oracle[key] for key in sections}, "receipt-359": view(receipt)},
                                   {"oracle-207": sections, "receipt-359": view(result)}),
    }


def compare(selection, evidence: Path) -> dict:
    sections = {
        "build": compare_build(selection, evidence),
        "execution": compare_execution(selection, evidence),
        "receipts": verify_receipts(selection, evidence),
        "flex_extract": compare_flex_extract(selection, evidence),
    }
    equal = not any(section["differences"] for section in sections.values())
    return {"schema": {"id": "flexpart-gpu.modern-oracle-ci-comparison", "version": 1},
            "environment": selection.environment, "status": "EQUAL" if equal else "DIFFERENT",
            "claim": "original build and execution on this machine; no candidate parity", **sections}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("images", "compare"))
    parser.add_argument("--environment", required=True)
    parser.add_argument("--evidence", type=Path, help="compare: directory with the outputs of the run")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    selection = resolve_reference("target", environment=args.environment, root=ROOT)
    if args.action == "images":
        result = pull_images(selection)
    elif args.evidence is None:
        parser.error("compare requires --evidence")
    else:
        result = compare(selection, args.evidence)
    write_json(args.output, result)
    print(json.dumps(result, indent=2))
    if result.get("status") == "DIFFERENT":
        sys.exit("the run differs from the committed evidence")


if __name__ == "__main__":
    main()
