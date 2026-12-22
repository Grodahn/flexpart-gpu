#!/usr/bin/env python3
"""Freeze and check the GRIB2 producer/reader compatibility matrix (#357).

``freeze <run> --regression <dir>...`` copies the raw outputs of
``run_grib2_matrix_357.py`` and ``run_grib2_regression_357.sh`` into new
fixtures, binds each reader environment with its own #53 manifest and writes the
decoded evidence and the admission decision. ``check`` derives both documents
again from the committed raw files and compares them.

A verdict is always computed from executed reader output, never typed:

- ``CORRECT_AS_PREPARED``    every audited value equals the prepared value within
  the #71 policy, no message is unrecognised and all other fields equal GRIB1;
- ``INCORRECT_AS_PREPARED``  the reader stores a field that differs;
- ``UNRESOLVED``             the reader stops and stores nothing.

Only ``CORRECT_AS_PREPARED`` is admitted, and only for the exact producer and
reader identity that was executed. No value is rescaled. The upstream regression
and the attribution controls never admit a combination.
See docs/research/grib2-compatibility-matrix-357.md.
"""

from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "precipitation"))

import oracle_routine_probe as probe  # noqa: E402
from check_met_c_11_2 import check_bound_sources, parse_cp_output  # noqa: E402
from decode_grib2_cp_units_evidence import (  # noqa: E402
    ABSOLUTE_TOLERANCE, RATIO_MIN_MM_PER_HOUR, RELATIVE_TOLERANCE, power_of_1000, within_policy)
from run_grib2_matrix_357 import MODERN, READERS, SETS  # noqa: E402

FAMILY = "fixtures/accumulation/grib2-compatibility-357-v1"
EVIDENCE = "fixtures/accumulation/grib2-compatibility-matrix-evidence-v1.json"
DECISION = "fixtures/accumulation/grib2-compatibility-matrix-v1.json"
NOTE = "docs/research/grib2-compatibility-matrix-357.md"
PREDECESSOR = "fixtures/accumulation/grib2-cp-units-v2.json"
PREDECESSOR_EVIDENCE = "fixtures/accumulation/grib2-cp-units-evidence-v2.json"
ADMISSION_346 = "fixtures/accumulation/grib2-cp-units-admission-11.2-v1.json"
PREDECESSOR_PREPARED = "fixtures/accumulation/grib2-cp-units-v2/prepared"
JAMMY = "jammy-eccodes-2.24.2"
READER_ECCODES = {JAMMY: "2.24.2", MODERN: "2.34.1"}
VARIANTS = {"grib1": "fe712-grib1", "grib2-eccodes-2.24.2": "fe712-grib2-eccodes-2.24.2",
            "grib2-eccodes-2.34.1": "fe712-grib2-eccodes-2.34.1"}
# ecCodes release whose process_output conversion made each variant.
PRODUCER_ECCODES = {"grib1": "2.24.2", "grib2-eccodes-2.24.2": "2.24.2", "grib2-eccodes-2.34.1": "2.34.1"}
CONTROLS = ("control-independent-build-2.34.1", "control-eccodes-2.34.1-paramid-2.24.2",
            "control-eccodes-2.24.2-paramid-2.34.1")
FILES = ("EN23110112", "EN23110206")
AUDITED = {"LSP": 142, "CP": 143, "SD": 141, "TCC": 164}
UNITS = {"LSP": "mm/h", "CP": "mm/h", "SD": "m water equivalent", "TCC": "1"}
NOT_STORED = -9999.0
# FLEXPART nodes (i, j) of the 3 x 3 grid in the order of the declared control values.
NODES = [(i, j) for j in range(3) for i in range(3)]
UNDEFINED_MESSAGE = "undefined GRiB2 message"
PRECIPITATION_STOP = "ERROR STOP precipitation fields missing in wind field file"
SOURCES = ["scripts/precipitation/run_grib2_matrix_357.py", "scripts/precipitation/run_grib2_matrix_reader_357.sh",
           "scripts/precipitation/grib2_matrix_files.py", "scripts/precipitation/grib2_cp_reader_oracle.f90",
           "scripts/precipitation/grib2_field_reader_oracle.f90", "scripts/meteorology/grib2_param_dispatch_oracle.f90",
           "scripts/precipitation/grib2_cp_units_trace.py", "scripts/precipitation/flex_extract_member_trace.py"]
