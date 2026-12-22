#!/usr/bin/env python3
"""Stage and publish the #320 FLEXPART 11.2 original-only M1 reference.

``stage`` verifies the #318 target build, the pristine 11.2 checkout and every
reused input against its frozen receipt, then writes a new run directory in
FLEXPART_DATA_ROOT. Nothing staged here is a FLEXPART output: the physical
options are regenerated from the unchanged #277 declaration and must be
byte-identical to its receipt, meteorology is the shared provider/flex_extract
input, and column/initializer inputs are the frozen #264/#272 inputs.
``m1_reference_11_2_original.sh`` then executes the original routines and
``publish`` verifies the original outputs and writes the versioned fixture.
"""

import argparse
from datetime import datetime
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts/corpus"))
sys.path.insert(0, str(ROOT / "scripts/etex"))
sys.path.insert(0, str(ROOT / "scripts/interpolation"))
sys.path.insert(0, str(ROOT / "scripts/vertical"))

import oracle_environment  # noqa: E402
import oracle_reference  # noqa: E402
from provenance import run_provenance as provenance  # noqa: E402
import compare_oracle_column as column_oracle  # noqa: E402
import replay_m1_paired_production as replay  # noqa: E402

REFERENCE_VERSION = "11.2"
SUCCESSOR_CASE_ID = "M1-ERA5-DET-320"
FROZEN_CASE_ID = "M1-ERA5-DET-277"
FROZEN_RECEIPT = ROOT / "fixtures/etex/m1-oracle-preflight-v1.json"
# Canonical #51 v2 successor manifest under the 11.2 profile (#324 successor rule).
CANONICAL_CASE = f"fixtures/corpus/cases/{SUCCESSOR_CASE_ID}.json"
FIXTURE = ROOT / "fixtures/etex/m1-reference-11.2-v1"
HANDOFF_V1 = ROOT / "fixtures/etex/eta-w-handoff-v1/handoff-manifest.json"
VERTICAL_RECEIPTS = ROOT / "fixtures/etex/reader-envelope-v1/vertical-inputs.json"
NATIVE_MINI = ROOT / "fixtures/etex/native-mini"
READER_ANALYSES = ("1994102321", "1994102400", "1994102403", "1994102406")
M1_MEMBERS = READER_ANALYSES[:3]
# Repository probe sources reused unchanged; their git blob ids are recorded so
# the provenance does not depend on the checkout's line endings.
PROBE_SOURCES = {
    "reader": "scripts/etex/era5_reader_oracle.f90",
    "columns": "scripts/vertical/direct_oracle_driver.f90",
    "initializer": "scripts/interpolation/shared_height_initializer_oracle.f90",
    "geometry": "scripts/etex/m1_geometry_oracle.f90",
    "wind": "scripts/etex/m1_prepared_wind_oracle.f90",
    "attribution": "scripts/interpolation/shared_height_attribution_oracle.f90",
    "petterssen": "scripts/interpolation/era5_petterssen_oracle.f90",
}
RECIPE_SOURCES = (
    "scripts/corpus/m1_reference_11_2.py",
    "scripts/corpus/m1_reference_11_2_original.sh",
    "scripts/corpus/m1_reference_11_2_run.sh",
    "scripts/corpus/m1_reference_11_2_observer.Dockerfile",
    "scripts/corpus/stage_m1_wind_decision.py",
    "scripts/corpus/trace_m1_wind_decision.gdb.py",
    "scripts/corpus/trace_m1_petterssen_x.gdb.py",
    "scripts/etex/check_reader_envelope.py",
    "scripts/interpolation/stage_shared_height_initializer.py",
    "scripts/interpolation/instrument_shared_height_attribution.py",
    "scripts/vertical/prepare_oracle_column.py",
    "scripts/vertical/compare_oracle_column.py",
    "scripts/etex/audit_eta_w_handoff.py",
    "scripts/corpus/decode_m1_reference_11_2.py",
    "scripts/corpus/report_m1_wind_decision.py",
    "scripts/corpus/replay_m1_paired_production.py",
)
# With an environment the observer recipe differs and ecCodes is measured (#415).
ENVIRONMENT_SOURCES = tuple(
    path.replace("observer.Dockerfile", "observer_resolute.Dockerfile") for path in RECIPE_SOURCES
) + ("scripts/oracle_eccodes_identity.py",)
# Original routines each probe must call and resolve from the cached #318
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


def target_selection(environment=None):
    selection = oracle_reference.resolve_reference("target", environment=environment)
    require(selection.version == REFERENCE_VERSION, "target reference is not FLEXPART 11.2")
    return selection


def verify_source(source, selection):
    """The pristine 11.2 checkout used for the observation build and options."""
    head = git("rev-parse", "HEAD", cwd=source).decode().strip()
    dirty = git("status", "--porcelain", "--untracked-files=all", cwd=source).decode()
    require(head == selection.pinned_commit and not dirty, f"11.2 checkout is not pristine: {source}")
    return {"path": str(source), "commit": head, "pristine": True}


def verify_build(status_path, selection):
    """Resolve the #318 build status to a receipt and rehash every artifact."""
    status = load(status_path)
    require(status.get("schema") == "flexpart-gpu.oracle-build-status.v1"
            and status.get("status") in ("REUSED", "REBUILT"), "invalid #318 build status")
    metadata = Path(status["metadata"])
    receipt = load(metadata)
    identity = receipt["identity"]
    require(identity["reference_version"] == REFERENCE_VERSION
            and identity["oracle_commit"] == selection.pinned_commit
            and identity["reference_manifest_sha256"] == selection.manifest_sha256
            and identity["source"]["pristine"] and receipt["source_after"]["pristine"]
            and identity["cache_key"] == status["cache_key"]
            and identity["docker_image_id"] == status["docker_image_id"],
            "#318 build receipt does not attest the selected 11.2 pin")
    if selection.environment is not None:
        oracle_environment.require_environment_build(selection, receipt)
    artifacts = metadata.parent / "artifacts"
    expected = dict(receipt["artifacts_sha256"], FLEXPART=receipt["oracle_executable_sha256"])
    require(sorted(p.name for p in artifacts.iterdir()) == sorted(expected),
            "#318 artifact set differs from its receipt")
    for name, value in expected.items():
        require(digest(artifacts / name) == value, f"#318 artifact changed: {name}")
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


def verify_provider_bytes():
    """M1-SOURCE-ERA5: provider GRIB bytes against their retrieval manifests."""
    checked = {}
    for manifest in sorted(NATIVE_MINI.glob("*.json")):
        record = load(manifest)
        if not isinstance(record, dict) or "sha256" not in record or "file" not in record:
            continue
        path = NATIVE_MINI / record["file"]
        require(path.stat().st_size == record.get("bytes", path.stat().st_size)
                and digest(path) == record["sha256"], f"ERA5 provider bytes changed: {path}")
        checked[f"fixtures/etex/native-mini/{record['file']}"] = record["sha256"]
    require(checked, "no ERA5 provider manifests found")
    return checked


def extract_options(source, destination):
    """Canonical 11.2 option blobs (independent of checkout line endings)."""
    archive = git("archive", "--format=tar", "HEAD", "options", cwd=source)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(destination, filter="data")
    return destination / "options"


def sha256_listing(directory):
    """Byte-for-byte the format written by the in-container staged.sha256."""
    files = sorted(p.relative_to(directory).as_posix() for p in (directory / "options").rglob("*")
                   if p.is_file())
    lines = [f"{digest(directory / name)}  {name}" for name in files]
    lines += [f"{digest(directory / name)}  {name}" for name in ("pathnames", "AVAILABLE")]
    return ("\n".join(lines) + "\n").encode()


