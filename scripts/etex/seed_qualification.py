#!/usr/bin/env python3
"""Qualify or reject the unchanged #323 seed instrument for the ETEX-MINI-013 release (#362).

``run`` executes the finite #323 campaign with the corrected ETEX mini configuration:
pristine controls, the instrument default, the prescribed identities, repetitions of
one identity and the rejected spellings. A second series switches the turbulence off
(``LTURBULENCE=0``). There the release position is the only remaining random input,
so it shows whether an identity reaches the release draws.

``verify`` derives the result again from the committed evidence, offline.
``require-admitted`` fails unless the admission record admits the case.

This is original-only stochastic identity evidence. It is no ETEX reference (#363),
no input equivalence, no parity and no statement of statistical independence.
"""

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
for folder in (SCRIPTS, SCRIPTS / "corpus", SCRIPTS / "evaluate", SCRIPTS / "provenance", SCRIPTS / "etex"):
    sys.path.insert(0, str(folder))

import io_fortran  # noqa: E402
from release_mass_proof import CONFIG, INVENTORY_KG, PARTICLES, SYNC_S, digest, require, spawned, with_value  # noqa: E402

CASE = "ETEX-MINI-013"
CASE_PATH = f"fixtures/corpus/cases/{CASE}.json"
WEATHER = ROOT / "fixtures/etex/native-mini"
RECORD = ROOT / "docs/corpus-stochastic-admission-etex-11.2-v1.json"
RECORD_SCHEMA = "flexpart-gpu.corpus-stochastic-admission-etex.v1"
PROOF = ROOT / "fixtures/corpus/proofs/etex-seed-qualification-v1"
SCHEMA = "flexpart-gpu.etex-seed-qualification.v1"
SPECIES = "SPECIES/SPECIES_024"
UPSTREAM_OPTIONS = {"PARTOPTIONS": "options/PARTOPTIONS", "IGBP_int1.dat": "options/IGBP_int1.dat",
                    "sfcdata.t": "options/sfcdata.t", "sfcdepo.t": "options/sfcdepo.t",
                    SPECIES: "examples/Tracer/SPECIES/SPECIES_024"}
# The spellings that #323 requires the instrument to reject.
INVALID = ("0", "81", "abc", "01", " 1", "1 ", "", "-1", "+1", "1000000001")
RELEASE_PREFIX = "release-"
# Switches that keep the other random consumers of the call surface inactive.
REQUIRED_SWITCHES = {"IPIN": 0, "MDOMAINFILL": 0, "CBLFLAG": 0, "LCONVECTION": 0, "LTURBULENCE_MESO": 0,
                     "LDIRECT": 1, "LSYNCTIME": SYNC_S}
RELEASE_END_S = 47 * SYNC_S
# releaseparticles draws x, y, the uncertainty class and z for each particle.
RELEASE_DRAWS = 4
# initialise_mod.f90:110, a saved local variable that no identity changes.
RELEASE_SEED = -7
RELEASE_BOTTOM_M, RELEASE_DEPTH_M = 5.0, 10.0
# The particle file is bound by its hash and its logical NetCDF inventory only.
OMITTED = re.compile(r"raw/partoutput_\d{14}_init\.nc")
RANDOM_CALL = re.compile(r"\b(?:ran1|ran3|gasdev1?|rannumb|iseed[12])\s*\(|\brandom_(?:number|seed|init)\b", re.I)
# The generators and the storage of their tables are no consumers.
GENERATOR_FILES = {"random_mod.f90", "com_mod.f90"}


def labels(contract):
    """Return every run of the campaign with its requested identity and control."""
    first = str(contract["repeatability_identity"])
    identities = [str(value) for value in contract["prescribed_identities"]]
    runs = {"pristine": ("pristine", None)}
    runs.update({f"pristine-{index}": ("pristine", None)
                 for index in range(2, contract["pristine_repeatability"]["minimum_repetitions"] + 1)})
    runs["default"] = ("default", None)
    runs.update({identity: ("identity", identity) for identity in identities})
    runs.update({f"{first}-{index}": ("identity", first)
                 for index in range(2, contract["repeatability_repetitions"] + 1)})
    runs.update({RELEASE_PREFIX + name: runs[name] for name in ("pristine", "default", *identities)})
    return runs


def call_sites(source):
    """List every line of the pinned source that draws or consumes a random number."""
    sites = {}
    for path in sorted([*source.glob("*.f90"), *source.glob("*.F90")]):
        if path.name in GENERATOR_FILES:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            code = line.split("!", 1)[0]
            if RANDOM_CALL.search(code):
                sites.setdefault(path.name, {})[str(number)] = code.strip()
    return sites


