#!/usr/bin/env python3
"""Qualify the unchanged flex_extract 7.1.2 release on a modern environment (#359).

``run`` executes ``flex_extract_probe.py`` in the locked producer image and
repeats the ``calc_etadot`` stage in the locked Jammy image of #70.
``publish`` retains the compact evidence and derives the route list for #360.
``verify`` re-checks that evidence offline.

A route is QUALIFIED only when every one of its checks holds; the checks use the
fixtures and tolerances of the issues that own them. This is evidence about the
flex_extract producer. It is not parity of the whole preprocessor, does not
execute a FLEXPART reader and rebinds no consumer.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from oracle_ci_images import load_lock, locked_image
from oracle_environment import (ROOT, OracleEnvironmentError, differences, environment_manifest,
                                inspect_image, require, resolve_reference, sha256, write_json)

RELEASE_COMMIT = "e0005c99ac81d12faa45a8ff799debbd592b0dc0"
EMOSLIB_ARCHIVE_SHA256 = "dba6a62a400db851636c87751ee7fbd5f058ff0ede65f664c9d030a8c3b4b4d5"
STAGES = ("build", "etadot", "precipitation", "reanalysis")
ANALYSES = ("run-23-15", "run-23-18", "run-23-21", "run-24-00", "run-24-03", "run-24-06")
CONSUMED = (  # Repository files that determine the runs.
    "scripts/flex_extract_probe.py",
    "scripts/vertical/prepare_real_era5_etadot_oracle.py",
    "scripts/precipitation/flex_extract_member_trace.py",
    "scripts/precipitation/darain_member_oracle.py",
    "scripts/etex/prepare_reader_precipitation.py",
)
# Native files kept in the repository; the complete run stays in the data root.
NATIVE = {
    "native/calc_etadot-build.log": "build/build.log",
    "native/linker-minimal.f90": "build/linker/minimal.f90",
    "native/installation-example.fort.15": "etadot/etadot/installation-example/fort.15",
    "native/installation-example.log": "etadot/etadot/installation-example/calc-etadot.log",
    "native/grib2-rrint1.CONTROL": "reanalysis/reanalysis/grib2-rrint1/CONTROL",
    "native/grib2-rrint1.EA18120112": "reanalysis/reanalysis/grib2-rrint1/output/EA18120112",
    "native/grib2-rrint0.CONTROL": "reanalysis/reanalysis/grib2-rrint0/CONTROL",
    "native/grib2-rrint0.EA18120112": "reanalysis/reanalysis/grib2-rrint0/output/EA18120112",
}
INVARIANT = [27, 28, 160, 244]  # Copied by flex_extract with their 00 UTC date.
REANALYSIS_LIMITS = [
    "Eight analyses of 2018-12-01 on 6x6 points and model levels 130-137, with the CONTROL_EA5 "
    "changes recorded in run.json.",
    "Controlled inputs: raw eta-dot (scaled), the CLWC/CIWC split of the real total cloud water, the "
    "hourly accumulations and ln(ps). Their values prove no meteorology.",
    "The released GRIB2 conversion forces template 4.8. ecCodes then names 2 m temperature "
    "paramId 228004 (mean2t) and marks the converted analysis fields as averages; values are unchanged.",
    "No FLEXPART reader was executed on these files.",
]


def load(path):
    return json.loads(Path(path).read_bytes())


def text_sha256(path: Path) -> str:
    """Hash a source file independently of the checkout's line endings."""
    return hashlib.sha256(path.read_text(encoding="utf-8").encode()).hexdigest()