def stage_trajectory(source, reader_dir, output):
    """Regenerate the #277 options with the unchanged generator and 11.2 ancillaries."""
    import stage_m1_wind_decision as wind_stage

    with tempfile.TemporaryDirectory(prefix="m1-320-options-") as temp:
        options = extract_options(source, Path(temp))
        report = wind_stage.stage(options, reader_dir, output / "trajectory")
    receipt = load(FROZEN_RECEIPT)
    staged = output / "trajectory/options"
    for name, value in receipt["staged_options_sha256"].items():
        require(digest(staged / name) == value, f"physical option differs from #277: {name}")
    (output / "trajectory.sha256").write_bytes(sha256_listing(output / "trajectory"))
    return {
        "physical_options_sha256": receipt["staged_options_sha256"],
        "physical_options_identical_to_frozen_277": True,
        "ancillary_options_sha256": {
            name: digest(staged / name) for name in ("IGBP_int1.dat", "sfcdata.t", "sfcdepo.t", "PARTOPTIONS")
        },
        "available": digest(output / "trajectory/AVAILABLE"),
        "pathnames": digest(output / "trajectory/pathnames"),
        "staged_listing_sha256": digest(output / "trajectory.sha256"),
        "meteorology_complete_grib_sha256": {
            stamp: digest(reader_dir / stamp / "complete.grib") for stamp in M1_MEMBERS
        },
        "input_equivalence_52": {"verdict": report["verdict"],
                                 "not_demonstrated_fields": [field["field_id"] for field in report["fields"]
                                                             if field["status"] == "not_demonstrated"]},
    }


def stage_initializer(handoff, output):
    import stage_shared_height_initializer as initializer

    initializer.stage(handoff / initializer.CASE / "snapshot.json", output / "initializer")
    return load(output / "initializer/inputs.json")


def column_inputs(eta, case, source, work):
    """Rebuild the #264 direct-column inputs exactly as audit_eta_w_handoff does."""
    analysis = datetime.strptime(case, "%Y%m%d%H")
    prepared, pv, _ = eta.decode(source / "fort.15", analysis,
                                 {77: 137, 130: 137, 131: 137, 132: 137, 133: 137, 134: 1})
    surface_path = work / f"{case}-surface.grib"
    model_bytes = (source / "fort.15").read_bytes()
    surface_path.write_bytes((source / "prepared.grib").read_bytes()[len(model_bytes):])
    surface, _, _ = eta.decode(surface_path, analysis, dict.fromkeys(eta.SURFACE, 1))
    result = {}
    for name, (lon, lat) in eta.COLUMNS.items():
        row = int((53. - lat) * 4.)
        col = int((lon + 8.) * 4.)
        cell = row * 65 + col
        values_by_field = {
            "surface_pressure": [prepared[134, 1][cell]],
            "temperature": [prepared[130, k][cell] for k in range(1, 138)],
            "specific_humidity": [prepared[133, k][cell] for k in range(1, 138)],
            "temperature2m": [surface[167, 0][cell]],
            "dewpoint2m": [surface[168, 0][cell]],
            "orography": [surface[129, 0][cell] / eta.GRAVITY],
        }
        column = eta.snapshot(analysis, pv, eta.np.array(values_by_field["surface_pressure"]), 1, 1, lon, lat)
        for field in column["fields"]:
            field["values"] = values_by_field[field["id"]]
            if field["vertical_staggering"] == "level_center":
                field["shape"][-1] = 137
        motion = eta.load(ROOT / "fixtures/vertical/synthetic-omega-interface-v1.json")
        motion["values"] = eta.prepare_motion(prepared, cell)
        motion["provenance"]["source_id"] = f"fort.15:{digest(source / 'fort.15')}:{case}:{row}:{col}"
        snapshot_path, motion_path = work / f"{case}-{name}-snapshot.json", work / f"{case}-{name}-motion.json"
        actual = work / f"{case}-{name}-oracle-input.txt"
        eta.write(snapshot_path, column)
        eta.write(motion_path, motion)
        subprocess.run([sys.executable, ROOT / "scripts/vertical/prepare_oracle_column.py",
                        "--snapshot", snapshot_path, "--motion", motion_path, "--output", actual], check=True)
        tokens = actual.read_text(encoding="utf-8").splitlines()
        tokens[-138:] = ["1.0"] * 138
        result[name] = (actual.read_text(encoding="utf-8"), "\n".join(tokens) + "\n")
    return result


def stage_columns(vertical_dir, output):
    import audit_eta_w_handoff as eta

    lock = {name: value for value, name in (line.split() for line in eta.GEOMETRY_LOCK.read_text().splitlines())}
    receipts = load(VERTICAL_RECEIPTS)["cases"]
    target = output / "columns"
    target.mkdir()
    names, record = [], {}
    with tempfile.TemporaryDirectory(prefix="m1-320-columns-") as temp:
        for case in eta.CASES:
            source = vertical_dir / datetime.strptime(case, "%Y%m%d%H").strftime("run-%d-%H")
            for name, value in receipts[source.name].items():
                require(digest(source / name) == value, f"#264 prepared input changed: {source / name}")
            for column, (actual, unit) in column_inputs(eta, case, source, Path(temp)).items():
                for suffix, text in (("actual", actual), ("output", unit)):
                    stem = f"{source.name}-{column}.{suffix}"
                    tokens = " ".join(text.split()).encode("ascii")
                    require(digest_bytes(tokens) == lock[f"{stem}.tokens"],
                            f"#264 column input differs from its frozen tokens: {stem}")
                    path = target / f"{stem}.input"
                    path.write_bytes(text.encode("utf-8"))
                    names.append(stem)
                    record[stem] = {"input_sha256": digest(path), "tokens_sha256": lock[f"{stem}.tokens"]}
    (target / "names.txt").write_bytes(("\n".join(names) + "\n").encode())
    return record


def reuse_inputs(retained, output):
    """Copy prepared inputs of a published run; the committed #53 manifest binds every file."""
    verify_handoff(FIXTURE, target_selection())
    groups = ("columns", "initializer", "trajectory")
    bound = {name: value for name, value in load(FIXTURE / "run-manifest.json")["artifacts"]["inputs"].items()
             if name.split("/")[0] in groups}
    for group in groups:
        shutil.copytree(retained / group, output / group)
    staged = {path.relative_to(output).as_posix(): digest(path)
              for group in groups for path in (output / group).rglob("*") if path.is_file()}
    require(staged == bound, "retained inputs differ from the published #320 run manifest: "
            f"{sorted(name for name in staged.keys() | bound.keys() if staged.get(name) != bound.get(name))}")
    (output / "trajectory.sha256").write_bytes(sha256_listing(output / "trajectory"))
    return {"path": str(retained), "files": len(staged),
            "run_manifest_sha256": digest(FIXTURE / "run-manifest.json")}


def stage(args):
    selection = target_selection(args.environment)
    run = Path(args.run).resolve()
    require(not run.exists(), f"run directory already exists: {run}")
    data_root = Path(os.environ["FLEXPART_DATA_ROOT"])
    require(data_root.is_absolute() and run.is_relative_to(data_root / "Target"),
            "run directory must be a new Target/ directory in FLEXPART_DATA_ROOT")
    canonical_successor_case()
    build = verify_build(args.build_status, selection)
    source = verify_source(Path(args.source).resolve(), selection)
    provider = verify_provider_bytes()
    readers = data_root / "Target/issue-266"
    inputs = run / "inputs"
    inputs.mkdir(parents=True)
    recipes = RECIPE_SOURCES if args.environment is None else ENVIRONMENT_SOURCES
    receipt = {
        "schema": "flexpart-gpu.m1-reference-stage.v1",
        "issue": 320,
        "successor_case_id": SUCCESSOR_CASE_ID,
        "reference": selection.as_dict() | {"manifest_path": selection.manifest_path.relative_to(ROOT).as_posix()},
        "build": build,
        "source": source,
        "repository_head": git("rev-parse", "HEAD").decode().strip(),
        "probe_source_blobs": blob_ids(PROBE_SOURCES.values()),
        "recipe_source_blobs": blob_ids(recipes),
        "provider_bytes_sha256": provider,
    }
    if args.reuse_inputs:
        receipt["reused_inputs"] = reuse_inputs(Path(args.reuse_inputs).resolve(), inputs)
    else:
        receipt |= prepare_inputs(args, readers, inputs)
    (inputs / "stage.json").write_bytes(json_bytes(receipt))
    print(json.dumps({"run": str(run), "cache_key": build["cache_key"]}))


