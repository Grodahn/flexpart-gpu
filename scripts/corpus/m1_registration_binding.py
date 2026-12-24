"""Finite dependency list and execution identity of the #292 registration (#445).

A dependency is bound in one of two ways:

* by source hash, if it can change a registered number and no output is compared with
  this evidence before the first step (``SOURCES``);
* by identity, if its complete output exists before the first step (``execution_identity``):
  the prepared winds, target heights, control words, release words, rendered options and
  the build of the original. The hashes of those bytes replace the sources behind them.

``admit`` compares an observed identity with the registered one. It does not observe
anything itself: the runner (#446) writes the document from the inputs it consumes.
"""
import hashlib
import json
import math
from pathlib import Path
import struct

from m1_registration_budget import GRID, PI180, require

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = "flexpart-gpu.m1-registration-binding.v1"
IDENTITY_SCHEMA = "flexpart-gpu.m1-execution-identity.v1"
BUILD_RECEIPT = "fixtures/corpus/proofs/flexpart-11.2-resolute-eccodes-2.34.1-v1/build.json"

# These files produced the raw evidence, or their operation order enters the bounds.
PROBE_SOURCES = (
    "src/shaders/advection_predictor_query.wgsl", "src/shaders/advection_corrector.wgsl",
    "src/shaders/resident_query_adapter.wgsl", "src/shaders/horizontal_interpolation.wgsl",
    "src/shaders/vertical_sample.wgsl", "src/shaders/temporal_interpolation.wgsl",
    "scripts/etex/m1_registration_fields.sh", "scripts/etex/m1_registration_fields_oracle.f90",
    "src/gpu/meteorology/m1_registration_fields.rs",
)
SOURCES = {
    "evidence probes and counted kernels": PROBE_SOURCES,
    "probe input admission and position split": (
        "src/gpu/meteorology/era5_frozen_wind_tests.rs", "src/gpu/meteorology/era5_forward_tests.rs"),
    # Together with the six counted kernels: every shader that the #270 route records.
    "preparation, query, status, stop and ledger kernels": tuple(f"src/shaders/{name}.wgsl" for name in (
        "shared_height_uv", "shared_height_w_remap", "interior_w_slope", "shared_height_query_status",
        "resident_status_reset", "particle_query", "resident_sample_status", "advection_step_guard",
        "advection_step_commit", "forward_mass_ledger", "forward_mass_commit")),
    "host preparation of the shared-height winds": ("src/gpu/shared_height.rs", "src/gpu/shared_height_w.rs"),
    "release placement and position encoding": (
        "src/coords/mod.rs", "src/release/mod.rs", "src/validation/release_adapter.rs", "src/particles/mod.rs"),
    "sampling geometry and parameters": (
        "src/gpu/meteorology.rs", "src/gpu/meteorology/resident.rs", "src/gpu/meteorology/shared_uv.rs",
        "src/gpu/meteorology/shared_w.rs", "src/gpu/horizontal.rs", "src/gpu/temporal.rs",
        "src/gpu/vertical/encode.rs", "src/gpu/vertical/pipeline.rs", "src/gpu/vertical/resources.rs",
        "src/meteorology/temporal.rs"),
    "scale, time step and stage order": (
        "src/gpu/advection_resident.rs", "src/gpu/meteorology/transport_boundary.rs",
        "src/simulation/timeloop/time.rs", "src/simulation/timeloop/meteorology.rs",
        "src/simulation/timeloop/forward/operators.rs"),
    "options and input audit": (
        "scripts/corpus/generate_fortran_fixtures.py", "scripts/corpus/validation_case_schema.py",
        "scripts/corpus/input_equivalence.py", "fixtures/corpus/cases/M1-ERA5-DET-320.json",
        "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024",
        "fixtures/etex/m1-reference-11.2-v1/preflight-11.2.json"),
    "original release, environment and build receipt": (
        "reference/flexpart-11.2.json", "reference/environments/resolute-eccodes-2.34.1.json", BUILD_RECEIPT),
    "derivation": ("scripts/corpus/m1_registration_budget.py", "scripts/corpus/m1_registration_binding.py",
                   "scripts/corpus/m1_registration.py"),
}
BOUND_SOURCES = tuple(path for paths in SOURCES.values() for path in paths)
# The derivation may change after the probes ran. Everything else belongs to their evidence.
EVIDENCE_SOURCES = tuple(path for group, paths in SOURCES.items() if group != "derivation" for path in paths)
# Changes of evidence sources after the probes ran, each reviewed for its effect on the registered numbers.
# Only these exact file states are admitted. A probe source is never admitted: it needs a new ``collect``.
REVIEWED_CHANGES = {
    "src/gpu/meteorology/resident.rs": {
        "evidence_sha256": "d1e699bb21041752ff457aebf7c9f1b23d65bb3ddfdf07f5247f91a277fbe9e4",
        "bound_sha256": "78b413bd58c23c68010576d5f6dfca85cfa9301398bf84d9cb228c5d064549b8",
        "reason": "#348: QueryPass::new passes the default compilation options explicitly. Its layouts, shaders and options "
                  "are the same; only the ledger audit uses the new constructor."},
    "src/release/mod.rs": {
        "evidence_sha256": "41f93af09f34866d9d45250b4198a11f82857b92fea3b3d873b01a90a0687126",
        "bound_sha256": "a24b38b803726dcc8d2e03e2054b1613d56c94e926151b2c2ce5f4b6e1dbeda6",
        "reason": "#308: three more re-exported names. No placement or encoding code changed."},
    "src/shaders/forward_mass_ledger.wgsl": {
        "evidence_sha256": "d74f0fa169450e7d9d30ecc58e39bf08a21720d5918562b01498561e5e69d412",
        "bound_sha256": "97c47907d3b2ddb44cf523d217775ab425d5999e612fe7ff83568323526240c5",
        "reason": "#348: after a rejected step all lanes still reach the barriers. For an accepted step the scan is the same. "
                  "The audit reads positions and never writes one."},
    "scripts/corpus/input_equivalence.py": {
        "evidence_sha256": "5686f921515e01c393221dd45cb78dc661907702fdceeb1b6d6db10175b00b1e",
        "bound_sha256": "7883a25dde3f94cb591afd214e8fb7a405d5bccae124adb550953b36594075a3",
        "reason": "#108: an optional path binds a report to verified #53 artifacts. The field audit is the same; the five "
                  "committed reports are derived again with this version and compared in every verify."},
    "src/gpu/meteorology.rs": {
        "evidence_sha256": "e7ad86efd8c0c0170d7d80e6b8db5a35a282305fc42b4784061804dd2f16d361",
        "bound_sha256": "b8d643fa14359111d068f015aabd925678a1b14e302f0e4aecdcece8d40d8896",
        "reason": "#460: one new error variant for a failed buffer transfer. No sampling parameter, layout or dispatch changed."},
    "src/gpu/horizontal.rs": {
        "evidence_sha256": "7deee8b4ead29de9944218a5d0fb0d4f6bed0f3250fc6de758f12945ca84c55c",
        "bound_sha256": "0509b19924867bca1746f5c6c0a1125783b40ad9682f03753d10b0f4c3281c00",
        "reason": "#460: the wait after pipeline creation and in the isolated dispatch helper returns an error if it takes 59 s or "
                  "longer. The device call, its place in the sequence and the error scopes are the same."},
    "src/gpu/temporal.rs": {
        "evidence_sha256": "e8e3ebc4f9ba9f85e9d729480c2b29eebe52434a5c7417fd486f9f5113afcc1f",
        "bound_sha256": "5970b840ffb8f8413653fbf1029280754dfa473e7de581a52b025308f98fadc6",
        "reason": "#460: the same change of both waits as in horizontal.rs."},
    "src/gpu/vertical/pipeline.rs": {
        "evidence_sha256": "f45a69c5f96bf091be41713e92e2708720b47a2f0940043ac8fbf6a6cb496f62",
        "bound_sha256": "0d14b7a1ded60aa7564ddd5a51fe5c63e8ce39941583a600aaaa1cb50d87e708",
        "reason": "#460: the same change of the wait after the creation of both pipelines as in horizontal.rs."},
    "src/gpu/advection_resident.rs": {
        "evidence_sha256": "6f75aca63660e5b5317f6ed614da0bde567853f56692025780a3665e48e3e888",
        "bound_sha256": "f7d962d82bb0cc6e8f6c289f89bde9237ae6f399704f0e4c2ac70d5d8dd70410",
        "reason": "#460: a failed readback of the final status keeps its error type. The control words, the dispatches and the "
                  "check of a status that was read are the same."},
}
NOT_BOUND = {
    "GRIB decoding, vertical geometry and pinned logf": "their outputs are the prepared winds and target heights, compared as bytes",
    "driver configuration": "its values are the control words and release words, compared as bits",
    "Cargo.lock, wgpu, naga and driver": "the bounds hold for every result that WGSL admits; the prepared winds of the adapter are compared as bytes",
    "m1_paired_production.rs, m1_reference_11_2_original.sh and the comparison tools": "the execution issue changes them to run the "
                                                                                     "registered cases; it binds them in its #53 manifest",
    "pathnames, AVAILABLE and the trace hook": "receipts of the execution issue; the consumed analyses are compared as bytes",
}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def source_hash(path):
    """Hash of the committed LF text, independent of the checkout's line endings."""
    return sha256((ROOT / path).read_bytes().replace(b"\r\n", b"\n"))


