#!/usr/bin/env python3
"""Qualify the reference environment and its original-only evidence (#358).

An environment (``reference/environments/<id>.json``) replaces the toolchain of
a pinned FLEXPART release. Selection, image lock, build cache and execution stay
with their existing owners. This module adds what they do not measure:

* ``qualify`` inspects the locked image and requires the exact recorded compiler,
  NetCDF, ecCodes library, definitions, tools and Python bindings;
* ``require_environment_build`` requires that a build receipt links exactly the
  recorded libraries and a single ecCodes;
* ``verify`` re-checks the committed evidence offline.

This is build and execution evidence. It is not scientific acceptance, input
equivalence or candidate parity.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import posixpath
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "provenance"))

from oracle_reference import require_run_reference, resolve_reference  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CASE = "ADV-ANA-001"

# Runs inside the image. Absent tools are reported as null, never skipped.
INSPECTOR = r'''
import glob, hashlib, json, os, subprocess, sys

prefix, forbidden = sys.argv[1], sys.argv[2:]

def output(*command):
    try:
        return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None

def sha256(path):
    try:
        with open(path, "rb") as stream:
            return hashlib.sha256(stream.read()).hexdigest()
    except OSError:
        return None

def tree_sha256(directory):
    digest = hashlib.sha256()
    count = 0
    for root, folders, files in os.walk(directory or ""):
        folders.sort()
        for name in sorted(files):
            path = os.path.join(root, name)
            digest.update(f"{sha256(path)}  {os.path.relpath(path, directory)}\n".encode())
            count += 1
    return {"files": count, "sha256": digest.hexdigest()}

def linked_eccodes(path):
    lines = (output("ldd", path) or "").splitlines()
    return sorted(os.path.realpath(line.split("=>")[1].split()[0])
                  for line in lines if "libeccodes" in line and "=> /" in line)

def bindings():
    try:
        import eccodes
        import numpy
    except Exception as error:
        return {"error": type(error).__name__}
    from importlib.metadata import version
    handle = eccodes.codes_grib_new_from_samples("GRIB2")
    eccodes.codes_release(handle)
    with open("/proc/self/maps") as maps:
        loaded = sorted({line.split()[-1] for line in maps if "libeccodes" in line})
    return {"bindings": version("eccodes"), "api_version": eccodes.codes_get_api_version(),
            "numpy": numpy.__version__, "loaded_libraries": loaded}

release = dict(line.rstrip().split("=", 1) for line in open("/etc/os-release") if "=" in line)
cache = {}
if os.path.exists("/opt/oracle-environment/eccodes-CMakeCache.txt"):
    for line in open("/opt/oracle-environment/eccodes-CMakeCache.txt"):
        key, separator, value = line.rstrip("\n").partition("=")
        name = key.split(":")[0]
        if separator and (name in ("CMAKE_C_COMPILER", "CMAKE_CXX_COMPILER", "CMAKE_Fortran_COMPILER",
                                   "CMAKE_BUILD_TYPE", "CMAKE_C_FLAGS", "CMAKE_CXX_FLAGS",
                                   "CMAKE_Fortran_FLAGS", "BUILD_SHARED_LIBS")
                          or name in ("ENABLE_AEC", "ENABLE_FORTRAN", "ENABLE_JPG", "ENABLE_MEMFS",
                                      "ENABLE_NETCDF", "ENABLE_PNG", "ENABLE_JPG_LIBOPENJPEG",
                                      "ENABLE_JPG_LIBJASPER")):
            cache[name] = value
definitions, samples = output("codes_info", "-d"), output("codes_info", "-s")
libraries = sorted({os.path.realpath(path) for root in ("/usr", "/opt", "/lib", "/lib64")
                    for path in glob.glob(root + "/**/libeccodes*", recursive=True)
                    if os.path.isfile(path)})
installed = (output("dpkg-query", "-W", "-f", "${binary:Package} ${Version} ${db:Status-Abbrev}\n") or "").splitlines()
names = {line.split()[0].split(":")[0] for line in installed if line.split()[-1] == "ii"}
print(json.dumps({
    "operating_system": f"{release['ID']} {release['VERSION_ID']}".replace('"', ""),
    "gfortran": output("gfortran", "-dumpfullversion"),
    "netcdf_c": output("nc-config", "--version"),
    "netcdf_fortran": output("nf-config", "--version"),
    "eccodes": {
        "version": output("codes_info", "-v"),
        "definitions_path": definitions,
        "definitions": tree_sha256(definitions),
        "paramid_def_sha256": sha256(f"{definitions}/grib2/localConcepts/ecmf/paramId.def"),
        "samples_path": samples,
        "samples": tree_sha256(samples),
        "libraries": {path: sha256(path) for path in libraries},
        "modules": {name: sha256(f"{prefix}/include/{name}") for name in ("eccodes.mod", "grib_api.mod")},
        "tools": {name: {"sha256": sha256(f"{prefix}/bin/{name}"),
                         "libraries": linked_eccodes(f"{prefix}/bin/{name}")}
                  for name in ("codes_info", "grib_get", "grib_ls", "grib_set")},
        "cmake": cache,
    },
    "python": dict(bindings(), version=sys.version.split()[0]),
    "forbidden_packages_installed": sorted(names & set(forbidden)),
    "packages": {"count": len(names), "sha256": hashlib.sha256("\n".join(sorted(installed)).encode()).hexdigest()},
}))
'''


class OracleEnvironmentError(ValueError):
    """The environment, its build or its evidence differs from the recorded identity."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise OracleEnvironmentError(message)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def environment_manifest(selection) -> dict:
    return json.loads(selection.manifest_path.read_bytes())


