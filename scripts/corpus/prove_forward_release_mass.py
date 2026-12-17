#!/usr/bin/env python3
"""Replay the #259 forward-mass controls using the existing ADV-ANA-001 gate."""

import argparse
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

from netCDF4 import Dataset

from decode_oracle_output import read_header
from generate_fortran_fixtures import namelist_value, set_namelist_key

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from oracle_build_cache import require_pristine, sha256
import oracle_release_build as release
from oracle_reference import resolve_reference, require_run_reference
from write_oracle_run_manifest import provenance

CASE = "ADV-ANA-001"


def hashes(directory):
    return {path.relative_to(directory).as_posix(): sha256(path)
            for path in sorted(directory.rglob("*")) if path.is_file()}


def observe(path, expected_total, particle_count):
    with Dataset(path) as native:
        variable = native.variables["m001"]
        time = native.variables["time"]
        if (variable.units != "kg" or variable.dimensions != ("particle", "time")
                or {"scale_factor", "add_offset"}.intersection(variable.ncattrs())
                or time.units != "seconds since 2024-01-01 00:00"
                or time[:].tolist() != [1800, 3600]):
            raise ValueError("unexpected native particle mass or time representation")
        sample = variable[:, 0]
        expected_per_particle = expected_total / particle_count
        if (sample.size != particle_count or sample.mask.any()
                or not (sample == expected_per_particle).all()):
            raise ValueError(f"unexpected initial particle inventory: {sample}")
        return {
            "variable": "m001",
            "unit": variable.units,
            "record_index": 0,
            "time_s": int(time[0]),
            "particle_count": int(sample.size),
            "mass_per_particle_kg": float(sample[0]),
            "total_mass_kg": math.fsum(sample),
        }


def replay(folder, base_options, meteo, checkout, image, env, mass_kg, particle_count,
           executable_directory=None):
    options = folder / "options"
    shutil.copytree(base_options, options)
    for file, key, value in (
        ("COMMAND", "IPOUT", "1"),
        ("PARTOPTIONS", "MASS", ".true."),
        ("RELEASES", "MASS", f"{mass_kg:.4E}"),
    ):
        path = options / file
        updated, _ = set_namelist_key(path.read_text(encoding="utf-8"), key, value)
        path.write_text(updated, encoding="utf-8", newline="\n")

    output = folder / "output"
    output.mkdir()
    pathnames = folder / "pathnames"
    pathnames.write_bytes(b"./options/\n./output/\n/meteo/\n/meteo/AVAILABLE\n")
    inputs = hashes(options)
    log = folder / "fortran.log"
    artifact_mount = executable_directory or checkout
    executable = "/oracle/FLEXPART" if executable_directory else "/oracle/src/FLEXPART"
    with log.open("wb") as stream:
        result = subprocess.run([
            "docker", "run", "--rm", *env,
            "--mount", f"type=bind,source={folder},target=/case",
            "--mount", f"type=bind,source={meteo},target=/meteo,readonly",
            "--mount", f"type=bind,source={artifact_mount},target=/oracle,readonly",
            "--workdir", "/case", image, executable,
        ], stdout=stream, stderr=subprocess.STDOUT, check=True)
    if b"CONGRATULATIONS" not in log.read_bytes() or inputs != hashes(options):
        raise ValueError(f"incomplete run or changed options: {folder}")
    raw = output / "partoutput_20240101000000_init.nc"
    observation = observe(raw, mass_kg, particle_count)
    header_mass = read_header(output / "header", "<")["release_mass_kg"]
    if observation["total_mass_kg"] != mass_kg or header_mass != mass_kg:
        raise ValueError("particle and binary output do not reproduce the requested inventory")
    return {
        "native_mass": mass_kg,
        "binary_header_release_mass_kg": header_mass,
        "observation": observation,
        "input_sha256": {"options": inputs, "pathnames": sha256(pathnames)},
        "output_sha256": hashes(output),
        "log_sha256": sha256(log),
        **({"exit_code": result.returncode} if executable_directory else {}),
    }



