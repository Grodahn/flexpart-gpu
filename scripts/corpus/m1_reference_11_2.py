#!/usr/bin/env python3
"""FLEXPART 11.2 original-only M1 reference (#320).

``verify`` admits the published fixture offline. ``stage`` copies the prepared
inputs that the fixture's run manifest binds into a new run directory of
FLEXPART_DATA_ROOT, ``m1_reference_11_2_original.sh`` executes the original
routines on them, and ``compare`` requires every original output of that run to
equal the published one. The derivation of the inputs and the publisher are at
Git revision 9634d1b0.
"""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/corpus")]

import oracle_environment  # noqa: E402
import oracle_reference  # noqa: E402
from provenance import run_provenance as provenance  # noqa: E402
import m1_trajectory as replay  # noqa: E402

REFERENCE_VERSION = "11.2"
CASE_ID = "M1-ERA5-DET-320"
CANONICAL_CASE = f"fixtures/corpus/cases/{CASE_ID}.json"
FIXTURE = ROOT / "fixtures/etex/m1-reference-11.2-v1"
READER_ANALYSES = ("1994102321", "1994102400", "1994102403", "1994102406")
M1_MEMBERS = READER_ANALYSES[:3]
INPUT_GROUPS = ("columns", "initializer", "trajectory")
# Probe drivers linked against the qualified objects.
PROBE_SOURCES = {
    "reader": "scripts/etex/era5_reader_oracle.f90",
    "columns": "scripts/vertical/direct_oracle_driver.f90",
    "initializer": "scripts/interpolation/shared_height_initializer_oracle.f90",
    "geometry": "scripts/etex/m1_geometry_oracle.f90",
    "wind": "scripts/etex/m1_prepared_wind_oracle.f90",
    "attribution": "scripts/interpolation/shared_height_attribution_oracle.f90",
    "petterssen": "scripts/interpolation/era5_petterssen_oracle.f90",
}
# Original routines each probe must call and resolve from the qualified
# objects; mirrors link_probe in m1_reference_11_2_original.sh.
PROBE_ROUTINES = {
    "reader": ("windfields_mod_MOD_gridcheck_ecmwf", "windfields_mod_MOD_readwind_ecmwf"),
    "columns": ("verttransform_mod_MOD_verttransform_ecmwf_heights",),
    "initializer": ("verttransform_mod_MOD_verttransform_init",
                    "verttransform_mod_MOD_verttransform_ecmwf_heights"),
    "geometry": ("windfields_mod_MOD_readwind_ecmwf", "verttransform_mod_MOD_verttransform_ecmwf_heights"),
    "wind": ("windfields_mod_MOD_readwind_ecmwf", "verttransform_mod_MOD_verttransform_ecmwf",
             "verttransform_mod_MOD_verttransform_ecmwf_heights",
             "verttransform_mod_MOD_verttransform_ecmwf_windfields"),
    "attribution": ("windfields_mod_MOD_readwind_ecmwf", "verttransform_mod_MOD_verttransform_init",
                    "verttransform_mod_MOD_verttransform_ecmwf_heights"),
    "petterssen": ("windfields_mod_MOD_readwind_ecmwf", "verttransform_mod_MOD_verttransform_ecmwf",
                   "interpol_mod_MOD_interpol_wind", "interpol_mod_MOD_interpol_wind_short"),
}
PROBE_BINARIES = {
    "reader": "era5-reader-oracle", "columns": "vertical-direct-oracle",
    "initializer": "shared-height-initializer-oracle", "geometry": "m1-geometry-oracle",
    "wind": "m1-prepared-wind-oracle", "attribution": "shared-height-attribution-oracle",
    "petterssen": "era5-petterssen-oracle",
}


PROFILE = {"id": "flexpart-11.2-single-thread", "version": 1}
HANDOFF_SCHEMA = "flexpart-gpu.m1-reference-handoff.v1"
SUPPORT_SCHEMA = "flexpart-gpu.m1-native-geometry-support.v2"
SHARED_SLOTS = 138
# m1_geometry_oracle.f90 writes, per member and in this order, full 65x41
# grids of ps, oro, then 138 slots each of w, pressure, center AGL,
# interface pressure and interface AGL.
GEOMETRY_FIELDS = (("surface_pressure_pa", 1), ("orography_m", 1), ("w_interface_m_s", SHARED_SLOTS),
                   ("pressure_center_pa", SHARED_SLOTS), ("height_center_agl_m", SHARED_SLOTS),
                   ("pressure_interface_pa", SHARED_SLOTS), ("height_interface_agl_m", SHARED_SLOTS))