def execute(selection, checkout: Path, data_root: Path, output: Path) -> None:
    """Run all stages without network access and with read-only sources and data."""
    manifest = environment_manifest(selection)
    images = {"modern": locked_image(ROOT, "flex_extract", pull=False, environment=selection.environment),
              "historical": locked_image(ROOT, "flex_extract", pull=False)}
    output.mkdir(parents=True)

    def stage(name, toolchain):
        directory = name if toolchain == "modern" else f"{name}-{toolchain}"
        command = ["docker", "run", "--rm", "--network", "none"]
        for source, target in ((ROOT, "/workspace/flexpart-gpu:ro"), (checkout, "/workspace/flex_extract:ro"),
                               (data_root, "/workspace/data:ro"), (output, "/workspace/out")):
            command += ["-v", f"{source.resolve().as_posix()}:{target}"]
        command += [images[toolchain]["image_id"], "python3",
                    "/workspace/flexpart-gpu/scripts/flex_extract_probe.py", name,
                    "--checkout", "/workspace/flex_extract", "--out", f"/workspace/out/{directory}",
                    "--toolchain", toolchain, "--data-root", "/workspace/data"]
        with (output / f"{directory}.log").open("w") as log:
            status = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode
        require(status == 0, f"stage {directory} failed, see {output / directory}.log")
        return directory

    with ThreadPoolExecutor(5) as pool:
        futures = [pool.submit(stage, name, "modern") for name in STAGES]
        futures.append(pool.submit(stage, "etadot", "historical"))
        names = [future.result() for future in futures]
    records = {key: {name: images[key][name] for name in ("reference", "config_id", "dockerfile_sha256")}
               for key in images}
    write_json(output / "environment.json", {
        "schema": {"id": "flexpart-gpu.flex-extract-environment", "version": 1},
        "environment": selection.environment,
        "environment_manifest_sha256": selection.manifest_sha256,
        "images": records,
        "identity": inspect_image(images["modern"]["image_id"], manifest),
    })
    write_json(output / "run.json", {
        "schema": {"id": "flexpart-gpu.flex-extract-run", "version": 1},
        "consumed_sha256": {name: text_sha256(ROOT / name) for name in CONSUMED},
        "stages": {name: load(output / name / "result.json") for name in names},
    })


def require_toolchain(selection, inspection: dict, run: dict) -> None:
    """Reject evidence of another image, release, library or build."""
    manifest = environment_manifest(selection)
    record = load_lock(ROOT, selection.environment)["images"]["flex_extract"]
    historical = load_lock(ROOT)["images"]["flex_extract"]
    require(inspection["environment"] == selection.environment
            and inspection["environment_manifest_sha256"] == selection.manifest_sha256,
            "evidence belongs to another environment")
    for name, expected in (("modern", record), ("historical", historical)):
        image = inspection["images"][name]
        require(image == {key: expected[key] for key in image} and "reference" in image,
                f"evidence was made with another {name} image")
    # The producer adds Genshi, so only the package list may differ from #358.
    changed = differences(manifest["toolchain"]["identity"], inspection["identity"])
    require(set(changed) <= {"packages/count", "packages/sha256"},
            f"producer image differs from the environment: {changed}")
    require(set(run["stages"]) == {*STAGES, "etadot-historical"}, "a stage is missing")
    require(run["consumed_sha256"] == {name: text_sha256(ROOT / name) for name in CONSUMED},
            "a consumed script changed after the run")
    executables = set()
    for name, stage in run["stages"].items():
        require(stage["checkout"]["before"] == stage["checkout"]["after"]
                == {"commit": RELEASE_COMMIT, "clean": True}, f"{name}: checkout is not the clean release")
        require(stage["toolchain"] == ("historical" if name.endswith("historical") else "modern"),
                f"{name}: wrong toolchain")
        if stage["toolchain"] == "historical":
            continue
        build = stage["build"]
        executables.add(build["executable_sha256"])
        linked, expected = build["linked_libraries"], manifest["toolchain"]["linked_libraries"]
        for path in expected:
            require(path not in linked or linked[path] == expected[path], f"{name}: linked library differs: {path}")
        require({path for path in linked if "libeccodes" in path} == {path for path in expected if "libeccodes" in path},
                f"{name}: not exactly one ecCodes is linked")
    require(len(executables) == 1, "repeated builds gave different executables")
    require(run["stages"]["build"]["linker"]["emoslib_archive_sha256"] == EMOSLIB_ARCHIVE_SHA256,
            "another EMOSLIB archive was linked")


def finished(case: dict, messages: int) -> bool:
    return case["exit_code"] == 0 and case["finished"] and case["messages"] == messages


def column_within_tolerance(case: dict, owner: dict, tolerances: dict) -> bool:
    values, expected = case["column"]["etadot_pa_s"], owner["oracle_below_level_pa_s"]
    return (len(values) == len(expected) == 137
            and case["column"]["surface_pressure_pa"] == owner["fort15_surface_pressure_pa"]
            and all(abs(a - b) <= max(tolerances["absolute_pa_s"], tolerances["relative"] * abs(b))
                    for a, b in zip(values, expected)))


