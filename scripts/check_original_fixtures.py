#!/usr/bin/env python3
"""Offline integrity check of the committed original-routine fixtures.

The fixtures are outputs of unmodified FLEXPART routines linked from the
qualified build. The technical gate executes the originals again and compares
bytes (``gate_oracle.py originals``). This check needs neither Docker nor a
FLEXPART checkout and fails unless:

- every probe directory is complete, bound to the reference pin and the
  qualified objects, unchanged since its run manifest, and its Fortran driver
  equals the committed driver;
- every decoded report or contract equals a fresh decode of its raw files;
- the derived temporal and accumulation fixtures carry the values of the
  decoded contract;
- the interior-W receipt is backed by two independent builds.

Original-routine evidence only: no GPU execution and no parity claim.
"""

import functools
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/interpolation"), str(ROOT / "scripts/precipitation")]

import oracle_routine_probe as probe  # noqa: E402
import prepare_interior_w_oracle as interior  # noqa: E402
import prepare_shared_height_oracle as shared  # noqa: E402
import prepare_surface_flux_temporal_oracle as flux  # noqa: E402
from prepare_interpolation_fixtures import parse_output  # noqa: E402
from prepare_w_production_oracle import (  # noqa: E402
    ABSOLUTE_TOLERANCE_M_S, RELATIVE_TOLERANCE, parse_oracle_output)
import temporal_oracle  # noqa: E402

FIXTURES = ROOT / "fixtures"
INTERPOLATION = FIXTURES / "interpolation"
ACCUMULATION = FIXTURES / "accumulation"
CONTRACT = INTERPOLATION / "contract-v2.json"
SCENARIO = FIXTURES / "temporal/oracle-temporal-bilinear-v2-scenario.json"
RATES = ACCUMULATION / "contract-v2.json"
OMEGA = FIXTURES / "meteorology/era5-etex-native-omega-v2"
REPORT_FAMILIES = {"shared-height": "MET-SHH-118-V2", "interior-w": "MET-INTW-186-V2",
                   "surface-flux-temporal": "MET-SFLUX-120-V2"}
FRESH_BUILDS = ("fresh-build-1", "fresh-build-2")
FRESH_ORIGIN = re.compile(r"/tmp/flexpart-height-research\.[^/\s]+/build/upstream")
HEIGHT_CALL_EDGES = [
    ("MAIN__", "__verttransform_mod_MOD_verttransform_ecmwf_heights"),
    ("MAIN__", "__verttransform_mod_MOD_verttransform_ecmwf_windfields"),
    ("MAIN__", "__interpol_mod_MOD_interpol_wind"),
    ("__interpol_mod_MOD_interpol_wind", "__interpol_mod_MOD_interpol_wind_meter"),
]
# Reader driver of the retained #211 evidence. No route runs it any more; it is at Git revision 9634d1b0.
RETIRED_DRIVERS = {"scripts/precipitation/grib2_cp_reader_oracle.f90"}
require = probe.require
IMPLEMENTATION = "FLEXPART-11.2"


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def plain(value):
    """JSON-normalise a value so that tuples, ints and floats compare as stored."""
    return json.loads(json.dumps(value))


def check_probe(directory):
    """Verify one probe directory and the committed bytes of its Fortran driver."""
    recipe = probe.verify_family(directory)
    for path, blob in recipe["sources"].items():
        if path.endswith(".f90") and path not in RETIRED_DRIVERS:
            current = subprocess.run(["git", "-C", str(ROOT), "hash-object", "--", path], check=True,
                                     capture_output=True, text=True).stdout.strip()
            require(current == blob, f"stale original: {path} changed after the run in {directory}")
    return recipe


# --- decoded reports (#118, #186, #120) --------------------------------------------------------

