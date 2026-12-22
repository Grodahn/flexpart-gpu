#!/usr/bin/env python3
"""Re-check the retained qualification of the flex_extract 7.1.2 producer (#359).

The evidence was made by ``flex_extract_probe.py`` in the locked producer
image, with one ``calc_etadot`` control in the image of #70. The check needs no
Docker, network or data root. The technical gate executes the ``precipitation``
stage again on every run (``gate_oracle.py originals``).

A route is QUALIFIED only when every one of its checks holds; the checks use the
fixtures and tolerances of the issues that own them. This is evidence about the
flex_extract producer. It is not parity of the whole preprocessor and does not
execute a FLEXPART reader.
"""

import argparse
import hashlib
import json
from pathlib import Path
import sys

from oracle_ci_images import load_lock
from oracle_environment import (ROOT, OracleEnvironmentError, differences, environment_manifest,
                                require, resolve_reference, sha256)

EVIDENCE = ROOT / "fixtures/corpus/proofs/flex-extract-7.1.2-resolute-eccodes-2.34.1-v1"
RELEASE_COMMIT = "e0005c99ac81d12faa45a8ff799debbd592b0dc0"
EMOSLIB_ARCHIVE_SHA256 = "dba6a62a400db851636c87751ee7fbd5f058ff0ede65f664c9d030a8c3b4b4d5"
# Image of the #70 executable, used only for the control stage of the retained run.
CONTROL_IMAGE = "sha256:a3ef188360d4941e231a41b8e667171e6fbbe2a5c3d97e2b2e2e49c17b64cd37"
STAGES = ("build", "etadot", "precipitation", "reanalysis")
ANALYSES = ("run-23-15", "run-23-18", "run-23-21", "run-24-00", "run-24-03", "run-24-06")
# Repository files that determined the retained runs and must stay unchanged.
# darain_member_oracle.py is not listed: the gate executes its current bytes.
CONSUMED = (
    "scripts/flex_extract_probe.py",
    "scripts/vertical/prepare_real_era5_etadot_oracle.py",
    "scripts/precipitation/flex_extract_member_trace.py",
    "scripts/etex/prepare_reader_precipitation.py",
)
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


def require_toolchain(selection, inspection: dict, run: dict) -> None:
    """Reject evidence of another image, release, library or build."""
    manifest = environment_manifest(selection)
    record = load_lock(ROOT, selection.environment)["images"]["flex_extract"]
    require(inspection["environment"] == selection.environment
            and inspection["environment_manifest_sha256"] == selection.manifest_sha256,
            "evidence belongs to another environment")
    image = inspection["images"]["modern"]
    require(image == {key: record[key] for key in image} and "reference" in image,
            "evidence was made with another producer image")
    require(inspection["images"]["historical"]["config_id"] == CONTROL_IMAGE,
            "evidence was made with another control image")
    # The producer adds Genshi, so only the package list may differ from #358.
    changed = differences(manifest["toolchain"]["identity"], inspection["identity"])
    require(set(changed) <= {"packages/count", "packages/sha256"},
            f"producer image differs from the environment: {changed}")
    require(set(run["stages"]) == {*STAGES, "etadot-historical"}, "a stage is missing")
    require(all(run["consumed_sha256"].get(name) == text_sha256(ROOT / name) for name in CONSUMED),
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
    parser.add_argument("evidence", type=Path, nargs="?", default=EVIDENCE)
    args = parser.parse_args()
    try:
        print(json.dumps(verify(resolve_reference(root=ROOT), args.evidence), indent=2))
    except OracleEnvironmentError as error:
        sys.exit(f"flex_extract qualification failed: {error}")


if __name__ == "__main__":
    main()