def audit_surface(surface, sites):
    """The record must name each call site of the source exactly once."""
    named = [(entry["file"], line) for entry in surface for line in entry["lines"]]
    require(len(named) == len(set(named)), "call site is named twice")
    require(set(named) == {(name, int(line)) for name, lines in sites.items() for line in lines},
            "the call surface differs from the pinned source")
    for entry in surface:
        require(entry["routine"] and entry["state"] and entry["reason"]
                and type(entry["reached"]) is bool and type(entry["follows_identity"]) is bool
                and type(entry["changes_result"]) is bool, f"incomplete call site: {entry['file']}")


def uncontrolled(surface):
    """Reached draws that change the result but do not follow the requested identity."""
    return [f"{entry['file']}:{entry['routine']}" for entry in surface
            if entry["reached"] and entry["changes_result"] and not entry["follows_identity"]]


def ran1_stream(seed):
    """Integer replica of ran1 (random_mod.f90:61-90), scaled in double precision."""
    modulus, table, last = 2147483647, [0] * 32, None
    state = max(-seed, 1)
    for index in range(40, 0, -1):
        state = 16807 * state % modulus
        if index <= 32:
            table[index - 1] = state
    last = table[0]
    while True:
        state = 16807 * state % modulus
        slot = last // (1 + (modulus - 1) // 32)
        last, table[slot] = table[slot], state
        yield last / modulus


def release_heights(count):
    """Heights that releaseparticles draws with the fixed ran1 seed."""
    stream = ran1_stream(RELEASE_SEED)
    draws = [[next(stream) for _ in range(RELEASE_DRAWS)] for _ in range(count)]
    return [RELEASE_BOTTOM_M + RELEASE_DEPTH_M * row[-1] for row in draws]


def batches(log):
    """Particle index ranges of the release steps, from the native spawn counts."""
    ends = [count for _, count in sorted(spawned(log).items())]
    return [(start, end) for start, end in zip([0, *ends], ends) if end > start]


def follows_fixed_stream(heights, log):
    """Without turbulence the native heights keep the order of the fixed ran1 draws."""
    drawn = release_heights(len(heights))
    return all(sorted(range(start, end), key=drawn.__getitem__) == sorted(range(start, end), key=heights.__getitem__)
               for start, end in batches(log))


def command_switches(text):
    """Read the integer switches that the original resolved."""
    return {key: int(value) for key, value in re.findall(r"(?m)^\s*(\w+)\s*=\s*(-?\d+)\s*,", text)}


def load_run(folder, label, mode, seed, bindings):
    """Check one #53 receipt with its complete file inventory and exact identity."""
    import audit_oracle_stochastic_11_2 as qualification
    import oracle_seedable_release as seedable
    from write_oracle_run_manifest import provenance, tree_hashes, validate_runtime_profile

    selection = bindings["selection"]
    receipt = json.loads((folder / "run_manifest.json").read_bytes())
    qualification.require_run_reference(selection, receipt)
    provenance.verify_manifest_integrity(receipt)
    execution, = receipt["executions"]
    record = receipt["execution_receipt"]
    runtime = json.loads((folder / "runtime_profile.json").read_bytes())
    profile = json.loads(selection.manifest_path.read_bytes())["execution_profile"]["runtime_environment"]
    require(runtime == record["runtime"] == validate_runtime_profile(selection.manifest_path, profile),
            f"{label}: unqualified runtime")
    instrumented = mode != "pristine"
    build = bindings["instrument" if instrumented else "pristine"]
    require(execution["case_id"] == CASE and execution["role"] == "oracle"
            and execution["case_manifest_sha256"] == bindings["case_sha256"]
            and execution["realization"] == realization(label, mode, seed)
            and execution["oracle_kind"] == (seedable.KIND if instrumented else "pristine-oracle")
            and execution["oracle_executable_sha256"] == build["executable_sha256"]
            and execution["cpu_runtime"] == bindings["image"]
            and record["build_receipt_sha256"] == bindings["pristine"]["build_sha256"]
            and record["instrument_build_sha256"] == (build["build_sha256"] if instrumented else None),
            f"{label}: receipt of another case, realization or build")
    require(record["exit_code"] == 0 and record["source_before"] == record["source_after"]
            and record["source_before"]["pristine"] and record["source_before"]["commit"] == selection.pinned_commit,
            f"{label}: unqualified execution")
    outputs = {name.removeprefix(f"{CASE}/"): sha for name, sha in execution["outputs_sha256"].items()}
    files = tree_hashes(folder)
    del files["run_manifest.json"]
    omitted = {name: sha for name, sha in outputs.items() if OMITTED.fullmatch(name) and name not in files}
    netcdf = json.loads((folder.parent / f"{label}.netcdf.json").read_bytes())
    require({**files, **omitted} == outputs, f"{label}: native output is missing, stale or changed")
    raw = {name.removeprefix("raw/"): sha for name, sha in outputs.items() if name.startswith("raw/")}
    decoded = json.loads((folder / "oracle_summary.json").read_bytes())
    require(decoded["status"] == "ORACLE_DECODED_NO_PARITY_VERDICT" and decoded["raw_sha256"] == raw
            and set(netcdf) == {name for name in raw if name.endswith(".nc")} and len(netcdf) == 2
            and len([name for name in raw if name.startswith("grid_conc_")]) == 4,
            f"{label}: incomplete native or decoded output")
    log = (folder / "fortran.log").read_text(encoding="utf-8", errors="replace")
    require("CONGRATULATIONS" in log and selection.pinned_commit in log, f"{label}: original did not complete")
    if instrumented:
        strategy = json.loads((folder / "stochastic_identity.json").read_bytes())
        require(strategy == execution["oracle_strategy"] and strategy["requested_env_value"] == seed
                and strategy["applied_state"] == seedable.verify_applied(log, seed),
                f"{label}: applied identity differs from the request")
    else:
        require(execution["oracle_strategy"] is None and seedable.INITIAL_STATE_MARKER not in log,
                f"{label}: instrument reported as pristine")
    inputs = {name.removeprefix(f"{CASE}/"): sha for name, sha in execution["inputs_sha256"].items()}
    return {"raw": raw, "decoded": decoded, "netcdf": netcdf, "log": log, "inputs": inputs, "folder": folder}