def shared_height_science(directory):
    native, rows, queries = shared.decode(directory / "output.txt")
    inputs = shared.decode_input(directory / "input.txt")
    target = shared.audit(inputs, native, rows, queries)
    return {
        "verdict": "shared_grid_remapping_required_for_supported_route",
        "comparison_policy": {"owner": "issue #80", "absolute_m_s": ABSOLUTE_TOLERANCE_M_S,
                              "relative": RELATIVE_TOLERANCE,
                              "formula": "abs(a-b) <= absolute + relative*max(abs(a),abs(b))"},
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
    }


def interior_w_science(directory):
    inputs = interior.decode_input(directory / "input.txt")
    decoded = interior.decode(directory / "output.txt")
    return {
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
    }


def surface_flux_science(directory):
    flux.validate_declaration()
    require((directory / "input.txt").read_text(encoding="utf-8") == flux.input_text(),
            "input differs from the #120 declaration")
    return {
        "comparison_policy": {"owner": "issue #74/#89 temporal default", "absolute": flux.ABSOLUTE_TOLERANCE,
                              "relative": flux.RELATIVE_TOLERANCE,
                              "formula": "abs(a-b) <= absolute OR abs(a-b) <= relative*max(abs(a),abs(b))"},
        "grid": {"nx": flux.GRID_NX, "ny": flux.GRID_NY, "storage_order": "x_fastest"},
        "snapshot_times_s": flux.SNAPSHOT_TIMES_S,
        "fields": [{k: v for k, v in f.items() if k != "values"} | {
            "flexpart_values_per_snapshot": f["values"],
            "canonical_values_per_snapshot": [[f["flexpart_to_canonical_factor"] * v for v in s]
                                              for s in f["values"]]} for f in flux.FIELDS],
        "records": flux.audit(*flux.decode_output(directory / "output.txt")),
    }


SCIENCE = {"shared-height": shared_height_science, "interior-w": interior_w_science,
           "surface-flux-temporal": surface_flux_science}


@functools.lru_cache
def verified_report(kind, directory=None):
    """Return a #118/#186/#120 report after binding it to its raw files, objects and manifest."""
    directory = directory or INTERPOLATION / f"{kind}-v2"
    recipe = check_probe(directory)
    report, view = load(directory / "report.json"), load(directory / "view.json")
    require(recipe["family"] == report["family"] == REPORT_FAMILIES[kind], f"{kind}: wrong probe family")
    for key, value in SCIENCE[kind](directory).items():
        require(plain(report.get(key)) == plain(value), f"{kind}: report {key} differs from the raw evidence")
    provenance = report["provenance"]
    require(provenance["pinned_commit"] == recipe["reference"]["pinned_commit"]
            and provenance["checkout_clean"] is True, f"{kind}: report is not from the clean pin")
    require(provenance["build_receipt_sha256"] == recipe["build_receipt_sha256"]
            and provenance["docker_image_id"] == view["build"]["docker_image_id"],
            f"{kind}: report names another build or image")
    require(provenance["compiler"] == (directory / "build/compiler-identity.txt").read_text(encoding="utf-8").strip(),
            f"{kind}: compiler identity differs")
    linked = (directory / "build/linked-objects.txt").read_text(encoding="utf-8").splitlines()
    require(linked == sorted(set(linked)) and len(linked) > 3 and "FLEXPART.o" not in linked
            and provenance["linked_objects_sha256"] == {name: view["objects_sha256"].get(name) for name in linked},
            f"{kind}: linked objects differ from the qualified receipt")
    artifacts = ("input.txt", "output.txt", "build/linked-objects.txt", "build/compiler-identity.txt")
    require(provenance["artifacts_sha256"] == {name: sha256(directory / name) for name in artifacts},
            f"{kind}: artifact hashes differ")
    require(provenance["executable_sha256"] == load(directory / "run_manifest.json")["oracle"]["executable_sha256"],
            f"{kind}: report and manifest name different executables")
    edges = provenance["verified_call_edges"]
    require(edges and all(edge["verified_in_linked_executable"] is True for edge in edges),
            f"{kind}: missing verified call edges")
    if kind == "surface-flux-temporal":
        require([edge["callee"] for edge in edges] == flux.CALL_EDGES, f"{kind}: incomplete call edges")
    else:
        require([(edge["caller"], edge["callee"]) for edge in edges] == HEIGHT_CALL_EDGES
                and provenance["initializer_binding_verified"] is True, f"{kind}: incomplete call edges")
    return report


