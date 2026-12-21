#!/usr/bin/env python3
"""Fail-closed integrity check of the #333 (321-B) FLEXPART 11.2 references.

The successors ``shared-height-v2`` (#118), ``interior-w-v2`` (#186) and
``surface-flux-temporal-v2`` (#120) were produced by
``regenerate_met_b_11_2.sh`` and frozen by ``freeze_met_b_11_2.py``. This
check needs neither Docker nor a FLEXPART checkout. It fails unless:

- every frozen probe directory is complete, bound to the 11.2 pin and the
  qualified #318 objects, unchanged since its #53 manifest, and its recipe's
  driver, launcher and input blobs equal the committed files (no stale run);
- each report's scientific content is exactly what the unchanged v1 decoders
  and audits (``prepare_*_oracle.py``) derive from the frozen raw files;
- each report's recorded delta to the 11.1 predecessor is the true one;
- the interior-W reproducibility receipt is backed by two independently
  compiled 11.2 builds whose objects equal the receipt and whose raw output
  equals the qualified-cache run byte for byte;
- the 11.1 ``*-v1`` evidence is byte-identical to the #319 scan base.

Original-routine evidence only: no GPU execution and no parity claim.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "interpolation"))

import oracle_routine_probe as probe  # noqa: E402
import prepare_interior_w_oracle as interior  # noqa: E402
import prepare_shared_height_oracle as shared  # noqa: E402
import prepare_surface_flux_temporal_oracle as flux  # noqa: E402
from prepare_w_production_oracle import ABSOLUTE_TOLERANCE_M_S, RELATIVE_TOLERANCE  # noqa: E402

INTERP = ROOT / "fixtures/interpolation"
ISSUE = 333
REFERENCE_VERSION = "11.2"
VALIDATION_LEVEL = {
    "shared-height": "direct_pinned_routines_synthetic_research_only",
    "interior-w": "direct_pinned_routines_synthetic_research_only",
    "surface-flux-temporal": "direct_pinned_routines_on_field_memory_slots",
}
FAMILY_ID = {
    "shared-height": "MET-SHH-118-V2",
    "interior-w": "MET-INTW-186-V2",
    "surface-flux-temporal": "MET-SFLUX-120-V2",
}
ORIGIN_ISSUE = {"shared-height": 118, "interior-w": 186, "surface-flux-temporal": 120}
SCHEMA_ID = {
    "shared-height": "flexpart-gpu.shared-height-research",
    "interior-w": "flexpart-gpu.interior-w-research",
    "surface-flux-temporal": "flexpart-gpu.surface-flux-temporal-oracle",
}
REPORT_SCHEMA_VERSION = 2
REPRODUCIBILITY_SCHEMA = {"id": "flexpart-gpu.interior-w-reproducibility", "version": 2}
FRESH_BUILDS = ("fresh-build-1", "fresh-build-2")
# Scientific report keys whose v1 and v2 values are compared one to one.
SCIENTIFIC_KEYS = {
    "shared-height": ("verdict", "comparison_policy", "scope", "target_height_m_agl",
                      "decoded_inputs", "native_rows", "shared_rows", "comparisons"),
    "interior-w": ("verdict", "comparison_policy", "scientific"),
    "surface-flux-temporal": ("comparison_policy", "grid", "snapshot_times_s", "fields", "records"),
}
# Frozen files of every primary family directory and of each fresh build.
FAMILY_FILES = ("input.txt", "output.txt", "report.json", "build/linked-objects.txt",
                "build/compiler-identity.txt")
FRESH_FILES = ("input.txt", "output.txt", "objects.sha256", "build/linked-objects.txt",
               "build/compiler-identity.txt")
DRIVER_FLAGS = ["-O0", "-fopenmp", "-mcmodel=large"]
HEIGHT_CALL_EDGES = [
    ("MAIN__", "__verttransform_mod_MOD_verttransform_ecmwf_heights"),
    ("MAIN__", "__verttransform_mod_MOD_verttransform_ecmwf_windfields"),
    ("MAIN__", "__interpol_mod_MOD_interpol_wind"),
    ("__interpol_mod_MOD_interpol_wind", "__interpol_mod_MOD_interpol_wind_meter"),
]
FRESH_ORIGIN = re.compile(r"/tmp/flexpart-height-research\.[^/\s]+/build/upstream")
# 11.1 predecessors (immutable) and their 11.2 successors.
PREDECESSOR = {
    "shared-height": "fixtures/interpolation/shared-height-v1",
    "interior-w": "fixtures/interpolation/interior-w-v1",
    "surface-flux-temporal": "fixtures/interpolation/surface-flux-temporal-v1",
}
SUCCESSOR = {
    "shared-height": "fixtures/interpolation/shared-height-v2",
    "interior-w": "fixtures/interpolation/interior-w-v2",
    "surface-flux-temporal": "fixtures/interpolation/surface-flux-temporal-v2",
}
# Git blob ids of the immutable 11.1 evidence at the #319 scan base f918bad8. Pinned
# here so that a shallow CI checkout can verify them without the base commit.
HISTORICAL = {
    "fixtures/interpolation/shared-height-v1/input.txt": "1ac750aa927d59cdc02e03dbdea589079f6d2c34",
    "fixtures/interpolation/shared-height-v1/output.txt": "c03444bb1b87d86d455d4de0045b9f89989a67aa",
    "fixtures/interpolation/shared-height-v1/report.json": "7f2f5636ceac6b0514bec0d2899fc14144352258",
    "fixtures/interpolation/interior-w-v1/input.txt": "4d2a102969a978706b0e2623c79b26a5f7003e5e",
    "fixtures/interpolation/interior-w-v1/output.txt": "e2e7cc2428e27fa5d12bbfebc8d1f59b0cae51d3",
    "fixtures/interpolation/interior-w-v1/report.json": "6df8684446daa0173f421910e638398b5d0d4a9c",
    "fixtures/interpolation/interior-w-v1/reproducibility.json": "176a7137d1c41e53e7baadb0ac521f4342cd5a73",
    "fixtures/interpolation/surface-flux-temporal-v1/input.txt": "3d39cd7e4bd32504ac2e7b239a396ae470e9ca3f",
    "fixtures/interpolation/surface-flux-temporal-v1/output.txt": "a8a3c32e79766c13746026ff243b9258df3e75c3",
    "fixtures/interpolation/surface-flux-temporal-v1/report.json": "4ef3edf9ab27120c63b23bd950e241f433633309",
}
NOT_CLAIMED = [
    "GPU execution or candidate parity",
    "FLEXPART model-executable behaviour beyond the linked routines",
    "11.2 behaviour on inputs outside the unchanged v1 case set",
]
require = probe.require


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def plain(value):
    """JSON-normalise a value so that tuples, ints and floats compare as stored."""
    return json.loads(json.dumps(value))


def v1_dir(kind: str) -> Path:
    return ROOT / PREDECESSOR[kind]


def v2_dir(kind: str) -> Path:
    return ROOT / SUCCESSOR[kind]


# ---------------------------------------------------------------------------
# Scientific content: the unchanged v1 decoders and audits applied to raw files.
# ---------------------------------------------------------------------------

def shared_height_science(directory: Path) -> dict:
    """Decode and audit #118 raw evidence exactly as prepare_shared_height_oracle.report does."""
    native, rows, queries = shared.decode(directory / "output.txt")
    inputs = shared.decode_input(directory / "input.txt")
    require(inputs["terrain_m_asl"] == [120, 870], "unexpected terrain fixture")
    for column in inputs["columns_repeated_in_y"]:
        for level, raw in enumerate(column["rows_t_k_q_kg_kg_u_m_s_v_m_s_omega_pa_s"], 1):
            row = native[column["memory"], column["x"], level]
            require(row[4:7] == list(map(shared.f32, raw[2:])), "raw wind input/output mismatch")
            if level == 1:
                require(row[2] == shared.f32(column["pressure_pa"]), "raw pressure input/output mismatch")
    target = [rows[1, 0, k][0] for k in range(1, 5)]
    shared.audit_query_inputs(inputs, target, queries)
    require(target == [native[1, 0, k][0] for k in range(1, 5)],
            "initializer did not select first high-pressure column")
    require(all([rows[m, x, k][0] for k in range(1, 5)] == target for m in (1, 2) for x in (0, 1)),
            "target grid changed across columns/times")
    require(any(native[1, 0, k][0] != native[1, 1, k][0] for k in range(2, 5)), "uniform columns")
    require(any(native[1, 0, k][0] != native[2, 0, k][0] for k in range(2, 5)),
            "time-invariant native geometry")
    v1 = load(v1_dir("shared-height") / "report.json")
    return plain({
        "verdict": "shared_grid_remapping_required_for_supported_route",
        "comparison_policy": {"owner": "issue #80", "absolute_m_s": ABSOLUTE_TOLERANCE_M_S,
                              "relative": RELATIVE_TOLERANCE,
                              "formula": "abs(a-b) <= absolute + relative*max(abs(a),abs(b))"},
        # The scope prose is the #118 declaration; 11.2 keeps the regional
        # boundary branch that skips the slope (verttransform_ecmwf_windfields).
        "scope": v1["scope"],
        "target_height_m_agl": target,
        "decoded_inputs": inputs,
        "native_rows": [{"memory": m, "x": x, "level": k, "height_m_agl": row[0],
                         "interface_height_m_agl": row[1], "pressure_pa": row[2],
                         "pinmconv_m_pa": row[3], "u_m_s": row[4], "v_m_s": row[5],
                         "omega_pa_s": row[6], "normalized_interface_w_m_s": row[7]}
                        for (m, x, k), row in sorted(native.items())],
        "shared_rows": [{"memory": m, "x": x, "level": k, "height_m_agl": row[0], "uv_w_m_s": row[1:]}
                        for (m, x, k), row in sorted(rows.items())],
        "comparisons": shared.investigate(native, rows, queries),
    })