def realization(label, mode, seed):
    """Identity of one run, including the control that changes an option."""
    result = {"mode": mode, "requested_identity": int(seed) if seed else None, "label": label}
    if label.startswith(RELEASE_PREFIX):
        result["control"] = "LTURBULENCE=0"
    return result


def observe_release(run, turbulent):
    """Return the release that the original resolved, not the one that was requested."""
    raw = run["folder"] / "raw"
    header = io_fortran.read_release_header(raw / "header_txt_releases")
    switches = command_switches((raw / "COMMAND.namelist").read_text(encoding="utf-8"))
    expected = {**REQUIRED_SWITCHES, "LTURBULENCE": int(turbulent)}
    require({key: switches.get(key) for key in expected} == expected, "resolved COMMAND switches differ")
    require(header == {"start_s": 0, "end_s": RELEASE_END_S, "particles": PARTICLES, "mass_kg": INVENTORY_KG},
            "unexpected native release")
    steps = [[time, count] for time, count in sorted(spawned(run["log"]).items())]
    require([time for time, _ in steps] == list(range(0, RELEASE_END_S + 1, SYNC_S)) and steps[-1][1] == PARTICLES,
            "unexpected release steps")
    return {"native_header": header, "cumulative_particles_by_second": steps}


def compare_runs(runs, contract):
    """Apply the #323 criteria and measure whether the release follows the identity."""
    import audit_oracle_stochastic_11_2 as qualification

    def equal(left, right):
        return qualification.differences(runs[left], runs[right])["logical_values_identical"]

    identities = [str(value) for value in contract["prescribed_identities"]]
    first = str(contract["repeatability_identity"])
    realizations = ["default", *identities]
    grids = {name: json.dumps({key: sha for key, sha in runs[name]["raw"].items() if key.startswith("grid_conc_")},
                              sort_keys=True) for name in realizations}
    pairs = [(left, right) for index, left in enumerate(realizations) for right in realizations[index + 1:]]
    controls = [name for name in runs if name.startswith(RELEASE_PREFIX)]
    return {
        "pristine_repeats": all(equal("pristine", name) for name in runs if name.startswith("pristine-")),
        "default_equals_pristine": equal("pristine", "default"),
        "same_identity_repeats": all(equal(first, name) for name in runs if name.startswith(f"{first}-")),
        "distinct_concentration_sets": len(set(grids.values())),
        "realizations": len(realizations),
        "realizations_distinct": not any(equal(left, right) for left, right in pairs),
        "release_control_runs": len(controls),
        "release_equal_for_all_identities": all(equal(controls[0], name) for name in controls[1:]),
    }


def audit_rejections(folder, bindings):
    """Every invalid spelling must stop the instrument before the first draw."""
    import oracle_seedable_release as seedable

    for index, value in enumerate(INVALID, 1):
        record = json.loads((folder / f"{index}.json").read_bytes())
        log = (folder / f"{index}.log").read_text(encoding="utf-8", errors="replace")
        require(record["requested"] == value and record["exit_code"] != 0
                and record["instrument_build_sha256"] == bindings["instrument"]["build_sha256"]
                and record["log_sha256"] == digest(folder / f"{index}.log")
                and "ERROR STOP" in log and seedable.SEED_ENV in log and seedable.INITIAL_STATE_MARKER not in log,
                f"invalid identity {value!r} was not rejected")
    return len(INVALID)