def require_oracle_identity(record_provenance, evidence_oracle, report, description):
    """Bind the oracle identity in a device record to one verified report."""
    provenance = report["provenance"]
    require(record_provenance == provenance, "oracle provenance mismatch")
    require(evidence_oracle == {
        "implementation_id": f"{IMPLEMENTATION} {description}",
        "revision": provenance["pinned_commit"],
        "executable_sha256": provenance["executable_sha256"],
        "output_sha256": provenance["artifacts_sha256"]["output.txt"],
    }, "oracle release identity mismatch")


def check_reproducibility(directory=INTERPOLATION / "interior-w-v2"):
    """Two independently compiled builds reproduce the interior-W run exactly."""
    receipt = load(directory / "reproducibility.json")
    require(receipt["state"] == "PASS" and receipt["exact_raw_and_decoded_reproduction"] is True,
            "missing interior-W reproducibility verdict")
    builds = receipt["builds"]
    require([build["build"] for build in builds] == ["qualified-318-cache", *FRESH_BUILDS],
            "the receipt must list the qualified build and two independent builds")
    output = sha256(directory / "output.txt")
    require(receipt["raw_output_sha256"] == output, "receipt names another raw output")
    qualified = {name: digest for name, digest in load(probe.RELEASE_RECEIPT)["artifacts_sha256"].items()
                 if name.endswith((".o", ".mod"))}
    require(len({build["object_origin"] for build in builds}) == 3, "the builds share an object origin")
    for build in builds:
        name = build["build"]
        path = directory if name not in FRESH_BUILDS else directory / name
        check_probe(path)
        require(build["executable_sha256"] == load(path / "run_manifest.json")["oracle"]["executable_sha256"],
                f"{name}: executable differs from its manifest")
        require(sha256(path / "output.txt") == build["raw_output_sha256"] == output,
                f"{name}: raw output does not reproduce")
        require(sha256(path / "input.txt") == sha256(directory / "input.txt"), f"{name}: different input")
        if name not in FRESH_BUILDS:
            continue
        require(FRESH_ORIGIN.fullmatch(build["object_origin"]), f"{name}: not an independent build")
        compiled = [line.split() for line in (path / "objects.sha256").read_text(encoding="utf-8").splitlines()]
        require({name: digest for digest, name in compiled} == qualified and len(compiled) == len(qualified),
                f"{name}: compiled objects differ from the qualified receipt")
        require(build["objects_sha256"] == sha256(path / "objects.sha256"), f"{name}: object list hash differs")
    return receipt


# --- interpolation contract and its derived fixtures (#71, #30, #80, #89, #90) ------------------

def check_contract(contract, provenance, raw):
    """Goldens and inputs are the raw outputs and inputs of each case."""
    require(provenance["pinned_commit"] == contract["pinned_flexpart"]["pinned_commit"]
            == probe.release_pin(root=ROOT).pinned_commit, "contract is not from the pin")
    require(set(provenance["cases"]) == {case["id"] for case in contract["cases"]}, "contract case set")
    for case in contract["cases"]:
        name = case["id"]
        output = raw / "oracle-output" / f"{name}.out"
        require(provenance["cases"][name] == sha256(output), f"{name}: raw output hash differs")
        require(parse_output(output.read_text(encoding="utf-8")) == case["golden"], f"{name}: golden differs")
        require((raw / f"oracle-input/{name}.txt").read_text(encoding="utf-8").splitlines() == case["input"],
                f"{name}: input differs")
    for source, name in (("interface_vertical_source", "routine-oracle-output.txt"),
                         ("real_vertical_source", "real-routine-oracle-output.txt")):
        require(provenance[source]["oracle_output_sha256"] == sha256(raw / "vertical-column" / name),
                f"{source}: another #30 routine output was used")


