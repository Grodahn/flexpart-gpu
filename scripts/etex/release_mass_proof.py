#!/usr/bin/env python3
"""Prove the native RELEASES mass unit for the timed ETEX release (#392).

``run`` executes the unmodified FLEXPART 11.2 original twice with the ETEX mini
options: once with the declared inventory and once with the historical value,
which is 1,000 times larger. The weather is synthetic. The run therefore covers
the complete release window, but it is no ETEX reference (#363). Particle
positions are not written, because no seed identity is admitted for this release
(#362); mass and particle count do not depend on random numbers.

``verify`` derives every result again from the committed native output.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import ctypes
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
for folder in (SCRIPTS, SCRIPTS / "corpus", SCRIPTS / "evaluate", SCRIPTS / "provenance"):
    sys.path.insert(0, str(folder))

import io_fortran  # noqa: E402

SCHEMA = "flexpart-gpu.etex-release-mass-proof.v1"
PROOF = ROOT / "fixtures/corpus/proofs/etex-release-mass-v1"
CONFIG = ROOT / "fixtures/etex/mini/config"
INVENTORY_KG = 340.0
PARTICLES = 10000
SYNC_S = 900
VARIANTS = {"declared": INVENTORY_KG, "historical": 1000 * INVENTORY_KG}
# The synthetic grid is global; ETEX COMMAND expects a regional one.
GRID_SHIFT = "17"
WEATHER = (("19941023", "21"), ("19941024", "6"))
WEATHER_ARGUMENTS = ["--u-wind", "0.5", "--v-wind", "0", "--sshf", "40", "--blh", "800"]
EARTH_RADIUS_M = 6.371e6
NG_PER_KG = 1e12
# Not needed to derive a result; only the hash is kept.
HASH_ONLY = {"factor_drygrid"}


def require(condition, message):
    """Reject incomplete or changed evidence."""
    if not condition:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def with_value(text, key, value):
    """Replace one namelist value that must occur exactly once."""
    changed, count = re.subn(rf"(?m)^(\s*{key}\s*=\s*)[^,\n]+", rf"\g<1>{value}", text)
    require(count == 1, f"{key} must occur exactly once")
    return changed


def variant_options(name):
    """The two consumed option files that differ from the ETEX mini configuration."""
    command = (CONFIG / "COMMAND").read_text(encoding="utf-8")
    releases = (CONFIG / "RELEASES").read_text(encoding="utf-8")
    return {"COMMAND": with_value(command, "NXSHIFT", GRID_SHIFT),
            "RELEASES": with_value(releases, "MASS", f"{VARIANTS[name]:.4E}")}


def spawned(log):
    """Cumulative released particles by the time of the release step.

    The original prints the count at the start of the next step.
    """
    rows = re.findall(r"Time:\s+(\d+) seconds\. Total spawned:\s+(\d+) alive:\s+(\d+)", log)
    require(rows and all(total == alive for _, total, alive in rows), "particles were lost")
    return {int(time) - SYNC_S: int(total) for time, total, _ in rows if int(time)}


def grid_mass(output, stamp, grid):
    """Sum of native concentration times cell volume, in native mass units of 1e-12 release units."""
    field = io_fortran.read_grid_conc_txt_format(
        output / f"grid_conc_{stamp}_001", grid["nx"], grid["ny"], grid["nz"])
    total, bottom = 0.0, 0.0
    for level, top in enumerate(grid["outheights"]):
        for row in range(grid["ny"]):
            south = math.radians(grid["outlat0"] + row * grid["dy"])
            north = math.radians(grid["outlat0"] + (row + 1) * grid["dy"])
            area = EARTH_RADIUS_M ** 2 * math.radians(grid["dx"]) * (math.sin(north) - math.sin(south))
            total += area * (top - bottom) * sum(field[column][row][level] for column in range(grid["nx"]))
        bottom = top
    return total


def observe(directory, native="output"):
    """Derive release, particle and grid mass from native files."""
    output = directory / native
    header = io_fortran.read_release_header(output / "header_txt_releases")
    released = spawned((directory / "fortran.log").read_text(encoding="utf-8", errors="replace"))
    grid = io_fortran.parse_header_txt(output / "header_txt")
    windows = []
    for index, stamp in enumerate(io_fortran.read_dates(output / "dates")):
        start, end = index * grid["interval_s"], (index + 1) * grid["interval_s"]
        times = range(start, end + SYNC_S, SYNC_S)
        last = max(released)
        counts = [released[min(time, last)] * (0.5 if time in (start, end) else 1) for time in times]
        expected_kg = sum(counts) / (len(counts) - 1) * header["mass_kg"] / header["particles"]
        windows.append({"end": stamp, "released_mean_mass": expected_kg,
                        "grid_mass_over_1e12": grid_mass(output, stamp, grid) / NG_PER_KG})
    return {"release_header": header, "released_particles": max(released.values()), "windows": windows}


def check(report, directory=PROOF):
    """Fail unless the native files prove kg for the complete timed release."""
    from oracle_environment import committed_build
    from oracle_reference import resolve_reference

    selection = resolve_reference(root=ROOT)
    build = committed_build(selection.environment)
    require(report["schema"] == SCHEMA and report["native_mass_unit"] == "kg", "unknown proof")
    require(report["reference_manifest_sha256"] == selection.manifest_sha256
            and report["environment"] == selection.environment
            and report["pinned_commit"] == selection.pinned_commit
            and report["executable_sha256"] == json.loads(build.read_bytes())["oracle_executable_sha256"],
            "proof belongs to another original")
    require(set(report["runs"]) == set(VARIANTS), "missing control run")
    concentrations = {}
    for name, mass in VARIANTS.items():
        run, folder = report["runs"][name], directory / name
        require(run["exit_code"] == 0 and digest(folder / "fortran.log") == run["log_sha256"], f"{name}: log changed")
        kept = {path.name: digest(path) for path in (folder / "output").iterdir()}
        require(kept == {key: value for key, value in run["output_sha256"].items() if key not in HASH_ONLY},
                f"{name}: native output is missing or changed")
        for option, text in variant_options(name).items():
            require(hashlib.sha256(text.encode()).hexdigest() == run["options_sha256"][option],
                    f"{name}: {option} differs from the ETEX configuration")
        observed = observe(folder)
        require(observed == run["observation"], f"{name}: observation differs from the native output")
        header, particle = observed["release_header"], run["particle_mass"]
        # The original rounds the window of 42000 s to the synchronisation grid (FLEXPART.f90:472-473).
        require(header == {"start_s": 0, "end_s": 47 * SYNC_S, "particles": PARTICLES, "mass_kg": mass},
                f"{name}: unexpected native release")
        require(particle["unit"] == "kg" and particle["count"] == observed["released_particles"] == PARTICLES
                and particle["minimum"] == particle["maximum"]
                and math.isclose(particle["maximum"], mass / PARTICLES, rel_tol=1e-6)
                and math.isclose(particle["total"], mass, rel_tol=1e-6), f"{name}: unexpected particle mass")
        for window in observed["windows"]:
            require(math.isclose(window["grid_mass_over_1e12"], window["released_mean_mass"], rel_tol=1e-3),
                    f"{name}: grid_conc is not 1e12 times the release unit per cubic metre")
        concentrations[name] = [window["grid_mass_over_1e12"] for window in observed["windows"]]
    require(all(math.isclose(high, 1000 * low, rel_tol=1e-5)
                for low, high in zip(concentrations["declared"], concentrations["historical"])),
            "the historical control does not scale by 1,000")
    return report


def decode_particle_mass(path):
    """Read the native particle mass with the NetCDF library of the original image."""
    import inspect_oracle_netcdf as netcdf

    handle, variable, length = ctypes.c_int(), ctypes.c_int(), ctypes.c_size_t()
    netcdf.call("nc_open", str(path).encode(), 0, ctypes.byref(handle))
    netcdf.call("nc_inq_varid", handle, b"m001", ctypes.byref(variable))
    netcdf.call("nc_inq_attlen", handle, variable, b"units", ctypes.byref(length))
    unit = ctypes.create_string_buffer(length.value + 1)
    netcdf.call("nc_get_att_text", handle, variable, b"units", unit)
    rank, dimensions = ctypes.c_int(), (ctypes.c_int * 2)()
    netcdf.call("nc_inq_varndims", handle, variable, ctypes.byref(rank))
    require(rank.value == 2, "unexpected particle mass dimensions")
    netcdf.call("nc_inq_vardimid", handle, variable, dimensions)
    size = 1
    for dimension in dimensions:
        netcdf.call("nc_inq_dimlen", handle, dimension, ctypes.byref(length))
        size *= length.value
    values = (ctypes.c_float * size)()
    netcdf.call("nc_get_var_float", handle, variable, values)
    netcdf.call("nc_close", handle)
    return {"variable": "m001", "unit": unit.value.decode(), "count": size, "minimum": min(values),
            "maximum": max(values), "total": math.fsum(values)}


def execute(work, build_status):
    """Run both variants with the verified original in its locked image."""
    import oracle_release_build as release
    from oracle_ci_images import locked_image
    from oracle_environment import require_committed_products, require_environment_build
    from oracle_reference import resolve_reference
    from write_oracle_run_manifest import release_container, tree_hashes

    selection = resolve_reference(root=ROOT)
    checkout = release.selected_checkout(ROOT, selection, None)
    metadata = Path(json.loads(build_status.read_bytes())["metadata"])
    build = json.loads(metadata.read_bytes())
    image = locked_image(ROOT, "fortran", pull=False, environment=selection.environment)
    identity = release.release_identity(ROOT, selection, checkout, image,
                                        release.toolchain_identity(image["image_id"]))
    require(build["identity"] == identity and release.valid_release(metadata.parent, identity),
            "the build is not the verified original")
    require_environment_build(selection, build)
    require_committed_products(selection, build)
    runtime = json.loads(selection.manifest_path.read_bytes())["execution_profile"]["runtime_environment"]
    work.mkdir(parents=True)
    repository = (ROOT, "/workspace/flexpart-gpu", True)

    def weather(day):
        folder = work / f"weather-{day[0]}"
        folder.mkdir()
        subprocess.run(release_container(image["image_id"], [repository, (folder, "/meteo", False)],
                                         "/workspace/flexpart-gpu",
                                         ["python3", "scripts/generate_synthetic_grib.py", "--output-dir", "/meteo",
                                          *WEATHER_ARGUMENTS, "--start-date", day[0], "--hours", day[1]]),
                       check=True, stdout=subprocess.DEVNULL)
        return folder

    def model(name):
        folder = work / name
        options = folder / "options"
        shutil.copytree(CONFIG, options)
        (folder / "output").mkdir()
        (options / "SPECIES").mkdir()
        shutil.copy(checkout / "examples/Tracer/SPECIES/SPECIES_024", options / "SPECIES")
        for table in ("IGBP_int1.dat", "sfcdata.t", "sfcdepo.t"):
            shutil.copy(checkout / "options" / table, options)
        output_fields = (checkout / "options/PARTOPTIONS").read_text(encoding="utf-8")
        output_fields = output_fields.replace(".true.", ".false.")
        changed = {**variant_options(name), "PARTOPTIONS": with_value(output_fields, "MASS", ".true.")}
        for option, text in changed.items():
            (options / option).write_text(text, encoding="utf-8", newline="\n")
        (folder / "pathnames").write_text("./options/\n./output/\n/meteo/\n/meteo/AVAILABLE\n" + "=" * 44 + "\n",
                                          encoding="utf-8", newline="\n")
        with (folder / "fortran.log").open("wb") as log:
            result = subprocess.run(release_container(image["image_id"], [
                (work / "weather", "/meteo", True), (metadata.parent / "artifacts", "/oracle-build", True),
                (folder, "/run-case", False)], "/run-case", ["/oracle-build/FLEXPART"], runtime),
                stdout=log, stderr=subprocess.STDOUT)
        text = (folder / "fortran.log").read_text(encoding="utf-8", errors="replace")
        require(result.returncode == 0 and "CONGRATULATIONS" in text and selection.pinned_commit in text,
                f"the original failed: {folder / 'fortran.log'}")
        [particles] = (folder / "output").glob("partoutput_*.nc")
        particle_mass = json.loads(subprocess.check_output(release_container(
            image["image_id"], [repository, (folder / "output", "/output", True)], "/workspace/flexpart-gpu",
            ["python3", "-B", "scripts/etex/release_mass_proof.py", "decode", f"/output/{particles.name}"])))
        return name, {"exit_code": result.returncode, "options_sha256": tree_hashes(options),
                      "output_sha256": tree_hashes(folder / "output"), "log_sha256": digest(folder / "fortran.log"),
                      "particle_mass": particle_mass, "observation": observe(folder)}

    with ThreadPoolExecutor(2) as pool:
        days = list(pool.map(weather, WEATHER))
        merged = work / "weather"
        merged.mkdir()
        available = []
        for index, folder in enumerate(days):
            for path in folder.glob("EN*"):
                shutil.copy(path, merged)
            available += (folder / "AVAILABLE").read_text(encoding="utf-8").splitlines()[3 if index else 0:]
        (merged / "AVAILABLE").write_text("\n".join(available) + "\n", encoding="utf-8", newline="\n")
        runs = dict(pool.map(model, VARIANTS))
    require(release.verify_release(selection, checkout) == identity["source"], "the original source changed")
    return {
        "schema": SCHEMA, "native_mass_unit": "kg",
        "scope": "Unit and amount of the native release mass; no ETEX reference, no seed identity, no parity.",
        "pinned_commit": selection.pinned_commit, "environment": selection.environment,
        "reference_manifest_sha256": selection.manifest_sha256,
        "executable_sha256": build["oracle_executable_sha256"], "build_receipt_sha256": digest(metadata),
        "docker_image_id": image["image_id"], "runtime": runtime,
        "weather": {"arguments": WEATHER_ARGUMENTS, "days": WEATHER,
                    "generator_sha256": digest(SCRIPTS / "generate_synthetic_grib.py"),
                    "sha256": tree_hashes(merged)},
        "changed_options": {"COMMAND": {"NXSHIFT": GRID_SHIFT}, "PARTOPTIONS": "only MASS is written"},
        "runs": runs,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="execute both variants and write a new proof directory")
    run.add_argument("--build-status", type=Path, required=True)
    run.add_argument("--work", type=Path, required=True, help="new scratch directory")
    run.add_argument("--output", type=Path, required=True, help="new proof directory")
    commands.add_parser("verify", help="check the committed proof offline")
    commands.add_parser("decode").add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command == "decode":
        print(json.dumps(decode_particle_mass(args.path)))
        return
    if args.command == "run":
        require(not args.output.exists(), "refusing to overwrite existing evidence")
        report = json.loads(json.dumps(execute(args.work.resolve(), args.build_status)))
        for name in VARIANTS:
            shutil.copytree(args.work / name / "output", args.output / name / "output",
                            ignore=shutil.ignore_patterns(*HASH_ONLY))
            shutil.copy(args.work / name / "fortran.log", args.output / name)
        (args.output / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
        check(report, args.output)
    else:
        report = check(json.loads((PROOF / "report.json").read_bytes()))
    print(json.dumps({name: {"native_MASS": run["observation"]["release_header"]["mass_kg"],
                             "particle_mass": run["particle_mass"]} for name, run in report["runs"].items()}, indent=1))


if __name__ == "__main__":
    main()