def derive(evidence, record, bindings, sites):
    """Derive all results and the decision from one evidence directory."""
    import oracle_seedable_release as seedable

    contract, _ = seedable.contract(ROOT, bindings["selection"])
    audit_surface(record["rng_call_surface"], sites)
    campaign = labels(contract)
    names = {path.name for path in evidence.iterdir()}
    require(names == {*campaign, *(f"{name}.netcdf.json" for name in campaign), "rejections", "release-heights.json"},
            "missing or unregistered run")
    runs = {label: load_run(evidence / label, label, mode, seed, bindings)
            for label, (mode, seed) in campaign.items()}
    releases = []
    for label, run in runs.items():
        control = label.startswith(RELEASE_PREFIX)
        options = dict(record["inputs"]["options_sha256"])
        if control:
            options["COMMAND"] = record["inputs"]["release_control_command_sha256"]
        consumed = {name.removeprefix("options/"): sha for name, sha in run["inputs"].items()
                    if name.startswith("options/")}
        weather = {name.removeprefix("weather-source/"): sha for name, sha in run["inputs"].items()
                   if name.startswith("weather-source/")}
        require(consumed == options and weather == record["inputs"]["weather_source_sha256"],
                f"{label}: consumed inputs differ from the admission record")
        prepared = {name: sha for name, sha in run["inputs"].items() if name.startswith("meteo/")}
        require(len(prepared) == 7 and prepared == {name: sha for name, sha in runs["pristine"]["inputs"].items()
                                                    if name.startswith("meteo/")},
                f"{label}: prepared weather differs between the runs")
        releases.append(observe_release(run, not control))
    require(all(release == releases[0] for release in releases), "the resolved release differs between the runs")
    observed = compare_runs(runs, contract)
    control = runs[RELEASE_PREFIX + "pristine"]
    heights = json.loads((evidence / "release-heights.json").read_bytes())
    particle_file, = (name for name in control["netcdf"] if name.startswith("partoutput_"))
    require(len(heights) == PARTICLES
            and hashlib.sha256(struct.pack(f"<{PARTICLES}f", *heights)).hexdigest()
            == control["netcdf"][particle_file]["variables"]["z"]["values_sha256"],
            "release heights differ from the native particle file")
    observed["release_heights_distinct"] = len(set(heights)) > PARTICLES // 2
    observed["release_heights_follow_fixed_ran1_stream"] = follows_fixed_stream(heights, control["log"])
    observed["rejected_spellings"] = audit_rejections(evidence / "rejections", bindings)
    observed["resolved_release"] = releases[0]
    unfollowed = uncontrolled(record["rng_call_surface"])
    # The source analysis and the native control must agree, whatever the decision is.
    require(bool(unfollowed) == (observed["release_equal_for_all_identities"]
                                 and observed["release_heights_distinct"]),
            "source analysis and release control disagree")
    criteria = {
        "logical_repeatability": observed["pristine_repeats"] and observed["same_identity_repeats"],
        "default_equals_pristine": observed["default_equals_pristine"],
        "distinct_realizations": observed["realizations_distinct"],
        "invalid_identities_rejected": observed["rejected_spellings"] == len(INVALID),
        "every_effective_random_draw_follows_the_identity": not unfollowed,
    }
    return {"observed": observed, "criteria": criteria, "uncontrolled_consumers": unfollowed,
            "decision": "ADMITTED" if all(criteria.values()) else "REJECTED"}


def expected_bindings(report):
    """Bind the evidence to the active reference, the #413 admission and the case."""
    from oracle_ci_images import load_lock
    from oracle_environment import committed_build
    from oracle_reference import resolve_reference
    import oracle_seedable_release as seedable
    from write_oracle_run_manifest import ENVIRONMENT_ADMISSION, provenance, require_instrument_environment

    selection = resolve_reference(root=ROOT)
    require_instrument_environment(ROOT, selection)
    admission = json.loads((ROOT / ENVIRONMENT_ADMISSION).read_bytes())
    build = json.loads(committed_build(selection.environment).read_bytes())
    image = load_lock(ROOT, selection.environment)["images"]["fortran"]
    # Classic Docker reports the config digest, containerd can report the manifest digest.
    image_ids = {image["config_id"], image["reference"].rsplit("@", 1)[1]}
    require(report["pinned_commit"] == selection.pinned_commit and report["environment"] == selection.environment
            and report["reference_manifest_sha256"] == selection.manifest_sha256
            and report["contract_sha256"] == digest(ROOT / seedable.CONTRACT)
            and report["patch_sha256"] == admission["patch_sha256"]
            and report["environment_admission_sha256"] == digest(ROOT / ENVIRONMENT_ADMISSION),
            "evidence belongs to another reference or instrument contract")
    require(report["pristine"]["executable_sha256"] == build["oracle_executable_sha256"]
            and report["instrument"]["executable_sha256"] == admission["instrument_executable_sha256"]
            and report["docker_image_reference"] == image["reference"]
            and report["docker_image_id"] in image_ids,
            "evidence belongs to another executable or toolchain image")
    return {"selection": selection, "pristine": report["pristine"], "instrument": report["instrument"],
            "image": report["docker_image_id"],
            "case_sha256": provenance.case_manifest_identity(str(ROOT / CASE_PATH))["case_manifest_sha256"]}