def check_derived(contract, scenario, rates):
    """The temporal scenario and the accumulation contract carry the contract's goldens."""
    goldens = {case["id"]: case["golden"]["queries"] for case in contract["cases"]
               if case["id"] in ("temporal-bilinear", "rain-layer-fields")}
    queries = goldens["temporal-bilinear"]
    require(len(queries) == len(scenario["queries"]), "temporal query count")
    for golden, query in zip(queries, scenario["queries"]):
        dts = query["oracle_dts"]
        require(golden["ITIME"][0] == query["requested_time_epoch_seconds"]
                and golden["VALUE"][0] == query["oracle_value"]
                and golden["DTS"] == [dts["dt1_seconds"], dts["dt2_seconds"], dts["inverse_span_per_second"]],
                "temporal scenario differs from the contract")
    [rain] = goldens["rain-layer-fields"]
    [case] = [case for case in rates["cases"] if case["id"] == "rain-layer-fields-bilinear-rates"]
    sample, golden = case["sample"], case["golden"]
    require(rates["oracle_source"]["fixture"] == CONTRACT.relative_to(ROOT).as_posix()
            and rain["XY_ITIME_KZ"][:3] == [sample["xt"], sample["yt"], sample["itime_epoch_seconds"]]
            and rain["LSP"][0] == golden["large_scale_precipitation_mm_per_hour"]
            and rain["CP"][0] == golden["convective_precipitation_mm_per_hour"],
            "accumulation contract differs from the interpolation contract")
    for path in (SCENARIO, RATES):
        sidecar = load(path.with_name(path.name.replace(".json", ".provenance.json")))
        require(sidecar["fixture_sha256"] == sha256(path)
                and sidecar["derived_from"]["fixture_sha256"] == sha256(CONTRACT), f"{path.name}: stale sidecar")


def check_w(report, raw):
    require(report["provenance"]["build"]["oracle_output_sha256"] == sha256(raw / "oracle-output.txt"),
            "W report was packed from another output")
    for key, value in parse_oracle_output(raw / "oracle-output.txt").items():
        require(report["synthetic_case"][key] == value, f"W report field {key} differs from the raw output")


def check_omega(decision, raw):
    """The omega decision equals the executed GRIB2 parameter dispatch."""
    lines = (raw / "dispatch-output.txt").read_text(encoding="utf-8").splitlines()
    require(lines[0] == "FLEXPART_GRIB2_PARAM_DISPATCH_V1", "bad dispatch output")
    executed = {}
    for line in lines[2:]:
        label, *numbers = line.split()
        executed[label] = {"keys": [int(v) for v in numbers[:5]], "is6": int(numbers[5])}
    require(decision["executed_dispatch"]["observations"] == executed, "decision differs from the dispatch")
    native, era5 = decision["native_source"], executed["era5_native_omega"]
    require(era5["keys"][:3] == native["discipline_category_number"] and era5["keys"][4] == native["param_id"]
            and era5["is6"] == -1 and decision["status"] == "REQUIRES_PREPROCESSING",
            "dispatch and decision status disagree")


# --- precipitation members, time and GRIB2 units (#202, #119, #211) -----------------------------