def prepare_inputs(args, readers, inputs):
    """Regenerate every prepared input from its frozen #264, #272 and #277 source."""
    trajectory = stage_trajectory(Path(args.source).resolve(), readers / "reader-review-4", inputs)
    handoff = Path(args.handoff).resolve()
    handoff_receipt = load(HANDOFF_V1)
    for case, member in handoff_receipt["cases"].items():
        for role in ("snapshot", "motion"):
            require(digest(handoff / case / f"{role}.json") == member[f"{role}_sha256"],
                    f"#264 typed handoff input changed: {case} {role}")
    initializer = stage_initializer(handoff, inputs)
    columns = stage_columns(readers / "vertical-replay", inputs)
    return {
        "typed_handoff_inputs": {"path": str(handoff), "manifest_v1_sha256": digest(HANDOFF_V1)},
        "trajectory": trajectory,
        "initializer": initializer,
        "columns": columns,
    }


PROFILE = {"id": "flexpart-11.2-single-thread", "version": 1}
HANDOFF_SCHEMA = "flexpart-gpu.m1-reference-handoff.v1"
SUPPORT_SCHEMA = "flexpart-gpu.m1-native-geometry-support.v2"
GRID_SHAPE = (41, 65)
SHARED_SLOTS = 138
# m1_geometry_oracle.f90 writes, per member and in this order, full 65x41
# grids of ps, oro, then 138 slots each of w, pressure, center AGL,
# interface pressure and interface AGL.
GEOMETRY_FIELDS = (("surface_pressure_pa", 1), ("orography_m", 1), ("w_interface_m_s", SHARED_SLOTS),
                   ("pressure_center_pa", SHARED_SLOTS), ("height_center_agl_m", SHARED_SLOTS),
                   ("pressure_interface_pa", SHARED_SLOTS), ("height_interface_agl_m", SHARED_SLOTS))
# m1_prepared_wind_oracle.f90 hard-codes its four probe columns (zero-based x, y).
WIND_PROBE_COLUMNS = [[24, 20], [24, 21], [25, 20], [25, 21]]
WIND_BYTES_PER_MEMBER = 22632
GEOMETRY_BYTES_PER_MEMBER = 7376720
INITIALIZER_CONTROLS = ("ordering", "first", "no_match")
TRAJECTORY_MODES = ("pristine", "pristine-repeat", "observation", "trace", "ground", "update-xy")
NAMELISTS = ("COMMAND", "RELEASES", "SPECIES_024", "OUTGRID", "PARTOPTIONS")
NATIVE_PARTICLES = "partoutput_19941023233000_init.nc"
ZIP_TIME = (1994, 10, 23, 23, 30, 0)
V1_RUN_MANIFEST = ROOT / "fixtures/etex/m1-wind-decision-v1/run-manifest.json"
UNSUPPORTED = (
    "Paired candidate trajectories, candidate geometry/wind comparisons and any M1 verdict (#325).",
    "Trajectory, position or mass tolerances: #292 receives the reference and profile only.",
    "Scientific 11.1-versus-11.2 differences: byte identities to 11.1 are provenance facts only.",
    "A canonical #51 v2 case document under the 11.2 execution profile (schema hard-codes 11.1).",
    "Stochastic turbulence, convection, deposition, decay and nested domains (disabled in this case).",
    "ERA5 member 1994-10-24 06 UTC for transport: reader-admitted, never sampled by the trajectory.",
)


def blob_id(data):
    """Git blob id of LF-normalized text (the repository's clean filter)."""
    data = data.replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def lf_sha256(data):
    """SHA-256 of LF-normalized text, independent of the checkout's line endings."""
    return digest_bytes(data.replace(b"\r\n", b"\n"))


def sha_lines(path):
    """Parse a sha256sum listing into {name: digest}."""
    return {name.lstrip("*"): value for value, name in
            (line.split(maxsplit=1) for line in Path(path).read_text(encoding="utf-8").splitlines())}


def first_token(path):
    return Path(path).read_text(encoding="utf-8").split()[0]


def deterministic_zip(path, members):
    """Byte-stable archive: fixed order, timestamp and permissions."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in members:
            info = zipfile.ZipInfo(name, ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)


def parse_namelist(text):
    """FLEXPART namelist echo as {group: {KEY: raw value}} (one group instance each)."""
    groups, current = {}, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("&"):
            current = groups.setdefault(line[1:], {})
        elif line == "/":
            current = None
        elif current is not None and "=" in line:
            key, value = line.split("=", 1)
            current[key.strip()] = value.strip().rstrip(",").strip()
    return groups


def f32_equal(text, declared):
    return numpy_float32(float(text)) == numpy_float32(declared)


def numpy_float32(value):
    import numpy as np

    return np.float32(value)


def verify_probes(original, stage_receipt, build):
    """Probe binaries linked from the verified cache objects with their routines."""
    record = {}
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
        driver = (directory / "driver.f90").read_bytes()
        record[name] = {"driver": PROBE_SOURCES[name], "driver_git_blob": blob_id(driver),
                        "driver_lf_sha256": lf_sha256(driver),
                        "binary_sha256": listing[binary], "routines": list(routines),
                        "linked_objects": f"#318 cache {build['cache_key']} artifacts except FLEXPART.o"}
    return record


def verify_original(run, stage_receipt, build, selection):
    """Checkout pins, cache key, executables and observation flags of the run."""
    original = run / "original"
    for marker in ("checkout-before.txt", "checkout-after-probes.txt", "checkout-after-trajectory.txt",
                   "checkout-after.txt"):
        require(first_token(original / marker) == selection.pinned_commit, f"11.2 checkout changed: {marker}")
    require(first_token(original / "cache-key.txt") == build["cache_key"], "run used another #318 cache entry")
    require(first_token(original / "pristine-executable.sha256") == build["oracle_executable_sha256"],
            "pristine executable is not the #318 executable")
    observation = first_token(original / "observation-executable.sha256")
    require(digest(original / "observation-build/FLEXPART") == observation, "observation executable changed")
    expected_flags = build["effective_fortran_flags"].replace("-O3 ", "-O0 ").replace(
        "-march=x86-64", "-march=x86-64 -g")
    flags = (original / "observation-flags.txt").read_text(encoding="utf-8").strip()
    require(flags == expected_flags, "observation build flags differ from the qualified profile")
    source_tree = sha_lines(original / "source.sha256")
    for name, value in source_tree.items():
        require(digest(original / "observation-build" / name) == value, f"observation source changed: {name}")
    return {"observation_executable_sha256": observation, "observation_fortran_flags": flags,
            "observation_source_tree_sha256": digest(original / "source.sha256")}


def check_reader(original, probes):
    report = load(original / "reader/comparison.json")
    require(report["state"] == "PASS" and report["flexpart_reference"] == REFERENCE_VERSION
            and report["reader_sha256"] == probes["reader"]["binary_sha256"]
            and sorted(report["cases"]) == list(READER_ANALYSES), "11.2 reader envelope did not pass")
    for stamp, case in report["cases"].items():
        require(case["positive_exit_code"] == 0 and case["negative_exit_code"] == 1,
                f"reader exit receipts: {stamp}")
    return report


def column_lock(original, inputs):
    """#264 lock format: original output bytes plus the consumed input tokens."""
    lines = []
    for stem in (inputs / "columns/names.txt").read_text(encoding="utf-8").split():
        output = original / "fields/columns" / stem
        parsed = column_oracle.read_oracle(output)
        require(parsed["execution_mode"] == "pinned_routine" and len(parsed["levels"]) == 137
                and parsed["motion"] is not None and len(parsed["motion"]) == SHARED_SLOTS,
                f"invalid original column output: {stem}")
        tokens = " ".join((inputs / "columns" / f"{stem}.input").read_text(encoding="utf-8").split())
        lines += [f"{digest(output)}  {stem}", f"{digest_bytes(tokens.encode('ascii'))}  {stem}.tokens"]
    return ("\n".join(lines) + "\n").encode()