def etadot_checks(run: dict) -> dict:
    cases = run["stages"]["etadot"]["cases"]
    control = run["stages"]["etadot-historical"]["cases"]
    fixture = load(ROOT / "fixtures/vertical/calc-etadot-l137-v1.json")
    archived = load(ROOT / "fixtures/etex/reader-envelope-v1/vertical-inputs.json")["cases"]
    example = "installation-example"
    checks = {"example": {
        "finished with 21 messages": finished(cases[example], 21),
        "inputs equal the historical run": cases[example]["inputs_sha256"] == control[example]["inputs_sha256"],
        "fort.15 bytes equal the historical run": cases[example]["fort15_sha256"] == control[example]["fort15_sha256"],
        "historical executable is the #70 executable":
            run["stages"]["etadot-historical"]["build"]["executable_sha256"] == fixture["build"]["executable_sha256"],
    }, "columns": {}, "analyses": {}}
    for owner in fixture["columns"]:
        case = cases.get(owner["id"])
        checks["columns"][owner["id"]] = bool(
            case and finished(case, 686) and case["inputs_sha256"] == owner["oracle_inputs_sha256"]
            and column_within_tolerance(case, owner, fixture["tolerances"])
            and case["fort15_sha256"] == owner["fort15_sha256"])
    for name in ANALYSES:
        case, owner = cases.get(name), archived[name]
        checks["analyses"][name] = bool(
            case and finished(case, 686) and case["fort15_sha256"] == owner["fort.15"]
            and all(owner[item] == digest for item, digest in case["inputs_sha256"].items() if item in owner))
    return checks


def precipitation_checks(run: dict) -> dict:
    result = run["stages"]["precipitation"]["precipitation"]
    evidence = load(ROOT / "fixtures/accumulation/precipitation-member-mapping-evidence-v2.json")
    darain = load(ROOT / "fixtures/accumulation/precipitation-darain-oracle-v1.json")
    audit = load(ROOT / "fixtures/etex/reader-envelope-v1/precipitation-audit.json")
    inputs = result["inputs_sha256"] == evidence["accumulated_input_sha256"]
    flux = {name: inputs and result["flux_sha256"].get(name) == expected
            for name, expected in evidence["prepared_flux_sha256"].items()}
    return {
        "darain": {"flux files RRINT 0": flux["rrint0"], "flux files RRINT 0, BASETIME 0": flux["rrint0_basetime0"],
                   "genuine darain calls": result["genuine"] == darain["genuine"],
                   "direct darain calls": result["direct"] == darain["direct"],
                   "darain was called": result["calls"]["rrint0"]["darain"] > 0},
        "rrint1": {"flux files RRINT 1": flux["rrint1"]},
        "era5": {"CDS responses": result["era5_rain"]["cds_responses"] == audit["cds_responses"],
                 "prepared fields": bool(audit["prepared"]) and result["era5_rain"]["prepared"] == audit["prepared"]},
    }


def reanalysis_checks(run: dict, rrint: str) -> dict:
    result = run["stages"]["reanalysis"]["reanalysis"]
    case = result["cases"][f"grib2-{rrint}"]
    conversion = result["conversion"][rrint]
    members = [0, 1, 2] if rrint == "rrint1" else [0]
    count = 66 + 2 * len(members)
    files = {f"EA181201{hour:02d}" for hour in range(0, 24, 3)}
    schema = case["schema"] or []
    rain = sorted((m["paramId"], int(m["stepRange"])) for m in schema if m["paramId"] in (142, 143))
    cloud = [m["level"] for m in schema if m["paramId"] == 201031 and m["units"] == "kg kg**-1"]
    renamed = {tuple(group["changed"]["paramId"]) for group in conversion["groups"] if "paramId" in group["changed"]}
    return {
        "command finished": case["exit_code"] == 0,
        "one complete file per analysis": set(case["files"]) == files and all(
            record["messages"] == count for record in case["files"].values()),
        "all but the invariant fields are dated at the analysis": all(
            set(record["dates"]) == {"20181201T0000", f"20181201T{name[-2:]}00"}
            and (name.endswith("00") or record["dates"]["20181201T0000"] == INVARIANT)
            for name, record in case["files"].items()),
        "every message is GRIB2 of class EA": len(schema) == count and case["schema_identical_in_all_files"] and all(
            m["edition"] == 2 and m["marsClass"] == "ea" for m in schema),
        "CWC 1 gives total cloud water on every level": cloud == list(range(130, 138))
            and case["real_fields"]["201031"]["max_abs_value"] > 0,
        "rain members": rain == [(param, step) for param in (142, 143) for step in members],
        "real fields unchanged within packing": all(
            field["count"] == (64 if param in ("130", "131", "132", "133", "201031") else 8) and field["within_packing"]
            for param, field in case["real_fields"].items()),
        "conversion keeps message count, units and values": set(conversion["messages"]) == files
            and all(before == after == count for before, after in conversion["messages"].values())
            and sum(group["messages"] for group in conversion["groups"]) == 8 * count
            and all(group["max_abs_difference"] == 0 and not {"units", "stepRange", "marsClass"} & set(group["changed"])
                    for group in conversion["groups"]),
        "only 2 m temperature is renamed": renamed == {(167, 228004)},
    }