def check_reviewed_changes(changed, old_hash, new_hash):
    """Admit exactly the reviewed changes of evidence sources, and none of a probe source."""
    require(set(changed) == set(REVIEWED_CHANGES), f"sources of the evidence changed after its run: "
                                                   f"{sorted(set(changed) ^ set(REVIEWED_CHANGES))}")
    for path, change in REVIEWED_CHANGES.items():
        require(path in EVIDENCE_SOURCES and path not in PROBE_SOURCES, f"a probe source needs new evidence: {path}")
        require((old_hash(path), new_hash(path)) == (change["evidence_sha256"], change["bound_sha256"]),
                f"unreviewed change of {path}")


def binary32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def word(value):
    """Bits of an exact binary32 value."""
    require(binary32(value) == value, "not a binary32 value")
    return f"0x{struct.pack('>f', value).hex()}"


def control_words(scale, dt, levels, lanes):
    """The uniform of both Petterssen stages (advection_resident.rs, ``prepare``).

    ``x_scale`` is left out: the registered mode replaces it by the stage-local scale.
    """
    pi180 = binary32(binary32(3.14159265) / 180.0)
    require(pi180 == PI180, "another degree conversion")
    return {
        "active_count": lanes, "nx": GRID["nx"], "ny": GRID["ny"], "dt": word(float(dt)), "y_scale": word(scale),
        "target_levels": levels, "top_margin_m": word(binary32(100.0 * binary32(GRID["nx"] / binary32(3.0e5)))),
        "stop_route": 0, "forward_exits": 1, "periodic_x": 0, "x_mode": 1, "dxconst": word(scale),
        "dy_deg": word(GRID["dy_deg"]), "ylat0_deg": word(GRID["ylat0_deg"]), "pi180": word(pi180)}