WIND_BYTES_PER_MEMBER = 22632
UNBOUND = ("run-manifest.json", "handoff.json", "negative-controls.json")
# NetCDF containers and logs carry the run time or the toolchain; their decoded values are compared.
EXEMPT_OUTPUTS = (".nc", ".log", "reader/comparison.json")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest_bytes(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    return digest_bytes(Path(path).read_bytes())


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def json_bytes(value):
    return (json.dumps(value, indent=2, allow_nan=False, sort_keys=False) + "\n").encode("utf-8")


def git(*args, cwd=ROOT):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout


def blob_ids(paths):
    """Git blob ids after the repository's clean filters (line-ending independent)."""
    return {path: git("hash-object", f"--path={path}", "--", path).decode().strip() for path in paths}


def verify_source(source, selection):
    """The pristine 11.2 checkout used for the observation build and options."""
    head = git("rev-parse", "HEAD", cwd=source).decode().strip()
    dirty = git("status", "--porcelain", "--untracked-files=all", cwd=source).decode()
    require(head == selection.pinned_commit and not dirty, f"11.2 checkout is not pristine: {source}")
    return {"path": str(source), "commit": head, "pristine": True}


def verify_build(status_path, selection):
    """Resolve the build status to a receipt and rehash every artifact."""
    status = load(status_path)
    require(status.get("schema") == "flexpart-gpu.oracle-build-status.v1"
            and status.get("status") in ("REUSED", "REBUILT"), "invalid build status")
    metadata = Path(status["metadata"])
    receipt = load(metadata)
    identity = receipt["identity"]
    require(identity["reference_version"] == REFERENCE_VERSION
            and identity["oracle_commit"] == selection.pinned_commit
            and identity["reference_manifest_sha256"] == selection.manifest_sha256
            and identity["source"]["pristine"] and receipt["source_after"]["pristine"]
            and identity["cache_key"] == status["cache_key"]
            and identity["docker_image_id"] == status["docker_image_id"],
            "build receipt does not attest the selected 11.2 pin")
    oracle_environment.require_environment_build(selection, receipt)
    oracle_environment.require_committed_products(selection, receipt)
    artifacts = metadata.parent / "artifacts"
    expected = dict(receipt["artifacts_sha256"], FLEXPART=receipt["oracle_executable_sha256"])
    require(sorted(p.name for p in artifacts.iterdir()) == sorted(expected),
            "artifact set differs from its receipt")
    for name, value in expected.items():
        require(digest(artifacts / name) == value, f"artifact changed: {name}")
    return {
        "cache_key": identity["cache_key"],
        "cache_dir": str(metadata.parent),
        "build_receipt_sha256": digest(metadata),
        "docker_image_id": identity["docker_image_id"],
        "docker_image_reference": identity["docker_image_reference"],
        "oracle_executable_sha256": receipt["oracle_executable_sha256"],
        "make_arguments": identity["build_profile"]["make_arguments"],
        "effective_fortran_flags": identity["build_profile"]["effective_fortran_flags"],
        "toolchain_sha256": identity["toolchain_sha256"],
        "artifact_count": len(receipt["artifacts_sha256"]),
    }


def stage(args):
    selection = oracle_reference.resolve_reference()
    run = Path(args.run).resolve()
    require(not run.exists(), f"run directory already exists: {run}")
    data_root = Path(os.environ["FLEXPART_DATA_ROOT"])
    require(data_root.is_absolute() and run.is_relative_to(data_root / "Target"),
            "run directory must be a new Target/ directory in FLEXPART_DATA_ROOT")
    verify_handoff(FIXTURE)
    build = verify_build(args.build_status, selection)
    source = verify_source(Path(args.source).resolve(), selection)
    inputs = run / "inputs"
    inputs.mkdir(parents=True)
    bound = {name: value for name, value in load(FIXTURE / "run-manifest.json")["artifacts"]["inputs"].items()
             if name.split("/")[0] in INPUT_GROUPS}
    for group in INPUT_GROUPS:
        shutil.copytree(Path(args.inputs).resolve() / group, inputs / group)
    staged = {path.relative_to(inputs).as_posix(): digest(path)
              for group in INPUT_GROUPS for path in (inputs / group).rglob("*") if path.is_file()}
    require(staged == bound, "inputs differ from the published run manifest: "
            f"{sorted(name for name in staged.keys() | bound.keys() if staged.get(name) != bound.get(name))}")
    (inputs / "trajectory.sha256").write_bytes(sha256_listing(inputs / "trajectory"))
    (inputs / "stage.json").write_bytes(json_bytes({
        "case_id": CASE_ID,
        "reference": selection.as_dict() | {"manifest_path": selection.manifest_path.relative_to(ROOT).as_posix()},
        "build": build, "source": source,
        "repository_head": git("rev-parse", "HEAD").decode().strip(),
        "probe_source_blobs": blob_ids(PROBE_SOURCES.values()),
        "run_manifest_sha256": digest(FIXTURE / "run-manifest.json"),
    }))
    print(json.dumps({"run": str(run), "cache_key": build["cache_key"]}))


def sha256_listing(directory):
    """Byte-for-byte the format written by the in-container staged.sha256."""
    files = sorted(p.relative_to(directory).as_posix() for p in (directory / "options").rglob("*")
                   if p.is_file())
    lines = [f"{digest(directory / name)}  {name}" for name in files]
    lines += [f"{digest(directory / name)}  {name}" for name in ("pathnames", "AVAILABLE")]
    return ("\n".join(lines) + "\n").encode()


def blob_id(data):
    """Git blob id of LF-normalized text (the repository's clean filter)."""
    data = data.replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def sha_lines(path):
    """Parse a sha256sum listing into {name: digest}."""
    return {name.lstrip("*"): value for value, name in
            (line.split(maxsplit=1) for line in Path(path).read_text(encoding="utf-8").splitlines())}


def first_token(path):
    return Path(path).read_text(encoding="utf-8").split()[0]


def verify_probes(original, stage_receipt):
    """Probe binaries linked from the verified objects with their routines."""
    for name, routines in PROBE_ROUTINES.items():
        directory = original / "probes" / name
        listing = sha_lines(directory / "build.sha256")
        binary = PROBE_BINARIES[name]
        require(set(listing) == {binary, "driver.f90", "driver.o", "call-sites.txt", "linked-routines.txt"},
                f"probe build listing incomplete: {name}")
        for file, value in listing.items():
            require(digest(directory / file) == value, f"probe artifact changed: {name}/{file}")
        require(blob_id((directory / "driver.f90").read_bytes())
                == stage_receipt["probe_source_blobs"][PROBE_SOURCES[name]],
                f"probe driver differs from the repository source: {name}")
        linked = [line.split()[-1] for line in (directory / "linked-routines.txt").read_text().splitlines()]
        require(linked == [f"__{routine}" for routine in routines], f"probe routine resolution: {name}")
        calls = (directory / "call-sites.txt").read_text(encoding="utf-8")
        require(all(f"__{routine}" in calls for routine in routines), f"probe call sites: {name}")
        for marker in ("checkout-before.txt", "checkout-after.txt"):
            require(first_token(directory / marker) == stage_receipt["source"]["commit"], f"probe checkout: {name}")


def verify_original(run, stage_receipt, build, selection):
    """Checkout pins, cache key, executables and observation flags of the run."""
    original = run / "original"
    for marker in ("checkout-before.txt", "checkout-after-probes.txt", "checkout-after-trajectory.txt",
                   "checkout-after.txt"):
        require(first_token(original / marker) == selection.pinned_commit, f"11.2 checkout changed: {marker}")
    require(first_token(original / "cache-key.txt") == build["cache_key"], "run used another cache entry")
    require(first_token(original / "pristine-executable.sha256") == build["oracle_executable_sha256"],
            "pristine executable is not the qualified executable")
    observation = first_token(original / "observation-executable.sha256")
    require(digest(original / "observation-build/FLEXPART") == observation, "observation executable changed")
    expected_flags = build["effective_fortran_flags"].replace("-O3 ", "-O0 ").replace(
        "-march=x86-64", "-march=x86-64 -g")
    flags = (original / "observation-flags.txt").read_text(encoding="utf-8").strip()
    require(flags == expected_flags, "observation build flags differ from the qualified profile")
    source_tree = sha_lines(original / "source.sha256")
    for name, value in source_tree.items():
        require(digest(original / "observation-build" / name) == value, f"observation source changed: {name}")


def derive_support(trace_text, initializer, geometry):
    """Original-only support: every bracket member of each observed query, .

    Ported from the original half of m1_geometry_support.support (#293): the
    current_pbl and endpoint queries select bilinear corners for both members
    of their time bracket; slope neighbours are the 4-neighbour halo.
    """
    rows = replay.index_trace(json.loads(line) for line in trace_text.splitlines())
    columns = {member: set() for member in M1_MEMBERS}
    queries = 0
    for row in rows.values():
        if row["stage"] not in ("current_pbl", "endpoint"):
            continue
        x, y, _ = map(replay.f32, replay.grid_xyz(row))
        i, j = math.floor(x), math.floor(y)
        require(1 <= i < 63 and 1 <= j < 39, "unsupported outer slope stencil")
        queries += 1
        for time in row["member_times_s"]:
            columns[M1_MEMBERS[replay.ANALYSES.index(replay.START + time)]].update(
                {(i, j), (i + 1, j), (i, j + 1), (i + 1, j + 1)})
    require(queries == 128, "incomplete original query coverage")
    initial_x, initial_y = initializer["selected_xy"]
    members = {}
    for member, time in zip(M1_MEMBERS, replay.ANALYSES, strict=True):
        corners = columns[member]
        require(corners, f"missing query corners for {member}")
        halo = {(x + dx, y + dy) for x, y in corners for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))} - corners
        start = {(initial_x, initial_y)} if member == initializer["member"] else set()
        members[member] = {
            "valid_time_epoch_seconds": time,
            "bilinear_cells": [list(cell) for cell in sorted(corners)],
            "slope_neighbors_only": [list(cell) for cell in sorted(halo)],
            "initializer_columns": [list(cell) for cell in sorted(start)],
            "geometry_cells": [list(cell) for cell in sorted(corners | halo | start)],
            "original_geometry_sha256": geometry[member],
        }
    return {
        "schema": SUPPORT_SCHEMA,
        "case_id": CASE_ID,
        "reference_version": REFERENCE_VERSION,
        "derivation": "original 11.2 trace current_pbl and endpoint queries plus the 11.2 #272 initializer column",
        "grid": {"nx": 65, "ny": 41, "origin_lon_lat_degrees": [-8, 43],
                 "spacing_degrees": [0.25, 0.25], "indexing": "zero-based southwest (x,y)"},
        "native_centers_top_down": list(range(137)),
        "native_interfaces_top_down": list(range(SHARED_SLOTS)),
        "shared_target_slots_bottom_up": list(range(SHARED_SLOTS)),
        "initializer_pressure_scan": {"member": initializer["member"], "y": initial_y,
                                      "x_inclusive": [0, initial_x]},
        "query_count": {"original": queries},
        "members": members,
    }