def linker_checks(run: dict) -> dict:
    linker = run["stages"]["build"]["linker"]
    return {"default link fails on .sframe": linker["default"]["exit_code"] != 0
            and any(".sframe" in line for line in linker["default"]["stderr"]),
            "--discard-sframe links": linker["discard_sframe"]["exit_code"] == 0}


def derive_routes(run: dict) -> dict:
    """List qualified, blocked and not executed producer routes for #360."""
    etadot, rain = etadot_checks(run), precipitation_checks(run)
    require(all(linker_checks(run).values()), "the linker reproduction does not show the recorded failure")

    def executed(identifier, owner, checks, limits=()):
        failed = sorted(name for name, passed in checks.items() if not passed)
        require(checks, f"{identifier} has no checks")
        return {"id": identifier, "owner_issues": owner, "status": "BLOCKED" if failed else "QUALIFIED",
                "checks": checks, "failed_checks": failed, "limits": list(limits)}

    def other(identifier, status, reason, alternatives=()):
        return {"id": identifier, "status": status, "reason": reason, "alternatives": list(alternatives)}

    return {
        "schema": {"id": "flexpart-gpu.flex-extract-routes", "version": 1},
        "consumer": "#360",
        "claim": "producer execution on the modern environment; no whole-preprocessor parity",
        "routes": [
            executed("calc_etadot.installation-example", ["#70"], etadot["example"],
                     ["Regular grid, META 1, MDPDETA 1, levels 88-91 of L91."]),
            executed("calc_etadot.l137-columns", ["#70"], etadot["columns"],
                     ["One real and two synthetic columns, replicated to 6x6."]),
            executed("calc_etadot.era5-analyses", ["#264"], etadot["analyses"],
                     ["Six archived ETEX analyses, 65x41 points; includes the fort.15 parameter 77 handoff."]),
            executed("deacc_fluxes.rrint0-darain", ["#202", "#207"], rain["darain"],
                     ["The regression series and policies of #202/#207, GRIB1."]),
            executed("deacc_fluxes.rrint1-ia3", ["#202"], rain["rrint1"], ["The series of #202, GRIB1."]),
            executed("deacc_fluxes.era5-rain", ["#266"], rain["era5"], ["The four archived #266 analyses."]),
            executed("prepare_flexpart.ea-grib2-cwc1-rrint1", ["#359"], reanalysis_checks(run, "rrint1"),
                     REANALYSIS_LIMITS),
            executed("prepare_flexpart.ea-grib2-cwc1-rrint0", ["#359"], reanalysis_checks(run, "rrint0"),
                     REANALYSIS_LIMITS),
            other("calc_etadot.link-without-discard-sframe", "BLOCKED",
                  "ld of binutils 2.46 cannot merge the SFrame v2 section of libemosR64.a. The #355 link line "
                  "therefore fails; minimal reproduction in run.json, stages/build/linker.",
                  ["Used here: -Wl,--discard-sframe. It drops stack-trace metadata only; archive and release stay unchanged.",
                   "objcopy --remove-section=.sframe on a copy of the archive.",
                   "EMOSLIB built from the pinned Ubuntu source package.",
                   "Ubuntu 24.04 base; needs a maintainer decision."]),
            other("calc_etadot.gaussian-and-omega", "NOT_EXECUTED",
                  "MGAUSS, MOMEGA, MSMOOTH and the difference switches. Their regression inputs are a separate "
                  "upstream download, not part of the release."),
            other("prepare_flexpart.other-classes", "NOT_EXECUTED",
                  "Operational, ensemble, ERA-Interim, CERA and pure-forecast CONTROL files."),
            other("retrieval.mars-cds", "NOT_EXECUTED", "#359 retrieves no meteorological data."),
            other("process_output.grib1-grib2-matrix", "OWNED_ELSEWHERE",
                  "#357 owns the #211 conversion controls and the FLEXPART reader matrix."),
        ],
    }