def release_words(position):
    """Split cell and binary32 words of one exact release."""
    x, y, z = position
    cells = [math.floor(v) for v in (x, y)]
    return {"cell_x": cells[0], "cell_y": cells[1], "pos_x": word(x - cells[0]), "pos_y": word(y - cells[1]),
            "pos_z": word(z)}


def execution_identity(receipt, environment, scope, scale, cases, ancillary):
    """What the runner must observe before the first step. Values come from the evidence."""
    original, candidate = receipt["original"], receipt["candidate"]
    build = json.loads((ROOT / BUILD_RECEIPT).read_text(encoding="utf-8"))
    require(build["identity"]["oracle_commit"] == original["revision"]
            and build["identity"]["build_profile"] == original["build"]["build_profile"]
            and build["oracle_executable_sha256"] == original["build"]["oracle_executable_sha256"],
            "the field evidence belongs to another original build")
    return {
        "schema": IDENTITY_SCHEMA,
        "original": {
            "revision": original["revision"], "environment": environment,
            "build_profile": original["build"]["build_profile"],
            "oracle_executable_sha256": original["build"]["oracle_executable_sha256"],
            "execution_profile": original["execution_profile"], "ancillary_options_sha256": ancillary},
        "candidate": {
            "adapter_class": "hardware_gpu", "backend": "vulkan", "software_fallback_requested": False,
            "calculation_path": candidate["calculation_path"], "mode": scope["mode"], "x_scaling": scope["x_scaling"],
            "control_words": control_words(scale, scope["dt_s"], scope["target_levels"], scope["lanes"])},
        "prepared": {
            "envelope_sha256": original["envelope_sha256"], "heights_sha256": original["heights_sha256"],
            "original_sha256": original["prepared_sha256"], "candidate_sha256": candidate["prepared_sha256"]},
        "cases": cases,
    }


def differences(expected, observed, path="identity"):
    """Name every field that is missing, unknown, of another type or different."""
    if isinstance(expected, dict) and isinstance(observed, dict):
        return [item for key in dict.fromkeys([*expected, *observed]) for item in (
            differences(expected[key], observed[key], f"{path}.{key}") if key in expected and key in observed
            else [f"{path}.{key}"])]
    return [] if type(expected) is type(observed) and expected == observed else [path]


def admit(expected, observed):
    """Reject an execution whose identity is absent or differs in any field."""
    require(isinstance(observed, dict), "BLOCKED: no observed execution identity")
    changed = differences(expected, observed)
    require(not changed, f"another execution identity: {changed}")
