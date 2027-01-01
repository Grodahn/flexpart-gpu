#!/usr/bin/env python3
"""Qualify the existing v1 seed instrument on the three locked R2 inputs (#848)."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_release_build as release
import oracle_seedable_release as seedable
from corpus.decode_oracle_output import sha256
from oracle_ci_images import locked_image
from oracle_reference import resolve_reference
from turbulence.observe_timestep import archived_inputs, require
from write_oracle_run_manifest import (ENVIRONMENT_ADMISSION, release_container,
                                      require_instrument_environment, tree_hashes, validate_runtime_profile)

CASES = ("PBL-STABLE-004-R2", "PBL-NEUTRAL-005-R2", "PBL-UNSTABLE-006-R2")
OUTPUTS = {"grid_conc_20240101003000_001", "grid_conc_20240101010000_001"}


def read(path):
    return json.loads(path.read_bytes())


def check_inputs(case, locked, original, weather):
    """Match the registered bytes before loading the model and after it exits."""
    require(sha256(ROOT / locked["case_path"]) == locked["case_sha256"]
            and tree_hashes(ROOT / locked["fortran_fixture"]) == locked["fortran_fixture_sha256"],
            f"{case}: case or fixture differs from registration")
    actual = {f"options/{name}": sha for name, sha in tree_hashes(original / "options").items()}
    actual.update({f"meteo/{name}": sha for name, sha in tree_hashes(weather).items()})
    actual["pathnames"] = sha256(original / "pathnames")
    require(actual == locked["expected_native_options_and_weather_sha256"],
            f"{case}: native input differs from registration")
    return actual


def model_run(output, original, weather, image, artifacts, reference, runtime, seed, instrumented):
    """Launch a qualification control from the pinned instrument or its pristine parent."""
    output.mkdir()
    shutil.copytree(original / "options", output / "options")
    shutil.copyfile(original / "pathnames", output / "pathnames")
    raw = output / "output"
    raw.mkdir()
    settings = dict(runtime)
    if seed is not None:
        settings[seedable.SEED_ENV] = str(seed)
    argv = release_container(image, [(ROOT, "/repository", True), (artifacts, "/build", True),
                                     (weather, "/oracle-meteo", True), (output, "/qualification", False)],
                             "/qualification", ["bash", "-euc", """