def retained_hashes(run: dict) -> dict:
    """Recorded hash of each retained native file."""
    etadot = run["stages"]["etadot"]["cases"]["installation-example"]
    cases = run["stages"]["reanalysis"]["reanalysis"]["cases"]
    expected = {"native/calc_etadot-build.log": run["stages"]["build"]["build"]["build_log_sha256"],
                "native/installation-example.fort.15": etadot["fort15_sha256"]}
    for name in ("grib2-rrint0", "grib2-rrint1"):
        expected[f"native/{name}.CONTROL"] = cases[name]["control_sha256"]
        expected[f"native/{name}.EA18120112"] = cases[name]["files"]["EA18120112"]["sha256"]
    return expected


def publish(selection, output: Path, evidence: Path) -> None:
    run, inspection = load(output / "run.json"), load(output / "environment.json")
    require_toolchain(selection, inspection, run)
    routes = derive_routes(run)
    evidence.mkdir(parents=True)
    (evidence / "native").mkdir()
    for target, source in NATIVE.items():
        shutil.copyfile(output / source, evidence / target)
    for name in ("environment.json", "run.json"):
        shutil.copyfile(output / name, evidence / name)
    write_json(evidence / "routes.json", routes)
    write_json(evidence / "files.json", {
        path.relative_to(evidence).as_posix(): sha256(path)
        for path in sorted(evidence.rglob("*")) if path.is_file()})


def verify(selection, evidence: Path) -> dict:
    """Re-check committed evidence without Docker, network or the data root."""
    files = {path.relative_to(evidence).as_posix(): sha256(path)
             for path in evidence.rglob("*") if path.is_file() and path.name != "files.json"}
    changed = differences(load(evidence / "files.json"), files)
    require(not changed, f"retained files changed: {changed}")
    run = load(evidence / "run.json")
    require_toolchain(selection, load(evidence / "environment.json"), run)
    for name, digest in retained_hashes(run).items():
        require(files.get(name) == digest, f"{name} is not the output of the run")
    routes = derive_routes(run)
    require(routes == load(evidence / "routes.json"), "route list does not follow from the run")
    blocked = [route["id"] for route in routes["routes"] if route.get("failed_checks")]
    require(not blocked, f"executed routes failed: {blocked}")
    return {route["id"]: route["status"] for route in routes["routes"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("run", "publish", "verify"))
    parser.add_argument("--environment", required=True)
    parser.add_argument("--checkout", type=Path, help="run: clean flex_extract 7.1.2 checkout")
    parser.add_argument("--data-root", type=Path, default=os.environ.get("FLEXPART_DATA_ROOT"))
    parser.add_argument("--output", type=Path, help="run, publish: complete run directory")
    parser.add_argument("--evidence", type=Path, help="publish, verify: compact evidence directory")
    args = parser.parse_args()
    needed = {"run": ("checkout", "data_root", "output"), "publish": ("output", "evidence"),
              "verify": ("evidence",)}[args.action]
    missing = [name for name in needed if getattr(args, name) is None]
    if missing:
        parser.error(f"{args.action} requires {', '.join('--' + name.replace('_', '-') for name in missing)}")
    selection = resolve_reference("target", environment=args.environment, root=ROOT)
    try:
        if args.action == "run":
            execute(selection, args.checkout, args.data_root, args.output)
        elif args.action == "publish":
            publish(selection, args.output, args.evidence)
        else:
            print(json.dumps(verify(selection, args.evidence), indent=2))
    except OracleEnvironmentError as error:
        sys.exit(f"flex_extract qualification failed: {error}")


if __name__ == "__main__":
    main()