require = probe.require


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# Reading the raw files.
# --------------------------------------------------------------------------

def parse_fields(text: str) -> dict:
    """Return {field: {"k,i,j": text value}} of the field driver output."""
    lines = text.splitlines()
    require(bool(lines) and lines[0] == "FLEXPART_GRIB2_FIELD_READER_ORACLE_V1", "unexpected field reader header")
    fields: dict = {}
    for line in lines[1:]:
        parts = line.split()
        if parts[0] == "VALUE":
            name, k, i, j, value = parts[1:]
            fields.setdefault(name, {})[f"{k},{i},{j}"] = value
    require(set(AUDITED) <= set(fields), "an audited field is missing in the reader output")
    return fields


def read_run(directory: Path, name: str) -> dict:
    """Read one harness run; a reader that failed must not have left an output."""
    status = int((directory / f"{name}-exit.txt").read_text().strip())
    output = directory / f"{name}-output.txt"
    log = (directory / f"{name}-reader.log").read_text(encoding="utf-8", errors="replace")
    require(output.is_file() == (status == 0), f"{directory.name}/{name}: exit {status} contradicts its output")
    diagnostics = sorted({" ".join(line.split()) for line in log.splitlines()
                          if UNDEFINED_MESSAGE in line or "ERROR" in line or "WARNING" in line})
    return {"exit_status": status, "outcome": "STORED" if status == 0 else "STOP",
            "undefined_messages": log.count(UNDEFINED_MESSAGE), "diagnostics": diagnostics,
            "text": output.read_text(encoding="utf-8") if status == 0 else None}


def control_values() -> dict:
    """The declared SD/TCC control values, read from the producer source.

    Importing that module needs numpy, which the offline check must not require.
    """
    source = (ROOT / "scripts/precipitation/grib2_matrix_files.py").read_text(encoding="utf-8")
    table = next(node.value for node in ast.parse(source).body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == "CONTROL_VALUES" for target in node.targets))
    params = {"SD_PARAM": AUDITED["SD"], "TCC_PARAM": AUDITED["TCC"]}
    return {ast.literal_eval(file): {params[param.id]: ast.literal_eval(values)
                                     for param, values in zip(fields.keys, fields.values)}
            for file, fields in zip(table.keys, table.values)}


def declared_values(name: str, input_set: str) -> dict:
    """Prepared physical values per node: #211 rates and the declared SD/TCC values."""
    rows = load(ROOT / PREDECESSOR_EVIDENCE)["conversions"]["GRIB2"]
    declared = {field: {row["node"]: row["declared_mm_per_h"] for row in rows["rows"]
                        if rows["cases"][row["case"]]["file"] == name and row["field"] == field.lower()}
                for field in ("LSP", "CP")}
    for field in ("SD", "TCC"):
        if input_set == "sd-tcc-control":
            values = control_values()[name][AUDITED[field]]
        else:
            values = [{"SD": 0.0, "TCC": 0.5}[field]] * len(NODES)
        declared[field] = {f"{i},{j}": value for (i, j), value in zip(NODES, values)}
    require(all(len(values) == len(NODES) for values in declared.values()), f"{name}: incomplete prepared values")
    return declared


# --------------------------------------------------------------------------
# Evidence.
# --------------------------------------------------------------------------

def producer_evidence(root: Path) -> dict:
    """Identities and bytes of every conversion, from the same pre-conversion files."""
    records: dict = {}
    for label in (*VARIANTS, *CONTROLS):
        for name in SETS:
            directory = root / "shared/producer" / label
            status = int((directory / f"{name}-exit.txt").read_text().strip())
            record = {"exit_status": status}
            if status == 0:
                record.update(load(directory / f"{name}.json"))
            else:
                require(label in CONTROLS, f"{label}/{name}: process_output failed")
                record["log_tail"] = (directory / f"{name}.log").read_text(encoding="utf-8").splitlines()[-3:]
            records.setdefault(label, {})[name] = record
    for name in SETS:
        before = {json.dumps(records[label][name]["pre_conversion_sha256"], sort_keys=True)
                  for label in records if records[label][name]["exit_status"] == 0}
        require(len(before) == 1, f"{name}: the producers did not start from the same pre-conversion bytes")
    for label in VARIANTS:
        for name in SETS:
            require(records[label][name]["tools"]["eccodes"] == PRODUCER_ECCODES[label],
                    f"{label}/{name}: converted by another ecCodes release")
            for file in FILES:
                require(probe.sha256(root / f"shared/prepared/{name}/{label}/{file}.grib")
                        == records[label][name]["prepared_sha256"][file],
                        f"{label}/{name}/{file}: prepared file is not the output of its producer")
    for label, folder in (("grib1", "prepared-grib1"), ("grib2-eccodes-2.24.2", "prepared-grib2")):
        for file in FILES:
            require(records[label]["issue-211"]["prepared_sha256"][file]
                    == probe.sha256(ROOT / PREDECESSOR_PREPARED / folder / f"{file}.grib"),
                    f"{label}/{file}: differs from the frozen #211/#334 input")
    return records


