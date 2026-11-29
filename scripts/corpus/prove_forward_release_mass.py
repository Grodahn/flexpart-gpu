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


def replay(folder, base_options, meteo, checkout, image, env, mass_kg, particle_count):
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
    with log.open("wb") as stream:
        subprocess.run([
            "docker", "run", "--rm", *env,
            "--mount", f"type=bind,source={folder},target=/case",
            "--mount", f"type=bind,source={meteo},target=/meteo,readonly",
            "--mount", f"type=bind,source={checkout},target=/oracle,readonly",
            "--workdir", "/case", image, "/oracle/src/FLEXPART",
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
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle-checkout", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    checkout = args.oracle_checkout.resolve()
    output = args.output_dir.resolve()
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