def interior_w_science(directory: Path) -> dict:
    """Decode and audit #186 raw evidence exactly as prepare_interior_w_oracle.build_report does."""
    inputs = interior.decode_input(directory / "input.txt")
    decoded = interior.decode(directory / "output.txt")
    return plain({
        "verdict": "independent_x_y_interior_correction_verified",
        "comparison_policy": {"owner": "issue #80", "absolute_m_s": ABSOLUTE_TOLERANCE_M_S,
                              "relative": RELATIVE_TOLERANCE},
        "scientific": {
            "decoded_inputs": inputs, "geometry": decoded[0],
            "native_rows": [{"key": list(k), "values": v} for k, v in sorted(decoded[1].items())],
            "shared_rows": [{"key": list(k), "height_uv_w": v} for k, v in sorted(decoded[2].items())],
            "queries": [{"key": list(k), "time_x_y_agl_asl_uv_w": v} for k, v in sorted(decoded[3].items())],
            **interior.investigate(inputs, decoded),
        },
    })


def surface_flux_science(directory: Path) -> dict:
    """Decode and audit #120 raw evidence exactly as prepare_surface_flux_temporal_oracle.report does."""
    flux.validate_declaration()
    require((directory / "input.txt").read_text(encoding="utf-8") == flux.input_text(),
            "input differs from the #120 declaration")
    records = flux.audit(*flux.decode_output(directory / "output.txt"))
    return plain({
        "comparison_policy": {"owner": "issue #74/#89 temporal default", "absolute": flux.ABSOLUTE_TOLERANCE,
                              "relative": flux.RELATIVE_TOLERANCE,
                              "formula": "abs(a-b) <= absolute OR abs(a-b) <= relative*max(abs(a),abs(b))"},
        "grid": {"nx": flux.GRID_NX, "ny": flux.GRID_NY, "storage_order": "x_fastest"},
        "snapshot_times_s": flux.SNAPSHOT_TIMES_S,
        "fields": [{k: v for k, v in f.items() if k != "values"} | {
            "flexpart_values_per_snapshot": f["values"],
            "canonical_values_per_snapshot": [[f["flexpart_to_canonical_factor"] * v for v in s]
                                              for s in f["values"]]} for f in flux.FIELDS],
        "records": records,
    })