def message_metadata(decoded: dict, name: str, variant: str, file: str, field: str) -> dict:
    """The GRIB identity of one audited field, found by the producer's message order."""
    control = decoded["files"][f"{name}/grib1/{file}"]["messages"]
    position = [n for n, message in enumerate(control) if message["indicatorOfParameter"] == AUDITED[field]]
    require(len(position) == 1, f"{name}/{file}: {field} must occur exactly once")
    messages = decoded["files"][f"{name}/{variant}/{file}"]["messages"]
    require(len(messages) == len(control), f"{name}/{variant}/{file}: message count differs from GRIB1")
    return messages[position[0]]


def field_evidence(field: str, declared: dict, message: dict, stored: dict | None) -> dict:
    """Compare prepared, decoded and stored values of one field in one file."""
    rows = []
    for node, expected in sorted(declared.items()):
        decoded = message.get("constant_value", message.get("values_by_node", {}).get(node))
        row = {"node": node, "prepared": expected, "decoded": decoded}
        if stored is not None:
            value = float(stored[f"1,{node}"])
            row.update({"stored": value, "matches": within_policy(value, expected)})
            if expected >= RATIO_MIN_MM_PER_HOUR and value > 0.0:
                row["power_of_1000"] = power_of_1000(value / expected)
        rows.append(row)
    keys = [key for key in ("editionNumber", "paramId", "shortName", "units", "discipline", "parameterCategory",
                            "parameterNumber", "typeOfFirstFixedSurface", "indicatorOfParameter", "stepRange",
                            "productDefinitionTemplateNumber", "typeOfStatisticalProcessing", "packingType",
                            "bitsPerValue", "binaryScaleFactor", "decimalScaleFactor", "referenceValue")
            if key in message]
    return {"grib": {key: message[key] for key in keys}, "rows": rows}


def cell_evidence(root: Path, reader: str, variant: str, decoded: dict) -> dict:
    """One producer/reader combination over both input sets and both files."""
    runs = root / "readers" / reader / "runs"
    files = {}
    for name in SETS:
        for file in FILES:
            directory = runs / name / variant
            field_run, cp_run = read_run(directory, f"{file}-field"), read_run(directory, f"{file}-cp")
            require(field_run["outcome"] == cp_run["outcome"], f"{reader}/{variant}/{file}: harness outcomes differ")
            fields = parse_fields(field_run["text"]) if field_run["text"] else None
            # Only the reader's own stop is a compatibility outcome; a crash is not evidence.
            require(field_run["outcome"] == "STORED" or all(
                PRECIPITATION_STOP in run["diagnostics"] for run in (field_run, cp_run)),
                f"{reader}/{variant}/{file}: the reader failed without its precipitation stop")
            record = {key: field_run[key] for key in ("exit_status", "outcome", "undefined_messages", "diagnostics")}
            if fields:
                control = parse_fields(read_run(runs / name / "grib1", f"{file}-field")["text"] or "")
                for node, pair in parse_cp_output(cp_run["text"]).items():
                    for field in ("LSP", "CP"):
                        require(float(fields[field][f"1,{node}"]) == pair[field.lower()],
                                f"{reader}/{variant}/{file}: the two harnesses disagree on {field}")
                record["other_fields_differing_from_grib1"] = sorted(
                    field for field in control if field not in AUDITED and fields.get(field) != control[field])
                record["not_stored_fields"] = sorted(
                    field for field, values in fields.items() if any(float(v) == NOT_STORED for v in values.values()))
                record["not_stored_in_grib1"] = sorted(
                    field for field, values in control.items() if any(float(v) == NOT_STORED for v in values.values()))
            declared = declared_values(file, name)
            record["fields"] = {field: field_evidence(
                field, declared[field], message_metadata(decoded, name, variant, file, field),
                fields[field] if fields else None) for field in AUDITED}
            files[f"{name}/{file}"] = record
    outcomes = {record["outcome"] for record in files.values()}
    require(len(outcomes) == 1, f"{reader}/{variant}: mixed reader outcomes")
    cell = {"producer_class": VARIANTS[variant], "variant": variant, "reader": reader,
            "producer_eccodes": PRODUCER_ECCODES[variant], "reader_eccodes": READER_ECCODES[reader],
            "reader_outcome": outcomes.pop(), "files": files}
    cell["summary"] = summarize(files)
    cell["verdict"] = verdict(cell)
    return cell