python3 -B /repository/scripts/write_oracle_run_manifest.py check-runtime-profile --oracle-manifest "$1" > runtime.json
/build/FLEXPART
python3 -B /repository/scripts/corpus/inspect_oracle_netcdf.py output/partoutput_*.nc > particles.json
python3 -B /repository/scripts/corpus/decode_oracle_output.py --raw-dir output --releases options/RELEASES --output decoded.json
""", "--", "/repository/" + reference.manifest_path.relative_to(ROOT).as_posix()], settings)
    log = output / "fortran.log"
    with log.open("xb") as stream:
        subprocess.run(argv, check=True, stdout=stream, stderr=subprocess.STDOUT)
    log_text = log.read_text(encoding="utf-8")
    require("CONGRATULATIONS" in log_text and reference.pinned_commit in log_text,
            f"{output}: original lacks completion or revision marker")
    require(read(output / "runtime.json") == validate_runtime_profile(reference.manifest_path, runtime),
            f"{output}: runtime profile changed")
    if instrumented:
        state = seedable.verify_applied(log_text, None if seed is None else str(seed))
    else:
        require(seedable.INITIAL_STATE_MARKER not in log_text, f"{output}: pristine seed marker")
        state = None
    require(tree_hashes(output / "options") == tree_hashes(original / "options")
            and sha256(output / "pathnames") == sha256(original / "pathnames"),
            f"{output}: native options changed")
    native = tree_hashes(raw)
    grids = {name: sha for name, sha in native.items() if name.startswith("grid_conc_")}
    require(set(grids) == OUTPUTS and read(output / "decoded.json")["file_count"] == len(OUTPUTS),
            f"{output}: incomplete concentration files")
    particles = read(output / "particles.json")
    require(particles and all(entry["variables"] for entry in particles.values()),
            f"{output}: empty particle output")
    particle_values = {name: {key: value["values_sha256"] for key, value in entry["variables"].items()}
                       for name, entry in particles.items()}
    return {"seed_state": state, "log_sha256": sha256(log), "raw_sha256": native,
            "grid_sha256": grids, "particle_values": particle_values,
            "decoded_sha256": sha256(output / "decoded.json"),
            "particles_sha256": sha256(output / "particles.json"),
            "runtime_sha256": sha256(output / "runtime.json")}


def qualify(lock_path, output):
    """Retain qualification evidence independently of active ensemble admission."""
    data_root = Path(os.environ["FLEXPART_DATA_ROOT"]).resolve(strict=True)
    require(output.resolve().is_relative_to(data_root), "qualification output must be under FLEXPART_DATA_ROOT")
    output.mkdir(parents=True)
    lock = read(lock_path)
    reference = resolve_reference(root=ROOT)
    contract, _ = seedable.contract(ROOT, reference)
    require(tuple(lock["cases"]) == CASES and lock["requested_identities"] == contract["prescribed_identities"]
            and lock["repeat_identity_per_case"] == contract["repeatability_identity"]
            and lock["reference"]["environment_manifest_sha256"] == reference.manifest_sha256
            and lock["reference"]["commit"] == reference.pinned_commit,
            "qualification does not match the registered R2 inputs or the v1 seed contract")
    cache = release.shared_cache(ROOT)
    image = locked_image(ROOT, "fortran", pull=False, environment=reference.environment)
    checkout = release.selected_checkout(ROOT, reference, None)
    identity = release.release_identity(ROOT, reference, checkout, image, release.toolchain_identity(image["image_id"]))
    metadata = cache / f"flexpart-{reference.version}" / identity["cache_key"] / "build.json"
    pristine = read(metadata)
    require(release.valid_release(metadata.parent, identity), "pristine build is not intact")
    require_instrument_environment(ROOT, reference, metadata, pristine)
    built, instrument = seedable.build_instrument(ROOT, reference, checkout, metadata, pristine)
    require_instrument_environment(ROOT, reference, metadata, pristine, instrument)
    repeat = contract["repeatability_identity"]
    runs = [("pristine", None, False), ("default", None, True)]
    runs += [(str(seed), seed, True) for seed in contract["prescribed_identities"]]
    runs += [(f"{repeat}-repeat-{index}", repeat, True)
             for index in range(2, contract["repeatability_repetitions"] + 1)]
    cases = {}
    for case, locked in lock["cases"].items():
        archive = data_root / locked["historical_run_relative_to_data_root"]
        original, weather, archived_grids, runtime, _ = archived_inputs(case, archive, cache)
        inputs = check_inputs(case, locked, original, weather)
        (output / case).mkdir()
        results = {}
        for label, seed, instrumented in runs:
            print(f"{case} {label}", flush=True)
            results[label] = model_run(output / case / label, original, weather, image["image_id"],
                                       (built if instrumented else metadata.parent) / "artifacts",
                                       reference, runtime, seed, instrumented)
        def signature(label):
            row = results[label]
            return row["grid_sha256"], row["particle_values"]

        require(results["pristine"]["grid_sha256"] == archived_grids
                and signature("pristine") == signature("default"), f"{case}: pristine/default mismatch")
        require(all(signature(label) == signature(str(repeat)) for label, _, _ in runs if "-repeat-" in label),
                f"{case}: identity {repeat} did not repeat")
        signatures = {json.dumps(signature(str(seed)), sort_keys=True) for seed in contract["prescribed_identities"]}
        require(len(signatures) == len(contract["prescribed_identities"]), f"{case}: identities collide")
        require(inputs == check_inputs(case, locked, original, weather), f"{case}: inputs changed")
        cases[case] = {"case_sha256": locked["case_sha256"], "fixture_sha256": locked["fortran_fixture_sha256"],
                       "native_inputs_sha256": inputs, "weather_cache_key": weather.name,
                       "runs": results}
        (output / case / "case-receipt.json").write_text(json.dumps(cases[case], indent=2) + "\n",
                                                        encoding="utf-8", newline="\n")
    require(identity["source"] == release.verify_release(reference, checkout)
            and release.valid_release(metadata.parent, identity), "source or pristine build changed")
    seedable.validate_instrument(built, instrument["identity"], pristine)
    report = {"schema": "flexpart-gpu.pbl-r2-seed-qualification.v1", "reference_revision": reference.pinned_commit,
              "environment_manifest_sha256": reference.manifest_sha256, "docker_image_id": image["image_id"],
              "environment_admission_sha256": sha256(ROOT / ENVIRONMENT_ADMISSION),
              "input_lock_sha256": sha256(lock_path), "driver_sha256": release.text_sha256(Path(__file__)),
              "pristine_build_sha256": sha256(metadata), "instrument_build_sha256": sha256(built / "build.json"),
              "pristine_executable_sha256": pristine["oracle_executable_sha256"],
              "instrument_executable_sha256": instrument["oracle_executable_sha256"], "cases": cases}
    (output / "qualification.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-lock", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    qualify(args.input_lock, args.output)


if __name__ == "__main__":
    main()