def check_member(confirmation, evidence, decision_path, directory, recipe):
    """The #202 decision holds for the executed member mapping."""
    require(confirmation["status"] == "CONFIRMED_UNCHANGED"
            and confirmation["decision"]["remains_in_force"] is True
            and confirmation["decision"]["sha256"] == sha256(decision_path)
            and confirmation["decision"]["verdict"] == load(decision_path)["verdict"], "#202 decision binding")
    require(confirmation["evidence"]["decoded_sha256"]
            == sha256(ACCUMULATION / "precipitation-member-mapping-evidence-v2.json"), "#202 evidence binding")
    require(evidence["rain_input_sha256"] == recipe["input_identity"]["rain_input_sha256"]
            and set(evidence["interpol_rain_cases"]) == set(confirmation["raw_output_identity"]), "#202 case set")
    for case, record in evidence["interpol_rain_cases"].items():
        raw = directory / "runs" / record["raw_output"]
        require(sha256(raw) == record["raw_output_sha256"] == confirmation["raw_output_identity"][case]["v2_sha256"],
                f"{case}: raw output differs from evidence")
        require(sha256(directory / f"rain-inputs/rain-{case}.txt") == evidence["rain_input_sha256"][case],
                f"{case}: rain input differs")
        rows = [[*row["query"], row["lsp"], row["cp"]]
                for row in temporal_oracle.parse_output(raw.read_text(encoding="utf-8"))]
        require(rows == [[r["xt"], r["yt"], r["itime"], r["lsp"], r["cp"]] for r in record["rows"]],
                f"{case}: decoded rows differ from the raw output")


def check_temporal(fixture, directory, recipe):
    """The #119 replay uses the genuine darain members and equals its raw output."""
    require(fixture["flexpart_revision"] == probe.release_pin(root=ROOT).pinned_commit
            and fixture["darain_oracle_sha256"] == sha256(temporal_oracle.ORACLE), "#119 references")
    require(fixture["executable_sha256"] == load(directory / "run_manifest.json")["oracle"]["executable_sha256"],
            "#119 replay was decoded from another executable")
    expected = list(temporal_oracle.cases())
    require(len(expected) == len(fixture["cases"]), "#119 case set")
    for case, declared in zip(fixture["cases"], expected):
        name = case["id"]
        require(all(case[key] == value for key, value in plain(declared).items()), f"#119 {name}: member identity")
        require(case["raw_input"] == temporal_oracle.driver_input(declared)
                and case["input_sha256"] == sha256(directory / f"rain-inputs/rain-{name}.txt")
                == recipe["input_identity"]["rain_input_sha256"][name], f"#119 {name}: input differs")
        raw = directory / f"runs/rain-{name}-output.txt"
        require(raw.read_text(encoding="utf-8") == case["raw_output"] and sha256(raw) == case["output_sha256"]
                and temporal_oracle.parse_output(case["raw_output"]) == case["rows"], f"#119 {name}: output differs")


def parse_cp_output(text):
    lines = text.splitlines()
    require(lines and lines[0] == "FLEXPART_GRIB2_CP_READER_ORACLE_V1", "unexpected CP reader header")
    rows = [line.split() for line in lines[1:] if line.startswith("NODE")]
    return {f"{row[2]},{row[3]}": {"lsp": float(row[4]), "cp": float(row[5])} for row in rows}


def cp_verdicts(evidence):
    """Verdicts of the executed classes: GRIB1, GRIB2 and the newer GRIB2 variant."""
    conversions = dict(evidence["conversions"])
    grib2 = conversions.pop("GRIB2")
    [variant] = conversions.values()
    cp, lsp = grib2["summary"]["cp"], grib2["summary"]["lsp"]
    require(grib2["reader_outcome"] == "STORED" and cp["grib1_reader_matches_declared"]
            and lsp["grib1_reader_matches_declared"] and lsp["grib2_reader_matches_declared"]
            and lsp["reader_grib2_powers_of_1000"] == [0], "a #211 control changed")
    verdict = {(True, 0): "CORRECT_AS_PREPARED", (False, 1): "INCORRECT_AS_PREPARED"}.get(
        (cp["grib2_reader_matches_declared"], *cp["reader_grib2_powers_of_1000"]), "UNRESOLVED")
    stopped = variant["reader_outcome"] == "STOP" and not variant["rows"]
    return ["CORRECT_AS_PREPARED", verdict, "UNRESOLVED" if stopped else "CHANGED"]