def initializer_heights(original):
    rows = (original / "fields/initializer/era5.output").read_text(encoding="utf-8").splitlines()
    x, y, pressure = rows[0].split()
    heights = []
    for index, row in enumerate(rows[1:], 1):
        level, value = row.split()
        require(int(level) == index, "initializer level order")
        heights.append(float(value))
    require(len(heights) == SHARED_SLOTS and heights[0] == 0.0, "initializer must emit 138 shared heights")
    controls = {}
    for name in INITIALIZER_CONTROLS:
        lines = (original / f"fields/initializer/{name}.output").read_text(encoding="utf-8").splitlines()
        require(len(lines) == SHARED_SLOTS + 1, f"initializer control incomplete: {name}")
        controls[name] = {"selected_xy": [int(v) for v in lines[0].split()[:2]],
                          "output_sha256": digest(original / f"fields/initializer/{name}.output")}
    return {"member": M1_MEMBERS[0], "selected_xy": [int(x), int(y)], "surface_pressure_pa": float(pressure),
            "heights_agl_m": heights, "raw_output_sha256": digest(original / "fields/initializer/era5.output"),
            "controls": controls}


def derive_support(trace_text, initializer, geometry):
    """Original-only support: every bracket member of each observed query, independently of v1.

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
        "case_id": SUCCESSOR_CASE_ID,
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


def geometry_cells(original, support):
    """Extract the support columns from the full original geometry grids."""
    import numpy as np

    archive = []
    for member, row in support["members"].items():
        data = np.fromfile(original / f"fields/geometry/{member}.geometry.f32", dtype="<f4")
        require(data.size * 4 == GEOMETRY_BYTES_PER_MEMBER and np.isfinite(data).all(),
                f"invalid original geometry: {member}")
        grids = data.reshape(-1, *GRID_SHAPE)
        cells = np.stack([grids[:, y, x] for x, y in row["geometry_cells"]]).astype("<f4")
        archive.append((f"{member}.cells.f32", cells.tobytes()))
    return archive


def trajectory_receipts(trajectory, decoded):
    """Re-hash every decoded file and parse termination and mass receipts."""
    for name, value in decoded["sha256"].items():
        require(digest(trajectory / name) == value, f"decoded trajectory file changed: {name}")
    for mode in TRAJECTORY_MODES:
        require(first_token(trajectory / mode / "exit-code.txt") == "0", f"{mode} did not exit 0")
    require(all(decoded["native_identity_with_pristine"].values())
            and set(decoded["native_identity_with_pristine"]) == set(TRAJECTORY_MODES) - {"ground"}
            and decoded["ground_native_differs"], "probe-versus-pristine native identity")
    pristine = {n: v for n, v in decoded["sha256"].items() if n.startswith("pristine/output/")}
    require(all(decoded["sha256"][n.replace("pristine/", "pristine-repeat/", 1)] == v for n, v in pristine.items()),
            "pristine repeat output bytes differ")
    receipts = {}
    for mode in ("pristine", "pristine-repeat"):
        lines = [line.strip() for line in (trajectory / mode / "stdout.log").read_text().splitlines()]
        alive = [" ".join(line.split()) for line in lines if line.startswith("Alive:")]
        require("Total mass released: 1.6000000E+01" in lines
                and alive == ["Alive: 16 Total spawned: 16 Terminated: 0"] * 2
                and "CONGRATULATIONS: YOU HAVE SUCCESSFULLY COMPLETED A FLEXPART MODEL RUN!" in lines,
                f"{mode} termination or mass receipt")
        receipts[mode] = {"total_mass_released_kg": 16.0, "alive_at_outputs": [16, 16],
                          "spawned_at_outputs": [16, 16], "terminated_at_outputs": [0, 0]}
    require(decoded["native_particles"]["m001"] == [[1.0, 1.0]] * 16, "native mass differs from 16 x 1 kg")
    return receipts


def gdb_trace(path):
    """The M1_TRACE payload exactly as report_m1_wind_decision.trace extracts it (#280)."""
    return b"".join(line[len(b"M1_TRACE "):] + b"\n" for line in Path(path).read_bytes().splitlines()
                    if line.startswith(b"M1_TRACE "))


def stdout_physics(path):
    lines = [" ".join(line.split()) for line in Path(path).read_text().splitlines()]
    required = ("Git: d511c8cf8877a7fd1e57c48308706d0930687a62", "Wet removal for gases is turned: OFF",
                "Dry deposition for gases is turned: OFF", "Below-cloud scavenging: OFF",
                "In-cloud scavenging: OFF", "Particles released (numpartmax): 16",
                "grid dim: 65 41 138 138 137 138")
    for line in required:
        require(line in lines, f"11.2 run did not report: {line}")
    return list(required)


def preflight(case, namelists, trace_rows, stdout):
    """11.2 COMMAND/RELEASES/branch semantics against the unchanged #277 declaration."""
    command, ctrl = namelists["COMMAND"]["COMMAND"], namelists["RELEASES"]["RELEASES_CTRL"]
    release = namelists["RELEASES"]["RELEASE"]
    overrides = case["oracle_command_overrides"]
    integration, output = case["integration"], case["output"]
    geometry = case["release"]["geometry"]
    checks = {
        "LDIRECT": command["LDIRECT"] == "1" and case["simulation_direction"] == "forward",
        "IBDATE/IBTIME": (command["IBDATE"], command["IBTIME"]) == ("19941023", "233000")
        and integration["start"] == "19941023233000",
        "IEDATE/IETIME": (command["IEDATE"], command["IETIME"]) == ("19941024", "3000")
        and integration["total_s"] == 3600,
        "LSYNCTIME": int(command["LSYNCTIME"]) == integration["dt_s"] == overrides["lsynctime_s"],
        "CTL": float(command["CTL"]) == overrides["ctl"],
        "IFINE": int(command["IFINE"]) == overrides["ifine"],
        "LTURBULENCE": int(command["LTURBULENCE"]) == overrides["lturbulence"] == 0,
        "LTURBULENCE_MESO": command["LTURBULENCE_MESO"] == "0",
        "LCONVECTION": int(command["LCONVECTION"]) == overrides["lconvection"] == 0,
        "LSUBGRID": command["LSUBGRID"] == "0",
        "MDOMAINFILL": command["MDOMAINFILL"] == "0",
        "LOUTSTEP/LOUTAVER/LOUTSAMPLE": (int(command["LOUTSTEP"]), int(command["LOUTAVER"]),
                                         int(command["LOUTSAMPLE"])) == (output["interval_s"],
                                                                         output["averaging_window_s"],
                                                                         output["sampling_interval_s"]),
        "IPOUT": command["IPOUT"] == "1",
        "NSPEC/SPECNUM_REL": (ctrl["NSPEC"], ctrl["SPECNUM_REL"]) == ("1", "24"),
        "release time": (release["IDATE1"], release["ITIME1"], release["IDATE2"], release["ITIME2"])
        == ("19941023", "233000", "19941023", "233000") and case["release"]["timing"]["at"] == "19941023233000",
        "release point": all(f32_equal(release[k], v) for k, v in (
            ("LON1", geometry["lon_deg"]), ("LON2", geometry["lon_deg"]), ("LAT1", geometry["lat_deg"]),
            ("LAT2", geometry["lat_deg"]), ("Z1", geometry["z_m"]), ("Z2", geometry["z_m"]))),
        "ZKIND (AGL)": release["ZKIND"] == "1" and case["release"]["vertical_ref"] == "agl",
        "release kg": f32_equal(release["MASS"], case["release"]["inventory"]["quantity_kg"]),
        "PARTS": int(release["PARTS"]) == case["release"]["particle_count"] == 16,
    }
    failed = [name for name, ok in checks.items() if not ok]
    require(not failed, f"11.2 COMMAND/RELEASES semantics differ from #277: {failed}")
    members = sorted({M1_MEMBERS[replay.ANALYSES.index(replay.START + t)]
                      for row in trace_rows.values() if "member_times_s" in row for t in row["member_times_s"]})
    require(members == list(M1_MEMBERS), "11.2 trajectory read other ERA5 members")
    return {
        "namelist_checks": {name: "PASS" for name in checks},
        "release_comment": release["COMMENT"].strip('" '),
        "reader_members_sampled": members,
        "reader_member_admitted_not_sampled": READER_ANALYSES[3],
        "transport_branch": "PBL diagnosis with PBL-dependent transport and h-based ground reflection at "
                            "LTURBULENCE=0 (trace stages current_pbl and predictor_raw_pbl for every step)",
        "stdout_physics": stdout,
        "observed_11_2_messages": [
            "RECEPTORS: 11.2 reports that the staged RECEPTORS file cannot be opened and continues without "
            "receptor output; the case declares no receptor quantity.",
            "11.2 writes namelist echoes of COMMAND, RELEASES, SPECIES_024, OUTGRID and PARTOPTIONS.",
            "The 11.2 executable prints the banner 'Version 11.0 (2023-07-11)' and the pinned git commit.",
        ],
    }


def publish(args):
    selection = target_selection()
    run = Path(args.run).resolve()
    fixture = Path(args.output).resolve()
    require(not fixture.exists(), f"fixture directory already exists: {fixture}")
    data_root = Path(os.environ["FLEXPART_DATA_ROOT"]).resolve()
    require(run.is_relative_to(data_root / "Target"), "run directory must be inside FLEXPART_DATA_ROOT/Target")
    stage_receipt = load(run / "inputs/stage.json")
    build = verify_build(args.build_status, selection)
    require(build == stage_receipt["build"], "#318 build differs from the staged receipt")
    source = verify_source(Path(args.source).resolve(), selection)
    require(source["commit"] == stage_receipt["source"]["commit"], "11.2 source differs from the staged receipt")
    require(stage_receipt["probe_source_blobs"] == blob_ids(PROBE_SOURCES.values())
            and stage_receipt["recipe_source_blobs"] == blob_ids(RECIPE_SOURCES),
            "probe or recipe sources changed since staging")
    require(stage_receipt["provider_bytes_sha256"] == verify_provider_bytes(), "ERA5 provider bytes changed")
    inputs, original = run / "inputs", run / "original"
    require(sha_lines(inputs / "trajectory.sha256") == {
        name: digest(inputs / "trajectory" / name) for name in sha_lines(inputs / "trajectory.sha256")},
        "staged trajectory inputs changed")
    observation = verify_original(run, stage_receipt, build, selection)
    probes = verify_probes(original, stage_receipt, build)
    reader = check_reader(original, probes)
    readers = data_root / "Target/issue-266/reader-review-4"
    for stamp in M1_MEMBERS:
        require(digest(original / "reader" / stamp / "complete.grib") == digest(readers / stamp / "complete.grib")
                == stage_receipt["trajectory"]["meteorology_complete_grib_sha256"][stamp],
                f"fresh reader envelope differs from the trajectory meteorology: {stamp}")
    decoded = load(run / "decode/trajectory.json")
    trajectory = original / "trajectory"
    termination = trajectory_receipts(trajectory, decoded)
    frozen_rows = replay.index_trace(json.loads(line) for line in decoded["frozen_trace"].splitlines())
    case = load(ROOT / "fixtures/corpus/cases" / f"{FROZEN_CASE_ID}.json")
    frozen = load(FROZEN_RECEIPT)
    require(digest(ROOT / frozen["case_path"]) == frozen["case_sha256"], "frozen #277 case changed")
    namelists = {name: parse_namelist((trajectory / "pristine/output" / f"{name}.namelist").read_text())
                 for name in NAMELISTS}
    stdout = stdout_physics(trajectory / "pristine/stdout.log")
    semantics = preflight(case, namelists, frozen_rows, stdout)
    initializer = initializer_heights(original)
    geometry_hashes = {}
    for member in M1_MEMBERS:
        path = original / f"fields/geometry/{member}.geometry.f32"
        require(path.stat().st_size == GEOMETRY_BYTES_PER_MEMBER, f"geometry size: {member}")
        geometry_hashes[member] = digest(path)
    support = derive_support(decoded["frozen_trace"], initializer, geometry_hashes)
    for member, row in support["members"].items():
        require(row["bilinear_cells"] == WIND_PROBE_COLUMNS,
                f"#294 probe columns do not equal the 11.2 bilinear support: {member}")
    wind = {}
    for member in M1_MEMBERS:
        first, repeat = (original / f"fields/{d}/{member}.original.f32" for d in ("wind", "wind-repeat"))
        require(first.stat().st_size == WIND_BYTES_PER_MEMBER and first.read_bytes() == repeat.read_bytes(),
                f"prepared-wind repeat differs: {member}")
        wind[member] = digest(first)
    attribution = original / "fields/attribution"
    require(digest(attribution / "original.f32") == digest(attribution / "instrumented/original.f32")
            and len((attribution / "trace.txt").read_text().splitlines()) == SHARED_SLOTS,
            "instrumented attribution differs from the pristine observation")

    for mode, key in (("trace", "frozen_trace"), ("ground", "ground_trace")):
        require(gdb_trace(trajectory / mode / "gdb.log") == decoded[key].encode("utf-8"),
                f"decoded {mode} trace differs from its GDB log")

    fixture.mkdir(parents=True)

    def write(relative, data):
        (fixture / relative).parent.mkdir(parents=True, exist_ok=True)
        (fixture / relative).write_bytes(data)

    def copy(relative, source):
        write(relative, Path(source).read_bytes())

    for name in ("toolchain.txt", "source.sha256", "source-blobs.txt", "observation-flags.txt"):
        copy(f"provenance/{name}", original / name)
    write("provenance/build.json", json_bytes({
        "reference": selection.as_dict(), "build": build, "observation_build": observation, "probes": probes,
        "source": {"commit": source["commit"], "pristine": True},
        "repository_head_at_stage": stage_receipt["repository_head"],
        "recipe_source_blobs": stage_receipt["recipe_source_blobs"],
        "probe_source_blobs": stage_receipt["probe_source_blobs"],
        "provider_bytes_sha256": stage_receipt["provider_bytes_sha256"],
        "observer_image": args.observer_image,
        "decoder_image": args.decoder_image,
    }))

    copy("reader/comparison.json", original / "reader/comparison.json")
    for stamp in READER_ANALYSES:
        for log in ("complete", "missing-rain"):
            copy(f"reader/{stamp}-{log}.log", original / "reader" / stamp / f"{log}.log")

    write("eta-w/geometry-output.sha256.txt", column_lock(original, inputs))
    copy("eta-w/pyrenees-1994102406-oracle.txt", original / "fields/columns/run-24-06-pyrenees.actual")
    handoff_v1 = load(HANDOFF_V1)
    write("eta-w/handoff-manifest.json", json_bytes({
        "pressure_representation": handoff_v1["pressure_representation"],
        "original_reader_comparison_sha256": digest(original / "reader/comparison.json"),
        "cases": {stamp: {**{k: v for k, v in member.items() if k != "reader_slots_sha256"},
                          "reader_slots_sha256": digest(original / "reader" / stamp / "complete.float32")}
                  for stamp, member in handoff_v1["cases"].items()},
    }))

    write("initializer/oracle-output.sha256.txt", "".join(
        f"{digest(original / 'fields/initializer' / f'{n}.output')}  {n}.output\n"
        for n in ("era5", "first", "no_match", "ordering")).encode())
    write("initializer/heights.json", json_bytes(initializer))

    write("geometry/support.json", json_bytes(support))
    deterministic_zip(fixture / "geometry/cells.zip", geometry_cells(original, support))

    deterministic_zip(fixture / "prepared-wind/original.zip",
                      [(f"{m}.original.f32", (original / f"fields/wind/{m}.original.f32").read_bytes())
                       for m in M1_MEMBERS])
    write("prepared-wind/columns.json", json_bytes({
        "probe": PROBE_SOURCES["wind"], "columns_xy": WIND_PROBE_COLUMNS,
        "equals_support_bilinear_cells": True, "original_sha256": wind, "repeat_identical": True,
        "layout": "height(1:levels), then per column u, v, w and the zero/X/Y/full W controls as written by "
                  "m1_prepared_wind_oracle.f90 (#294)",
    }))

    copy("attribution/trace.txt", attribution / "trace.txt")
    copy("attribution/original.f32", attribution / "original.f32")
    write("attribution/identity.json", json_bytes({
        "pristine_output_sha256": digest(attribution / "original.f32"),
        "instrumented_output_sha256": digest(attribution / "instrumented/original.f32"),
        "instrumented_object_sha256": digest(attribution / "instrumented/verttransform_mod.o"),
        "instrumented_source_sha256": digest(attribution / "instrumented/verttransform_mod.f90"),
        "pristine_source_sha256": digest(attribution / "instrumented/pristine.f90"),
        "instrumented_flags": (attribution / "instrumented/flags.txt").read_text().strip(),
        "instrumentation": "scripts/interpolation/instrument_shared_height_attribution.py",
        "outputs_identical": True,
    }))

    petterssen = original / "fields/petterssen"
    copy("petterssen/oracle.txt", petterssen / "oracle.txt")
    write("petterssen/oracle-outputs.sha256.txt", (
        f"{probes['petterssen']['binary_sha256']}  era5-petterssen-oracle\n"
        f"{digest(petterssen / 'oracle.txt')}  oracle.txt\n" + "".join(
            f"{digest(petterssen / f'{s}.uv.f32')}  ./{s}.uv.f32\n" for s in READER_ANALYSES)).encode())

    write("trajectory/frozen-trace.txt", decoded["frozen_trace"].encode("utf-8"))
    write("trajectory/ground-trace.txt", decoded["ground_trace"].encode("utf-8"))
    write("trajectory/native-particles.json", json_bytes(decoded["native_particles"]))
    copy(f"trajectory/{NATIVE_PARTICLES}", trajectory / "pristine/output" / NATIVE_PARTICLES)
    for name in NAMELISTS:
        copy(f"trajectory/namelists/{name}.namelist", trajectory / "pristine/output" / f"{name}.namelist")
    predictor = min(r["position"]["z"] for r in frozen_rows.values() if r["stage"] == "predictor_raw_pbl")
    corrector = min(r["position"]["z"] for r in frozen_rows.values() if r["stage"] == "corrector_raw")
    write("trajectory/decision.json", json_bytes({
        "checks": {
            "original_pristine_execution": "PASS",
            "original_pristine_repeat_identity": "PASS",
            "probe_versus_pristine_native_identity": "PASS",
            "original_pbl_branch_and_two_wind_stages": "PASS",
            "original_frozen_no_ground_crossing": "PASS" if min(predictor, corrector) > 0 else "FAIL",
            "original_controlled_ground_behaviors": "PASS",
            "paired_trajectory": "NOT_IN_SCOPE_325",
            "input_equivalence": stage_receipt["trajectory"]["input_equivalence_52"]["verdict"],
        },
        "predictor_min_m_agl": predictor,
        "corrector_min_m_agl": corrector,
        "ground_columns": ["w0_m_s", "w1_m_s", "predictor_raw_m", "predictor_query_m", "final_m"],
        "ground_controls": decoded["ground_controls"],
        "frozen_particle_steps": 64,
        "termination": termination,
        "native_identity_with_pristine": decoded["native_identity_with_pristine"],
    }))
    require(min(predictor, corrector) > 0, "ground activation in the frozen 11.2 trajectory")

    copy("petterssen-x/update-xy.txt", trajectory / "update-xy.txt")
    write("petterssen-x/observation-provenance.json", json_bytes({
        "schema": {"id": "flexpart-gpu.update-xy-observation", "version": 2},
        "oracle_revision": selection.pinned_commit,
        "executable_sha256": observation["observation_executable_sha256"],
        "source_tree_sha256": observation["observation_source_tree_sha256"],
        "staged_inputs_sha256": digest(inputs / "trajectory.sha256"),
        "toolchain_sha256": digest(original / "toolchain.txt"),
        "gdb_log_sha256": decoded["sha256"]["update-xy/gdb.log"],
        "observation_sha256": digest(trajectory / "update-xy.txt"),
        "native_identity_with_pristine": decoded["native_identity_with_pristine"]["update-xy"],
    }))

    write("case.json", json_bytes(successor_case(case, frozen, stage_receipt, selection, initializer)))
    write("preflight-11.2.json", json_bytes({
        "state": "ORIGINAL_EXECUTED",
        "successor_case_id": SUCCESSOR_CASE_ID,
        "frozen_case_id": FROZEN_CASE_ID,
        "reference": {"version": REFERENCE_VERSION, "commit": selection.pinned_commit},
        "staged_options_sha256": stage_receipt["trajectory"]["physical_options_sha256"],
        "ancillary_options_sha256": stage_receipt["trajectory"]["ancillary_options_sha256"],
        "input_equivalence_52": stage_receipt["trajectory"]["input_equivalence_52"],
        "original_reader_members": {stamp: {
            "complete.grib": digest(original / "reader" / stamp / "complete.grib"),
            "complete.float32": digest(original / "reader" / stamp / "complete.float32")}
            for stamp in READER_ANALYSES},
        **semantics,
        "full_original_execution": {"status": "EXECUTED", "pristine_executable_sha256":
                                    build["oracle_executable_sha256"], "termination": termination},
    }))

    data_root_artifacts = {
        str((path).relative_to(data_root).as_posix()): digest(path) for path in sorted(
            [original / f"fields/geometry/{m}.geometry.f32" for m in M1_MEMBERS]
            + [original / "reader" / s / n for s in READER_ANALYSES for n in ("complete.float32", "complete.grib")]
            + [petterssen / f"{s}.uv.f32" for s in READER_ANALYSES])
    }
    write("provenance/byte-identity-11.1.json", json_bytes(byte_identity(fixture)))
    manifest = run_manifest(run, fixture, data_root, stage_receipt, build, observation, probes, decoded, selection)
    provenance.write_run_manifest(manifest, fixture / "run-manifest.json")
    seal(fixture, selection, data_root_artifacts, stage_receipt)
    controls = negative_controls(fixture, selection)
    (fixture / "negative-controls.json").write_bytes(json_bytes(controls))
    seal(fixture, selection, data_root_artifacts, stage_receipt)
    verify_handoff(fixture, selection, data_root=data_root)
    print(json.dumps({"fixture": str(fixture), "artifacts": len(load(fixture / "handoff.json")["artifacts"]),
                      "negative_controls": {k: v["state"] for k, v in controls.items()}}))


# Published 11.2 files and their frozen 11.1 counterparts. Equal bytes are
# recorded as provenance facts only, never as a comparison verdict.
V1_COUNTERPARTS = {
    "trajectory/frozen-trace.txt": "fixtures/etex/m1-wind-decision-v1/frozen-trace.txt",
    "trajectory/ground-trace.txt": "fixtures/etex/m1-wind-decision-v1/ground-trace.txt",
    "trajectory/native-particles.json": "fixtures/etex/m1-wind-decision-v1/native-particles.json",
    "petterssen-x/update-xy.txt": "fixtures/etex/m1-petterssen-x-v1/update-xy.txt",
    "eta-w/pyrenees-1994102406-oracle.txt": "fixtures/etex/eta-w-handoff-v1/pyrenees-1994102406-oracle.txt",
    "eta-w/geometry-output.sha256.txt": "fixtures/etex/eta-w-handoff-v1/geometry-output.sha256.txt",
    "initializer/oracle-output.sha256.txt": "fixtures/interpolation/shared-height-initializer-v1/oracle-output.sha256.txt",
    "petterssen/oracle-outputs.sha256.txt": "fixtures/etex/petterssen-v1/oracle-outputs.sha256.txt",
}


def byte_identity(fixture):
    return {
        "scope": "Provenance facts only: whether a freshly regenerated 11.2 file has the same bytes as its "
                 "frozen 11.1 counterpart. Not a comparison study and not a parity claim.",
        "files": {name: {"v1": v1, "identical_bytes": (fixture / name).read_bytes() == (ROOT / v1).read_bytes()}
                  for name, v1 in V1_COUNTERPARTS.items()},
    }


def canonical_successor_case():
    """Identity of the canonical #51 v2 successor manifest.

    Same rule as #324's reference successors: the manifest equals the frozen
    #277 manifest with only ``case_id`` and ``execution_profile`` replaced.
    Any other difference would change the physical inputs and fails closed.
    """
    expected = load(ROOT / load(FROZEN_RECEIPT)["case_path"])
    expected["case_id"] = SUCCESSOR_CASE_ID
    expected["execution_profile"] = {**PROFILE, "manifest_path": f"reference/flexpart-{REFERENCE_VERSION}.json"}
    require(load(ROOT / CANONICAL_CASE) == expected,
            "canonical successor manifest differs from the frozen #277 manifest beyond case_id/profile")
    identity = provenance.case_manifest_identity(ROOT / CANONICAL_CASE)
    identity["manifest_path"] = CANONICAL_CASE
    return identity


def successor_case(case, frozen, stage_receipt, selection, initializer):
    return {
        "schema": "flexpart-gpu.m1-successor-case.v1",
        "case_id": SUCCESSOR_CASE_ID,
        "supersedes": {"case_id": FROZEN_CASE_ID, "case_path": frozen["case_path"],
                       "case_sha256": frozen["case_sha256"], "edited": False},
        "physical_declaration": "unchanged #277 v2 declaration bound by case_sha256",
        "physical_options_sha256": stage_receipt["trajectory"]["physical_options_sha256"],
        "physical_options_identical_to_frozen_277": True,
        "reference": {"version": REFERENCE_VERSION, "pinned_commit": selection.pinned_commit,
                      "manifest_path": f"reference/flexpart-{REFERENCE_VERSION}.json",
                      "manifest_sha256": selection.manifest_sha256},
        "execution_profile": PROFILE,
        "admitted_analyses_utc": list(M1_MEMBERS),
        "native_slots": {"model_levels": 137, "interfaces": SHARED_SLOTS},
        "integration": case["integration"],
        "physics_switches": case["physics_switches"],
        "release": {"particle_count": 16, "mass_kg_per_particle": 1, "quantity_kg": 16,
                    "species": case["release"]["species"]["id"]},
        "shared_target": {"source": "11.2 #272 initializer on member " + initializer["member"],
                          "selected_xy": initializer["selected_xy"],
                          "wind_heights_m": initializer["heights_agl_m"], "wind_heights_ref": "agl"},
        "canonical_manifest": canonical_successor_case(),
        "successor_rule": "frozen #277 v2 manifest with only case_id and execution_profile replaced",
    }


def run_manifest(run, fixture, data_root, stage_receipt, build, observation, probes, decoded, selection):
    """#53 manifest: pristine runs as oracle executions, observation/probe runs as validation."""
    case = canonical_successor_case()
    original, inputs = run / "original", run / "inputs"
    runtime = "single-thread Linux gfortran in the #318 image; observation runs add GDB 12.1"
    staged = {f"trajectory/{n}": v for n, v in sha_lines(inputs / "trajectory.sha256").items()}
    meteo = {f"meteo/{s}/complete.grib": v
             for s, v in stage_receipt["trajectory"]["meteorology_complete_grib_sha256"].items()}
    recipes = {f"recipe/{p}": lf_sha256((ROOT / p).read_bytes()) for p in stage_receipt["recipe_source_blobs"]}
    executions = []

    def record(role, mode, executable, consumed, produced):
        executions.append(provenance.build_execution_record(
            role=role, case=case, realization={"successor_case_id": SUCCESSOR_CASE_ID, "mode": mode},
            oracle_kind=provenance.ORACLE_PRISTINE, oracle_revision=selection.pinned_commit,
            oracle_executable_sha256=executable, oracle_profile=PROFILE, cpu_runtime=runtime,
            inputs_sha256={**recipes, **consumed}, outputs_sha256=produced))

    for mode in TRAJECTORY_MODES:
        produced = {n: v for n, v in decoded["sha256"].items() if n.startswith(f"{mode}/")}
        executable = (build["oracle_executable_sha256"] if mode.startswith("pristine")
                      else observation["observation_executable_sha256"])
        record("oracle" if mode.startswith("pristine") else "validation", f"trajectory/{mode}",
               executable, {**staged, **meteo}, produced)
    reader_inputs = {f"reader/{s}/{n}": digest(original / "reader" / s / n)
                     for s in READER_ANALYSES for n in ("complete.grib", "surface.grib")}
    fields = original / "fields"
    groups = {
        "reader": ({}, {f"reader/{s}/{n}": digest(original / "reader" / s / n) for s in READER_ANALYSES
                        for n in ("complete.float32", "complete.log", "missing-rain.log")}
                   | {"reader/comparison.json": digest(original / "reader/comparison.json")}),
        "columns": ({f"columns/{p.name}": digest(p) for p in sorted((inputs / "columns").iterdir())},
                    {f"columns/{p.name}.out": digest(p) for p in sorted((fields / "columns").iterdir())}),
        "initializer": ({f"initializer/{p.name}": digest(p) for p in sorted((inputs / "initializer").iterdir())},
                        {f"initializer/{p.name}": digest(p) for p in sorted((fields / "initializer").iterdir())}),
        "geometry": (reader_inputs, {f"geometry/{p.name}": digest(p) for p in sorted((fields / "geometry").iterdir())}),
        "wind": (reader_inputs, {f"wind/{p.name}": digest(p) for p in sorted((fields / "wind").iterdir())}),
        "wind-repeat": (reader_inputs, {f"wind-repeat/{p.name}": digest(p)
                                        for p in sorted((fields / "wind-repeat").iterdir())}),
        "attribution": (reader_inputs, {"attribution/original.f32": digest(fields / "attribution/original.f32"),
                                        "attribution/instrumented.f32":
                                        digest(fields / "attribution/instrumented/original.f32"),
                                        "attribution/trace.txt": digest(fields / "attribution/trace.txt")}),
        "petterssen": (reader_inputs, {f"petterssen/{p.name}": digest(p)
                                       for p in sorted((fields / "petterssen").iterdir())}),
    }
    for name, (consumed, produced) in groups.items():
        probe = probes["wind" if name == "wind-repeat" else name]
        record("validation", f"probe/{name}", probe["binary_sha256"],
               {**consumed, f"probe/{name}/driver": probe["driver_lf_sha256"]}, produced)
    published = {f"fixture/{name}": value for name, value in fixture_artifacts(fixture).items()
                 if name not in UNBOUND}
    record("validation", "publish", None, {"decode/trajectory.json": digest(run / "decode/trajectory.json")},
           published)
    manifest = provenance.create_run_manifest(
        cases=[case], candidate={}, oracle={
            "kind": provenance.ORACLE_PRISTINE, "pinned_commit": selection.pinned_commit, "worktree_dirty": False,
            "executable_sha256": build["oracle_executable_sha256"], "execution_profile": PROFILE,
        }, runtime={"cpu_runtime": runtime}, executions=executions,
        base="FLEXPART_DATA_ROOT", run_dir=run.relative_to(data_root).as_posix(),
        notes=["Original-only #320 reference for successor case M1-ERA5-DET-320 (the unchanged #277 "
               "declaration under the 11.2 profile).",
               "Oracle executions are the #318 pristine executable and its repeat. Observation-build (-O0 -g) "
               "and direct-routine probe executions are validation records: they use other executables "
               "built from the same pinned 11.2 objects or source.",
               "Recipe and probe-driver hashes are SHA-256 of LF-normalized text."],
    )
    provenance.verify_manifest_integrity(manifest)
    oracle_reference.require_run_reference(selection, manifest)
    return manifest


UNBOUND = ("run-manifest.json", "handoff.json", "negative-controls.json")


def fixture_artifacts(fixture):
    return {p.relative_to(fixture).as_posix(): digest(p) for p in sorted(fixture.rglob("*"))
            if p.is_file() and p.name != "handoff.json"}


def seal(fixture, selection, data_root_artifacts, stage_receipt):
    """Write the top-level handoff binding every fixture file and data-root artifact."""
    artifacts = fixture_artifacts(fixture)
    previous = load(fixture / "handoff.json") if (fixture / "handoff.json").exists() else None
    handoff = {
        "schema": HANDOFF_SCHEMA,
        "issue": 320,
        "state": "ORIGINAL_REFERENCE_COMPLETE",
        "scientific_m1_verdict": "NOT_EVALUATED",
        "evidence_level": "genuine original 11.2 routines and full executable, original-only",
        "case": {"successor_case_id": SUCCESSOR_CASE_ID, "frozen_case_id": FROZEN_CASE_ID,
                 "frozen_case_sha256": load(FROZEN_RECEIPT)["case_sha256"],
                 "canonical_manifest": CANONICAL_CASE},
        "reference": {"version": REFERENCE_VERSION, "pinned_commit": selection.pinned_commit,
                      "manifest_sha256": selection.manifest_sha256, "execution_profile": PROFILE},
        "build": {"cache_key": stage_receipt["build"]["cache_key"],
                  "oracle_executable_sha256": stage_receipt["build"]["oracle_executable_sha256"]},
        "run_manifest_sha256": artifacts["run-manifest.json"],
        "artifacts": artifacts,
        "data_root_artifacts": data_root_artifacts if previous is None else previous["data_root_artifacts"],
        "consumers": {
            "325": {
                "case": "case.json", "preflight": "preflight-11.2.json",
                "trajectory_stages": "trajectory/frozen-trace.txt",
                "native_particles": "trajectory/native-particles.json",
                "support": "geometry/support.json", "support_geometry_columns": "geometry/cells.zip",
                "prepared_uv_w_cells": "geometry/support.json:members.*.bilinear_cells",
                "prepared_wind": "prepared-wind/original.zip",
                "shared_target": "initializer/heights.json",
                "reader_slots": "eta-w/handoff-manifest.json",
                "direct_columns": "eta-w/geometry-output.sha256.txt",
                "petterssen": "petterssen/oracle-outputs.sha256.txt",
                "update_xy": "petterssen-x/update-xy.txt",
                "attribution": "attribution/trace.txt",
            },
            "292": {"reference": "reference", "execution_profile": PROFILE, "case": "case.json",
                    "canonical_case_manifest": CANONICAL_CASE,
                    "tolerances": "NOT_PROVIDED"},
        },
        "geometry_cells_layout": {"order": "support members.*.geometry_cells", "dtype": "<f4",
                                  "fields": [[name, count] for name, count in GEOMETRY_FIELDS]},
        "unsupported": list(UNSUPPORTED),
        "tolerances": None,
    }
    (fixture / "handoff.json").write_bytes(json_bytes(handoff))


def verify_handoff(fixture, selection, data_root=None):
    """Fail-closed admission of the 11.2 reference for #325/#292."""
    fixture = Path(fixture)
    handoff = load(fixture / "handoff.json")
    reference = handoff.get("reference", {})
    require(handoff.get("schema") == HANDOFF_SCHEMA and selection.version == REFERENCE_VERSION
            and reference.get("version") == selection.version
            and reference.get("pinned_commit") == selection.pinned_commit
            and reference.get("manifest_sha256") == selection.manifest_sha256
            and reference.get("execution_profile") == PROFILE, "wrong FLEXPART reference for the M1 handoff")
    artifacts = handoff["artifacts"]
    require(fixture_artifacts(fixture) == artifacts, "handoff artifact set or hashes differ (mixed artifacts)")
    case = load(fixture / "case.json")
    require(case["case_id"] == SUCCESSOR_CASE_ID and case["supersedes"]["case_id"] == FROZEN_CASE_ID
            and case["supersedes"]["case_sha256"] == load(FROZEN_RECEIPT)["case_sha256"]
            and case["execution_profile"] == PROFILE
            and case.get("canonical_manifest") == canonical_successor_case(), "successor case identity")
    heights = load(fixture / "initializer/heights.json")
    require(len(heights["heights_agl_m"]) == SHARED_SLOTS
            and case["shared_target"]["wind_heights_m"] == heights["heights_agl_m"],
            "missing or inconsistent shared-target level")
    support = load(fixture / "geometry/support.json")
    require(support.get("schema") == SUPPORT_SCHEMA and support.get("reference_version") == REFERENCE_VERSION
            and support.get("case_id") == SUCCESSOR_CASE_ID, "support is not the versioned 11.2 support")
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


def negative_controls(fixture, selection):
    """Each control must be rejected by verify_handoff; the messages are recorded."""
    historical = oracle_reference.resolve_reference("historical", version="11.1")

    def mutate_json(relative, change):
        def apply(directory):
            value = load(directory / relative)
            change(value)
            (directory / relative).write_bytes(json_bytes(value))
        return apply

    def replace(relative, source):
        return lambda directory: (directory / relative).write_bytes(Path(source).read_bytes())

    def drop_member(value):
        del value["members"][M1_MEMBERS[-1]]

    def drop_stencil(value):
        value["members"][M1_MEMBERS[0]]["bilinear_cells"].pop()

    controls = {
        "wrong_reference_selection_11_1": (historical, None, True, "wrong FLEXPART reference"),
        "relabelled_11_1_run_manifest": (selection, replace("run-manifest.json", V1_RUN_MANIFEST), True,
                                         "run manifest does not attest the 11.2 reference"),
        "missing_member": (selection, mutate_json("geometry/support.json", drop_member), True,
                           "missing support member"),
        "missing_level": (selection, mutate_json("initializer/heights.json",
                                                 lambda v: v["heights_agl_m"].pop()), True,
                          "missing or inconsistent shared-target level"),
        "missing_stencil_cell": (selection, mutate_json("geometry/support.json", drop_stencil), True,
                                 "support stencil does not match"),
        "mixed_v1_support_resealed": (selection, replace(
            "geometry/support.json", ROOT / "fixtures/etex/m1-native-geometry-v1/support.json"), True,
            "support is not the versioned 11.2 support"),
        "mixed_v1_eta_handoff_resealed": (selection, replace(
            "eta-w/handoff-manifest.json", ROOT / "fixtures/etex/eta-w-handoff-v1/handoff-manifest.json"), True,
            "run manifest does not bind"),
        "mixed_v1_reader_comparison_unsealed": (selection, replace(
            "reader/comparison.json", ROOT / "fixtures/etex/reader-envelope-v1/comparison.json"), False,
            "mixed artifacts"),
    }
    results = {}
    for name, (chosen, mutation, reseal, expected) in controls.items():
        with tempfile.TemporaryDirectory(prefix="m1-320-control-") as temp:
            copy = Path(temp) / "fixture"
            shutil.copytree(fixture, copy)
            if mutation is not None:
                mutation(copy)
                if reseal:
                    handoff = load(copy / "handoff.json")
                    handoff["artifacts"] = fixture_artifacts(copy)
                    handoff["run_manifest_sha256"] = handoff["artifacts"]["run-manifest.json"]
                    (copy / "handoff.json").write_bytes(json_bytes(handoff))
            try:
                verify_handoff(copy, chosen)
            except (ValueError, KeyError) as exc:
                message = str(exc)
                require(expected is None or expected in message, f"control {name} rejected for another reason: {message}")
                results[name] = {"state": "REJECTED", "message": message, "resealed": reseal}
                continue
            raise ValueError(f"negative control was admitted: {name}")
    return results

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    staging = commands.add_parser("stage", help="verify and stage inputs into a new run directory")
    staging.add_argument("--run", required=True)
    staging.add_argument("--build-status", required=True)
    staging.add_argument("--source", required=True, help="pristine v11.2 checkout")
    prepared = staging.add_mutually_exclusive_group(required=True)
    prepared.add_argument("--handoff", help="#264 typed handoff directory (snapshot/motion)")
    prepared.add_argument("--reuse-inputs", help="inputs directory of the published #320 run")
    staging.add_argument("--environment", help="explicit oracle environment, e.g. resolute-eccodes-2.34.1")
    publishing = commands.add_parser("publish", help="verify an executed run and write the versioned fixture")
    publishing.add_argument("--run", required=True)
    publishing.add_argument("--build-status", required=True)
    publishing.add_argument("--source", required=True, help="pristine v11.2 checkout")
    publishing.add_argument("--observer-image", required=True, help="image id of the GDB observer image")
    publishing.add_argument("--decoder-image", required=True, help="image id of the netCDF4 decoder image")
    publishing.add_argument("--output", default=str(FIXTURE))
    verifying = commands.add_parser("verify", help="fail-closed admission of the published handoff")
    verifying.add_argument("--fixture", default=str(FIXTURE))
    verifying.add_argument("--data-root", help="also rehash the FLEXPART_DATA_ROOT artifacts")
    args = parser.parse_args()
    if args.command == "stage":
        stage(args)
    elif args.command == "publish":
        publish(args)
    else:
        verify_handoff(Path(args.fixture), target_selection(), data_root=args.data_root)
        print(json.dumps({"fixture": args.fixture, "state": "ADMITTED"}))


if __name__ == "__main__":
    main()
