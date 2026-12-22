#!/usr/bin/env python3
"""Freeze a #333 (321-B) FLEXPART 11.2 run into new versioned fixtures.

Input is a run directory written by ``regenerate_met_b_11_2.sh``:
``view/`` (the #318 routine-probe view), ``probe/`` (the three drivers linked
against the qualified objects) and ``fresh-1/``, ``fresh-2/`` (interior W
linked against two independent scratch compiles of the pinned source).

For each family this script verifies the retained execution evidence (call
edges in the linked executable, initializer binding, object origin in the
link map), compares every linked routine with the pristine 11.1 source, packs
a v2 report with the unchanged v1 decoders, and freezes it with a recipe and
an oracle-only #53 run manifest into a new directory:

- ``fixtures/interpolation/shared-height-v2/``;
- ``fixtures/interpolation/interior-w-v2/`` with the reproducibility receipt
  and one manifest-bound directory per independent build;
- ``fixtures/interpolation/surface-flux-temporal-v2/`` with the #120 source
  trace re-anchored to 11.2.

It refuses existing destinations; the 11.1 ``*-v1`` evidence is never touched.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "interpolation"))

import check_met_b_11_2 as check  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402
import prepare_surface_flux_temporal_oracle as flux  # noqa: E402
from prepare_w_production_oracle import canonical_text_sha256, verify_call_edges  # noqa: E402

require = probe.require
PRODUCER = "scripts/interpolation/regenerate_met_b_11_2.sh"
HEIGHT_EXECUTABLE = "build/w-production-oracle"
FLUX_EXECUTABLE = "build/surface-flux-temporal-oracle"
COMMON_SOURCES = [PRODUCER, "scripts/interpolation/w_production_oracle.sh",
                  "scripts/interpolation/prepare_w_production_oracle.py", "scripts/oracle_build_cache.py"]
HEIGHT_ROUTINES = [
    ("src/windfields_mod.f90", "alloc_fixedfields"), ("src/windfields_mod.f90", "alloc_windfields"),
    ("src/verttransform_mod.f90", "verttransform_init"),
    ("src/verttransform_mod.f90", "verttransform_ecmwf_heights"),
    ("src/verttransform_mod.f90", "verttransform_ecmwf_windfields"),
    ("src/interpol_mod.f90", "interpol_wind"), ("src/interpol_mod.f90", "find_ngrid_sp"),
    ("src/interpol_mod.f90", "find_grid_indices"), ("src/interpol_mod.f90", "find_grid_distances"),
    ("src/interpol_mod.f90", "find_time_vars"), ("src/interpol_mod.f90", "find_z_level_meters"),
    ("src/interpol_mod.f90", "interpol_wind_meter"), ("src/interpol_mod.f90", "find_vert_vars"),
    ("src/interpol_mod.f90", "hor_interpol_4d"), ("src/interpol_mod.f90", "vert_interpol"),
    ("src/interpol_mod.f90", "temporal_interpolation"),
]
FLUX_ROUTINES = [
    ("src/windfields_mod.f90", "alloc_fixedfields"), ("src/windfields_mod.f90", "alloc_windfields"),
    ("src/interpol_mod.f90", "find_grid_indices"), ("src/interpol_mod.f90", "find_grid_distances"),
    ("src/interpol_mod.f90", "find_time_vars"), ("src/interpol_mod.f90", "hor_interpol_4d"),
    ("src/interpol_mod.f90", "temporal_interpolation"),
]
CLAMP_OWNER = ("#326: boundary/out-of-domain sampling semantics of the candidate "
               "(same routing as the #332 delta table)")


# ---------------------------------------------------------------------------
# Original-source crosswalk.
# ---------------------------------------------------------------------------

def source_lines(checkout: Path, path: str) -> list[str]:
    return (checkout / path).read_text(encoding="utf-8", errors="replace").splitlines()


def routine_span(lines: list[str], name: str) -> tuple[int, int]:
    """1-based inclusive line range of one subroutine/function definition."""
    starts = [i for i, line in enumerate(lines)
              if re.match(rf"\s*(?:real\s+)?(?:subroutine|function)\s+{name}\b", line, re.I)]
    require(len(starts) == 1, f"{name}: expected one definition, found {len(starts)}")
    ends = [i for i in range(starts[0], len(lines))
            if re.match(rf"\s*end\s+(?:subroutine|function)\s+{name}\b", lines[i], re.I)]
    require(bool(ends), f"{name}: unterminated definition")
    return starts[0] + 1, ends[0] + 1


def crosswalk(legacy: Path, target: Path, routines: list[tuple[str, str]]) -> list[dict]:
    """Compare each linked routine of the 11.2 view with the pristine 11.1 source."""
    rows = []
    for path, name in routines:
        old, new = source_lines(legacy, path), source_lines(target, path)
        a, b = routine_span(old, name), routine_span(new, name)
        identical = old[a[0] - 1:a[1]] == new[b[0] - 1:b[1]]
        rows.append({"routine": f"{Path(path).stem}::{name}", "file": path,
                     "lines_11_1": list(a), "lines_11_2": list(b),
                     "status_vs_11_1": "identical" if identical else "changed"})
    return rows


def find_line(lines: list[str], text: str) -> int:
    hits = [i + 1 for i, line in enumerate(lines) if line.strip() == text]
    require(len(hits) == 1, f"expected one source line {text!r}, found {hits}")
    return hits[0]


def block_location(legacy: Path, target: Path, path: str, first: int, last: int) -> list[int]:
    """Unique 11.2 location of an 11.1 block that must be text-identical apart from indentation."""
    old = [line.strip() for line in source_lines(legacy, path)[first - 1:last]]
    new = [line.strip() for line in source_lines(target, path)]
    hits = [i + 1 for i in range(len(new) - len(old) + 1) if new[i:i + len(old)] == old]
    require(len(hits) == 1, f"{path}:{first}-{last} has {len(hits)} text-identical 11.2 locations")
    return [hits[0], hits[0] + len(old) - 1]


def drhodz_change(legacy: Path, target: Path) -> dict:
    statement = "drhodz(0:nxlim,0:nylim,nz,n)=drhodz(0:nxlim,0:nylim,nz-1,n)"
    interior = "forall (ix=0:nxlim,jy=0:nylim,iz=2:nz-1)"
    path = "src/verttransform_mod.f90"
    old, new = source_lines(legacy, path), source_lines(target, path)
    old_line, new_line = find_line(old, statement), find_line(new, statement)
    old_loop, new_loop = find_line(old, interior), find_line(new, interior)
    require(old_line < old_loop < new_line and new_loop < new_line,
            "the drhodz top-level assignment did not move behind the interior gradients")
    return {
        "routine": "verttransform_mod::verttransform_ecmwf_windfields",
        "change": "the top-level density gradient drhodz(:,:,nz,n)=drhodz(:,:,nz-1,n) is assigned "
                  "after the interior gradients of the same field; 11.1 assigned it before them, "
                  "i.e. from the previous contents of memory slot n",
        "evidence": {"11.1": {"file": path, "assignment_line": old_line, "interior_loop_line": old_loop},
                     "11.2": {"file": path, "assignment_line": new_line, "interior_loop_line": new_loop}},
        "reached": True, "active_for_this_case": True, "observed_by_this_probe": False,
        "effect_on_outputs": "none: the driver records heights, U/V and W only; drhodz is no output",
        "owner": "#326: route the top-level drhodz change to the drhodz consumers "
                 "(src/wind/mod.rs, scripts/etex/prepare_gpu_meteo.py; M1 production path #325)",
    }


def clamp_changes(kind: str, queries: list[tuple[float, float]], nx: int, ny: int) -> list[dict]:
    """Index/distance clamps of find_grid_*: when do they act for the executed queries?"""
    clamped = sum(1 for x, y in queries if int(x) >= nx - 1 or int(y) >= ny - 1)
    outside = sum(1 for x, y in queries if not (0 <= x <= nx - 1 and 0 <= y <= ny - 1))
    require(outside == 0, f"{kind}: a query lies outside the grid")
    effect = ("none: the clamped neighbour carries zero weight (ddx or ddy is 0 at the last "
              "grid line) and the raw output is byte-identical to 11.1" if clamped
              else "none: every query has ix+1 <= nx-1 and jy+1 <= ny-1")
    return [
        {"routine": "interpol_mod::find_grid_indices",
         "change": "ix/jy clamped to [0, nx-1]/[0, ny-1] and ixp/jyp to nx-1/ny-1; 11.1 used "
                   "ixp=ix+1, jyp=jy+1 without bounds",
         "reached": True, "active_for_this_case": clamped > 0, "queries_with_clamped_neighbour": clamped,
         "observed_by_this_probe": clamped > 0, "effect_on_outputs": effect, "owner": CLAMP_OWNER},
        {"routine": "interpol_mod::find_grid_distances",
         "change": "ddx/ddy clamped to [0, 1]",
         "reached": True, "active_for_this_case": False, "observed_by_this_probe": False,
         "effect_on_outputs": "none: every executed query lies inside the grid, so 0 <= ddx, ddy <= 1",
         "owner": CLAMP_OWNER},
    ]


def time_change(pairs: list[tuple[int, int]]) -> dict:
    require(all(a != b for a, b in pairs), "a probe uses equal memory times")
    return {"routine": "interpol_mod::find_time_vars",
            "change": "memtime(1) == memtime(2) gives dt1=0, dt2=1, dtt=1 instead of a division by zero",
            "reached": True, "active_for_this_case": False, "observed_by_this_probe": False,
            "effect_on_outputs": "none: both memory times differ in every executed pair",
            "owner": "#326: last-field temporal semantics (same routing as the #332 delta table)"}


NEST_CHANGE = {"routine": "interpol_mod::find_ngrid_sp",
               "change": "the nest interior test divides the nest spacing by the mother spacing",
               "reached": True, "active_for_this_case": False, "observed_by_this_probe": False,
               "effect_on_outputs": "none: numbnests=0, the nest loop is empty",
               "owner": "none: nested input is unsupported candidate input (#321 delta table)"}


# ---------------------------------------------------------------------------
# Execution evidence.
# ---------------------------------------------------------------------------

def load_origins(link_map: str, linked: list[str]) -> set[str]:
    loads = re.findall(r"^LOAD (\S+)/([^/\s]+\.o)$", link_map, re.M)
    pristine = sorted(name for origin, name in loads if name in linked)
    require(pristine == linked, "link map and linked object inventory differ")
    return {origin for origin, name in loads if name in linked}


def height_execution(directory: Path, origin_pattern: str) -> tuple[list[dict], str]:
    build = directory / "build"
    edges = verify_call_edges((build / "w-production-oracle.nm").read_text(),
                              (build / "w-production-oracle.call-sites").read_text())
    link_map = (build / "w-production-oracle.link-map").read_text()
    require(re.search(r"^__verttransform_mod_MOD_verttransform_init\s+[^\n]*verttransform_mod.o\n"
                      r"\s+w-production-oracle-driver.o$", link_map, re.M) is not None,
            "initializer not linked from the pristine object to the driver")
    linked = (build / "linked-objects.txt").read_text().splitlines()
    origins = load_origins(link_map, linked)
    require(len(origins) == 1 and re.fullmatch(origin_pattern, next(iter(origins))),
            f"unexpected object origin {sorted(origins)}")
    return edges, origins.pop()


def flux_execution(directory: Path) -> tuple[list[dict], str]:
    build = directory / "build"
    edges = flux.verify_call_edges((build / "surface-flux-temporal-oracle.nm").read_text(),
                                   (build / "surface-flux-temporal-oracle.call-sites").read_text(),
                                   flux.CALL_EDGES)
    link_map = (build / "surface-flux-temporal-oracle.link-map").read_text()
    linked = (build / "linked-objects.txt").read_text().splitlines()
    origins = load_origins(link_map, linked)
    require(origins == {f"{probe.CONTAINER_VIEW}/src"}, f"unexpected object origin {sorted(origins)}")
    return edges, origins.pop()


def provenance(kind: str, directory: Path, view: dict, executable: str, edges: list[dict],
               destination: Path) -> dict:
    record = {
        "reference_version": view["reference"]["version"],
        "pinned_commit": view["reference"]["pinned_commit"],
        "reference_manifest": view["reference"]["manifest"],
        "checkout_clean": True,
        "build_receipt_sha256": view["build"]["receipt_sha256"],
        "build_cache_key": view["build"]["cache_key"],
        "docker_image_id": view["build"]["docker_image_id"],
        "execution_profile": view["execution_profile"]["id"],
        "driver_flags": check.DRIVER_FLAGS,
        "compiler": (directory / "build/compiler-identity.txt").read_text(encoding="utf-8").strip(),
        "linked_objects_sha256": check.linked_objects_bound(directory, view),
        "executable_sha256": check.sha256(directory / executable),
        "artifacts_sha256": {name: check.sha256(directory / name)
                             for name in check.FAMILY_FILES if name != "report.json"},
        "retained_run_evidence_sha256": {
            path.relative_to(directory).as_posix(): check.sha256(path)
            for path in sorted((directory / "build").iterdir())
            if path.is_file() and path.name not in ("linked-objects.txt", "compiler-identity.txt")},
        "verified_call_edges": edges,
        "run_manifest": (destination / "run_manifest.json").relative_to(ROOT).as_posix(),
    }
    if kind != "surface-flux-temporal":
        record["initializer_binding_verified"] = True
    return record


def base_report(kind: str, directory: Path, view: dict, crosswalk_rows: list[dict],
                changes: list[dict], record: dict) -> dict:
    science = check.SCIENCE[kind](directory)
    report = {"schema": {"id": check.SCHEMA_ID[kind], "version": check.REPORT_SCHEMA_VERSION},
              "issue": check.ORIGIN_ISSUE[kind], "regenerated_by": check.ISSUE,
              "family": check.FAMILY_ID[kind], "validation_level": check.VALIDATION_LEVEL[kind]}
    report.update(science)
    report["delta_from_v1"] = check.delta_from_v1(kind, science, directory)
    report["routine_crosswalk"] = crosswalk_rows
    report["semantic_changes"] = changes
    report["not_claimed"] = check.NOT_CLAIMED
    report["provenance"] = record
    return report


def height_report(kind: str, run: Path, view: dict, legacy: Path) -> dict:
    directory = run / "probe" / kind
    edges, _ = height_execution(directory, re.escape(f"{probe.CONTAINER_VIEW}/src"))
    target = run / "view/flexpart"
    rows = crosswalk(legacy, target, HEIGHT_ROUTINES)
    if kind == "shared-height":
        decoded = check.shared.decode_input(directory / "input.txt")
        queries = [(q[1], q[2]) for q in decoded["query_time_s_x_y_target_bracket_fraction"]]
        nx = ny = 2
    else:
        decoded = check.interior.decode_input(directory / "input.txt")
        queries = [(q[1], q[2]) for q in decoded["queries_time_s_x_y_bracket_fraction"]]
        nx = ny = 3
    changes = [drhodz_change(legacy, target), NEST_CHANGE, *clamp_changes(kind, queries, nx, ny),
               time_change([(0, 3600)])]
    record = provenance(kind, directory, view, HEIGHT_EXECUTABLE, edges, check.v2_dir(kind))
    return base_report(kind, directory, view, rows, changes, record)


# The #120 decision cites these 11.1 blocks; each must be text-identical in 11.2.
FLUX_TRACE_BLOCKS = {
    "reader_sshf_ssr_ewss_nsss_store": ("src/windfields_mod.f90", 2351, 2386),
    "reader_sfcstress": ("src/windfields_mod.f90", 2543, 2579),
    "reader_missing_flux_fallback": ("src/windfields_mod.f90", 2583, 2609),
    "grib2_flux_dispatch": ("src/windfields_mod.f90", 2148, 2155),
    "memory_pair_shift": ("src/getfields_mod.f90", 159, 177),
    "calcpar_consumer": ("src/getfields_mod.f90", 976, 1067),
    "obukhov_sshf_convention": ("src/getfields_mod.f90", 1449, 1449),
    "surface_chain_ustar_wstar_oli": ("src/interpol_mod.f90", 697, 737),
    "hmix_interpolation": ("src/interpol_mod.f90", 1119, 1158),
    "vdep_interpolation": ("src/drydepo_mod.f90", 805, 814),
}


def flux_source_trace(legacy: Path, target: Path, flex_extract: Path) -> dict:
    lines = {role: {"file": path, "lines_11_1": [a, b],
                    "lines_11_2": block_location(legacy, target, path, a, b), "text_identical": True}
             for role, (path, a, b) in FLUX_TRACE_BLOCKS.items()}
    span = routine_span(source_lines(target, "src/windfields_mod.f90"), "grib2_to_grib1_param")
    dispatch = lines["grib2_flux_dispatch"]["lines_11_2"]
    require(span[0] < dispatch[0] <= dispatch[1] < span[1],
            "11.2 flux dispatch is not inside grib2_to_grib1_param")
    v1 = check.load(check.v1_dir("surface-flux-temporal") / "report.json")
    extract = check.load(ROOT / "reference/flex-extract.json")
    require(probe._git(flex_extract, "rev-parse", "HEAD") == extract["pinned_commit"]
            == v1["provenance"]["flex_extract_pinned_commit"], "wrong pinned flex_extract revision")
    require(probe._git(flex_extract, "status", "--porcelain") == "", "dirty flex_extract checkout")
    hashes = {p: canonical_text_sha256(flex_extract / p) for p in flux.SOURCE_TRACE["flex_extract_files"]}
    require(hashes == v1["provenance"]["flex_extract_sources_sha256"], "flex_extract sources differ from #120")

    def at(role):
        a, b = lines[role]["lines_11_2"]
        return f"{a}-{b}" if a != b else f"{a}"
    return {
        "flexpart_revision_files": flux.SOURCE_TRACE["flexpart_revision_files"],
        "flex_extract_files": flux.SOURCE_TRACE["flex_extract_files"],
        "preprocessing": flux.SOURCE_TRACE["preprocessing"],
        "reader": "readwind_ecmwf stores values unscaled per memory slot (windfields_mod.f90:"
                  f"{at('reader_sshf_ssr_ewss_nsss_store')}); SSR < 0 is clipped to 0; EWSS/NSSS remain "
                  f"locals and form sfcstress ({at('reader_sfcstress')}); missing fluxes trigger the "
                  f"pbl_profile fallback ({at('reader_missing_flux_fallback')}). GRIB2 SHF/SR/EWSS/NSSS "
                  f"keys map to 146/176/180/181 without scaling in grib2_to_grib1_param ({at('grib2_flux_dispatch')})",
        "consumer": f"calcpar(memind(n)) consumes values at memtime(n) only (getfields_mod.f90:"
                    f"{at('calcpar_consumer')}); derived ustar/wstar/oli (interpol_mod.f90:"
                    f"{at('surface_chain_ustar_wstar_oli')}), hmix ({at('hmix_interpolation')}) and vdep "
                    f"(drydepo_mod.f90:{at('vdep_interpolation')}) are interpolated in time",
        "original_production_temporal_interpolation_of_field": False,
        "anchors_11_1_to_11_2": lines,
        "flex_extract": {"pinned_commit": extract["pinned_commit"], "checkout_clean": True,
                         "sources_sha256": hashes, "status": "unchanged independent preprocessing reference"},
    }


def flux_report(run: Path, view: dict, legacy: Path, flex_extract: Path) -> dict:
    directory = run / "probe/surface-flux-temporal"
    edges, _ = flux_execution(directory)
    target = run / "view/flexpart"
    rows = crosswalk(legacy, target, FLUX_ROUTINES)
    queries = [(x, y) for pair in flux.PAIRS for _, x, y in flux.queries(pair)]
    pairs = [tuple(flux.SNAPSHOT_TIMES_S[s] for s in pair["snapshots"]) for pair in flux.PAIRS]
    changes = [*clamp_changes("surface-flux-temporal", queries, flux.GRID_NX, flux.GRID_NY),
               time_change(pairs)]
    record = provenance("surface-flux-temporal", directory, view, FLUX_EXECUTABLE, edges,
                        check.v2_dir("surface-flux-temporal"))
    report = base_report("surface-flux-temporal", directory, view, rows, changes, record)
    report["source_trace"] = flux_source_trace(legacy, target, flex_extract)
    return report


def fresh_build(run: Path, number: int, manifest: dict) -> dict:
    directory = run / f"fresh-{number}/interior-w"
    _, origin = height_execution(directory, check.FRESH_ORIGIN.pattern)
    flags = manifest["execution_profile"]["build"]["effective_fortran_flags"]
    require(f"FFLAGS: {flags}" in (directory / "full-build.log").read_text(encoding="utf-8").splitlines(),
            f"fresh-{number}: build flags differ from the qualified profile")
    receipt = check.load(probe.QUALIFIED_RECEIPT)
    expected = {n: d for n, d in receipt["artifacts_sha256"].items() if n.endswith((".o", ".mod"))}
    compiled = dict(reversed(line.split()) for line in
                    (directory / "objects.sha256").read_text(encoding="utf-8").splitlines())
    destination = check.v2_dir("interior-w") / f"fresh-build-{number}"
    return {"build": f"fresh-build-{number}", "object_origin": origin,
            "effective_fortran_flags": flags,
            "objects_identical_to_qualified_receipt": compiled == expected,
            "objects_sha256": check.sha256(directory / "objects.sha256"),
            "executable_sha256": check.sha256(directory / HEIGHT_EXECUTABLE),
            "raw_output_sha256": check.sha256(directory / "output.txt"),
            "run_manifest": (destination / "run_manifest.json").relative_to(ROOT).as_posix()}


def reproducibility(run: Path, report: dict, manifest: dict) -> dict:
    primary = run / "probe/interior-w"
    science = check.interior_w_science(primary)
    builds = [{"build": "qualified-318-cache", "object_origin": f"{probe.CONTAINER_VIEW}/src",
               "executable_sha256": report["provenance"]["executable_sha256"],
               "raw_output_sha256": check.sha256(primary / "output.txt"),
               "run_manifest": report["provenance"]["run_manifest"]}]
    for number in (1, 2):
        build = fresh_build(run, number, manifest)
        directory = run / f"fresh-{number}/interior-w"
        require(build["objects_identical_to_qualified_receipt"],
                f"fresh-{number}: compiled objects differ from the #318 receipt")
        require(build["raw_output_sha256"] == builds[0]["raw_output_sha256"],
                f"fresh-{number}: raw output does not reproduce")
        require(check.interior_w_science(directory) == science, f"fresh-{number}: decoded science differs")
        builds.append(build)
    require(len({b["object_origin"] for b in builds}) == 3, "builds share an object origin")
    return {"schema": check.REPRODUCIBILITY_SCHEMA, "state": "PASS",
            "validation_level": check.VALIDATION_LEVEL["interior-w"],
            "exact_raw_and_decoded_reproduction": True,
            "raw_output_sha256": builds[0]["raw_output_sha256"],
            "comparison_policy": report["comparison_policy"],
            "verifier": "scripts/interpolation/check_met_b_11_2.py",
            "builds": builds,
            "note": "Both independent builds compile the pristine pinned source from scratch with the "
                    "qualified #318 profile in separate containers; their objects and probe executable "
                    "are byte-identical to the qualified build, so the raw output is reproduced exactly."}


# ---------------------------------------------------------------------------
# Freezing.
# ---------------------------------------------------------------------------

def recipe(kind: str, routines: list[tuple[str, str]], sources: list[str], inputs: list[str],
           invocation: str, probe_id: str | None = None, **extra) -> dict:
    return {"probe_id": probe_id or check.FAMILY_ID[kind], "family": check.FAMILY_ID[kind],
            "producer": PRODUCER, "invocation": invocation,
            "routines": [f"{Path(path).stem}::{name}" for path, name in routines],
            "sources": sources, "inputs": inputs, "evidence_level": "original-routine",
            "not_claimed": check.NOT_CLAIMED, **extra}


def write_run_report(directory: Path, name: str, document: dict) -> None:
    path = directory / name
    require(not path.exists(), f"refusing to overwrite {path}")
    probe.write_json(path, document, sort_keys=False)


def freeze(run: Path, legacy: Path, flex_extract: Path) -> None:
    view_dir = run / "view"
    view = probe.load_view(view_dir)
    legacy_selection = resolve_reference("historical", version="11.1", root=ROOT)
    require(probe._git(legacy, "rev-parse", "HEAD") == legacy_selection.pinned_commit,
            "legacy checkout is not at the 11.1 pin")
    require(probe._git(legacy, "status", "--porcelain") == "", "dirty legacy checkout")
    manifest = check.load(ROOT / view["reference"]["manifest"])
    for kind in check.FAMILY_ID:
        require(not check.v2_dir(kind).exists(), f"refusing to overwrite {check.v2_dir(kind)}")

    reports = {kind: height_report(kind, run, view, legacy) for kind in ("shared-height", "interior-w")}
    reports["surface-flux-temporal"] = flux_report(run, view, legacy, flex_extract)
    receipt = reproducibility(run, reports["interior-w"], manifest)
    for kind, report in reports.items():
        write_run_report(run / "probe" / kind, "report.json", report)
    write_run_report(run / "probe/interior-w", "reproducibility.json", receipt)

    height_sources = {"shared-height": ["scripts/interpolation/shared_height_oracle.f90",
                                        "scripts/interpolation/prepare_shared_height_oracle.py"],
                      "interior-w": ["scripts/interpolation/interior_w_oracle.f90",
                                     "scripts/interpolation/prepare_interior_w_oracle.py",
                                     "scripts/interpolation/prepare_shared_height_oracle.py"]}
    for kind in ("shared-height", "interior-w"):
        names = list(check.FAMILY_FILES) + (["reproducibility.json"] if kind == "interior-w" else [])
        probe.freeze_family(
            view_dir, run / "probe", check.v2_dir(kind),
            recipe(kind, HEIGHT_ROUTINES, height_sources[kind] + COMMON_SOURCES,
                   [f"fixtures/interpolation/{kind}-v1/input.txt"],
                   "w_production_oracle.sh with DRIVER=" + height_sources[kind][0]
                   + " and ORACLE_SRC=<view>/src on the unchanged v1 input"),
            {f"{kind}/{name}": name for name in names}, f"{kind}/{HEIGHT_EXECUTABLE}", [])
    probe.freeze_family(
        view_dir, run / "probe", check.v2_dir("surface-flux-temporal"),
        recipe("surface-flux-temporal", FLUX_ROUTINES,
               ["scripts/interpolation/surface_flux_temporal_oracle.f90",
                "scripts/interpolation/prepare_surface_flux_temporal_oracle.py", PRODUCER],
               ["fixtures/interpolation/surface-flux-temporal-v1/input.txt"],
               "prepare_surface_flux_temporal_oracle.py --emit-input (equal to the v1 input); "
               "surface_flux_temporal_oracle.sh link line against <view>/src"),
        {f"surface-flux-temporal/{name}": name for name in check.FAMILY_FILES},
        f"surface-flux-temporal/{FLUX_EXECUTABLE}", [])
    flags = manifest["execution_profile"]["build"]
    for number in (1, 2):
        probe.freeze_family(
            view_dir, run / f"fresh-{number}", check.v2_dir("interior-w") / f"fresh-build-{number}",
            recipe("interior-w", HEIGHT_ROUTINES, height_sources["interior-w"] + COMMON_SOURCES,
                   ["fixtures/interpolation/interior-w-v1/input.txt"],
                   "independent scratch compile: git archive <pin>:src; make -f makefile "
                   + " ".join(flags["make_arguments"]) + " GIT_VERSION=<pin>; then w_production_oracle.sh "
                   "with DRIVER=scripts/interpolation/interior_w_oracle.f90 against the fresh objects",
                   probe_id=f"{check.FAMILY_ID['interior-w']}/fresh-build-{number}",
                   build={"kind": "independent_scratch_compile",
                          "object_origin": receipt["builds"][number]["object_origin"],
                          "effective_fortran_flags": flags["effective_fortran_flags"],
                          "objects_identical_to_qualified_receipt": True}),
            {f"interior-w/{name}": name for name in check.FRESH_FILES},
            f"interior-w/{HEIGHT_EXECUTABLE}", [])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="run directory of regenerate_met_b_11_2.sh")
    parser.add_argument("--legacy-checkout", type=Path, required=True,
                        help="pristine FLEXPART 11.1 checkout for the routine crosswalk")
    parser.add_argument("--flex-extract", type=Path, required=True,
                        help="pristine pinned flex_extract checkout for the #120 source trace")
    args = parser.parse_args()
    try:
        freeze(args.run, args.legacy_checkout, args.flex_extract)
        check.check_all()
    except (probe.ProbeError, ValueError, OSError, KeyError) as exc:
        print(f"freeze failed: {exc}", file=sys.stderr)
        return 1
    print("321-B 11.2 fixtures frozen and verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