def summarize(files: dict) -> dict:
    summary = {}
    for field in AUDITED:
        rows = [row for record in files.values() for row in record["fields"][field]["rows"]]
        summary[field] = {"unit": UNITS[field], "rows": len(rows),
                          "nonzero_rows": sum(row["prepared"] != 0.0 for row in rows),
                          "distinct_prepared_values": len({row["prepared"] for row in rows})}
        if "stored" in rows[0]:
            summary[field].update({
                "matching_rows": sum(row["matches"] for row in rows),
                "powers_of_1000": sorted({row["power_of_1000"] for row in rows if "power_of_1000" in row}),
                "max_abs_difference": max(abs(row["stored"] - row["prepared"]) for row in rows)})
    return summary


def verdict(cell: dict) -> str:
    if cell["reader_outcome"] == "STOP":
        return "UNRESOLVED"
    values = all(entry["matching_rows"] == entry["rows"] for entry in cell["summary"].values())
    complete = all(not record["undefined_messages"] and not record["other_fields_differing_from_grib1"]
                   and record["not_stored_fields"] == record["not_stored_in_grib1"]
                   for record in cell["files"].values())
    return "CORRECT_AS_PREPARED" if values and complete else "INCORRECT_AS_PREPARED"


def outcome_identity(root: Path, reader: str, name: str, variant: str, file: str) -> str:
    """The stored fields of a run as text, or STOP."""
    run = read_run(root / "readers" / reader / "runs" / name / variant, f"{file}-field")
    return run["text"] or "STOP"


def control_conversion(root: Path, producers: dict, label: str) -> dict:
    """What a control conversion wrote for the audited fields, or its failure."""
    record: dict = {"exit_status": {name: producers[label][name]["exit_status"] for name in SETS}}
    if any(record["exit_status"].values()):
        return record
    decoded, grib1 = load(root / "shared/decoded-controls.json"), load(root / f"shared/decoded-{MODERN}.json")
    combined = {"files": {**grib1["files"], **decoded["files"]}}
    fields: dict = {field: {"grib2_identity": set(), "powers_of_1000": set()} for field in AUDITED}
    for name in SETS:
        for file in FILES:
            path = f"{name}/{label}/{file}"
            require(decoded["files"][path]["sha256"] == producers[label][name]["prepared_sha256"][file],
                    f"{path}: decoded another control file")
            for field, values in declared_values(file, name).items():
                evidence = field_evidence(field, values, message_metadata(combined, name, label, file, field), None)
                grib = evidence["grib"]
                fields[field]["grib2_identity"].add(
                    "/".join(str(grib[key]) for key in ("discipline", "parameterCategory", "parameterNumber")))
                fields[field]["powers_of_1000"] |= {power_of_1000(row["decoded"] / row["prepared"])
                                                    for row in evidence["rows"]
                                                    if row["prepared"] >= RATIO_MIN_MM_PER_HOUR}
    record["fields"] = {field: {key: sorted(value) for key, value in entry.items()}
                        for field, entry in fields.items()}
    return record


def swapped_reader(root: Path, reader: str) -> dict:
    """The ecCodes 2.34.1 files read with only the paramId.def of the other release."""
    outcomes, matches = set(), []
    for name in SETS:
        for file in FILES:
            run = read_run(root / "readers" / reader / "definition-swap" / name / "grib2-eccodes-2.34.1",
                           f"{file}-field")
            outcomes.add(run["outcome"])
            if run["text"]:
                fields = parse_fields(run["text"])
                matches += [within_policy(float(fields[field][f"1,{node}"]), value)
                            for field, values in declared_values(file, name).items() for node, value in values.items()]
    require(len(outcomes) == 1, f"{reader}: mixed outcomes with the swapped paramId.def")
    return {"outcome": outcomes.pop(), "audited_rows": len(matches), "audited_rows_matching": sum(matches)}