def check_cp(decision, evidence, directory):
    """No GRIB2 CP class is admitted that the executed reader stored incorrectly."""
    require(decision["evidence_sha256"] == sha256(ROOT / decision["evidence"]), "#211 evidence binding")
    require(decision["normative_references"]["flexpart"]["pinned_commit"]
            == probe.release_pin(root=ROOT).pinned_commit, "#211 reference")
    classes = decision["input_classes"]
    executed = cp_verdicts(evidence)
    require([record["verdict"] for record in classes] == executed + ["UNRESOLVED"] * (len(classes) - len(executed)),
            "#211 verdict differs from the runs")
    require([record["id"] for record in classes if record["admission_11_2"] == "ACCEPT"] == ["fe712-grib1"],
            "#211 admits a class that was not stored correctly")
    runs = directory / "runs"
    for label, conversion in evidence["conversions"].items():
        prefix = "grib2" if label == "GRIB2" else label.replace("prepared-", "", 1)
        prepared = "prepared-grib2" if label == "GRIB2" else label
        for case in conversion["cases"].values():
            name = case["file"]
            require(sha256(directory / f"prepared/prepared-grib1/{name}.grib") == case["grib1_sha256"]
                    and sha256(directory / f"prepared/{prepared}/{name}.grib") == case["grib2_sha256"],
                    f"{label} {name}: input differs")
            status = int((runs / f"{prefix}-{name}-exit.txt").read_text())
            output = runs / f"{prefix}-{name}-output.txt"
            require(status == case["reader_grib2_exit_status"]
                    and (status == 0) == (case["reader_grib2_outcome"] == "STORED") == output.exists(),
                    f"{label} {name}: outcome differs")
            require(status or sha256(output) == case["reader_grib2_output_sha256"], f"{label} {name}: output differs")
        for row in conversion["rows"]:
            name = conversion["cases"][row["case"]]["file"]
            for edition, key in (("grib1", "reader_grib1_mm_per_h"), (prefix, "reader_grib2_mm_per_h")):
                stored = parse_cp_output((runs / f"{edition}-{name}-output.txt").read_text(encoding="utf-8"))
                require(stored[row["node"]][row["field"]] == row[key], f"{label} {name}: stored value differs")


def check_all():
    raw = INTERPOLATION / "contract-v2"
    w, member = INTERPOLATION / "w-production-oracle-v2", ACCUMULATION / "precipitation-member-mapping-v2"
    temporal, cp = INTERPOLATION / "precipitation-temporal-v2", ACCUMULATION / "grib2-cp-units-v2"
    recipes = {path: check_probe(path) for path in (raw, raw / "vertical-column", w, OMEGA, member, temporal, cp)}
    contract = load(CONTRACT)
    check_contract(contract, load(INTERPOLATION / "contract-v2.provenance.json"), raw)
    check_derived(contract, load(SCENARIO), load(RATES))
    check_w(load(INTERPOLATION / "w-production-oracle-v2.json"), w)
    check_omega(load(OMEGA.with_name(OMEGA.name + ".decision.json")), OMEGA)
    for kind in REPORT_FAMILIES:
        verified_report(kind)
    check_reproducibility()
    check_member(load(ACCUMULATION / "precipitation-member-mapping-11.2-confirmation.json"),
                 load(ACCUMULATION / "precipitation-member-mapping-evidence-v2.json"),
                 ACCUMULATION / "precipitation-member-mapping-v1.json", member, recipes[member])
    check_temporal(load(INTERPOLATION / "precipitation-temporal-v2.json"), temporal, recipes[temporal])
    check_cp(load(ACCUMULATION / "grib2-cp-units-v2.json"), load(ACCUMULATION / "grib2-cp-units-evidence-v2.json"), cp)
    return len(recipes) + len(REPORT_FAMILIES) + len(FRESH_BUILDS)


def main():
    try:
        count = check_all()
    except (ValueError, KeyError, IndexError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"original fixture check failed: {error}")
    print(f"original fixtures: PASS ({count} probe directories)")


if __name__ == "__main__":
    main()