def input_identity():
    """Hashes of the corrected configuration and the native weather in this checkout."""
    configuration = {path.name: digest(path) for path in sorted(CONFIG.iterdir())}
    command = (CONFIG / "COMMAND").read_text(encoding="utf-8")
    control = with_value(command, "LTURBULENCE", "0")
    weather = {path.name: digest(path) for path in sorted(WEATHER.glob("era5-*")) if used_weather(path.name)}
    return configuration, hashlib.sha256(control.encode()).hexdigest(), weather


def used_weather(name):
    """prepare_native_era5.py reads the model levels, eta velocity and surface fields."""
    return name.endswith(("-ml.grib", "-etadot.grib")) or name.startswith("era5-surface-")


def check_record(record):
    """The record must describe the current corrected configuration and unchanged #323 contract."""
    import oracle_seedable_release as seedable

    configuration, control, weather = input_identity()
    inputs = record["inputs"]
    require(record["schema"] == RECORD_SCHEMA and record["case"] == CASE, "unknown admission record")
    require(record["contract_sha256"] == digest(ROOT / seedable.CONTRACT), "admission of another seed contract")
    require({name: inputs["options_sha256"].get(name) for name in configuration} == configuration
            and set(inputs["options_sha256"]) == {*configuration, *UPSTREAM_OPTIONS}
            and inputs["release_control_command_sha256"] == control
            and inputs["weather_source_sha256"] == weather
            and inputs["case_manifest_file_sha256"] == digest(ROOT / CASE_PATH),
            "the ETEX configuration differs from the admission record")


def verify(record=None, proof=PROOF):
    """Check the record and derive the committed decision again."""
    record = json.loads(RECORD.read_bytes()) if record is None else record
    check_record(record)
    report = json.loads((proof / "report.json").read_bytes())
    archive = proof / "evidence.zip"
    require(report["schema"] == SCHEMA and report["evidence_sha256"] == digest(archive), "evidence archive changed")
    require(record["evidence"] == {"report": (PROOF / "report.json").relative_to(ROOT).as_posix(),
                                   "report_sha256": digest(proof / "report.json")},
            "the admission record names other evidence")
    bindings = expected_bindings(report)
    with tempfile.TemporaryDirectory() as folder:
        with zipfile.ZipFile(archive) as source:
            source.extractall(folder)
        result = derive(Path(folder), record, bindings, report["call_sites"])
    require(result == report["result"], "the committed result differs from the evidence")
    require(record["decision"] == result["decision"]
            and record["uncontrolled_consumers"] == result["uncontrolled_consumers"],
            "the recorded decision differs from the evidence")
    return report


def require_admitted(record=None, proof=PROOF):
    """Gate of every seeded ETEX original: only a proven ADMITTED decision passes."""
    report = verify(record, proof)
    require(report["result"]["decision"] == "ADMITTED",
            f"{CASE} is not admitted for the #323 seed instrument: {report['result']['uncontrolled_consumers']}")
    return report


def read_heights(path):
    """Read the particle heights with the NetCDF library of the original image."""
    import inspect_oracle_netcdf as netcdf

    handle, variable = ctypes.c_int(), ctypes.c_int()
    values = (ctypes.c_float * PARTICLES)()
    netcdf.call("nc_open", str(path).encode(), 0, ctypes.byref(handle))
    netcdf.call("nc_inq_varid", handle, b"z", ctypes.byref(variable))
    netcdf.call("nc_get_var_float", handle, variable, values)
    netcdf.call("nc_close", handle)
    return list(values)