def attribution(root: Path, producers: dict, decoded: dict) -> dict:
    """Separate ecCodes effects from compiler and toolchain effects by executed controls."""
    def same_bytes(left: str, right: str) -> bool | None:
        records = [(producers[left][name], producers[right][name]) for name in SETS]
        if any(record["exit_status"] for pair in records for record in pair):
            return None
        return all(a["prepared_sha256"] == b["prepared_sha256"] for a, b in records)

    cases = [(name, variant, file) for name in SETS for variant in VARIANTS for file in FILES]
    native = {reader: {case: outcome_identity(root, reader, *case) for case in cases} for reader in READERS}
    both = [case for case in cases if "STOP" not in (native[JAMMY][case], native[MODERN][case])]
    dispatch = {reader: (root / "readers" / reader / "dispatch-output.txt").read_text() for reader in READERS}
    values = {reader: {path: [message.get("values_by_node", message.get("constant_value"))
                              for message in record["messages"]]
                       for path, record in decoded[reader]["files"].items()} for reader in READERS}
    return {
        "producer": {
            "independent_2.34.1_build_writes_identical_files":
                same_bytes("grib2-eccodes-2.34.1", "control-independent-build-2.34.1"),
            "eccodes_2.34.1_with_2.24.2_paramid_def":
                control_conversion(root, producers, "control-eccodes-2.34.1-paramid-2.24.2"),
            "eccodes_2.24.2_with_2.34.1_paramid_def":
                control_conversion(root, producers, "control-eccodes-2.24.2-paramid-2.34.1")},
        "reader": {
            "decoded_values_identical_in_both_eccodes": values[JAMMY] == values[MODERN],
            "dispatch_identical_for_identical_keys": dispatch[JAMMY] == dispatch[MODERN],
            "dispatch_tuples": int(dispatch[JAMMY].splitlines()[1]),
            "files_stored_by_both_readers": len(both),
            "stored_fields_bit_identical_in_both_toolchains":
                all(native[JAMMY][case] == native[MODERN][case] for case in both),
            "2.34.1_files_with_paramid_def_of_other_release":
                {reader: swapped_reader(root, reader) for reader in READERS}},
    }


def regression_evidence(root: Path) -> dict:
    """The official upstream test as executed; not a flex_extract class and not a #53 run."""
    records = {}
    for directory in sorted((root / "shared/upstream-regression").iterdir()):
        toolchain = {name: (directory / f"{name}.txt").read_text().strip() for name in ("compiler-version", "image")}
        toolchain["executable_sha256"] = (directory / "executable.sha256").read_text().split()[0]
        for run in sorted(path for path in directory.iterdir() if path.is_dir()):
            status = int((run / "exit.txt").read_text().strip())
            log = (run / "test.log").read_text(encoding="utf-8")
            failed = [line.split("]", 1)[1].split("[")[0].strip() for line in log.splitlines()
                      if line.rstrip().endswith("FAILED]")]
            require((status == 0) == (not failed and "Tests failed: 0" in log),
                    f"{run.name}: upstream exit status contradicts its report")
            tools = (run / "tools.txt").read_text().split()
            messages = run / "messages.txt"
            records[run.name] = {
                "toolchain": directory.name, **toolchain, "reencoder": tools[0],
                "reencoder_eccodes": tools[tools.index("Version") + 1], "exit_status": status,
                "result": "PASS" if status == 0 else "FAIL", "failed_checks": failed,
                "filter_exit": dict(line.split() for line in (run / "filter-exit.txt").read_text().splitlines()),
                "messages": messages.read_text().splitlines() if messages.is_file() else []}
    require(bool(records), "no upstream regression run was recorded")
    return records