SCIENCE = {"shared-height": shared_height_science, "interior-w": interior_w_science,
           "surface-flux-temporal": surface_flux_science}


def delta_from_v1(kind: str, science: dict, directory: Path) -> dict:
    """The exact difference between the 11.1 predecessor and a regenerated directory."""
    predecessor = v1_dir(kind)
    v1 = load(predecessor / "report.json")
    changed = [key for key in SCIENTIFIC_KEYS[kind] if plain(v1[key]) != science[key]]
    return {
        "predecessor": (predecessor / "report.json").relative_to(ROOT).as_posix(),
        "predecessor_pinned_commit": v1["provenance"]["pinned_commit"],
        "raw_input_identical": sha256(predecessor / "input.txt") == sha256(directory / "input.txt"),
        "raw_output_identical": sha256(predecessor / "output.txt") == sha256(directory / "output.txt"),
        "compared_keys": list(SCIENTIFIC_KEYS[kind]),
        "changed_keys": changed,
    }


# ---------------------------------------------------------------------------
# Frozen-family verification.
# ---------------------------------------------------------------------------

def committed_blob(path: str) -> str:
    """Git blob id of the current file, after the repository's clean filters."""
    return subprocess.run(["git", "-C", str(ROOT), "hash-object", "--", path],
                          check=True, capture_output=True, text=True).stdout.strip()


