#!/usr/bin/env python3
"""Handoff manifest of the external CDO preprocessing of native ICON-EU (#302).

Why: a later provider adapter (#32) must consume CDO-transformed ICON-EU data
without re-deciding the regridding science. This module builds the versioned
manifest of the #302 reference run from the compact evidence and validates any
manifest against the contract in
``fixtures/meteorology/icon-eu-cdo-302-v1/handoff-manifest-contract.json``.
It is standard-library only, reads no GRIB or NetCDF and never calls CDO; the
values it checks were established by ``icon_eu_cdo_302.py evaluate``.

Usage (repository root)::

    python -I scripts/provider/icon_eu_cdo_302_handoff.py build
    python -I scripts/provider/icon_eu_cdo_302_handoff.py validate [MANIFEST]
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures/meteorology/icon-eu-cdo-302-v1"
CONTRACT = FIXTURE / "handoff-manifest-contract.json"
MATRIX = FIXTURE / "field-operator-matrix.json"
EVIDENCE = FIXTURE / "evidence.json"
MANIFEST = FIXTURE / "handoff-manifest.json"
TARGET_DEFINITION = FIXTURE / "target-grid-legacy-0p0625.txt"
DOCKERFILE = ROOT / "docker/Dockerfile.cdo"
CONDA_LOCK = ROOT / "docker/cdo/conda-linux-64.lock"

# Pinned identities the validator compares against (independent of the manifest).
GRID_FILE_SHA256 = "432ed645535bd194034399e497991370db8b4290073b9652b3cb267d5674a741"
ADMITTED_METHOD = "nn"
ADMITTED_STATUSES = ("QUALIFIED_TRANSFORMATION", "QUALIFIED_BY_CLASS_NOT_REPLAYED",
                     "TRANSFORMED_CONSUMER_UNSUPPORTED", "DIAGNOSTIC_ONLY")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
CYCLE = re.compile(r"^\d{10}$")


class HandoffError(ValueError):
    """A manifest violates the #302 handoff contract."""


def sha256_lf(path):
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    """Pretty header, one line per output (compact and diffable)."""
    head = json.dumps({key: item for key, item in value.items() if key != "outputs"},
                      indent=2, sort_keys=True, allow_nan=False)
    lines = [json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) for row in value["outputs"]]
    text = head[:-2] + ',\n  "outputs": [\n    ' + ",\n    ".join(lines) + "\n  ]\n}\n"
    if json.loads(text) != value:
        raise HandoffError("compact JSON writer changed the manifest")
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def field_status(matrix):
    """Map every matrix field to (class, status)."""
    statuses = {}
    for entry in matrix["classes"]:
        for field in entry["fields"]:
            if field in statuses:
                raise HandoffError(f"field {field} appears in two matrix classes")
            statuses[field] = (entry["class"], entry["status"])
    return statuses


def processing_order(matrix):
    """Per-class order of the matrix for every class the profile may transform."""
    return {entry["class"]: entry.get("order", []) for entry in matrix["classes"]
            if entry["status"] in ADMITTED_STATUSES}


def cycle_of(reference_time):
    """'2026-12-16T00:00:00Z' -> '2026121600'."""
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):00:00Z", reference_time or "")
    if not match:
        raise HandoffError(f"unexpected reference time {reference_time!r}")
    return "".join(match.groups())


# ------------------------------------------------------------------ build


def nn_weights_hash(evidence):
    matches = [item["content_sha256"] for name, item in evidence["repeat"]["weights_content"].items()
               if Path(name).name == "weights_nn.nc"]
    if len(matches) != 1:
        raise HandoffError("evidence holds no unique admitted NN weights content hash")
    return matches[0]


def output_entry(row, weights_hash, statuses):
    identity = row["identity"]
    field_class, status = statuses[row["field"]]
    entry = {
        "field": row["field"], "level": row["level"], "step_h": row["step"],
        "field_class": field_class, "admission": status,
        "reference_time": identity["reference_time"],
        "parameter": [identity["discipline"], identity["category"], identity["number"]],
        "product_template": identity["product_template"],
        "statistical_processing": identity.get("statistical_processing"),
        "first_surface": [identity["first_surface_type"], identity["first_surface_value"]],
        "unit_of_time_range": identity["unit_of_time_range"],
        "forecast_time_minutes": identity["forecast_time"],
        "statistical_range_minutes": identity.get("statistical_range_length"),
        "grid": identity["grid"],
        "source_path": row["path"], "source_sha256": row["sha256"],
        "source_decoded_sha256": row["decoded_sha256"],
        "source_packing": identity["packing"], "source_quantum": row["quantum"],
        "method": ADMITTED_METHOD, "weights_content_sha256": weights_hash,
        "output_sha256": row["nn_output_sha256"], "output_decoded_sha256": row["nn_decoded_sha256"],
        "output_missing": row["nn_missing"], "output_values_nn_identical": row["nn_bitwise_native"],
    }
    return entry


