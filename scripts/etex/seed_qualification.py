#!/usr/bin/env python3
"""Qualify or reject a seed instrument version for the ETEX-MINI-013 release.

Version 1 is the unchanged #323 instrument, which #362 rejects for this release.
Version 2 (#444) also derives the seed of the release positions from the identity.

``run`` executes the finite #323 campaign with the corrected ETEX mini configuration:
pristine controls, the instrument default, the prescribed identities, repetitions of
one identity and the rejected spellings. A second series switches the turbulence off
(``LTURBULENCE=0``). There the release position is the only remaining random input,
so it shows whether an identity reaches the release draws. Version 2 repeats the first
series with the point release WIND-UNI-002 and adds runs of the previous instrument.

``verify`` derives the result again from the committed evidence, offline.
``require-admitted`` fails unless the admission record of the version admits the case.

This is original-only stochastic identity evidence. It is no ETEX reference (#363),
no input equivalence, no parity and no statement of statistical independence.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
from dataclasses import dataclass
from functools import lru_cache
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
# The campaign of each instrument version: issue, admission record, proof directory.
CAMPAIGNS = {
    1: (362, RECORD, PROOF),
    2: (444, ROOT / "docs/corpus-stochastic-admission-etex-11.2-v2.json",
        ROOT / "fixtures/corpus/proofs/etex-seed-qualification-v2"),
}
POINT_CASE = "WIND-UNI-002"
POINT_FIXTURE = ROOT / "fixtures/corpus/fortran" / POINT_CASE
# Files of the fixture that describe the weather and are no options.
POINT_DESCRIPTIONS = {"METEO_ARGS.txt", "METEO.txt", "INPUT_DERIVATION.json"}
SPECIES = "SPECIES/SPECIES_024"
UPSTREAM_OPTIONS = {"PARTOPTIONS": "options/PARTOPTIONS", "IGBP_int1.dat": "options/IGBP_int1.dat",
                    "sfcdata.t": "options/sfcdata.t", "sfcdepo.t": "options/sfcdepo.t",
                    SPECIES: "examples/Tracer/SPECIES/SPECIES_024"}
# The spellings that #323 requires the instrument to reject.
INVALID = ("0", "81", "abc", "01", " 1", "1 ", "", "-1", "+1", "1000000001")
RELEASE_PREFIX = "release-"
POINT_PREFIX = "wind-"
# Runs of the previous instrument version inside a later campaign.
PREVIOUS = "previous-"
# Switches that keep the other random consumers of the call surface inactive.
REQUIRED_SWITCHES = {"IPIN": 0, "MDOMAINFILL": 0, "CBLFLAG": 0, "LCONVECTION": 0, "LTURBULENCE_MESO": 0,
                     "LDIRECT": 1, "LSYNCTIME": SYNC_S}
GRID_FILES = {CASE: 4, POINT_CASE: 2}
POINT_SYNC_S = 300
POINT_RELEASE = {"start_s": 0, "end_s": 0, "particles": 1000, "mass_kg": 1.0}
RELEASE_END_S = 47 * SYNC_S
# releaseparticles draws x, y, the uncertainty class and z for each particle.
RELEASE_DRAWS = 4
# initialise_mod.f90:110, a saved local variable. Only instrument version 2 offsets it.
RELEASE_SEED = -7
RELEASE_BOTTOM_M, RELEASE_DEPTH_M = 5.0, 10.0
# The particle file is bound by its hash and its logical NetCDF inventory only.
OMITTED = re.compile(r"raw/partoutput_\d{14}_init\.nc")
RANDOM_CALL = re.compile(r"\b(?:ran1|ran3|gasdev1?|rannumb|iseed[12])\s*\(|\brandom_(?:number|seed|init)\b", re.I)
# The generators and the storage of their tables are no consumers.
GENERATOR_FILES = {"random_mod.f90", "com_mod.f90"}


@dataclass(frozen=True)
class Plan:
    """What one campaign runs and how its #53 receipts describe the runs.

    The defaults are those of the qualification. The original reference (#363) executes
    its own runs of the successor case with the same steps and the admission ``gate``.
    """

    runs: dict
    note: str
    case: str = CASE
    status: str = "SEED_QUALIFICATION_RUN"
    base: str = "target/etex/seed-qualification"
    inputs: tuple = ()
    gate: object = None
    controls: bool = True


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
    point = {POINT_PREFIX + name: run for name, run in runs.items()}
    runs.update({RELEASE_PREFIX + name: runs[name] for name in ("pristine", "default", *identities)})
    if contract["version"] > 1:
        runs.update(point)
        runs.update({prefix + PREVIOUS + first: ("identity", first) for prefix in (RELEASE_PREFIX, POINT_PREFIX)})
    return runs


def case_of(label):
    """Name the case that a run of the campaign executes."""
    return POINT_CASE if label.startswith(POINT_PREFIX) else CASE


def version_of(label, version):
    """Name the instrument version that a run of the campaign executes."""
    return version - 1 if PREVIOUS in label else version


def case_inputs(record, case):
    """Version 1 covers one case. Later records name the inputs of each case."""
    return record["inputs"] if record["schema"] == RECORD_SCHEMA else record["inputs"][case]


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


@lru_cache(maxsize=None)
def release_heights(count, seed=RELEASE_SEED):
    """Heights that releaseparticles draws with one ran1 seed."""
    stream = ran1_stream(seed)
    draws = [[next(stream) for _ in range(RELEASE_DRAWS)] for _ in range(count)]
    return tuple(RELEASE_BOTTOM_M + RELEASE_DEPTH_M * row[-1] for row in draws)


def batches(log):
    """Particle index ranges of the release steps, from the native spawn counts."""
    ends = [count for _, count in sorted(spawned(log).items())]
    return [(start, end) for start, end in zip([0, *ends], ends) if end > start]


def follows_stream(heights, log, seed=RELEASE_SEED):
    """Without turbulence the native heights keep the order of the ran1 draws of one seed."""
    drawn = release_heights(len(heights), seed)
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

    selection, case = bindings["selection"], case_of(label)
    name = bindings.get("etex_case", CASE) if case == CASE else case
    version = version_of(label, bindings["version"])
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
    build = bindings["pristine" if not instrumented else "previous" if PREVIOUS in label else "instrument"]
    require(execution["case_id"] == name and execution["role"] == "oracle"
            and execution["case_manifest_sha256"] == bindings["case_sha256"][name]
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
    outputs = {path.removeprefix(f"{name}/"): sha for path, sha in execution["outputs_sha256"].items()}
    files = tree_hashes(folder)
    del files["run_manifest.json"]
    omitted = {path: sha for path, sha in outputs.items() if OMITTED.fullmatch(path) and path not in files}
    netcdf = json.loads((folder.parent / f"{label}.netcdf.json").read_bytes())
    require({**files, **omitted} == outputs, f"{label}: native output is missing, stale or changed")
    raw = {name.removeprefix("raw/"): sha for name, sha in outputs.items() if name.startswith("raw/")}
    decoded = json.loads((folder / "oracle_summary.json").read_bytes())
    require(decoded["status"] == "ORACLE_DECODED_NO_PARITY_VERDICT" and decoded["raw_sha256"] == raw
            and set(netcdf) == {name for name in raw if name.endswith(".nc")} and len(netcdf) == 2
            and len([name for name in raw if name.startswith("grid_conc_")]) == GRID_FILES[case],
            f"{label}: incomplete native or decoded output")
    log = (folder / "fortran.log").read_text(encoding="utf-8", errors="replace")
    require("CONGRATULATIONS" in log and selection.pinned_commit in log, f"{label}: original did not complete")
    if instrumented:
        strategy = json.loads((folder / "stochastic_identity.json").read_bytes())
        contract = ROOT / seedable.INSTRUMENTS[version].contract
        require(strategy == execution["oracle_strategy"] and strategy["requested_env_value"] == seed
                and strategy["version"] == version and strategy["contract_sha256"] == digest(contract)
                and strategy["applied_state"] == seedable.verify_applied(log, seed, version),
                f"{label}: applied identity differs from the request")
    else:
        require(execution["oracle_strategy"] is None and seedable.INITIAL_STATE_MARKER not in log,
                f"{label}: instrument reported as pristine")
    inputs = {path.removeprefix(f"{name}/"): sha for path, sha in execution["inputs_sha256"].items()}
    return {"raw": raw, "decoded": decoded, "netcdf": netcdf, "log": log, "inputs": inputs, "folder": folder,
            "receipt": receipt}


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


def observe_point_release(run):
    """The point release has no extent, so its release draws cannot change the result."""
    raw = run["folder"] / "raw"
    switches = command_switches((raw / "COMMAND.namelist").read_text(encoding="utf-8"))
    expected = {**REQUIRED_SWITCHES, "LTURBULENCE": 1, "LSYNCTIME": POINT_SYNC_S}
    require({key: switches.get(key) for key in expected} == expected, "resolved COMMAND switches differ")
    header = io_fortran.read_release_header(raw / "header_txt_releases")
    require(header == POINT_RELEASE, "unexpected native point release")
    return header


def logically_equal(left, right):
    """Compare all native values; only the NetCDF history attribute is excluded, as in #323."""
    import audit_oracle_stochastic_11_2 as qualification

    return qualification.differences(left, right)["logical_values_identical"]


def compare_series(runs, contract):
    """Apply the #323 criteria to the default, the identities and the repetitions of one case."""
    def equal(left, right):
        return logically_equal(runs[left], runs[right])

    identities = [str(value) for value in contract["prescribed_identities"]]
    first = str(contract["repeatability_identity"])
    realizations = ["default", *identities]
    grids = {name: json.dumps({key: sha for key, sha in runs[name]["raw"].items() if key.startswith("grid_conc_")},
                              sort_keys=True) for name in realizations}
    pairs = [(left, right) for index, left in enumerate(realizations) for right in realizations[index + 1:]]
    return {
        "pristine_repeats": all(equal("pristine", name) for name in runs if name.startswith("pristine-")),
        "default_equals_pristine": equal("pristine", "default"),
        "same_identity_repeats": all(equal(first, name) for name in runs if name.startswith(f"{first}-")),
        "distinct_concentration_sets": len(set(grids.values())),
        "realizations": len(realizations),
        "realizations_distinct": not any(equal(left, right) for left, right in pairs),
    }


def series(runs, prefix):
    """Select the runs of one series and drop its prefix."""
    return {label.removeprefix(prefix): run for label, run in runs.items() if label.startswith(prefix)}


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


def bound_heights(evidence, label, run, heights):
    """The particle file is not archived, but its inventory binds the exact heights."""
    particle_file, = (name for name in run["netcdf"] if name.startswith("partoutput_"))
    require(len(heights) == PARTICLES
            and hashlib.sha256(struct.pack(f"<{PARTICLES}f", *heights)).hexdigest()
            == run["netcdf"][particle_file]["variables"]["z"]["values_sha256"],
            f"release heights differ from the native particle file: {label}")
    return heights


def audit_inputs(label, run, record):
    """The original must have consumed exactly the admitted options and weather sources."""
    admitted = case_inputs(record, case_of(label))
    options = dict(admitted["options_sha256"])
    if label.startswith(RELEASE_PREFIX):
        options["COMMAND"] = admitted["release_control_command_sha256"]
    consumed = {name.removeprefix("options/"): sha for name, sha in run["inputs"].items()
                if name.startswith("options/")}
    weather = {name.removeprefix("weather-source/"): sha for name, sha in run["inputs"].items()
               if name.startswith("weather-source/")}
    require(consumed == options and weather == admitted["weather_source_sha256"],
            f"{label}: consumed inputs differ from the admission record")


def load_campaign(evidence, record, bindings, contract, extra):
    """Load every run and check its inputs and the release that the original resolved."""
    campaign = labels(contract)
    names = {path.name for path in evidence.iterdir()}
    require(names == {*campaign, *(f"{name}.netcdf.json" for name in campaign), "rejections", extra},
            "missing or unregistered run")
    runs = {label: load_run(evidence / label, label, mode, seed, bindings)
            for label, (mode, seed) in campaign.items()}
    releases = {}
    for label, run in runs.items():
        control, case = label.startswith(RELEASE_PREFIX), case_of(label)
        audit_inputs(label, run, record)
        prepared = {name: sha for name, sha in run["inputs"].items() if name.startswith("meteo/")}
        first = runs[POINT_PREFIX + "pristine" if case == POINT_CASE else "pristine"]
        require(len(prepared) == (4 if case == POINT_CASE else 7)
                and prepared == {name: sha for name, sha in first["inputs"].items() if name.startswith("meteo/")},
                f"{label}: prepared weather differs between the runs")
        release = observe_point_release(run) if case == POINT_CASE else observe_release(run, not control)
        require(releases.setdefault(case, release) == release, "the resolved release differs between the runs")
    return runs, releases


def derive(evidence, record, bindings, sites):
    """Derive all results and the decision from one evidence directory."""
    import oracle_seedable_release as seedable

    contract, _ = seedable.contract(ROOT, bindings["selection"], bindings["version"])
    audit_surface(record["rng_call_surface"], sites)
    conclude = conclude_unchanged_instrument if bindings["version"] == 1 else conclude_release_instrument
    observed, criteria = conclude(evidence, record, bindings, contract)
    return {"observed": observed, "criteria": criteria,
            "uncontrolled_consumers": uncontrolled(record["rng_call_surface"]),
            "decision": "ADMITTED" if all(criteria.values()) else "REJECTED"}


def conclude_unchanged_instrument(evidence, record, bindings, contract):
    """The #362 campaign: one case and one height sample, because all runs share it."""
    runs, releases = load_campaign(evidence, record, bindings, contract, "release-heights.json")
    observed = compare_series(runs, contract)
    controls = list(series(runs, RELEASE_PREFIX).values())
    observed["release_control_runs"] = len(controls)
    observed["release_equal_for_all_identities"] = all(logically_equal(controls[0], run) for run in controls[1:])
    control = RELEASE_PREFIX + "pristine"
    heights = bound_heights(evidence, control, runs[control],
                            json.loads((evidence / "release-heights.json").read_bytes()))
    observed["release_heights_distinct"] = len(set(heights)) > PARTICLES // 2
    observed["release_heights_follow_fixed_ran1_stream"] = follows_stream(heights, runs[control]["log"])
    observed["rejected_spellings"] = audit_rejections(evidence / "rejections", bindings)
    observed["resolved_release"] = releases[CASE]
    unfollowed = uncontrolled(record["rng_call_surface"])
    # The source analysis and the native control must agree, whatever the decision is.
    require(bool(unfollowed) == (observed["release_equal_for_all_identities"]
                                 and observed["release_heights_distinct"]),
            "source analysis and release control disagree")
    return observed, {
        "logical_repeatability": observed["pristine_repeats"] and observed["same_identity_repeats"],
        "default_equals_pristine": observed["default_equals_pristine"],
        "distinct_realizations": observed["realizations_distinct"],
        "invalid_identities_rejected": observed["rejected_spellings"] == len(INVALID),
        "every_effective_random_draw_follows_the_identity": not unfollowed,
    }


def observe_release_control(evidence, runs, contract):
    """Without turbulence, compare the native release of each run with the ran1 stream of its seed."""
    import oracle_seedable_release as seedable

    control = series(runs, RELEASE_PREFIX)
    previous, = (name for name in control if name.startswith(PREVIOUS))
    identities = [str(value) for value in contract["prescribed_identities"]]
    seeds = {"pristine": RELEASE_SEED, previous: RELEASE_SEED}
    seeds.update({name: seedable.requested_state(None if name == "default" else name, 2)["release_idummy"]
                  for name in ("default", *identities)})
    require(set(seeds) == set(control), "missing or unregistered release control")
    require({path.name for path in (evidence / "release-heights").iterdir()}
            == {f"{RELEASE_PREFIX}{name}.f32" for name in control}, "missing or unregistered release heights")
    followed = {}
    for name, run in control.items():
        label = RELEASE_PREFIX + name
        content = (evidence / f"release-heights/{label}.f32").read_bytes()
        require(len(content) == 4 * PARTICLES, f"incomplete release heights: {label}")
        heights = bound_heights(evidence, label, run, struct.unpack(f"<{PARTICLES}f", content))
        followed[name] = [seed for seed in sorted(set(seeds.values()), reverse=True)
                          if follows_stream(heights, run["log"], seed)]
    realizations = ["default", *identities]
    return {
        "runs": len(control),
        "default_equals_pristine": logically_equal(control["pristine"], control["default"]),
        "realizations_distinct": not any(
            logically_equal(control[left], control[right])
            for index, left in enumerate(realizations) for right in realizations[index + 1:]),
        "previous_instrument_equals_pristine": logically_equal(control["pristine"], control[previous]),
        "ran1_seeds_that_match_the_native_height_order": followed,
        "heights_follow_only_the_applied_seed": followed == {name: [seed] for name, seed in seeds.items()},
    }


def conclude_release_instrument(evidence, record, bindings, contract):
    """The #444 campaign: both cases, and a release that must follow the identity."""
    runs, releases = load_campaign(evidence, record, bindings, contract, "release-heights")
    point = series(runs, POINT_PREFIX)
    first = str(contract["repeatability_identity"])
    observed = {CASE: compare_series(runs, contract), POINT_CASE: compare_series(point, contract),
                "release_control": observe_release_control(evidence, runs, contract)}
    # A point release has no random position, so both versions must give the same realization.
    observed[POINT_CASE]["equals_previous_instrument"] = logically_equal(point[first], point[PREVIOUS + first])
    observed["rejected_spellings"] = audit_rejections(evidence / "rejections", bindings)
    observed["resolved_release"] = releases
    control, cases = observed["release_control"], (observed[CASE], observed[POINT_CASE])
    unfollowed = uncontrolled(record["rng_call_surface"])
    follows = control["realizations_distinct"] and control["heights_follow_only_the_applied_seed"]
    require(bool(unfollowed) != follows, "source analysis and release control disagree")
    return observed, {
        "logical_repeatability": all(case["pristine_repeats"] and case["same_identity_repeats"] for case in cases),
        "default_equals_pristine": all(case["default_equals_pristine"] for case in (*cases, control)),
        "distinct_realizations": all(case["realizations_distinct"] for case in cases),
        "invalid_identities_rejected": observed["rejected_spellings"] == len(INVALID),
        "release_heights_follow_the_identity": follows,
        "unrelated_draws_unchanged": observed[POINT_CASE]["equals_previous_instrument"],
        "every_effective_random_draw_follows_the_identity": not unfollowed,
    }


def expected_bindings(report, previous=True):
    """Bind the evidence to the active reference, the #413 admission and the case.

    Only a qualification also runs the ``previous`` instrument version.
    """
    from oracle_ci_images import load_lock
    from oracle_environment import committed_build
    from oracle_reference import resolve_reference
    import oracle_seedable_release as seedable
    from write_oracle_run_manifest import ENVIRONMENT_ADMISSIONS, provenance, require_instrument_environment

    selection = resolve_reference(root=ROOT)
    version = report.get("instrument_version", 1)
    require_instrument_environment(ROOT, selection, version=version)
    admission_path = ROOT / ENVIRONMENT_ADMISSIONS[version][0]
    admission = json.loads(admission_path.read_bytes())
    build = json.loads(committed_build(selection.environment).read_bytes())
    image = load_lock(ROOT, selection.environment)["images"]["fortran"]
    # Classic Docker reports the config digest, containerd can report the manifest digest.
    image_ids = {image["config_id"], image["reference"].rsplit("@", 1)[1]}
    require(report["pinned_commit"] == selection.pinned_commit and report["environment"] == selection.environment
            and report["reference_manifest_sha256"] == selection.manifest_sha256
            and report["contract_sha256"] == digest(ROOT / seedable.INSTRUMENTS[version].contract)
            and report["patch_sha256"] == admission["patch_sha256"]
            and report["environment_admission_sha256"] == digest(admission_path),
            "evidence belongs to another reference or instrument contract")
    require(report["pristine"]["executable_sha256"] == build["oracle_executable_sha256"]
            and report["instrument"]["executable_sha256"] == admission["instrument_executable_sha256"]
            and report["docker_image_reference"] == image["reference"]
            and report["docker_image_id"] in image_ids,
            "evidence belongs to another executable or toolchain image")
    if version > 1 and previous:
        require_instrument_environment(ROOT, selection, version=version - 1)
        previous = json.loads((ROOT / ENVIRONMENT_ADMISSIONS[version - 1][0]).read_bytes())
        require(report["previous_instrument"]["executable_sha256"] == previous["instrument_executable_sha256"],
                "evidence belongs to another previous instrument")
    return {"selection": selection, "version": version, "pristine": report["pristine"],
            "instrument": report["instrument"], "previous": report.get("previous_instrument"),
            "image": report["docker_image_id"],
            "case_sha256": {case: provenance.case_manifest_identity(str(case_manifest(case)))["case_manifest_sha256"]
                            for case in GRID_FILES}}


def case_manifest(case):
    return ROOT / f"fixtures/corpus/cases/{case}.json"


def input_identity():
    """Hashes of the corrected configuration and the native weather in this checkout."""
    configuration = {path.name: digest(path) for path in sorted(CONFIG.iterdir())}
    command = (CONFIG / "COMMAND").read_text(encoding="utf-8")
    control = with_value(command, "LTURBULENCE", "0")
    return configuration, hashlib.sha256(control.encode()).hexdigest(), native_sources()


def point_sources():
    """Hash the generator, its arguments and the profile, independent of the checkout line ends."""
    import oracle_release_build as release

    arguments = (POINT_FIXTURE / "METEO_ARGS.txt").read_text(encoding="utf-8").split()
    paths = (ROOT / "scripts/generate_synthetic_grib.py", POINT_FIXTURE / "METEO_ARGS.txt",
             ROOT / arguments[arguments.index("--profile") + 1])
    return {path.name: release.text_sha256(path) for path in paths}


def native_sources():
    """Hash the native ERA5 files that the campaign prepares."""
    return {path.name: digest(path) for path in sorted(WEATHER.glob("era5-*")) if used_weather(path.name)}


def point_options():
    """The option files of the point-release fixture."""
    return {path.relative_to(POINT_FIXTURE).as_posix(): path for path in sorted(POINT_FIXTURE.rglob("*"))
            if path.is_file() and path.name not in POINT_DESCRIPTIONS}


def used_weather(name):
    """prepare_native_era5.py reads the model levels, eta velocity and surface fields."""
    return name.endswith(("-ml.grib", "-etadot.grib")) or name.startswith("era5-surface-")


def record_version(record):
    """The schema of a record names its instrument version."""
    versions = {RECORD_SCHEMA.replace(".v1", f".v{version}"): version for version in CAMPAIGNS}
    require(record["schema"] in versions and record["case"] == CASE, "unknown admission record")
    return versions[record["schema"]]


def check_record(record):
    """The record must describe the current corrected configuration and one instrument version."""
    import oracle_seedable_release as seedable

    version = record_version(record)
    configuration, control, weather = input_identity()
    inputs = case_inputs(record, CASE)
    require(record["contract_sha256"] == digest(ROOT / seedable.INSTRUMENTS[version].contract),
            "admission of another seed contract")
    require({name: inputs["options_sha256"].get(name) for name in configuration} == configuration
            and set(inputs["options_sha256"]) == {*configuration, *UPSTREAM_OPTIONS}
            and inputs["release_control_command_sha256"] == control
            and inputs["weather_source_sha256"] == weather
            and inputs["case_manifest_file_sha256"] == digest(ROOT / CASE_PATH),
            "the ETEX configuration differs from the admission record")
    if version > 1:
        check_successor_record(record, version)


def check_successor_record(record, version):
    """Later records also bind the point release, the previous record and the limits of the claim."""
    import oracle_seedable_release as seedable

    contract = json.loads((ROOT / seedable.INSTRUMENTS[version].contract).read_bytes())
    _, previous, _ = CAMPAIGNS[version - 1]
    require(record["instrument"] == {"strategy": contract["strategy"], "version": version,
                                     "contract": seedable.INSTRUMENTS[version].contract,
                                     "patch": contract["validation_patch"]["file"]},
            "admission of another instrument")
    require(record["identities"] == {"minimum": contract["canonical_identity"]["minimum"],
                                     "maximum": contract["canonical_identity"]["maximum"],
                                     "executed": contract["prescribed_identities"]},
            "admission of other identities")
    require(record["predecessor"] == {"record": previous.relative_to(ROOT).as_posix(), "sha256": digest(previous),
                                      "decision": json.loads(previous.read_bytes())["decision"]},
            "the previous admission record changed")
    require(record["claims"]["statistical_independence"] == "NOT_DEMONSTRATED",
            "the campaign cannot demonstrate statistical independence")
    inputs = case_inputs(record, POINT_CASE)
    options = {name: digest(path) for name, path in point_options().items()}
    require({name: inputs["options_sha256"].get(name) for name in options} == options
            and set(inputs["options_sha256"]) == {*options, *(set(UPSTREAM_OPTIONS) - {SPECIES})}
            and inputs["weather_source_sha256"] == point_sources()
            and inputs["case_manifest_file_sha256"] == digest(case_manifest(POINT_CASE)),
            "the point-release configuration differs from the admission record")


def verify(record=None, proof=None, version=1):
    """Check the record and derive the committed decision again."""
    _, path, committed = CAMPAIGNS[version]
    record = json.loads(path.read_bytes()) if record is None else record
    require(record_version(record) == version, "admission record of another instrument version")
    check_record(record)
    proof = committed if proof is None else proof
    report = json.loads((proof / "report.json").read_bytes())
    archive = proof / "evidence.zip"
    require(report["schema"] == SCHEMA.replace(".v1", f".v{version}")
            and report.get("instrument_version", 1) == version, "evidence of another instrument version")
    require(report["evidence_sha256"] == digest(archive), "evidence archive changed")
    require(record["evidence"] == {"report": (committed / "report.json").relative_to(ROOT).as_posix(),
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


def require_admitted(record=None, proof=None, version=1, identity=None):
    """Gate of every seeded ETEX original: only a proven ADMITTED decision passes.

    ``identity`` is the requested spelling; without it the instrument default is meant.
    """
    import oracle_seedable_release as seedable

    seedable.requested_state(identity, version)
    report = verify(record, proof, version)
    require(report["result"]["decision"] == "ADMITTED",
            f"{CASE} is not admitted for seed instrument version {version}: "
            f"{report['result']['uncontrolled_consumers']}")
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


def write_release_heights(evidence, paths, version, inspect):
    """Read the native release heights of the runs without turbulence."""
    particles = {owner: path for path, (owner, name) in paths.items()
                 if owner.startswith(RELEASE_PREFIX) and name.startswith("partoutput_")}
    heights = json.loads(inspect(["python3", "-B", "scripts/etex/seed_qualification.py", "heights",
                                  *particles.values()]))
    if version == 1:
        path = evidence / "release-heights.json"
        path.write_text(json.dumps(heights[particles[RELEASE_PREFIX + "pristine"]]), encoding="utf-8")
        return
    (evidence / "release-heights").mkdir()
    for label, path in particles.items():
        (evidence / f"release-heights/{label}.f32").write_bytes(struct.pack(f"<{PARTICLES}f", *heights[path]))


def execute(work, build_status, record, jobs, plan=None):
    """Run the complete campaign with the verified original and instrument builds."""
    import oracle_release_build as release
    import oracle_seedable_release as seedable
    from oracle_ci_images import locked_image
    from oracle_reference import require_run_reference, resolve_reference
    from write_oracle_run_manifest import (ENVIRONMENT_ADMISSIONS, atomic_json, git_state, provenance,
                                           qualified_meteo, release_container, require_instrument_environment,
                                           tree_hashes, validate_runtime_profile)

    selection, version = resolve_reference(root=ROOT), record_version(record)
    contract, patch = seedable.contract(ROOT, selection, version)
    checkout = release.selected_checkout(ROOT, selection, None)
    metadata = Path(json.loads(build_status.read_bytes())["metadata"])
    build = json.loads(metadata.read_bytes())
    image = locked_image(ROOT, "fortran", pull=False, environment=selection.environment)
    identity = release.release_identity(ROOT, selection, checkout, image,
                                        release.toolchain_identity(image["image_id"]))
    require(build["identity"] == identity and release.valid_release(metadata.parent, identity),
            "the build is not the verified original")
    if plan is None:
        plan = Plan(labels(contract), f"Original-only seed qualification (#{CAMPAIGNS[version][0]}). "
                                      "No ETEX reference and no paired verdict.")
    campaign = plan.runs
    instruments = {}
    for number in sorted({version_of(label, version) for label in campaign}):
        require_instrument_environment(ROOT, selection, metadata, build, version=number)
        directory, built = seedable.build_instrument(ROOT, selection, checkout, metadata, build, number)
        require_instrument_environment(ROOT, selection, metadata, build, built, version=number)
        contract_path = ROOT / seedable.INSTRUMENTS[number].contract
        instruments[number] = {
            "directory": directory, "record": built, "build_sha256": digest(directory / "build.json"),
            "contract_sha256": digest(contract_path),
            "patch_sha256": digest(seedable.contract(ROOT, selection, number)[1]),
            "admission_sha256": digest(ROOT / ENVIRONMENT_ADMISSIONS[number][0])}
    profile = json.loads(selection.manifest_path.read_bytes())["execution_profile"]["runtime_environment"]
    sites = call_sites(checkout / "src")
    audit_surface(record["rng_call_surface"], sites)

    evidence, runs, meteo = work / "evidence", work / "runs", work / "meteo"
    for folder in (evidence, runs, meteo):
        folder.mkdir(parents=True)
    repository = (ROOT, "/workspace/flexpart-gpu", True)

    def container(mounts, command, workdir="/workspace/flexpart-gpu", environment=None):
        return release_container(image["image_id"], mounts, workdir, command, environment)

    # Many small reads through a desktop bind mount are slow, so the container reads local copies.
    subprocess.run(container([repository, (meteo, "/meteo", False)], ["bash", "-euc", """
mkdir -p /tmp/repository/fixtures/etex /tmp/meteo
cp -r scripts /tmp/repository/
cp -r fixtures/etex/native-mini /tmp/repository/fixtures/etex/
cd /tmp/repository
python3 -B scripts/etex/verify_native_model_levels.py
python3 -B scripts/etex/prepare_native_era5.py --native-dir fixtures/etex/native-mini \\
    --meteo-dir /tmp/meteo --gpu-dir /tmp/unused-candidate-input
cp /tmp/meteo/* /meteo/
"""]), check=True, stdout=subprocess.DEVNULL)
    prepared = {CASE: meteo}
    if POINT_CASE in map(case_of, campaign):
        prepared[POINT_CASE], _ = qualified_meteo(ROOT, POINT_FIXTURE, image["image_id"], selection.environment)
    weather = {case: tree_hashes(folder) for case, folder in prepared.items()}
    sources = {CASE: native_sources, POINT_CASE: point_sources}
    cases = {}
    for name in prepared:
        path = case_manifest(plan.case if name == CASE else name)
        cases[name] = provenance.case_manifest_identity(str(path))
        cases[name]["manifest_path"] = path.relative_to(ROOT).as_posix()
    repository_inputs = [selection.manifest_path, Path(__file__), ROOT / "scripts/oracle_seedable_release.py",
                         *(ROOT / name for name in (
                             "scripts/etex/prepare_native_era5.py", "scripts/etex/prepare_flexpart_input_from_npy.py",
                             "scripts/etex/verify_native_model_levels.py", "scripts/corpus/decode_oracle_output.py",
                             "scripts/corpus/inspect_oracle_netcdf.py", "scripts/provenance/run_provenance.py",
                             *plan.inputs))]
    # The original writes its user name into the NetCDF history. #323 accepts only a complete
    # entry, but the user of a CI runner is unknown inside the image. Windows runs as root.
    users = []
    if hasattr(os, "getuid"):
        (work / "passwd").write_text(f"oracle:x:{os.getuid()}:{os.getgid()}::/tmp:/bin/sh\n", encoding="utf-8")
        users = [(work / "passwd", "/etc/passwd", True)]
    pristine_sha = digest(metadata)

    def stage(label):
        folder = runs / label
        options = folder / "options"
        (options / "SPECIES").mkdir(parents=True)
        (folder / "output").mkdir()
        configuration = {path.name: path for path in CONFIG.iterdir()}
        upstream = dict(UPSTREAM_OPTIONS)
        if case_of(label) == POINT_CASE:
            configuration = point_options()
            del upstream[SPECIES]
        configuration.update({name: checkout / source for name, source in upstream.items()})
        for name, source in configuration.items():
            shutil.copyfile(source, options / name)
        if label.startswith(RELEASE_PREFIX):
            command = with_value((options / "COMMAND").read_text(encoding="utf-8"), "LTURBULENCE", "0")
            (options / "COMMAND").write_text(command, encoding="utf-8", newline="\n")
        (folder / "pathnames").write_text("./options/\n./output/\n/tmp/oracle-meteo/\n/tmp/oracle-meteo/AVAILABLE\n"
                                          + "=" * 44 + "\n", encoding="utf-8", newline="\n")
        return folder

    def model(case, folder, target, artifacts, seed):
        settings = dict(profile, **({} if seed is None else {seedable.SEED_ENV: seed}))
        manifest = selection.manifest_path.relative_to(ROOT).as_posix()
        command = container([repository, (prepared[case], "/oracle-meteo", True),
                             (artifacts, "/oracle-build", True), *users, (folder, "/run-case", False),
                             (target, "/evidence", False)],
                            ["bash", "-euc", 'python3 -B "$1" check-runtime-profile --oracle-manifest "$2" '
                             "> /evidence/runtime_profile.json\ncp -r /oracle-meteo /tmp/oracle-meteo\n"
                             "exec /oracle-build/FLEXPART", "--",
                             "/workspace/flexpart-gpu/scripts/write_oracle_run_manifest.py",
                             f"/workspace/flexpart-gpu/{manifest}"], "/run-case", settings)
        with (target / "fortran.log").open("wb") as log:
            return subprocess.run(command, stdout=log, stderr=subprocess.STDOUT).returncode

    def source_state():
        return release.verify_release(selection, checkout)

    def inputs_of(case, folder, instrument):
        inputs = {f"repository/{path.relative_to(ROOT).as_posix()}": digest(path)
                  for path in (*repository_inputs, ROOT / cases[case]["manifest_path"])}
        inputs.update({f"options/{name}": sha for name, sha in tree_hashes(folder / "options").items()})
        inputs.update({f"meteo/{name}": sha for name, sha in tree_hashes(prepared[case]).items()})
        inputs.update({f"weather-source/{name}": sha for name, sha in sources[case]().items()})
        inputs.update({"pathnames": digest(folder / "pathnames"), "build.json": pristine_sha})
        if instrument:
            inputs.update({"instrument/build.json": digest(instrument["directory"] / "build.json"),
                           "instrument/patch": instrument["patch_sha256"],
                           "instrument/contract.json": instrument["contract_sha256"],
                           "instrument/environment_admission.json": instrument["admission_sha256"]})
        return {f"{cases[case]['case_id']}/{name}": sha for name, sha in inputs.items()}

    def original(label, mode, seed):
        name, number = case_of(label), version_of(label, version)
        case = cases[name]
        instrument = instruments[number] if mode != "pristine" else None
        folder, target = stage(label), evidence / label
        (target / "raw").mkdir(parents=True)
        artifacts = (instrument["directory"] if instrument else metadata.parent) / "artifacts"
        inputs, before = inputs_of(name, folder, instrument), source_state()
        gate = plan.gate(seed) if plan.gate and instrument else None
        status = model(name, folder, target, artifacts, seed)
        log = (target / "fortran.log").read_text(encoding="utf-8", errors="replace")
        require(status == 0 and "CONGRATULATIONS" in log, f"the original failed: {target / 'fortran.log'}")
        for path in (folder / "output").iterdir():
            shutil.copyfile(path, target / "raw" / path.name)
        subprocess.run([sys.executable, str(SCRIPTS / "corpus/decode_oracle_output.py"), "--raw-dir",
                        str(target / "raw"), "--releases", str(folder / "options/RELEASES"),
                        "--output", str(target / "oracle_summary.json")], check=True, stdout=subprocess.DEVNULL)
        after = source_state()
        require(before == after and inputs == inputs_of(name, folder, instrument),
                "inputs or source changed during a run")
        executable = (instrument["record"] if instrument else build)["oracle_executable_sha256"]
        require(digest(artifacts / "FLEXPART") == executable, "the executable changed")
        strategy = None
        if instrument:
            strategy = {"id": contract["strategy"], "version": number,
                        "contract_sha256": instrument["contract_sha256"],
                        "patch_sha256": instrument["patch_sha256"], "build_sha256": instrument["build_sha256"],
                        "pristine_executable_sha256": build["oracle_executable_sha256"],
                        "applied_state": seedable.verify_applied(log, seed, number), "requested_env_value": seed}
            atomic_json(target / "stochastic_identity.json", strategy)
        runtime = json.loads((target / "runtime_profile.json").read_bytes())
        require(runtime == validate_runtime_profile(selection.manifest_path, profile), "unqualified runtime")
        kind = provenance.ORACLE_SEEDABLE if instrument else provenance.ORACLE_PRISTINE
        execution = provenance.build_execution_record(
            role="oracle", case=case, realization=realization(label, mode, seed), oracle_kind=kind,
            oracle_strategy=strategy, oracle_revision=selection.pinned_commit, oracle_executable_sha256=executable,
            oracle_profile=runtime["execution_profile"], cpu_runtime=image["image_id"], inputs_sha256=inputs,
            outputs_sha256={f"{case['case_id']}/{path}": sha for path, sha in tree_hashes(target).items()})
        manifest = provenance.create_run_manifest(
            cases=[case], candidate={},
            oracle={"kind": kind, "pinned_commit": selection.pinned_commit, "executable_sha256": executable,
                    "execution_profile": runtime["execution_profile"], "worktree_dirty": False, "strategy": strategy},
            runtime={"cpu_runtime": image["image_id"]}, executions=[execution], base=plan.base,
            run_dir=f"{plan.base}/evidence/{label}", notes=[plan.note])
        manifest["execution_receipt"] = {
            "status": plan.status, "reference_manifest_sha256": selection.manifest_sha256,
            "build_receipt_sha256": pristine_sha, "build_cache_key": identity["cache_key"],
            "source_before": before, "source_after": after, "exit_code": status,
            "executable": "/oracle-build/FLEXPART", "runtime": runtime,
            "instrument_build_sha256": instrument["build_sha256"] if instrument else None,
            "environment": selection.environment}
        if gate:
            manifest["execution_receipt"]["seed_admission"] = gate
        require_run_reference(selection, manifest)
        provenance.verify_manifest_integrity(manifest)
        atomic_json(target / "run_manifest.json", manifest)

    # Every run has its own process, container and fresh directory, so they can run side by side.
    with ThreadPoolExecutor(jobs) as pool:
        pending = {label: pool.submit(original, label, mode, seed) for label, (mode, seed) in campaign.items()}
        try:
            for label, run in pending.items():
                run.result()
                print(f"completed {label}", flush=True)
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise
    current = instruments[version]
    if plan.controls:
        (evidence / "rejections").mkdir()
    for index, value in enumerate(INVALID if plan.controls else (), 1):
        folder, target = stage(f"reject-{index}"), work / "rejected" / str(index)
        target.mkdir(parents=True)
        status = model(CASE, folder, target, current["directory"] / "artifacts", value)
        shutil.copyfile(target / "fortran.log", evidence / f"rejections/{index}.log")
        atomic_json(evidence / f"rejections/{index}.json", {
            "requested": value, "exit_code": status, "instrument_build_sha256": current["build_sha256"],
            "log_sha256": digest(target / "fortran.log")})
    paths = {f"/runs/{label}/raw/{path.name}": (label, path.name)
             for label in campaign for path in (evidence / label / "raw").glob("*.nc")}
    inspected = json.loads(subprocess.check_output(container(
        [repository, (evidence, "/runs", True)],
        ["python3", "-B", "scripts/corpus/inspect_oracle_netcdf.py", *paths])))
    for label in campaign:
        atomic_json(evidence / f"{label}.netcdf.json",
                    {name: inspected[path] for path, (owner, name) in paths.items() if owner == label})
    for instrument in instruments.values():
        seedable.validate_instrument(instrument["directory"], instrument["record"]["identity"], build)
    if plan.controls:
        write_release_heights(evidence, paths, version, lambda command: subprocess.check_output(
            container([repository, (evidence, "/runs", True)], command)))
    report = {
        "schema": SCHEMA.replace(".v1", f".v{version}"), "issue": CAMPAIGNS[version][0], "case": CASE,
        "scope": "Original-only stochastic identity. No ETEX reference, parity or statistical independence.",
        "repository": git_state(ROOT), "pinned_commit": selection.pinned_commit,
        "environment": selection.environment, "reference_manifest_sha256": selection.manifest_sha256,
        "docker_image_id": image["image_id"], "docker_image_reference": image["reference"],
        "contract_sha256": current["contract_sha256"], "patch_sha256": digest(patch),
        "environment_admission_sha256": current["admission_sha256"],
        "pristine": {"build_sha256": pristine_sha, "executable_sha256": build["oracle_executable_sha256"]},
        "instrument": instrument_binding(current),
        "weather_sha256": weather if version > 1 else weather[CASE], "call_sites": sites,
    }
    if version > 1:
        report["instrument_version"] = version
        report["instrument_build"] = current["record"]
        if version - 1 in instruments:
            report["previous_instrument"] = instrument_binding(instruments[version - 1])
    return report


def instrument_binding(instrument):
    return {"build_sha256": instrument["build_sha256"],
            "executable_sha256": instrument["record"]["oracle_executable_sha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="execute the campaign and write a new proof directory")
    run.add_argument("--build-status", type=Path, required=True)
    run.add_argument("--work", type=Path, required=True, help="new scratch directory")
    run.add_argument("--output", type=Path, required=True, help="new proof directory")
    run.add_argument("--jobs", type=int, default=1, help="simultaneous single-thread originals")
    check = commands.add_parser("verify", help="derive the committed decision again, offline")
    gate = commands.add_parser("require-admitted", help="fail unless the case is admitted")
    gate.add_argument("--identity", help="requested identity; without it the instrument default")
    for command in (run, check, gate):
        command.add_argument("--instrument-version", type=int, choices=sorted(CAMPAIGNS), default=1)
    commands.add_parser("heights").add_argument("paths", type=Path, nargs="+")
    args = parser.parse_args()
    if args.command == "heights":
        print(json.dumps({path.as_posix(): read_heights(path) for path in args.paths}))
        return
    if args.command == "run":
        require(not args.output.exists() and not args.work.exists(), "refusing to overwrite existing evidence")
        record = json.loads(CAMPAIGNS[args.instrument_version][1].read_bytes())
        check_record(record)
        work = args.work.resolve()
        report = execute(work, args.build_status, record, args.jobs)
        report["result"] = derive(work / "evidence", record, expected_bindings(report), report["call_sites"])
        args.output.mkdir(parents=True)
        write_archive(work / "evidence", args.output / "evidence.zip")
        report["evidence_sha256"] = digest(args.output / "evidence.zip")
        (args.output / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    else:
        version = args.instrument_version
        report = (require_admitted(version=version, identity=args.identity)
                  if args.command == "require-admitted" else verify(version=version))
    result = {key: report["result"][key] for key in ("decision", "criteria", "uncontrolled_consumers")}
    print(json.dumps({"state": "EVIDENCE_VERIFIED", **result}, indent=1))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, zipfile.BadZipFile) as error:
        print(json.dumps({"state": "BLOCKED", "reason": str(error)}), file=sys.stderr)
        raise SystemExit(1) from error