def write_archive(evidence, target):
    """Store the evidence without the particle files, with reproducible archive bytes."""
    with zipfile.ZipFile(target, "x", zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path in sorted(evidence.rglob("*")):
            name = path.relative_to(evidence).as_posix()
            if path.is_file() and not OMITTED.fullmatch(name.partition("/")[2]):
                archive.writestr(zipfile.ZipInfo(name), path.read_bytes(), zipfile.ZIP_DEFLATED)


def execute(work, build_status, record):
    """Run the complete campaign with the verified original and instrument builds."""
    import oracle_release_build as release
    import oracle_seedable_release as seedable
    from oracle_ci_images import locked_image
    from oracle_reference import require_run_reference, resolve_reference
    from write_oracle_run_manifest import (ENVIRONMENT_ADMISSION, atomic_json, git_state, provenance,
                                           release_container, require_instrument_environment, tree_hashes,
                                           validate_runtime_profile)

    selection = resolve_reference(root=ROOT)
    contract, patch = seedable.contract(ROOT, selection)
    checkout = release.selected_checkout(ROOT, selection, None)
    metadata = Path(json.loads(build_status.read_bytes())["metadata"])
    build = json.loads(metadata.read_bytes())
    image = locked_image(ROOT, "fortran", pull=False, environment=selection.environment)
    identity = release.release_identity(ROOT, selection, checkout, image,
                                        release.toolchain_identity(image["image_id"]))
    require(build["identity"] == identity and release.valid_release(metadata.parent, identity),
            "the build is not the verified original")
    require_instrument_environment(ROOT, selection, metadata, build)
    instrument_directory, instrument = seedable.build_instrument(ROOT, selection, checkout, metadata, build)
    require_instrument_environment(ROOT, selection, metadata, build, instrument)
    profile = json.loads(selection.manifest_path.read_bytes())["execution_profile"]["runtime_environment"]
    sites = call_sites(checkout / "src")
    audit_surface(record["rng_call_surface"], sites)

    evidence, runs, meteo = work / "evidence", work / "runs", work / "meteo"
    for folder in (evidence, runs, meteo, evidence / "rejections"):
        folder.mkdir(parents=True)
    repository = (ROOT, "/workspace/flexpart-gpu", True)

    def container(mounts, command, workdir="/workspace/flexpart-gpu", environment=None):
        return release_container(image["image_id"], mounts, workdir, command, environment)

    subprocess.run(container([repository], ["python3", "-B", "scripts/etex/verify_native_model_levels.py"]),
                   check=True, stdout=subprocess.DEVNULL)
    subprocess.run(container([repository, (meteo, "/meteo", False)], [
        "python3", "-B", "scripts/etex/prepare_native_era5.py", "--native-dir", "fixtures/etex/native-mini",
        "--meteo-dir", "/meteo", "--gpu-dir", "/tmp/unused-candidate-input"]), check=True, stdout=subprocess.DEVNULL)
    weather = tree_hashes(meteo)
    case = provenance.case_manifest_identity(str(ROOT / CASE_PATH))
    case["manifest_path"] = CASE_PATH
    repository_inputs = [selection.manifest_path, ROOT / CASE_PATH, Path(__file__),
                         *(ROOT / name for name in (
                             "scripts/etex/prepare_native_era5.py", "scripts/etex/prepare_flexpart_input_from_npy.py",
                             "scripts/etex/verify_native_model_levels.py", "scripts/corpus/decode_oracle_output.py",
                             "scripts/corpus/inspect_oracle_netcdf.py", "scripts/provenance/run_provenance.py"))]
    # The original writes its user name into the NetCDF history. #323 accepts only a complete
    # entry, but the user of a CI runner is unknown inside the image.
    users = work / "passwd"
    users.write_text(f"oracle:x:{os.getuid()}:{os.getgid()}::/tmp:/bin/sh\n", encoding="utf-8")
    pristine_sha, instrument_sha = digest(metadata), digest(instrument_directory / "build.json")

    def stage(label):
        folder = runs / label
        options = folder / "options"
        shutil.copytree(CONFIG, options)
        (options / "SPECIES").mkdir()
        (folder / "output").mkdir()
        for name, source in UPSTREAM_OPTIONS.items():
            shutil.copyfile(checkout / source, options / name)
        if label.startswith(RELEASE_PREFIX):
            command = with_value((options / "COMMAND").read_text(encoding="utf-8"), "LTURBULENCE", "0")
            (options / "COMMAND").write_text(command, encoding="utf-8", newline="\n")
        (folder / "pathnames").write_text("./options/\n./output/\n/oracle-meteo/\n/oracle-meteo/AVAILABLE\n"
                                          + "=" * 44 + "\n", encoding="utf-8", newline="\n")
        return folder

    def model(folder, target, artifacts, seed):
        settings = dict(profile, **({} if seed is None else {seedable.SEED_ENV: seed}))
        manifest = selection.manifest_path.relative_to(ROOT).as_posix()
        command = container([repository, (meteo, "/oracle-meteo", True), (artifacts, "/oracle-build", True),
                             (users, "/etc/passwd", True), (folder, "/run-case", False),
                             (target, "/evidence", False)],
                            ["bash", "-euc", 'python3 -B "$1" check-runtime-profile --oracle-manifest "$2" '
                             "> /evidence/runtime_profile.json\nexec /oracle-build/FLEXPART", "--",
                             "/workspace/flexpart-gpu/scripts/write_oracle_run_manifest.py",
                             f"/workspace/flexpart-gpu/{manifest}"], "/run-case", settings)
        with (target / "fortran.log").open("wb") as log:
            return subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode

    def source_state():
        return release.verify_release(selection, checkout)

    def inputs_of(folder, instrumented):
        inputs = {f"repository/{path.relative_to(ROOT).as_posix()}": digest(path) for path in repository_inputs}
        inputs.update({f"options/{name}": sha for name, sha in tree_hashes(folder / "options").items()})
        inputs.update({f"meteo/{name}": sha for name, sha in tree_hashes(meteo).items()})
        inputs.update({f"weather-source/{path.name}": digest(path) for path in WEATHER.glob("era5-*")
                       if used_weather(path.name)})
        inputs.update({"pathnames": digest(folder / "pathnames"), "build.json": pristine_sha})
        if instrumented:
            inputs.update({"instrument/build.json": instrument_sha, "instrument/patch": digest(patch),
                           "instrument/contract.json": digest(ROOT / seedable.CONTRACT),
                           "instrument/environment_admission.json": digest(ROOT / ENVIRONMENT_ADMISSION)})
        return {f"{CASE}/{name}": sha for name, sha in inputs.items()}

    def original(label, mode, seed):
        instrumented = mode != "pristine"
        folder, target = stage(label), evidence / label
        (target / "raw").mkdir(parents=True)
        artifacts = (instrument_directory if instrumented else metadata.parent) / "artifacts"
        inputs, before = inputs_of(folder, instrumented), source_state()
        status = model(folder, target, artifacts, seed)
        log = (target / "fortran.log").read_text(encoding="utf-8", errors="replace")
        require(status == 0 and "CONGRATULATIONS" in log, f"the original failed: {target / 'fortran.log'}")
        for path in (folder / "output").iterdir():
            shutil.copyfile(path, target / "raw" / path.name)
        subprocess.run([sys.executable, str(SCRIPTS / "corpus/decode_oracle_output.py"), "--raw-dir",
                        str(target / "raw"), "--releases", str(folder / "options/RELEASES"),
                        "--output", str(target / "oracle_summary.json")], check=True, stdout=subprocess.DEVNULL)
        after = source_state()
        require(before == after and inputs == inputs_of(folder, instrumented), "inputs or source changed during a run")
        executable = (instrument if instrumented else build)["oracle_executable_sha256"]
        require(digest(artifacts / "FLEXPART") == executable, "the executable changed")
        strategy = None
        if instrumented:
            strategy = {"id": contract["strategy"], "version": contract["version"],
                        "contract_sha256": digest(ROOT / seedable.CONTRACT), "patch_sha256": digest(patch),
                        "build_sha256": instrument_sha,
                        "pristine_executable_sha256": build["oracle_executable_sha256"],
                        "applied_state": seedable.verify_applied(log, seed), "requested_env_value": seed}
            atomic_json(target / "stochastic_identity.json", strategy)
        runtime = json.loads((target / "runtime_profile.json").read_bytes())
        require(runtime == validate_runtime_profile(selection.manifest_path, profile), "unqualified runtime")
        kind = provenance.ORACLE_SEEDABLE if instrumented else provenance.ORACLE_PRISTINE
        execution = provenance.build_execution_record(
            role="oracle", case=case, realization=realization(label, mode, seed), oracle_kind=kind,
            oracle_strategy=strategy, oracle_revision=selection.pinned_commit, oracle_executable_sha256=executable,
            oracle_profile=runtime["execution_profile"], cpu_runtime=image["image_id"], inputs_sha256=inputs,
            outputs_sha256={f"{CASE}/{name}": sha for name, sha in tree_hashes(target).items()})
        base = "target/etex/seed-qualification"
        manifest = provenance.create_run_manifest(
            cases=[case], candidate={},
            oracle={"kind": kind, "pinned_commit": selection.pinned_commit, "executable_sha256": executable,
                    "execution_profile": runtime["execution_profile"], "worktree_dirty": False, "strategy": strategy},
            runtime={"cpu_runtime": image["image_id"]}, executions=[execution], base=base,
            run_dir=f"{base}/evidence/{label}",
            notes=["Original-only seed qualification (#362). No ETEX reference and no paired verdict."])
        manifest["execution_receipt"] = {
            "status": "SEED_QUALIFICATION_RUN", "reference_manifest_sha256": selection.manifest_sha256,
            "build_receipt_sha256": pristine_sha, "build_cache_key": identity["cache_key"],
            "source_before": before, "source_after": after, "exit_code": status,
            "executable": "/oracle-build/FLEXPART", "runtime": runtime,
            "instrument_build_sha256": instrument_sha if instrumented else None,
            "environment": selection.environment}
        require_run_reference(selection, manifest)
        provenance.verify_manifest_integrity(manifest)
        atomic_json(target / "run_manifest.json", manifest)

    campaign = labels(contract)
    for label, (mode, seed) in campaign.items():
        original(label, mode, seed)
        print(f"completed {label}", flush=True)
    for index, value in enumerate(INVALID, 1):
        folder, target = stage(f"reject-{index}"), work / "rejected" / str(index)
        target.mkdir(parents=True)
        status = model(folder, target, instrument_directory / "artifacts", value)
        shutil.copyfile(target / "fortran.log", evidence / f"rejections/{index}.log")
        atomic_json(evidence / f"rejections/{index}.json", {
            "requested": value, "exit_code": status, "instrument_build_sha256": instrument_sha,
            "log_sha256": digest(target / "fortran.log")})
    paths = {f"/runs/{label}/raw/{path.name}": (label, path.name)
             for label in campaign for path in (evidence / label / "raw").glob("*.nc")}
    inspected = json.loads(subprocess.check_output(container(
        [repository, (evidence, "/runs", True)],
        ["python3", "-B", "scripts/corpus/inspect_oracle_netcdf.py", *paths])))
    for label in campaign:
        atomic_json(evidence / f"{label}.netcdf.json",
                    {name: inspected[path] for path, (owner, name) in paths.items() if owner == label})
    particle, = (path for path, (owner, name) in paths.items()
                 if owner == RELEASE_PREFIX + "pristine" and name.startswith("partoutput_"))
    atomic_json(evidence / "release-heights.json", json.loads(subprocess.check_output(container(
        [repository, (evidence, "/runs", True)],
        ["python3", "-B", "scripts/etex/seed_qualification.py", "heights", particle]))))
    seedable.validate_instrument(instrument_directory, instrument["identity"], build)
    return {
        "schema": SCHEMA, "issue": 362, "case": CASE,
        "scope": "Original-only stochastic identity. No ETEX reference, parity or statistical independence.",
        "repository": git_state(ROOT), "pinned_commit": selection.pinned_commit,
        "environment": selection.environment, "reference_manifest_sha256": selection.manifest_sha256,
        "docker_image_id": image["image_id"], "docker_image_reference": image["reference"],
        "contract_sha256": digest(ROOT / seedable.CONTRACT), "patch_sha256": digest(patch),
        "environment_admission_sha256": digest(ROOT / ENVIRONMENT_ADMISSION),
        "pristine": {"build_sha256": pristine_sha, "executable_sha256": build["oracle_executable_sha256"]},
        "instrument": {"build_sha256": instrument_sha,
                       "executable_sha256": instrument["oracle_executable_sha256"]},
        "weather_sha256": weather, "call_sites": sites,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="execute the campaign and write a new proof directory")
    run.add_argument("--build-status", type=Path, required=True)
    run.add_argument("--work", type=Path, required=True, help="new scratch directory")
    run.add_argument("--output", type=Path, required=True, help="new proof directory")
    commands.add_parser("verify", help="derive the committed decision again, offline")
    commands.add_parser("require-admitted", help="fail unless the case is admitted")
    commands.add_parser("heights").add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command == "heights":
        print(json.dumps(read_heights(args.path)))
        return
    if args.command == "run":
        require(not args.output.exists() and not args.work.exists(), "refusing to overwrite existing evidence")
        record = json.loads(RECORD.read_bytes())
        check_record(record)
        work = args.work.resolve()
        report = execute(work, args.build_status, record)
        report["result"] = derive(work / "evidence", record, expected_bindings(report), report["call_sites"])
        args.output.mkdir(parents=True)
        write_archive(work / "evidence", args.output / "evidence.zip")
        report["evidence_sha256"] = digest(args.output / "evidence.zip")
        (args.output / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    else:
        report = require_admitted() if args.command == "require-admitted" else verify()
    result = {key: report["result"][key] for key in ("decision", "criteria", "uncontrolled_consumers")}
    print(json.dumps({"state": "EVIDENCE_VERIFIED", **result}, indent=1))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, zipfile.BadZipFile) as error:
        print(json.dumps({"state": "BLOCKED", "reason": str(error)}), file=sys.stderr)
        raise SystemExit(1) from error