def replay_qualified(run_root, output, checkout):
    """Reuse the verified deterministic corpus run and pristine release build."""
    selection = resolve_reference("target", root=REPO)
    checkout = release.selected_checkout(REPO, selection, checkout)
    source = release.verify_release(selection, checkout)
    pin = json.loads(selection.manifest_path.read_bytes())
    status = json.loads((run_root / "build-status.json").read_bytes())
    metadata_path = Path(status["metadata"])
    metadata = json.loads(metadata_path.read_bytes())
    identity = metadata["identity"]
    case_id = CASE + "-FP112"
    case_path = REPO / f"fixtures/corpus/cases/{case_id}.json"
    manifest_path = run_root / "oracle" / case_id / "run_manifest.json"
    manifest = json.loads(manifest_path.read_bytes())
    require_run_reference(selection, manifest)
    provenance.verify_manifest_integrity(manifest)
    execution = manifest["executions"][0]
    inputs = execution["inputs_sha256"]
    if (execution["case_id"] != case_id or execution["case_manifest_sha256"] != sha256(case_path)
            or manifest["execution_receipt"]["exit_code"] != 0
            or identity["source"] != source
            or identity["cache_key"] != status["cache_key"]
            or identity["docker_image_id"] != status["docker_image_id"]
            or inputs[f"{case_id}/build.json"] != sha256(metadata_path)
            or not release.valid_release(metadata_path.parent, identity)):
        raise ValueError("unverified corpus or build for the release-mass controls")
    binary = metadata_path.parent / "artifacts/FLEXPART"
    if sha256(binary) != execution["oracle_executable_sha256"]:
        raise ValueError("corpus executable mismatch")
    base_options = run_root / "fortran_run" / case_id / "options"
    options = hashes(base_options)
    expected_options = {name.split("/options/", 1)[1]: sha for name, sha in inputs.items()
                        if name.startswith(f"{case_id}/options/")}
    if options != expected_options:
        raise ValueError("corpus options changed")
    expected_weather = {name.split("/meteo/", 1)[1]: sha for name, sha in inputs.items()
                        if name.startswith(f"{case_id}/meteo/")}
    meteo = next((path.parent for path in (release.shared_cache(REPO) / "meteo").glob("*/meteo.json")
                  if sha256(path) == expected_weather["meteo.json"]), None)
    if meteo is None or hashes(meteo) != expected_weather:
        raise ValueError("corpus meteorology is missing or changed")
    case = json.loads(case_path.read_bytes())
    parts = case["release"]["particle_count"]
    mass_kg = case["release"]["inventory"]["quantity_kg"]
    command = (base_options / "COMMAND").read_text(encoding="utf-8")
    releases = (base_options / "RELEASES").read_text(encoding="utf-8")
    if (int(namelist_value(command, "LDIRECT")) != 1 or int(namelist_value(command, "IND_SOURCE")) != 1
            or int(namelist_value(releases, "PARTS")) != parts
            or float(namelist_value(releases, "MASS")) != mass_kg):
        raise ValueError("unexpected admitted forward release mass prerequisites")
    runtime = pin["execution_profile"]["runtime_environment"]
    env = [item for key, value in runtime.items() for item in ("-e", f"{key}={value}")]
    output.mkdir(parents=True, exist_ok=False)
    observations = {
        variant: replay(output / variant, base_options, meteo, checkout, status["docker_image_id"],
                        env, mass_kg * multiplier, parts, binary.parent)
        for variant, multiplier in (("corrected", 1), ("legacy", 1000))
    }
    if (source != release.verify_release(selection, checkout)
            or not release.valid_release(metadata_path.parent, identity)
            or hashes(meteo) != expected_weather or hashes(base_options) != expected_options):
        raise ValueError("release-mass control inputs changed")
    report = {
        "schema": "flexpart-gpu.forward-release-mass-proof.v2",
        "case_id": case_id, "case_sha256": sha256(case_path),
        "corpus_run_manifest_sha256": sha256(manifest_path),
        "oracle": manifest["oracle"], "build_receipt_sha256": sha256(metadata_path),
        "reference_manifest_sha256": selection.manifest_sha256,
        "mode": {"LDIRECT": 1, "IND_SOURCE": 1},
        "native_mass_unit": "kg", "inventory_kg": mass_kg,
        "meteorology_sha256": expected_weather, "runtime": runtime,
        "runs": observations,
    }
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n",
                                        encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle-checkout", type=Path)
    parser.add_argument("--qualified-run", type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    output = args.output_dir.resolve()
    if args.qualified_run:
        replay_qualified(args.qualified_run.resolve(), output, args.oracle_checkout)
        return
    if args.oracle_checkout is None:
        parser.error("--oracle-checkout is required for historical replay")
    checkout = args.oracle_checkout.resolve()
    reference = REPO / "reference" / "flexpart-11.1.json"
    manifest = json.loads(reference.read_bytes())
    require_pristine(checkout, REPO)
    cache = REPO / "target" / "oracle-cache"
    metadata = json.loads((cache / "build.json").read_bytes())
    image = metadata["docker_image_id"]
    executable = checkout / "src" / "FLEXPART"
    binary_hash = sha256(executable)
    revision = manifest["pinned_commit"]
    if (metadata["identity"]["oracle_commit"] != revision
            or metadata["oracle_executable_sha256"] != binary_hash):
        raise ValueError("oracle binary does not match the existing pinned gate build")

    corpus = REPO / "target" / "corpus"
    base_options = corpus / "fortran_run" / CASE / "options"
    meteo = corpus / "meteo" / CASE
    fixture = REPO / "fixtures" / "corpus" / "fortran" / CASE
    case_path = REPO / "fixtures" / "corpus" / "cases" / f"{CASE}.json"
    case = json.loads(case_path.read_bytes())
    for name in ("COMMAND", "RELEASES", "OUTGRID", "AGECLASSES", "RECEPTORS", "SPECIES/SPECIES_024"):
        if (base_options / name).read_bytes() != (fixture / name).read_bytes():
            raise ValueError(f"repeat the existing oracle gate with the current fixture: {name}")
    command = (base_options / "COMMAND").read_text(encoding="utf-8")
    releases = (base_options / "RELEASES").read_text(encoding="utf-8")
    mode = {k: int(namelist_value(command, k)) for k in ("LDIRECT", "IND_SOURCE")}
    parts = int(namelist_value(releases, "PARTS"))
    mass_kg = case["release"]["inventory"]["quantity_kg"]
    if (mode != {"LDIRECT": 1, "IND_SOURCE": 1} or parts != 1024 or mass_kg != 1024
            or float(namelist_value(releases, "MASS")) != mass_kg
            or not (meteo / "AVAILABLE").is_file()):
        raise ValueError("incorrect ADV-ANA-001 probe prerequisites")

    omp = manifest["execution_profile"]["runtime_environment"]
    env = [item for key, value in omp.items() for item in ("-e", f"{key}={value}")]
    meteo_hashes = hashes(meteo)
    compiler = subprocess.check_output(
        ["docker", "run", "--rm", image, "gfortran", "--version"], text=True
    ).splitlines()[0]
    output.mkdir(parents=True, exist_ok=False)
    observations = {
        variant: replay(output / variant, base_options, meteo, checkout,
                        image, env, mass_kg * multiplier, parts)
        for variant, multiplier in (("corrected", 1), ("legacy", 1000))
    }
    require_pristine(checkout, REPO)
    if hashes(meteo) != meteo_hashes or sha256(executable) != binary_hash:
        raise ValueError("meteorology or executable changed during the probes")
    report = {
        "schema": "flexpart-gpu.forward-release-mass-proof.v1",
        "case_id": CASE,
        "case_sha256": sha256(case_path),
        "mode": mode,
        "release_profile": case["release"]["timing"],
        "candidate_inventory_kg": mass_kg,
        "native_mass_unit": "kg",
        "oracle": {
            "revision": revision,
            "compiler": compiler,
            "image": image,
            "make_arguments": metadata["identity"]["make_arguments"],
            "executable": "src/FLEXPART",
            "executable_sha256": binary_hash,
            "reference_manifest_sha256": sha256(reference),
            "source_sha256": {name: sha256(checkout / name) for name in (
                "src/readoptions_mod.f90", "src/initialise_mod.f90",
                "src/output_mod.f90", "src/netcdf_output_mod.f90", "src/binary_output_mod.f90",
            )},
        },
        "openmp": omp,
        "meteo_args": (fixture / "METEO_ARGS.txt").read_text(encoding="utf-8").strip(),
        "meteorology_sha256": meteo_hashes,
        "runs": observations,
    }
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n",
                                        encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