def derive(root: Path) -> dict:
    """Decode the complete evidence document from the raw files below ``root``."""
    producers = producer_evidence(root)
    decoded = {}
    for reader, version in READER_ECCODES.items():
        document = load(root / f"shared/decoded-{reader}.json")
        require(document["tools"]["eccodes"] == version, f"{reader}: decoded with another ecCodes release")
        for path, record in document["files"].items():
            require(probe.sha256(root / "shared/prepared" / f"{path}.grib") == record["sha256"],
                    f"{reader}: decoded another file than {path}")
        require(len(document["files"]) == len(SETS) * len(VARIANTS) * len(FILES), f"{reader}: decoded file set")
        decoded[reader] = document
    return {
        "schema": "flexpart-gpu/grib2-compatibility-evidence/v1", "issue": 357,
        "tolerance_policy": {"absolute": ABSOLUTE_TOLERANCE, "relative": RELATIVE_TOLERANCE,
                             "ratio_minimum": RATIO_MIN_MM_PER_HOUR, "source": "#71, unchanged from #211/#334"},
        "run": load(root / "shared/run.json"),
        "producers": producers,
        "reader_tools": {reader: {
            **decoded[reader]["tools"],
            "compiler": (root / "readers" / reader / "compiler-version.txt").read_text().strip()}
            for reader in READERS},
        "cells": [cell_evidence(root, reader, variant, decoded[reader]) for variant in VARIANTS for reader in READERS],
        "attribution": attribution(root, producers, decoded),
        "upstream_regression": regression_evidence(root),
    }


# --------------------------------------------------------------------------
# Decision.
# --------------------------------------------------------------------------

REJECTIONS = {"INCORRECT_AS_PREPARED": "grib2_cp_class_rejected_for_flexpart_11_2",
              "UNRESOLVED": "grib2_precipitation_not_identified_by_reader_eccodes"}
# Cited lines of the pinned release; ``freeze`` compares them with the source.
SOURCE_ANCHORS = {
    "snow_depth_store": ("windfields_mod.f90", 2104, "case(141)"),
    "total_cloud_cover_store": ("windfields_mod.f90", 2118, "case(164)"),
}
UNDECIDED = {
    "fe712-grib2-eccodes-2.50.0-reader-eccodes-2.24.2": "Executed in #334: the reader stops. Not repeated here.",
    "fe712-grib2-eccodes-ge-2.31-reader-eccodes-ge-2.31":
        "Only the exact pair 2.34.1/2.34.1 of this decision is executed. Every other release stays unexecuted.",
    "fe712-grib2-eccodes-2.25-to-2.30": "Not executed.",
    "non-flex-extract-grib2": "No original producer. The upstream regression re-encodes with grib_filter.",
    "fe712-grib2-rrint1-numpf3": "#212 (numpf=3).",
}


def combination(cell: dict) -> dict:
    """The admission of one executed producer/reader identity."""
    accepted = cell["verdict"] == "CORRECT_AS_PREPARED"
    record = {key: cell[key] for key in ("producer_class", "producer_eccodes", "reader", "reader_eccodes",
                                         "reader_outcome", "verdict")}
    record["admission_11_2"] = "ACCEPT" if accepted else "REJECT"
    if not accepted:
        record["rejection"] = REJECTIONS[cell["verdict"]]
    if cell["reader_outcome"] == "STORED":
        record["stored_over_prepared_powers_of_1000"] = {
            field: entry["powers_of_1000"] for field, entry in cell["summary"].items()}
    return record


def residual_toolchain_effect(result: dict) -> bool:
    """True if a control shows a difference that the ecCodes release does not explain."""
    return not (result["producer"]["independent_2.34.1_build_writes_identical_files"]
                and result["reader"]["decoded_values_identical_in_both_eccodes"]
                and result["reader"]["dispatch_identical_for_identical_keys"]
                and result["reader"]["stored_fields_bit_identical_in_both_toolchains"])