def gdb_trace(path):
    """The M1_TRACE payload of one GDB log (#280)."""
    return b"".join(line[len(b"M1_TRACE "):] + b"\n" for line in Path(path).read_bytes().splitlines()
                    if line.startswith(b"M1_TRACE "))


def output_path(original, mode, name):
    """Location of one output named by the published run manifest."""
    if mode.startswith("trajectory/"):
        return original / "trajectory" / name
    if name.startswith("reader/"):
        return original / name
    if name == "attribution/instrumented.f32":
        return original / "fields/attribution/instrumented/original.f32"
    return original / "fields" / name.removesuffix(".out")


def compare(args):
    """Require an executed run to reproduce every published original output."""
    selection = oracle_reference.resolve_reference()
    run = Path(args.run).resolve()
    verify_handoff(FIXTURE)
    stage_receipt = load(run / "inputs/stage.json")
    build = verify_build(args.build_status, selection)
    require(build == stage_receipt["build"], "build differs from the staged receipt")
    original = run / "original"
    verify_original(run, stage_receipt, build, selection)
    verify_probes(original, stage_receipt)
    reader = load(original / "reader/comparison.json")
    require(reader["state"] == "PASS" and sorted(reader["cases"]) == list(READER_ANALYSES),
            "the original reader envelope did not pass")
    compared, differences = 0, []
    for record in load(FIXTURE / "run-manifest.json")["executions"]:
        mode = record["realization"]["mode"]
        for name, value in record["outputs_sha256"].items() if mode != "publish" else ():
            path = output_path(original, mode, name)
            require(path.is_file(), f"missing original output: {name}")
            if not name.endswith(EXEMPT_OUTPUTS):
                compared += 1
                if digest(path) != value:
                    differences.append(name)
    decoded = load(run / "decode/trajectory.json")
    trajectory = original / "trajectory"
    for name, value in decoded["sha256"].items():
        require(digest(trajectory / name) == value, f"decoded trajectory file changed: {name}")
    for mode, key in (("trace", "frozen_trace"), ("ground", "ground_trace")):
        require(gdb_trace(trajectory / mode / "gdb.log") == decoded[key].encode(), f"{mode}: decoded another GDB log")
        compared += 1
        if decoded[key].encode() != (FIXTURE / f"trajectory/{key.replace('_', '-')}.txt").read_bytes():
            differences.append(key)
    published = load(FIXTURE / "trajectory/decision.json")
    for key, expected in (("native_particles", load(FIXTURE / "trajectory/native-particles.json")),
                          ("native_identity_with_pristine", published["native_identity_with_pristine"]),
                          ("ground_controls", published["ground_controls"])):
        compared += 1
        if decoded[key] != expected:
            differences.append(key)
    require(not differences, f"original outputs differ from the published reference: {differences}")
    print(json.dumps({"state": "REPRODUCED", "compared": compared, "environment": selection.environment}))