def build(evidence, contract, matrix):
    statuses = field_status(matrix)
    weights_hash = nn_weights_hash(evidence)
    rows = [row for row in evidence["messages"] if "nn_output_sha256" in row]
    cycles = {cycle_of(row["identity"]["reference_time"]) for row in rows}
    if len(cycles) != 1:
        raise HandoffError(f"evidence mixes cycles {sorted(cycles)}")
    target = contract["target_grid"]
    manifest = {
        "schema": contract["manifest_schema"], "version": contract["manifest_version"], "issue": 302,
        "contract_sha256_lf": sha256_lf(CONTRACT),
        "field_operator_matrix_sha256_lf": sha256_lf(MATRIX),
        "evidence_sha256_lf": sha256_lf(EVIDENCE),
        "product": contract["product"],
        "cycle": cycles.pop(),
        "tool": {"cdo_version": evidence["tool"]["cdo_version_first_line"],
                 "image_id": evidence["tool"]["image_id"],
                 "dockerfile_sha256_lf": sha256_lf(DOCKERFILE),
                 "conda_lock_sha256_lf": sha256_lf(CONDA_LOCK)},
        "source_grid": {"file": "icon_grid_0062_R03B08_N02.nc",
                        "file_sha256": GRID_FILE_SHA256,  # verified by the replay before use
                        "uuid_of_horizontal_grid": contract["product"]["uuid_of_horizontal_grid"],
                        "number_of_grid_used": contract["product"]["number_of_grid_used"],
                        "cells": evidence["grid"]["grid_file_cells"]},
        "target_grid": {"definition_sha256_lf": sha256_lf(TARGET_DEFINITION),
                        **{key: target[key] for key in ("nx", "ny", "xfirst_deg", "yfirst_deg",
                                                        "increment_deg", "longitude_convention", "row_order")}},
        "weights": [{"name": ADMITTED_METHOD, "operator": contract["admitted_profile"]["operator"],
                     "content_sha256": weights_hash, "applies_to_reference": 1}],
        "processing_order": processing_order(matrix),
        "run_manifest_sha256": evidence["run_manifest_sha256"],
        "outputs": sorted((output_entry(row, weights_hash, statuses) for row in rows),
                          key=lambda item: (item["field"], item["level"] or 0, item["step_h"])),
        "limitations": [
            "Single reference cycle 2026121600; schedule coverage is evidenced by listings, not by transformed data.",
            "NetCDF outputs carry no GRIB statistical-processing metadata or packing; consumers take them from this manifest.",
            "NN output is piecewise constant: no horizontal derivatives (W slope terms) may be taken from it.",
            "Field admission remains with the owning issues named in the field-operator matrix.",
        ],
    }
    return manifest


# --------------------------------------------------------------- validate


def require(errors, condition, message):
    if not condition:
        errors.append(message)


def validate_header(manifest, contract, errors):
    require(errors, manifest.get("schema") == contract["manifest_schema"], "schema differs from the contract")
    require(errors, manifest.get("version") == contract["manifest_version"], "version differs from the contract")
    require(errors, manifest.get("contract_sha256_lf") == sha256_lf(CONTRACT), "contract hash differs")
    require(errors, manifest.get("product") == contract["product"], "product identity differs from the contract")
    require(errors, bool(CYCLE.match(str(manifest.get("cycle")))), "cycle is not YYYYMMDDHH")
    tool = manifest.get("tool", {})
    require(errors, f"version {contract['admitted_profile']['cdo_version']} " in f"{tool.get('cdo_version', '')} ",
            "CDO version is not the admitted one")
    for key in ("image_id", "dockerfile_sha256_lf", "conda_lock_sha256_lf"):
        require(errors, bool(tool.get(key)), f"tool.{key} missing")
    grid = manifest.get("source_grid", {})
    require(errors, grid.get("file_sha256") == GRID_FILE_SHA256, "source grid file hash differs")
    require(errors, grid.get("uuid_of_horizontal_grid") == contract["product"]["uuid_of_horizontal_grid"]
            and grid.get("number_of_grid_used") == contract["product"]["number_of_grid_used"]
            and grid.get("cells") == contract["product"]["cells"], "source grid differs from the product")
    target = manifest.get("target_grid", {})
    require(errors, target.get("definition_sha256_lf") == sha256_lf(TARGET_DEFINITION),
            "target definition is not the pinned one (a new target needs a new containment test)")
    for key in ("nx", "ny", "xfirst_deg", "yfirst_deg", "increment_deg", "longitude_convention", "row_order"):
        require(errors, target.get(key) == contract["target_grid"][key], f"target_grid.{key} differs")
    weights = manifest.get("weights", [])
    require(errors, len(weights) == 1 and weights[0].get("name") == ADMITTED_METHOD
            and weights[0].get("operator") == contract["admitted_profile"]["operator"]
            and weights[0].get("applies_to_reference") == 1
            and bool(SHA256.match(str(weights[0].get("content_sha256")))),
            "weights are not exactly the admitted NN set")