def decide(evidence: dict, evidence_sha256: str) -> dict:
    """Derive the complete decision document; no verdict is an input."""
    residual = residual_toolchain_effect(evidence["attribution"])
    admission = load(ROOT / ADMISSION_346)
    reference = load(ROOT / "reference/flexpart-11.2.json")
    return {
        "schema": "flexpart-gpu/grib2-compatibility-matrix/v1", "version": 1, "issue": 357,
        "epic_issue": 316, "related_issues": [32, 211, 326, 334, 346, 355, 356, 358, 359],
        "research_note": NOTE,
        "evidence": {"path": EVIDENCE, "sha256": evidence_sha256},
        "run_manifests": {reader: f"{FAMILY}/readers/{reader}/run_manifest.json" for reader in READERS},
        "preserved_decisions": {path: probe.sha256(ROOT / path) for path in (PREDECESSOR, ADMISSION_346)},
        "normative_reference": {"manifest": "reference/flexpart-11.2.json",
                                "pinned_commit": reference["pinned_commit"]},
        "source_anchors_11_2": {**admission["source_anchors_11_2"],
                                **{name: f"{path}:{line}" for name, (path, line, _) in SOURCE_ANCHORS.items()}},
        "tolerance_policy": evidence["tolerance_policy"],
        "audited_fields": {field: UNITS[field] for field in AUDITED},
        "combinations": [combination(cell) for cell in evidence["cells"]],
        "admission_rule": "ACCEPT holds only for the exact producer and reader identity listed. A missing, unknown "
                          "or mixed identity is rejected. No conversion makes a rejected combination admissible.",
        "permitted_conversions": [],
        "classes_not_decided_here": {name: {"verdict": "UNRESOLVED", "admission_11_2": "REJECT", "reason": reason}
                                     for name, reason in UNDECIDED.items()},
        "attribution": {
            "results": evidence["attribution"],
            "residual_compiler_or_toolchain_effect": residual,
            "needs_356": residual,
        },
        "upstream_regression": {
            "runs": {name: {key: run[key] for key in ("toolchain", "reencoder_eccodes", "exit_status", "result",
                                                      "failed_checks")}
                     for name, run in evidence["upstream_regression"].items()},
            "scope": "grib_filter re-encoding of SD, LSP and CP with FLEXPART_ETA (eta=yes). It does not execute "
                     "flex_extract and is not a #53 run of the qualified eta=no profile. It admits no class."},
        "handoff": {
            "32": "Accept GRIB2 only with a recorded flex_extract 7.1.2 producer under ecCodes 2.34.1 and a "
                  "resolute-eccodes-2.34.1 reference. Values are mm/h (CP, LSP), m water equivalent (SD) and a "
                  "fraction (TCC), stored unscaled. #346 stays in force for the Jammy reference.",
            "326": "The closed #326 campaign compared no GRIB2 class. EXCLUDE stays the routing until a later "
                   "comparison issue adopts this decision by exact producer and reader identity.",
            "359": "process_output is executed here in both environments. calc_etadot and deacc_fluxes under the "
                   "modern toolchain stay with #359."},
        "not_claimed": [
            "GPU execution, production-path behaviour or FLEXPART 11.2 parity",
            "correctness of any ecCodes release other than the executed 2.24.2 and 2.34.1",
            "deacc_fluxes or calc_etadot under the modern toolchain",
            "physical correctness of the synthetic support fields",
            "RRINT=1/numpf=3, ensemble or nested-domain input",
            "an upstream defect report or correction"],
    }


# --------------------------------------------------------------------------
# Freezing and checking.
# --------------------------------------------------------------------------

def check_source_anchors(view: Path) -> None:
    for name, (path, line, text) in SOURCE_ANCHORS.items():
        lines = (view / "flexpart/src" / path).read_text(encoding="utf-8", errors="replace").splitlines()
        require(text.replace(" ", "") in lines[line - 1].replace(" ", ""), f"source anchor {name} is wrong")


def stage(run: Path, regressions: list[Path], root: Path) -> None:
    """Lay out the raw files of the runs as they are committed."""
    work, shared = run / "work", root / "shared"
    shared.mkdir(parents=True)
    shutil.copyfile(run / "run.json", shared / "run.json")
    shutil.copyfile(work / "decoded-controls.json", shared / "decoded-controls.json")
    for name in SETS:
        for variant in VARIANTS:
            for file in FILES:
                target = shared / f"prepared/{name}/{variant}/{file}.grib"
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(work / "prepared" / name / variant / file, target)
        for label in (*VARIANTS, *CONTROLS):
            target = shared / "producer" / label
            target.mkdir(parents=True, exist_ok=True)
            failed = (work / f"producer/{label}/{name}-exit.txt").read_text().strip() != "0"
            for suffix in ("-exit.txt", ".log" if failed else ".json"):
                shutil.copyfile(work / f"producer/{label}/{name}{suffix}", target / f"{name}{suffix}")
    for reader in READERS:
        shutil.copyfile(work / f"decoded-{reader}.json", shared / f"decoded-{reader}.json")
        source, target = run / "reader" / reader, root / "readers" / reader
        for path in sorted(source.rglob("*")):
            relative = path.relative_to(source)
            if path.is_file() and path.suffix in (".txt", ".log", ".sha256"):
                (target / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target / relative)
    for directory in regressions:
        target = shared / "upstream-regression" / directory.name.removeprefix("regression-")
        shutil.copytree(directory, target)
        for log in target.rglob("run-*.log"):
            log.unlink()  # 9 kB of model progress output; test.log holds the verdicts.