def differences(expected, observed, prefix: str = "") -> list[str]:
    """Name every field in which two JSON documents differ."""
    if isinstance(expected, dict) and isinstance(observed, dict):
        return [item for key in sorted(set(expected) | set(observed))
                for item in differences(expected.get(key), observed.get(key), f"{prefix}{key}/")]
    return [] if expected == observed else [prefix.rstrip("/")]


def inspect_image(image: str, manifest: dict, *, settings: dict | None = None) -> dict:
    """Measure the toolchain identity of an image without network access."""
    toolchain = manifest["toolchain"]
    command = ["docker", "run", "--rm", "--network", "none"]
    for key, value in (settings or {}).items():
        command += ["--env", f"{key}={value}"]
    command += [image, "python3", "-c", INSPECTOR, toolchain["eccodes_prefix"],
                *toolchain["forbidden_packages"]]
    return json.loads(subprocess.check_output(command, text=True))


def require_environment_build(selection, build: dict) -> None:
    """Reject a build that is not linked against exactly the recorded libraries."""
    manifest = environment_manifest(selection)
    identity = build["identity"]
    require(identity["reference_manifest_sha256"] == selection.manifest_sha256
            and identity["oracle_commit"] == selection.pinned_commit,
            "build receipt belongs to another environment or release")
    require(identity["build_profile"] == manifest["execution_profile"]["build"]
            and identity["docker_profile"] == manifest["execution_profile"]["docker"],
            "build receipt records another build profile")
    # ldd reports the unresolved rpath of libeccodes_f90 (lib/../lib).
    linked = {posixpath.normpath(path): digest for path, digest in build["linked_libraries"].items()}
    for path, digest in manifest["toolchain"]["linked_libraries"].items():
        require(linked.get(path) == digest, f"linked library differs from the environment: {path}")
    eccodes = {path for path in linked if Path(path).name.startswith("libeccodes")}
    expected = {path for path in manifest["toolchain"]["linked_libraries"]
                if Path(path).name.startswith("libeccodes")}
    require(eccodes == expected, f"unexpected ecCodes libraries are linked: {sorted(eccodes ^ expected)}")


def committed_build(environment: str) -> Path:
    """Return the build receipt of the qualified original in an environment."""
    return ROOT / f"fixtures/corpus/proofs/flexpart-11.2-{environment}-v1/build.json"


def require_committed_products(selection, build: dict) -> None:
    """Require every compiled byte and linked library of the qualified original.

    A rebuild has its own receipt: it records the build scripts and the log.
    """
    receipt = json.loads(committed_build(selection.environment).read_bytes())
    for field in ("oracle_executable_sha256", "artifacts_sha256", "linked_libraries"):
        changed = differences(receipt[field], build[field])
        require(not changed, f"build product differs from the qualified {field}: {changed}")