def validate_output(entry, manifest, statuses, weights_hash, errors):
    label = f"{entry.get('field')}/{entry.get('level')}/{entry.get('step_h')}"
    product = manifest["product"]
    require(errors, entry.get("field") in statuses, f"{label}: field not in the operator matrix")
    status = statuses.get(entry.get("field"), (None, None))[1]
    require(errors, status in ADMITTED_STATUSES, f"{label}: matrix status {status} forbids transformation")
    require(errors, entry.get("admission") == status, f"{label}: admission differs from the matrix")
    require(errors, entry.get("reference_time") is not None
            and cycle_of(entry.get("reference_time")) == manifest.get("cycle"),
            f"{label}: reference time is not the manifest cycle (mixed runs)")
    require(errors, entry.get("grid") == [product["grid_definition_template"], product["cells"],
                                          product["number_of_grid_used"], product["number_of_grid_in_reference"],
                                          product["uuid_of_horizontal_grid"]],
            f"{label}: source octets are not the admitted native grid (template/grid/reference/UUID)")
    require(errors, entry.get("method") == ADMITTED_METHOD, f"{label}: non-admitted method {entry.get('method')}")
    require(errors, entry.get("weights_content_sha256") == weights_hash, f"{label}: weights hash differs")
    require(errors, valid_minutes(entry) == 60 * (entry.get("step_h") or 0),
            f"{label}: valid time differs from the step")
    require(errors, entry.get("output_missing") == 0, f"{label}: output has missing values")
    require(errors, entry.get("output_values_nn_identical") is True,
            f"{label}: output values are not the native source-cell values")
    for key in ("source_sha256", "source_decoded_sha256", "output_sha256", "output_decoded_sha256"):
        require(errors, bool(SHA256.match(str(entry.get(key)))), f"{label}: {key} is not a SHA-256")


def valid_minutes(entry):
    """Valid time in minutes: forecastTime (PDT 4.0) or interval end (PDT 4.8)."""
    if entry.get("unit_of_time_range") != 0 or not isinstance(entry.get("forecast_time_minutes"), int):
        return None
    if entry.get("product_template") == 8:
        if not isinstance(entry.get("statistical_range_minutes"), int):
            return None
        return entry["forecast_time_minutes"] + entry["statistical_range_minutes"]
    return entry["forecast_time_minutes"]


def validate(manifest, contract=None, matrix=None):
    """Return the list of contract violations (empty: valid)."""
    contract = contract or load_json(CONTRACT)
    matrix = matrix or load_json(MATRIX)
    errors = []
    validate_header(manifest, contract, errors)
    require(errors, manifest.get("processing_order") == processing_order(matrix),
            "processing_order differs from the field/operator matrix")
    outputs = manifest.get("outputs") or []
    require(errors, bool(outputs), "manifest has no outputs")
    if errors and not outputs:
        return errors
    statuses = field_status(matrix)
    weights_hash = (manifest.get("weights") or [{}])[0].get("content_sha256")
    keys = [(entry.get("field"), entry.get("level"), entry.get("step_h")) for entry in outputs]
    require(errors, len(keys) == len(set(keys)), "duplicate (field, level, step) outputs")
    for entry in outputs:
        validate_output(entry, manifest, statuses, weights_hash, errors)
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("build")
    check = sub.add_parser("validate")
    check.add_argument("manifest", nargs="?", default=str(MANIFEST))
    args = parser.parse_args(argv)
    if args.command == "build":
        manifest = build(load_json(EVIDENCE), load_json(CONTRACT), load_json(MATRIX))
        errors = validate(manifest)
        if errors:
            print("handoff: FAILED:\n  " + "\n  ".join(errors[:20]), file=sys.stderr)
            return 1
        write_json(MANIFEST, manifest)
        print(f"handoff: {len(manifest['outputs'])} outputs -> {MANIFEST.relative_to(ROOT).as_posix()}")
        return 0
    errors = validate(load_json(args.manifest))
    if errors:
        print("handoff: INVALID:\n  " + "\n  ".join(errors[:20]), file=sys.stderr)
        return 1
    print("handoff: valid")
    return 0


if __name__ == "__main__":
    sys.exit(main())