def check_recipe_current(recipe: dict) -> None:
    """A frozen run is stale when a driver, launcher or input changed since it ran."""
    for group in ("sources", "inputs"):
        for path, blob in recipe[group].items():
            require((ROOT / path).is_file(), f"recipe {group[:-1]} {path} is missing")
            require(committed_blob(path) == blob, f"stale reference: {path} changed after the 11.2 run")


def linked_objects_bound(directory: Path, view: dict) -> dict:
    """Linked objects are a sorted subset of the qualified receipt objects."""
    linked = (directory / "build/linked-objects.txt").read_text(encoding="utf-8").splitlines()
    require(linked == sorted(set(linked)) and len(linked) > 3 and "FLEXPART.o" not in linked,
            "invalid linked object inventory")
    objects = view["objects_sha256"]
    require(all(name in objects for name in linked), "a linked object is not a qualified #318 object")
    return {name: objects[name] for name in linked}


def check_report(kind: str, report: dict, directory: Path, recipe: dict, view: dict) -> None:
    """A frozen report equals a fresh decode of its raw files plus its bound provenance."""
    selection_pin = recipe["reference"]["pinned_commit"]
    require(report.get("schema") == {"id": SCHEMA_ID[kind], "version": REPORT_SCHEMA_VERSION},
            f"{kind}: unknown report schema")
    require(report.get("issue") == ORIGIN_ISSUE[kind] and report.get("regenerated_by") == ISSUE
            and report.get("family") == FAMILY_ID[kind], f"{kind}: wrong report identity")
    require(report.get("validation_level") == VALIDATION_LEVEL[kind], f"{kind}: changed validation level")
    science = SCIENCE[kind](directory)
    for key, value in science.items():
        require(plain(report.get(key)) == value, f"{kind}: report {key} differs from the raw evidence")
    require(report.get("delta_from_v1") == delta_from_v1(kind, science, directory),
            f"{kind}: recorded delta to 11.1 is not the true one")
    provenance = report.get("provenance") or {}
    require(provenance.get("reference_version") == REFERENCE_VERSION
            and provenance.get("pinned_commit") == selection_pin, f"{kind}: report names another reference")
    require(provenance.get("checkout_clean") is True, f"{kind}: no clean-view proof")
    require(provenance.get("build_receipt_sha256") == recipe["build_receipt_sha256"]
            and provenance.get("docker_image_id") == view["build"]["docker_image_id"],
            f"{kind}: report names another build or image")
    require(provenance.get("driver_flags") == DRIVER_FLAGS, f"{kind}: changed driver flags")
    require(provenance.get("compiler") == (directory / "build/compiler-identity.txt")
            .read_text(encoding="utf-8").strip(), f"{kind}: compiler identity differs")
    require(provenance.get("linked_objects_sha256") == linked_objects_bound(directory, view),
            f"{kind}: linked objects differ from the qualified receipt")
    expected = {name: sha256(directory / name) for name in FAMILY_FILES if name != "report.json"}
    require(provenance.get("artifacts_sha256") == expected, f"{kind}: frozen artifact hashes differ")
    manifest = load(directory / "run_manifest.json")
    require(provenance.get("executable_sha256") == manifest["oracle"]["executable_sha256"],
            f"{kind}: report and manifest name different probe executables")
    require(provenance.get("run_manifest") == f"{SUCCESSOR[kind]}/run_manifest.json",
            f"{kind}: report names another run manifest")
    edges = provenance.get("verified_call_edges") or []
    require(edges and all(edge.get("verified_in_linked_executable") is True for edge in edges),
            f"{kind}: missing verified call edges")
    if kind != "surface-flux-temporal":
        require([(e["caller"], e["callee"]) for e in edges] == HEIGHT_CALL_EDGES,
                f"{kind}: incomplete routine call edges")
        require(provenance.get("initializer_binding_verified") is True, f"{kind}: initializer not bound")
    else:
        require([e["callee"] for e in edges] == flux.CALL_EDGES, f"{kind}: incomplete routine call edges")
    crosswalk = report.get("routine_crosswalk") or []
    require(crosswalk and all(set(row) >= {"routine", "status_vs_11_1", "lines_11_2"} for row in crosswalk),
            f"{kind}: missing 11.2 routine crosswalk")
    for change in report.get("semantic_changes", []):
        require(change.get("routine") in {row["routine"] for row in crosswalk}
                and change.get("owner"), f"{kind}: semantic change without routine or owner")
    changed = {row["routine"] for row in crosswalk if row["status_vs_11_1"] == "changed"}
    require(changed == {c["routine"] for c in report.get("semantic_changes", [])},
            f"{kind}: every changed linked routine needs a recorded consequence")