def freeze(run: Path, regressions: list[Path]) -> None:
    for path in (FAMILY, EVIDENCE, DECISION):
        require(not (ROOT / path).exists(), f"refusing to overwrite {path}")
    for reader, environment in READERS.items():
        probe.load_view(run / "view" / reader, environment)
        check_source_anchors(run / "view" / reader)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary) / "family"
        stage(run, regressions, root)
        evidence = derive(root)
        probe.write_json(ROOT / EVIDENCE, evidence)
        shutil.copytree(root / "shared", ROOT / FAMILY / "shared")
        common = [path for path in sorted((ROOT / FAMILY / "shared").rglob("*"))
                  if path.is_file() and "upstream-regression" not in path.parts] + [ROOT / EVIDENCE]
        for reader, environment in READERS.items():
            source = root / "readers" / reader
            names = [path.relative_to(source).as_posix() for path in sorted(source.rglob("*")) if path.is_file()]
            probe.freeze_family(run / "view" / reader, source, ROOT / FAMILY / "readers" / reader, {
                "probe_id": f"MET-GRIB2-357-{reader}", "family": f"MET-GRIB2-357-{reader}",
                "producer": SOURCES[0], "evidence_level": "original-reader execution",
                "invocation": "grib2-cp-reader-oracle and grib2-field-reader-oracle <prepared-dir/> <EN file> "
                              "<output> per prepared file",
                "routines": ["windfields_mod::gridcheck_ecmwf", "windfields_mod::readwind_ecmwf",
                             "windfields_mod::grib2_to_grib1_param"],
                "sources": SOURCES, "inputs": ["reference/flex-extract.json"],
                "inputs_origin": f"{FAMILY}/shared/prepared, written by the unmodified flex_extract 7.1.2 "
                                 "process_output as recorded in shared/producer; stored with a .grib suffix",
                "executables_sha256": {line.split()[1].lstrip("*"): line.split()[0] for line in
                                       (source / "build/executables.sha256").read_text().splitlines()},
                "not_claimed": ["GPU execution or candidate parity",
                                "FLEXPART model-executable behaviour beyond the linked routines"],
            }, {name: name for name in names},
                str((run / "reader" / reader / "build/grib2-field-reader-oracle").resolve()), common, environment)
    probe.write_json(ROOT / DECISION, decide(evidence, probe.sha256(ROOT / EVIDENCE)))


def check_documents(root: Path, evidence_path: Path, decision_path: Path) -> None:
    """The committed documents are exactly what the raw files imply."""
    require(derive(root) == load(evidence_path), "evidence differs from the raw reader and producer files")
    expected = decide(load(evidence_path), probe.sha256(evidence_path))
    require(load(decision_path) == expected, "decision differs from the executed evidence")


def check() -> None:
    for reader, environment in READERS.items():
        directory = ROOT / FAMILY / "readers" / reader
        recipe = probe.verify_family(directory, environment=environment)
        check_bound_sources(recipe)
        field_driver = recipe["executables_sha256"]["grib2-field-reader-oracle"]
        require(load(directory / "run_manifest.json")["oracle"]["executable_sha256"] == field_driver,
                f"{reader}: manifest names another executable")
    check_documents(ROOT / FAMILY, ROOT / EVIDENCE, ROOT / DECISION)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    actions = parser.add_subparsers(dest="action", required=True)
    freezing = actions.add_parser("freeze")
    freezing.add_argument("run", type=Path, help="run directory of run_grib2_matrix_357.py")
    freezing.add_argument("--regression", type=Path, action="append", required=True,
                          help="output directory of run_grib2_regression_357.sh")
    actions.add_parser("check")
    arguments = parser.parse_args()
    try:
        if arguments.action == "freeze":
            freeze(arguments.run, arguments.regression)
        check()
    except (probe.ProbeError, ValueError, KeyError, IndexError, OSError, subprocess.CalledProcessError) as exc:
        print(f"GRIB2 compatibility matrix check failed: {exc}", file=sys.stderr)
        return 1
    print("GRIB2 compatibility matrix: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