def canonical_case():
    """Identity of the canonical #51 v2 case manifest, as the published case binds it."""
    identity = provenance.case_manifest_identity(ROOT / CANONICAL_CASE)
    identity["manifest_path"] = CANONICAL_CASE
    return identity


def fixture_artifacts(fixture):
    return {p.relative_to(fixture).as_posix(): digest(p) for p in sorted(fixture.rglob("*"))
            if p.is_file() and p.name != "handoff.json"}


def verify_handoff(fixture, data_root=None):
    """Fail-closed admission of the reference for #325/#292."""
    # The published receipts bind the release manifest from before named environments.
    selection = oracle_reference.release_pin(root=ROOT)
    fixture = Path(fixture)
    handoff = load(fixture / "handoff.json")
    reference = handoff.get("reference", {})
    require(handoff.get("schema") == HANDOFF_SCHEMA and reference.get("version") == selection.version
            and reference.get("pinned_commit") == selection.pinned_commit
            and reference.get("manifest_sha256") == selection.manifest_sha256
            and reference.get("execution_profile") == PROFILE, "wrong FLEXPART reference for the M1 handoff")
    artifacts = handoff["artifacts"]
    require(fixture_artifacts(fixture) == artifacts, "handoff artifact set or hashes differ (mixed artifacts)")
    case = load(fixture / "case.json")
    require(case["case_id"] == handoff["case"]["successor_case_id"] == CASE_ID
            and case["supersedes"]["case_sha256"] == handoff["case"]["frozen_case_sha256"]
            and case["execution_profile"] == PROFILE
            and case.get("canonical_manifest") == canonical_case(), "successor case identity")
    heights = load(fixture / "initializer/heights.json")
    require(len(heights["heights_agl_m"]) == SHARED_SLOTS
            and case["shared_target"]["wind_heights_m"] == heights["heights_agl_m"],
            "missing or inconsistent shared-target level")
    support = load(fixture / "geometry/support.json")
    require(support.get("schema") == SUPPORT_SCHEMA and support.get("reference_version") == REFERENCE_VERSION
            and support.get("case_id") == CASE_ID, "support is not the versioned 11.2 support")
    require(set(support["members"]) == set(M1_MEMBERS), "missing support member")
    geometry = {m: support["members"][m]["original_geometry_sha256"] for m in M1_MEMBERS}
    trace = (fixture / "trajectory/frozen-trace.txt").read_text(encoding="utf-8")
    expected = derive_support(trace, heights, geometry)
    require(expected == support, "support stencil does not match the 11.2 trajectory queries")
    with zipfile.ZipFile(fixture / "geometry/cells.zip") as archive:
        names = archive.namelist()
        require(names == [f"{m}.cells.f32" for m in M1_MEMBERS], "missing geometry member")
        for member in M1_MEMBERS:
            require(len(archive.read(f"{member}.cells.f32")) == 4 * len(support["members"][member]["geometry_cells"])
                    * sum(count for _, count in GEOMETRY_FIELDS), f"missing geometry level or cell: {member}")
    with zipfile.ZipFile(fixture / "prepared-wind/original.zip") as archive:
        require(archive.namelist() == [f"{m}.original.f32" for m in M1_MEMBERS]
                and all(len(archive.read(n)) == WIND_BYTES_PER_MEMBER for n in archive.namelist()),
                "missing prepared-wind member")
    require(all(row["bilinear_cells"] == load(fixture / "prepared-wind/columns.json")["columns_xy"]
                for row in support["members"].values()), "prepared-wind stencil differs from support")
    eta = load(fixture / "eta-w/handoff-manifest.json")
    require(sorted(eta["cases"]) == list(READER_ANALYSES), "missing reader member")
    reader = load(fixture / "reader/comparison.json")
    require(reader["state"] == "PASS" and reader["flexpart_reference"] == REFERENCE_VERSION
            and sorted(reader["cases"]) == list(READER_ANALYSES), "reader envelope reference or member")
    manifest = load(fixture / "run-manifest.json")
    try:
        oracle_reference.require_run_reference(selection, manifest)
        provenance.verify_manifest_integrity(manifest)
    except (oracle_reference.ReferenceSelectionError, provenance.ProvenanceError) as exc:
        raise ValueError(f"run manifest does not attest the 11.2 reference: {exc}") from exc
    require(handoff["run_manifest_sha256"] == digest(fixture / "run-manifest.json"), "run manifest binding")
    produced = manifest["artifacts"]["outputs"]
    bound = {name[len("fixture/"):]: value for name, value in produced.items() if name.startswith("fixture/")}
    require(bound == {n: v for n, v in artifacts.items() if n not in UNBOUND},
            "run manifest does not bind the published original outputs (mixed artifacts)")
    native = load(fixture / "trajectory/native-particles.json")
    require(native["m001"] == [[1.0, 1.0]] * 16, "native mass")
    require(all(produced[f"geometry/{m}.geometry.f32"] == geometry[m]
                and produced[f"wind/{m}.original.f32"] == produced[f"wind-repeat/{m}.original.f32"]
                for m in M1_MEMBERS), "geometry or prepared-wind repeat bindings")
    with zipfile.ZipFile(fixture / "prepared-wind/original.zip") as archive:
        require(all(digest_bytes(archive.read(f"{m}.original.f32")) == produced[f"wind/{m}.original.f32"]
                    for m in M1_MEMBERS), "prepared-wind archive differs from the executed output")
    lock = sha_lines(fixture / "eta-w/geometry-output.sha256.txt")
    require(all(produced[f"columns/{name}.out"] == value for name, value in lock.items()
                if not name.endswith(".tokens")) and len(lock) == 48, "direct column outputs")
    for path, value in handoff["data_root_artifacts"].items():
        if data_root is not None:
            require(digest(Path(data_root) / path) == value, f"data-root artifact changed: {path}")
    return handoff


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    staging = commands.add_parser("stage", help="verify and stage the published inputs into a new run directory")
    staging.add_argument("--source", required=True, help="pristine v11.2 checkout")
    staging.add_argument("--inputs", required=True, help="inputs directory of the published run")
    comparing = commands.add_parser("compare", help="compare an executed run with the published originals")
    for command in (staging, comparing):
        command.add_argument("--run", required=True)
        command.add_argument("--build-status", required=True)
    verifying = commands.add_parser("verify", help="fail-closed admission of the published handoff")
    verifying.add_argument("--data-root", help="also rehash the FLEXPART_DATA_ROOT artifacts")
    args = parser.parse_args()
    if args.command == "verify":
        verify_handoff(FIXTURE, data_root=args.data_root)
        print(json.dumps({"fixture": str(FIXTURE), "state": "ADMITTED"}))
    else:
        {"stage": stage, "compare": compare}[args.command](args)


if __name__ == "__main__":
    main()