def check_family(kind: str, directory: Path | None = None) -> dict:
    """Verify one frozen successor family directory; return its report."""
    directory = directory or v2_dir(kind)
    recipe = probe.verify_family(directory)
    require(recipe.get("family") == FAMILY_ID[kind], f"{kind}: recipe names another family")
    check_recipe_current(recipe)
    view = load(directory / "view.json")
    report = load(directory / "report.json")
    check_report(kind, report, directory, recipe, view)
    return report


def check_reproducibility(directory: Path | None = None) -> dict:
    """Two independent 11.2 builds reproduce the qualified-cache interior-W run exactly."""
    directory = directory or v2_dir("interior-w")
    receipt = load(directory / "reproducibility.json")
    require(receipt.get("schema") == REPRODUCIBILITY_SCHEMA and receipt.get("state") == "PASS"
            and receipt.get("exact_raw_and_decoded_reproduction") is True,
            "missing interior-W reproducibility verdict")
    require(receipt.get("validation_level") == VALIDATION_LEVEL["interior-w"], "changed validation level")
    primary_output = sha256(directory / "output.txt")
    require(receipt.get("raw_output_sha256") == primary_output, "receipt names another raw output")
    qualified = load(probe.QUALIFIED_RECEIPT)
    expected_objects = {n: d for n, d in qualified["artifacts_sha256"].items() if n.endswith((".o", ".mod"))}
    science = interior_w_science(directory)
    builds = receipt.get("builds") or []
    require([b.get("build") for b in builds] == ["qualified-318-cache", *FRESH_BUILDS],
            "the receipt must list the qualified build and two independent builds")
    origins = set()
    for build in builds:
        name = build["build"]
        path = directory if name == "qualified-318-cache" else directory / name
        recipe = probe.verify_family(path)
        require(recipe.get("family") == FAMILY_ID["interior-w"], f"{name}: recipe names another family")
        check_recipe_current(recipe)
        manifest = load(path / "run_manifest.json")
        # Repository-relative identity, independent of where the directory is checked.
        expected_manifest = (Path(SUCCESSOR["interior-w"]) / path.relative_to(directory) / "run_manifest.json")
        require(build.get("run_manifest") == expected_manifest.as_posix(),
                f"{name}: receipt names another manifest")
        require(build.get("executable_sha256") == manifest["oracle"]["executable_sha256"],
                f"{name}: executable differs from its manifest")
        require(sha256(path / "output.txt") == primary_output, f"{name}: raw output does not reproduce")
        require(sha256(path / "input.txt") == sha256(directory / "input.txt"), f"{name}: different input")
        require(interior_w_science(path) == science, f"{name}: decoded science does not reproduce")
        require(build.get("raw_output_sha256") == primary_output, f"{name}: receipt raw hash differs")
        origin = build.get("object_origin")
        require(isinstance(origin, str) and origin, f"{name}: missing object origin")
        origins.add(origin)
        if name == "qualified-318-cache":
            require(origin == f"{probe.CONTAINER_VIEW}/src", "qualified build must link the view objects")
            continue
        require(FRESH_ORIGIN.fullmatch(origin) is not None, f"{name}: not an independent scratch build")
        compiled = {}
        for line in (path / "objects.sha256").read_text(encoding="utf-8").splitlines():
            digest, object_name = line.split()
            require(object_name not in compiled, f"{name}: duplicate object {object_name}")
            compiled[object_name] = digest
        require(compiled == expected_objects, f"{name}: freshly compiled objects differ from the #318 receipt")
        require(build.get("objects_identical_to_qualified_receipt") is True, f"{name}: object identity not recorded")
        require(build.get("objects_sha256") == sha256(path / "objects.sha256"), f"{name}: object list hash differs")
        require(build.get("effective_fortran_flags") == load(ROOT / "reference/flexpart-11.2.json")
                ["execution_profile"]["build"]["effective_fortran_flags"], f"{name}: unqualified build flags")
    require(len(origins) == len(builds), "the builds do not have independent object origins")
    return receipt


def check_historical() -> None:
    """The 11.1 predecessor evidence is byte-identical to the #319 scan base."""
    for path, blob in HISTORICAL.items():
        require(committed_blob(path) == blob, f"historical artifact changed: {path}")


def check_all() -> None:
    for kind in FAMILY_ID:
        check_family(kind)
    check_reproducibility()
    check_historical()


def main() -> int:
    try:
        check_all()
    except (probe.ProbeError, ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        print(f"321-B 11.2 reference check failed: {exc}", file=sys.stderr)
        return 1
    print("321-B 11.2 references: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