def qualify(selection) -> dict:
    """Inspect the locked image and require that foreign definitions are rejected."""
    from oracle_ci_images import locked_image

    manifest = environment_manifest(selection)
    expected = manifest["toolchain"]["identity"]
    image = locked_image(ROOT, "fortran", pull=False, environment=selection.environment)
    observed = inspect_image(image["image_id"], manifest)
    changed = differences(expected, observed)
    require(not changed, f"image differs from the recorded environment: {changed}")
    foreign = inspect_image(image["image_id"], manifest, settings={"ECCODES_DEFINITION_PATH": "/usr/share"})
    rejected = differences(expected, foreign)
    require("eccodes/definitions_path" in rejected, "a foreign definitions path was accepted")
    return {
        "schema": {"id": "flexpart-gpu.oracle-environment-inspection", "version": 1},
        "environment": selection.environment,
        "environment_manifest_sha256": selection.manifest_sha256,
        "image": {"reference": image["reference"], "config_id": image["config_id"],
                  "dockerfile_sha256": image["dockerfile_sha256"]},
        "identity": observed,
        "rejected_controls": {"foreign_definitions_path": {"differing_fields": rejected}},
    }


def verify(directory: Path, selection) -> dict:
    """Re-check committed evidence without Docker, network or the data root."""
    import run_provenance as provenance
    from oracle_ci_images import load_lock

    manifest = environment_manifest(selection)
    record = load_lock(ROOT, selection.environment)["images"]["fortran"]
    inspection = json.loads((directory / "environment.json").read_bytes())
    build = json.loads((directory / "build.json").read_bytes())
    run = json.loads((directory / "run_manifest.json").read_bytes())
    require(inspection["environment_manifest_sha256"] == selection.manifest_sha256
            and inspection["environment"] == selection.environment
            and inspection["image"] == {key: record[key] for key in inspection["image"]}
            and not differences(manifest["toolchain"]["identity"], inspection["identity"]),
            "image inspection is stale or belongs to another environment")
    require_environment_build(selection, build)
    images = (record["config_id"], record["reference"].rsplit("@", 1)[1])
    require(build["docker_image_id"] == build["identity"]["docker_image_id"]
            and build["docker_image_id"] in images
            and build["identity"]["docker_image_reference"] == record["reference"],
            "build receipt was made with another image")
    require(build["source_before"] == build["source_after"] == build["identity"]["source"]
            and build["source_before"]["pristine"] is True, "build does not prove a pristine source")
    require_run_reference(selection, run)
    provenance.verify_manifest_integrity(run)
    [execution] = run["executions"]
    receipt = run["execution_receipt"]
    require(execution["role"] == "oracle" and execution["oracle_kind"] == provenance.ORACLE_PRISTINE
            and execution["case_id"] == CASE and not run["candidate"], "expected one pristine oracle execution")
    require(receipt["status"] == "ORACLE_EXECUTION_QUALIFIED" and receipt["exit_code"] == 0
            and receipt["build_receipt_sha256"] == sha256(directory / "build.json")
            and receipt["build_cache_key"] == build["identity"]["cache_key"]
            and receipt["source_before"] == receipt["source_after"] == build["identity"]["source"]
            and execution["oracle_executable_sha256"] == build["oracle_executable_sha256"]
            and execution["cpu_runtime"] == build["docker_image_id"],
            "run receipt does not bind the qualified build")
    retained = {f"{CASE}/{path.relative_to(directory).as_posix()}": sha256(path)
                for path in directory.rglob("*") if path.is_file()
                and (path.parent.name == "raw" or path.name in (
                    "fortran.log", "oracle_summary.json", "runtime_profile.json"))}
    require(retained == execution["outputs_sha256"], "retained native or decoded output differs from the receipt")
    return {"environment": selection.environment, "status": "ORIGINAL_ONLY_EVIDENCE_VERIFIED",
            "image": record["reference"], "build_cache_key": build["identity"]["cache_key"],
            "oracle_executable_sha256": build["oracle_executable_sha256"], "run_id": run["run_id"]}


def write_json(path: Path, document: dict) -> None:
    path.write_bytes((json.dumps(document, indent=2) + "\n").encode())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inspect", "qualify", "verify"))
    parser.add_argument("--image", help="inspect: local image to measure before it is locked")
    parser.add_argument("--evidence", type=Path, help="verify: evidence directory")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    selection = resolve_reference(root=ROOT)
    if args.action == "inspect":
        if not args.image:
            parser.error("inspect requires --image")
        result = inspect_image(args.image, environment_manifest(selection))
    elif args.action == "qualify":
        result = qualify(selection)
    else:
        if args.evidence is None:
            parser.error(f"{args.action} requires --evidence")
        result = verify(args.evidence, selection)
    if args.output:
        write_json(args.output, result)
    else:
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
