"""Recompute the #325 M1 comparisons against the FLEXPART 11.2 originals (#320).

Every function consumes a fresh hardware harness observation and the 11.2
original bytes and applies the comparison policy that is already owned by the
surface's issue (#272, #281, #284/#286, #270, #293, #294 and the #288 mass and
boundary rules). No tolerance is introduced. Trajectory residuals stay
diagnostic: #292 owns trajectory scoring.

The #293 and #294 comparison functions are reused unchanged; only their
11.1-labelled oracle identity fields are replaced by the #320 11.2 records that
produced the compared bytes.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
from pathlib import Path
import struct
import sys
import zipfile

from rebaseline_m1_11_2 import CASE_ID, MEMBERS, PIN_11_2, REFERENCE_FIXTURE, ROOT, RUN_320, digest, load, require
import compare_m1_native_geometry as native
import compare_m1_prepared_wind as wind
import input_equivalence as audit
import m1_resolved_inputs as resolved
import replay_m1_paired_production as replay

LEVELS = 138
CASE_PATH = ROOT / "fixtures/corpus/cases" / f"{CASE_ID}.json"
SUPPORT_11_1 = ROOT / "fixtures/etex/m1-native-geometry-v1/support.json"
INITIALIZER_POLICY = {"owner": "#272", "absolute_tolerance": 0.02, "relative_tolerance": 1e-5,
                      "rule": "gpu::compare_finite_values: abs <= A or abs/max(|c|,|o|) <= R"}
WIND_POLICY = {"owner": "#270/#281", "absolute_m_s": wind.WIND_ABS, "relative": wind.WIND_REL,
               "rule": "|gpu-original| <= A + R*max(|gpu|,|original|)"}
POSITION_POLICY = {"owner": "#270", "absolute_grid_x_grid_y_m_agl": [3e-6, 3e-6, 2e-4]}
X_POLICY = {"owner": "#284/#286", "absolute_grid_intervals": 3e-6}
HISTORICAL_11_1 = {
    "trajectory_288": ROOT / "fixtures/etex/m1-paired-production-v1/comparison.json",
    "same_point_281": ROOT / "fixtures/etex/m1-frozen-wind-281-v1/hardware-report.json",
    "petterssen_x_286": ROOT / "fixtures/etex/m1-petterssen-x-v2/hardware-report.json",
    "pressure_314": ROOT / "fixtures/etex/m1-full-level-pressure-v1/handoff.json",
    "initializer_314": ROOT / "fixtures/etex/m1-full-level-pressure-v1/initializer.json",
}


def bits(value):
    return struct.unpack("<I", struct.pack("<f", value))[0]


def word_value(word):
    return struct.unpack("<f", struct.pack("<I", word))[0]


def hash_lines(path):
    return {name.removeprefix("./"): value for value, name in
            (line.split("  ", 1) for line in Path(path).read_text().splitlines())}


def canonical_digest(value):
    return replay.provenance.hash_bytes(replay.provenance.canonical_json(value))


def reference_trace():
    with (REFERENCE_FIXTURE / "trajectory/frozen-trace.txt").open(encoding="utf-8") as stream:
        return replay.index_trace(map(json.loads, stream))


def reference_native():
    particles = load(REFERENCE_FIXTURE / "trajectory/native-particles.json")
    require(set(particles) == {"lon", "lat", "z", "m001"}
            and all(len(lanes) == 16 and all(len(times) == 2 for times in lanes) for lanes in particles.values())
            and all(masses == [1, 1] for masses in particles["m001"]), "11.2 native particle export")
    return particles


def reference_record(mode):
    """The #320 execution record that produced one family of compared original bytes."""
    rows = [row for row in load(REFERENCE_FIXTURE / "run-manifest.json")["executions"]
            if row["realization"].get("mode") == mode]
    require(len(rows) == 1 and rows[0]["oracle_revision"] == PIN_11_2 and rows[0]["attribution"] == "VERIFIED",
            f"#320 execution record {mode}")
    return rows[0]


def oracle_identity(mode, implementation, outputs):
    record = reference_record(mode)
    return {"implementation_id": implementation, "reference_version": "11.2", "revision": PIN_11_2,
            "execution_id": record["execution_id"], "executable_sha256": record["oracle_executable_sha256"],
            "output_sha256": canonical_digest(outputs)}


def limit_units(rows, error, limit):
    return [abs(row[error]) / row[limit] if row[limit] else (0.0 if row[error] == 0 else float("inf"))
            for row in rows]


def gpu_evidence(surface, adapter, revision, executable, oracle, rows, error, limit):
    """GPU_CONTRACT evidence in the #281 error-in-limit-units encoding, bound to 11.2."""
    errors = limit_units(rows, error, limit)
    failure = next((index for index, value in enumerate(errors) if value > 1), None)
    compared = len(errors) if failure is None else failure + 1
    return {
        "schema": {"id": "flexpart-gpu.gpu-execution-evidence", "version": 1}, "case_id": CASE_ID,
        "candidate": {"implementation_id": f"production {surface}/error-in-limit-units", "revision": revision,
                      "executable_sha256": executable},
        "execution": {"status": "passed", "calculation_path": "wgsl_device", "adapter": adapter,
                      "failure": None, "skip_reason": None},
        "oracle": oracle,
        "comparison": {
            "verdict": "passed" if failure is None else "failed",
            "policy": {"absolute_tolerance": 1.0, "relative_tolerance": 0.0},
            "compared_value_count": compared, "oracle_value_count": len(errors),
            "candidate_value_count": len(errors), "max_absolute_error": max(errors[:compared]),
            "max_relative_error": 1.0 if any(errors[:compared]) else 0.0,
            "first_failure": None if failure is None else {
                "kind": "tolerance_exceeded", "index": failure, "oracle_value": 0.0,
                "candidate_value": errors[failure]},
        },
    }


def summary(rows, error, limit):
    worst = max(rows, key=lambda row: abs(row[error]))
    return {"count": len(rows), "outside_policy": sum(not row["within_policy"] for row in rows),
            "exact": sum(row[error] == 0 for row in rows), "max_abs_error": abs(worst[error]),
            "max_error_in_limit_units": max(limit_units(rows, error, limit)), "worst": worst,
            "first_outside_policy": next((row for row in rows if not row["within_policy"]), None)}


# ----------------------------------------------------------- lock identity


def harness_locks():
    """Prove that every compile-time harness lock equals the bytes or values of its 11.2 artifact.

    The harnesses were preregistered against the #277/#280 fixtures. Their locks
    only admit original data; each consumed byte string must equal the #320 one.
    """
    artifacts = load(REFERENCE_FIXTURE / "handoff.json")["artifacts"]
    rows = []

    def add(harness_lock, reference, role, comparison, identical):
        rows.append({"harness_lock": harness_lock, "reference_11_2": f"{REFERENCE_FIXTURE.name}/{reference}",
                     "role": role, "comparison": comparison, "identical": bool(identical)})

    for lock, reference, role in (
            ("fixtures/etex/m1-wind-decision-v1/frozen-trace.txt", "trajectory/frozen-trace.txt",
             "original stage trace (#281 queries, #288 stage positions and winds)"),
            ("fixtures/etex/m1-wind-decision-v1/native-particles.json", "trajectory/native-particles.json",
             "original native particle export (#288)"),
            ("fixtures/etex/m1-petterssen-x-v1/update-xy.txt", "petterssen-x/update-xy.txt",
             "original #284 update-xy increments (#286)"),
            ("fixtures/interpolation/shared-height-initializer-v1/oracle-output.sha256.txt",
             "initializer/oracle-output.sha256.txt", "initializer output lock (#272 default selection)")):
        add(lock, reference, role, "bytes", digest(ROOT / lock) == artifacts[reference])

    old_probe = hash_lines(ROOT / "fixtures/etex/petterssen-v1/oracle-outputs.sha256.txt")
    new_probe = hash_lines(REFERENCE_FIXTURE / "petterssen/oracle-outputs.sha256.txt")
    outputs = sorted(name for name in new_probe if name != "era5-petterssen-oracle")
    add("fixtures/etex/petterssen-v1/oracle-outputs.sha256.txt", "petterssen/oracle-outputs.sha256.txt",
        "reference heights and native U/V read by admit_sources (#281/#286/#288/#293/#294)",
        f"output hashes {outputs}; the 11.2 probe executable differs by design",
        set(old_probe) == set(new_probe) and all(old_probe[name] == new_probe[name] for name in outputs)
        and old_probe["era5-petterssen-oracle"] != new_probe["era5-petterssen-oracle"])

    old_eta = load(ROOT / "fixtures/etex/eta-w-handoff-v1/handoff-manifest.json")
    new_eta = load(REFERENCE_FIXTURE / "eta-w/handoff-manifest.json")
    add("fixtures/etex/eta-w-handoff-v1/handoff-manifest.json", "eta-w/handoff-manifest.json",
        "#264 typed snapshot/motion admission (candidate input)", "cases and pressure_representation",
        old_eta["cases"] == new_eta["cases"] and old_eta["pressure_representation"] == new_eta["pressure_representation"])

    old_reader = load(ROOT / "fixtures/etex/reader-envelope-v1/comparison.json")["cases"]
    new_reader = load(REFERENCE_FIXTURE / "reader/comparison.json")
    consumed = ("fort.15", "surface.grib", "complete.grib", "complete.float32")
    add("fixtures/etex/reader-envelope-v1/comparison.json", "reader/comparison.json",
        "#266 reader source lineage (candidate input admission)",
        f"per-member {consumed} and flux digests; 11.2 reader state PASS",
        new_reader["state"] == "PASS"
        and all(old_reader[m]["sha256"][key] == new_reader["cases"][m]["sha256"][key]
                for m in MEMBERS for key in (*consumed, f"flux{m}")))

    old_preflight = load(ROOT / "fixtures/etex/m1-oracle-preflight-v1.json")
    new_preflight = load(REFERENCE_FIXTURE / "preflight-11.2.json")
    add("fixtures/etex/m1-oracle-preflight-v1.json", "preflight-11.2.json",
        "staged physical options (SPECIES_024 consumed by #288)", "staged_options_sha256",
        old_preflight["staged_options_sha256"] == new_preflight["staged_options_sha256"])

    old_support = load(SUPPORT_11_1)
    new_support = load(REFERENCE_FIXTURE / "geometry/support.json")
    member_keys = ("bilinear_cells", "slope_neighbors_only", "initializer_columns", "geometry_cells",
                   "valid_time_epoch_seconds")
    shared_keys = ("native_centers_top_down", "native_interfaces_top_down", "shared_target_slots_bottom_up", "grid")
    add("fixtures/etex/m1-native-geometry-v1/support.json", "geometry/support.json",
        "#293/#294 observation cells read by the candidate harnesses",
        f"per-member {list(member_keys)} and {list(shared_keys)}",
        all(old_support["members"][m][k] == new_support["members"][m][k] for m in MEMBERS for k in member_keys)
        and all(old_support[k] == new_support[k] for k in shared_keys))

    def physical(case):
        return {key: value for key, value in case.items() if key not in ("case_id", "execution_profile")}
    rows.append({"harness_lock": "fixtures/corpus/cases/M1-ERA5-DET-277.json",
                 "reference_11_2": "fixtures/corpus/cases/M1-ERA5-DET-320.json",
                 "role": "physical case declaration (release, window, physics, domain)",
                 "comparison": "#324 successor rule: equal except case_id and execution_profile",
                 "identical": physical(load(ROOT / "fixtures/corpus/cases/M1-ERA5-DET-277.json"))
                 == physical(load(CASE_PATH))})
    require(all(row["identical"] for row in rows), "a harness lock differs from its 11.2 artifact: "
            + ", ".join(row["harness_lock"] for row in rows if not row["identical"]))
    return rows


# -------------------------------------------------------------- initializer


def original_attribution(path):
    """Decode the #311 original probe words from the 11.2 regeneration."""
    sys.path.insert(0, str(ROOT / "scripts/interpolation"))
    import attribute_shared_height as height
    raw = Path(path).read_bytes()
    data = struct.unpack(f"<{7 + LEVELS * len(height.ORIGINAL_COLUMNS)}I", raw)
    source = dict(zip(height.ORIGINAL_COLUMNS, zip(*[iter(data[7:])] * LEVELS)))
    require(source["target"] == source["agl"], "11.2 original target differs from native AGL")
    return data[0], source


def compare_initializer(candidate_dir, view):
    report = load(candidate_dir / "initializer-272.json")
    observation = load(candidate_dir / "initializer-272-observation.json")
    evidence = report["gpu_evidence"]
    lock = hash_lines(REFERENCE_FIXTURE / "initializer/oracle-output.sha256.txt")
    record = reference_record("probe/initializer")
    require(report["state"] == "PASS" and report["oracle_reference_version"] == "11.2"
            and evidence["oracle"]["revision"] == PIN_11_2
            and evidence["oracle"]["executable_sha256"] == record["oracle_executable_sha256"]
            and evidence["execution"]["calculation_path"] == "wgsl_device"
            and evidence["execution"]["adapter"]["adapter_class"] == "hardware_gpu",
            "#272 harness did not run on hardware against the 11.2 initializer")
    for name in ("era5", "first", "no_match", "ordering"):
        require(digest(view / f"{name}.output") == lock[f"{name}.output"]
                == record["outputs_sha256"][f"initializer/{name}.output"], f"11.2 {name}.output identity")
    heights = [float(line.split()[1]) for line in (view / "era5.output").read_text().splitlines()[1:]]
    era5 = report["cases"]["era5"]
    rows = era5["heights"]
    require(len(rows) == len(heights) == LEVELS and era5["selected_xy_zero_based"] == [44, 0]
            and era5["status"] == observation["device_status"] == [2, 44], "#272 column or level inventory")
    attribution = REFERENCE_FIXTURE / "attribution/original.f32"
    require(digest(attribution) == load(REFERENCE_FIXTURE / "handoff.json")["artifacts"]["attribution/original.f32"]
            == reference_record("probe/attribution")["outputs_sha256"]["attribution/original.f32"],
            "11.2 attribution probe bytes")
    surface, source = original_attribution(attribution)
    words = observation["rows"]
    require(len(words) == LEVELS and observation["surface_bits"][0] == surface == source["pressure"][0],
            "#311 candidate observation or 11.2 surface pressure word")
    points = []
    for slot, row in enumerate(rows):
        original, gpu = heights[slot], row["gpu_m_agl"]
        require(row["oracle_m_agl"] == original, f"slot {slot}: harness and 11.2 original heights differ")
        require(source["target"][slot] == bits(original), f"slot {slot}: 11.2 probe and output heights differ")
        device_word = words[slot]["device_height_bits"]
        require(device_word == bits(gpu) and words[slot]["slot"] == slot, f"slot {slot}: observation differs")
        pressure_word = words[slot]["level"][3] if slot else surface
        error = gpu - original
        scale = max(abs(gpu), abs(original))
        points.append({"slot": slot, "fortran_level": slot + 1, "original_m_agl": original, "gpu_m_agl": gpu,
                       "signed_error_m": error, "original_word": source["target"][slot], "device_word": device_word,
                       "full_level_pressure_word_equal": pressure_word == source["pressure"][slot],
                       "limit_m": max(INITIALIZER_POLICY["absolute_tolerance"],
                                      INITIALIZER_POLICY["relative_tolerance"] * scale),
                       "within_policy": abs(error) <= INITIALIZER_POLICY["absolute_tolerance"]
                       or (abs(error) / scale if scale else 0.0) <= INITIALIZER_POLICY["relative_tolerance"]})
    controls = {name: report["cases"][name]["state"] for name in ("first", "no_match", "ordering")}
    require(controls == {"first": "PASS", "no_match": "BLOCKED", "ordering": "PASS"}, "#272 initializer controls")
    historical = load(HISTORICAL_11_1["initializer_314"])
    result = {
        "surface": "#272 shared-height initializer (138-slot shared AGL target, column [44, 0])",
        "policy": INITIALIZER_POLICY, "surface_pressure_pa": word_value(surface),
        "differing_height_words": sum(p["original_word"] != p["device_word"] for p in points),
        "matched_full_level_pressure_words": sum(p["full_level_pressure_word_equal"] for p in points[1:]),
        "controls": controls, "harness_comparison": evidence["comparison"],
        "historical_11_1_314": {"max_abs_height_error_m": historical["max_abs_height_error_m"],
                                "differing_height_words": historical["differing_height_words"],
                                "scope": "historical #314 receipt against 11.1, context only"},
    } | summary(points, "signed_error_m", "limit_m") | {"points": points}
    oracle = oracle_identity("probe/initializer", "FLEXPART 11.2 verttransform_init", lock)
    return result, gpu_evidence("shared-height initializer", evidence["execution"]["adapter"],
                                evidence["candidate"]["revision"], None, oracle, points, "signed_error_m", "limit_m")


# ----------------------------------------------------------------- geometry


def support_with_sources():
    """The 11.2 support, carrying the 11.2 reader lineage that #293 hashes per member."""
    support = load(REFERENCE_FIXTURE / "geometry/support.json")
    reader = load(REFERENCE_FIXTURE / "reader/comparison.json")["cases"]
    for member, spec in support["members"].items():
        spec["source"] = {"sources_sha256": reader[member]["sha256"]}
    return support


def compare_geometry(paths, candidate_dir, device, output, basis):
    support = support_with_sources()
    record = reference_record("probe/geometry")
    candidate_path = candidate_dir / "geometry-293.json"
    candidate = load(candidate_path)
    native.candidate_identities(candidate, device, SUPPORT_11_1)
    for member in MEMBERS:
        require(digest(paths.oracle_dir / f"{member}.geometry.f32") == support["members"][member]["original_geometry_sha256"]
                == record["outputs_sha256"][f"geometry/{member}.geometry.f32"], f"{member}: 11.2 geometry identity")
    output.mkdir()
    args = argparse.Namespace(**(vars(paths) | {"output": output, "candidate": candidate_path}))
    report = native.compare(args, support, candidate, basis)
    report["case_id"] = CASE_ID
    report["support_sha256"] = digest(REFERENCE_FIXTURE / "geometry/support.json")
    report["support_identity"] = "#320 support v2; the harness cells equal it by lock identity"
    report["original_probe"] = {"pin": PIN_11_2, "reference_version": "11.2", "execution_id": record["execution_id"],
                                "executable_sha256": record["oracle_executable_sha256"]}
    report["candidate_probe"]["revision"] = basis["candidate_revision"]
    replay.write_json(output / "comparison.json", report)
    rows = [{"quantity": q, "outside": report["statistics"][q]["outside"], "limit": 0,
             "within_policy": report["statistics"][q]["outside"] == 0} for q in native.QUANTITIES]
    oracle = oracle_identity("probe/geometry", "FLEXPART 11.2 verttransform_ecmwf geometry probe",
                             {m: record["outputs_sha256"][f"geometry/{m}.geometry.f32"] for m in MEMBERS})
    return report, gpu_evidence("native geometry (outside-policy points per quantity)", candidate["adapter"],
                                basis["candidate_revision"], candidate["executable_sha256"], oracle, rows,
                                "outside", "limit")


# ------------------------------------------------------------- prepared wind


def compare_prepared_wind(paths, candidate_dir, device, same_point, geometry_dir, output, basis):
    support = support_with_sources()
    columns = load(REFERENCE_FIXTURE / "prepared-wind/columns.json")["columns_xy"]
    first, repeat = reference_record("probe/wind"), reference_record("probe/wind-repeat")
    for member in MEMBERS:
        name = f"{member}.original.f32"
        require(digest(paths.original / name) == digest(paths.original_repeat / name)
                == first["outputs_sha256"][f"wind/{name}"] == repeat["outputs_sha256"][f"wind-repeat/{name}"],
                f"{member}: 11.2 prepared-wind original or repeat identity")
        require(support["members"][member]["bilinear_cells"] == columns, f"{member}: 11.2 probe columns")
    gpu = load(candidate_dir / "wind-294/candidate.json")
    repeat_gpu = load(candidate_dir / "wind-294-repeat/candidate.json")
    native.candidate_identities(gpu, device, SUPPORT_11_1, "flexpart-gpu.m1-candidate-prepared-wind.v1")
    require(wind.stable_candidate(gpu) == wind.stable_candidate(repeat_gpu), "candidate prepared winds did not repeat")
    output.mkdir()
    args = argparse.Namespace(**(vars(paths) | {"output": output}))
    artifacts = {name: digest(geometry_dir / name) for name in ("comparison.json", "points.zip")}
    control = {"path": "candidate/same-point-281.json", "sha256": digest(candidate_dir / "same-point-281.json")}
    report = wind.compare(args, (support, artifacts, basis, control, gpu, device), geometry_dir,
                          basis["candidate_revision"])
    targets = {m: wind.read_stream(paths.original / f"{m}.original.f32", LEVELS * (1 + 10 * len(columns)))[:LEVELS]
               for m in MEMBERS}
    require(wind.sampled_slots(support, gpu["target"]["heights_m_agl"], targets, device, same_point)
            == report["sampled_slots_by_member"], "fresh #281 queries sample different slots")
    oracle = oracle_identity("probe/wind", "FLEXPART-11.2 verttransform_ecmwf and verttransform_ecmwf_windfields",
                             {name: sha for name, sha in report["raw_sha256"].items() if name.endswith(".original.f32")})
    report["case_id"] = CASE_ID
    report["oracle"] = oracle | {"repeat_execution_id": repeat["execution_id"]}
    report["gpu_execution_evidence"]["case_id"] = CASE_ID
    report["gpu_execution_evidence"]["oracle"] = oracle
    report["preregistration"] = "#294 preregistration b5b8d6b; the support equals it by #325 lock identity"
    report["candidate"] = {"sha256": digest(candidate_dir / "wind-294/candidate.json"),
                           "repeat_sha256": digest(candidate_dir / "wind-294-repeat/candidate.json"),
                           "executable_sha256": gpu["executable_sha256"], "adapter": gpu["adapter"],
                           "shader_sha256": gpu["shader_sha256"]}
    replay.write_json(output / "comparison.json", report)
    write_exceedances(output, gpu["target"]["heights_m_agl"])
    return report, report["gpu_execution_evidence"]


def write_exceedances(output, candidate_target):
    """Publish every #294 point outside its policy next to the full observation archive."""
    with zipfile.ZipFile(output / "observations.zip") as archive, archive.open("points.csv") as entry:
        rows = [row for row in csv.DictReader(io.TextIOWrapper(entry, encoding="utf-8", newline=""))
                if row["within_policy"] != "True"]
    with (output / "exceedances.csv").open("x", newline="", encoding="utf-8") as stream:
        fields = [*(rows[0] if rows else ["member"]), "candidate_target_m_agl"]
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        for row in rows:
            writer.writerow(row | {"candidate_target_m_agl": candidate_target[int(row["slot"])]})


# --------------------------------------------------------------- same point


def compare_same_point(candidate_dir, trace):
    report = load(candidate_dir / "same-point-281.json")
    execution = report["gpu_execution_evidence"]["execution"]
    require(execution["adapter"]["adapter_class"] == "hardware_gpu" and execution["calculation_path"] == "wgsl_device"
            and len(report["queries"]) == 8, "#281 harness did not execute all queries on hardware")
    originals = [trace[step * 900, 1, stage] for step in range(4) for stage in ("current_pbl", "endpoint")]
    rows = []
    for query, original in zip(report["queries"], originals, strict=True):
        require(query["position_grid_xy_and_m_agl"] == replay.grid_xyz(original)
                and query["original_target_bounds_m_agl"] == original["levels"],
                "#281 query is not the 11.2 trace query")
        for axis, component in enumerate(query["components"]):
            expected, gpu = original["applied_wind_m_s"][axis], component["gpu_m_s"]
            require(component["original_m_s"] == expected, "#281 original value differs from the 11.2 trace")
            limit = WIND_POLICY["absolute_m_s"] + WIND_POLICY["relative"] * max(abs(gpu), abs(expected))
            rows.append({"itime": original["itime"], "stage": original["stage"], "field": component["field"],
                         "original_m_s": expected, "gpu_m_s": gpu, "signed_error_m_s": gpu - expected,
                         "limit_m_s": limit, "within_policy": abs(gpu - expected) <= limit})
    historical = load(HISTORICAL_11_1["same_point_281"])
    result = {"surface": "#281 same-point canonical wind sampling (8 frozen queries, 24 components)",
              "policy": WIND_POLICY, "harness_state": report["state"],
              "historical_11_1": {"max_absolute_error_m_s": historical["max_absolute_error_m_s"],
                                  "scope": "pre-#314 11.1 receipt, context only"},
              } | summary(rows, "signed_error_m_s", "limit_m_s") | {"rows": rows}
    oracle = oracle_identity("trajectory/trace", "FLEXPART 11.2 frozen trace (GDB observation build)",
                             {"frozen-trace.txt": digest(REFERENCE_FIXTURE / "trajectory/frozen-trace.txt")})
    return result, report, gpu_evidence("same-point wind sampling", execution["adapter"], report["candidate_revision"],
                                        report["candidate_executable_sha256"], oracle, rows,
                                        "signed_error_m_s", "limit_m_s")


# ------------------------------------------------------------- Petterssen X


def compare_petterssen_x(candidate_dir):
    report = load(candidate_dir / "petterssen-x-286.json")
    execution = report["gpu_execution_evidence"]["execution"]
    require(execution["adapter"]["adapter_class"] == "hardware_gpu", "#286 harness did not execute on hardware")
    originals = [json.loads(line.split(" ", 1)[1]) for line in
                 (REFERENCE_FIXTURE / "petterssen-x/update-xy.txt").read_text().splitlines()]
    require(len(originals) == len(report["rows"]) == 8, "#286 increment inventory")
    rows = []
    for row, original in zip(report["rows"], originals, strict=True):
        require(row["original"] == original, "#286 increment is not the 11.2 update-xy record")
        original_dx = original["x_after"] - original["x_before"]
        error = row["gpu_dx"] - original_dx
        rows.append({"itime": original["itime"], "stage": original["stage"], "ipart": original["ipart"],
                     "original_dx": original_dx, "gpu_dx": row["gpu_dx"], "signed_error_grid_intervals": error,
                     "scale_only_signed_error": row["scale_only_signed_error"],
                     "remaining_signed_error": row["remaining_signed_error"],
                     "limit": X_POLICY["absolute_grid_intervals"],
                     "within_policy": abs(error) <= X_POLICY["absolute_grid_intervals"]})
    historical = load(HISTORICAL_11_1["petterssen_x_286"])
    result = {"surface": "#284/#286 stage-local regional X increments (8 predictor/corrector stages)",
              "policy": X_POLICY, "x_scaling": report["x_scaling"], "harness_state": report["state"],
              "historical_11_1": {"max_absolute_error_grid_intervals": historical["max_absolute_error_grid_intervals"],
                                  "scope": "pre-#314 11.1 receipt, context only"},
              } | summary(rows, "signed_error_grid_intervals", "limit") | {"rows": rows}
    oracle = oracle_identity("trajectory/update-xy", "FLEXPART 11.2 update_xy (GDB observation build)",
                             {"update-xy.txt": digest(REFERENCE_FIXTURE / "petterssen-x/update-xy.txt")})
    return result, gpu_evidence("stage-local X increment", execution["adapter"], report["candidate_revision"],
                                report["candidate_executable_sha256"], oracle, rows,
                                "signed_error_grid_intervals", "limit")


# ------------------------------------------------------------- forward 270


def compare_forward(candidate_dir, view):
    report = load(candidate_dir / "forward-270.json")
    evidence = report["evidence"]
    lock = hash_lines(REFERENCE_FIXTURE / "petterssen/oracle-outputs.sha256.txt")
    require(report["state"] == "PASS" and evidence["oracle_revision"] == PIN_11_2
            and {k.removeprefix("./"): v for k, v in evidence["oracle_hashes"].items()} == lock
            and evidence["adapter"]["adapter_class"] == "hardware_gpu" and evidence["calculation_path"] == "wgsl_device",
            "#270 harness did not admit the 11.2 probe on hardware")
    require(digest(view / "oracle.txt") == lock["oracle.txt"], "11.2 #270 probe output")
    lines = [[float(word) for word in line.split()] for line in (view / "oracle.txt").read_text().splitlines()]
    points = []
    for index, step in enumerate(evidence["steps"]):
        oracle_step, oracle_final = step["oracle_queries_and_samples"], step["oracle_final_grid_xy_agl"]
        require(oracle_step in lines and oracle_final in lines, "#270 oracle values are not the 11.2 probe output")
        # Oracle row: current x,y,z,u,v,w then predicted x,y,z,u,v,w; GPU samples: current u,v,w then predicted.
        for stage, offset, sample in (("current", 3, 0), ("predicted", 9, 3)):
            for axis, name in enumerate(("u", "v", "w")):
                expected, gpu = oracle_step[offset + axis], step["samples_u_v_w"][sample + axis]
                limit = WIND_POLICY["absolute_m_s"] + WIND_POLICY["relative"] * max(abs(gpu), abs(expected))
                points.append({"step": index + 1, "quantity": f"{stage}_{name}_m_s", "original": expected,
                               "gpu": gpu, "signed_error": gpu - expected, "limit": limit,
                               "within_policy": abs(gpu - expected) <= limit})
        for axis, name in enumerate(("grid_x", "grid_y", "z_m_agl")):
            expected, gpu = oracle_final[axis], step["final_grid_xy_agl"][axis]
            limit = POSITION_POLICY["absolute_grid_x_grid_y_m_agl"][axis]
            points.append({"step": index + 1, "quantity": f"final_{name}", "original": expected, "gpu": gpu,
                           "signed_error": gpu - expected, "limit": limit, "within_policy": abs(gpu - expected) <= limit})
    result = {"surface": "#270 ordinary forward production replay (Petterssen predictor/corrector steps)",
              "policy": {"wind": WIND_POLICY, "position": POSITION_POLICY},
              "height_comparison": evidence["height_comparison"], "ledger": evidence["ledger"],
              } | summary(points, "signed_error", "limit") | {"rows": points}
    oracle = oracle_identity("probe/petterssen", "FLEXPART 11.2 Petterssen probe", lock)
    return result, gpu_evidence("ordinary forward Petterssen replay", evidence["adapter"], report["candidate_revision"],
                                evidence["candidate_executable_sha256"], oracle, points, "signed_error", "limit")


# --------------------------------------------------------------- trajectory


def compare_trajectory(candidate_dir, trace, particles, same_point_report):
    first = load(candidate_dir / "trajectory-288.json")
    second = load(candidate_dir / "trajectory-288-repeat.json")
    steps = replay.compare(first, trace, particles)
    replay.compare(second, trace, particles)
    repeat = replay.same_device_result(first, second)
    lanes = [row for step in steps for row in step["lanes"]]
    boundary = all(row["gpu_active"] and row["gpu_stop_word"] == 0 and not row["original_nstop"]
                   and not row["observed_lower_boundary"] and not row["upper_boundary_reached_or_placement"]
                   for row in lanes)
    winds = {stage: max(abs(axis) for row in lanes for axis in row["stages"][stage]["wind_delta_m_s"])
             for stage in ("current_pbl", "endpoint")}
    native_rows = [row["native_output"] for row in lanes if "native_output" in row]
    historical = load(HISTORICAL_11_1["trajectory_288"])
    return {
        "surface": "#288 uninterrupted production Petterssen trajectory, 16 x 1 kg, 4 x 900 s",
        "trajectory_policy": first["trajectory_policy"], "scoring_owner": "#292",
        "gpu_particle_steps": len(lanes), "adapter": first["adapter"],
        "statistics_by_step": [replay.statistics(step["lanes"]) for step in steps],
        "statistics_all_particle_steps": replay.statistics(lanes),
        "max_abs_wind_delta_m_s": winds,
        "native_output": {
            "max_gpu_minus_native_horizontal_m": max(r["gpu_minus_native"]["horizontal_m"] for r in native_rows),
            "max_native_minus_original_internal_horizontal_m": max(
                r["native_minus_original_internal"]["horizontal_m"] for r in native_rows)},
        "first_observed_difference": replay.first_difference(steps, same_point_report),
        "verdicts": {"hardware_gpu_execution": "PASS", "meteorological_sampling": "PASS",
                     "mass_conservation": "PASS", "boundary_and_termination": "PASS" if boundary else "FAIL",
                     "reproducibility": "PASS" if repeat else "FAIL"},
        "terminal_ledger": first["terminal_device_ledger"],
        "historical_11_1_288": {"statistics_by_step": historical["statistics_by_step"],
                                "statistics_all_particle_steps": historical["statistics_all_particle_steps"],
                                "first_observed_difference": historical["first_observed_difference"],
                                "scope": "pre-#314 11.1 #288 receipt, context only"},
        "steps": steps,
    }, first


# ---------------------------------------------------------- input equivalence


def input_equivalence(paths, device, trace, candidate_record, results, basis):
    """Issue a #52 verdict for M1-ERA5-DET-320 from the 11.2-bound resolved evidence.

    Identity, coverage, grid, configuration and representation reuse the
    canonical #291 checks; vertical geometry and both meteorological
    transformations take the fresh 11.2 surface verdicts, as #293/#294/#314 did
    for 11.1.
    """
    report = audit.evaluate_case_file(CASE_PATH, paths.run / "inputs/trajectory/options")
    require(report["verdict"] == audit.VERDICT_NOT_DEMONSTRATED, "static #52 audit of the 11.2 staged options")
    fields = {field["field_id"]: field for field in report["fields"]}
    oracle = [row for row in load(REFERENCE_FIXTURE / "run-manifest.json")["executions"] if row["role"] == "oracle"]
    case = load(CASE_PATH)
    differences = None
    try:
        _, grids, _, _ = resolved.verified_members(paths, candidate_record, oracle, device["input"])
        coverage = resolved.coverage_evidence(device, trace, paths)
        grid = resolved.grid_evidence(case, device, grids, trace)
        resolved.configuration_evidence(case, device)
        differences = resolved.representation_evidence(device, trace)
    except resolved.InputMismatch as error:
        fields[error.field] = audit._mismatch(error.field, str(error), candidate=basis)
    else:
        members = load(REFERENCE_FIXTURE / "preflight-11.2.json")["original_reader_members"]
        fields[audit.FIELD_METEOROLOGY_IDENTITY] = audit._equivalent(
            audit.FIELD_METEOROLOGY_IDENTITY,
            "All three source members are shared with both 11.2 pristine executions; derived snapshot and reader "
            "artifacts retain their own hashes and equal the 11.2 reader lineage.",
            basis | {"members": device["input"]["staged_members"]}, {"members": members},
            "m1_era5_member_lineage:v1")
        fields[audit.FIELD_METEOROLOGY_COVERAGE] = audit._equivalent(
            audit.FIELD_METEOROLOGY_COVERAGE,
            "All four current/endpoint pairs and the terminal window are covered without extrapolation against "
            "the 11.2 AVAILABLE file and stage trace.", basis | coverage,
            {"original_available": coverage["original_available"]}, "m1_era5_analysis_brackets:v1")
        fields[audit.FIELD_DOMAIN_GRID] = audit._equivalent(
            audit.FIELD_DOMAIN_GRID, "All three source grids and the runtime grid agree; both normalize to "
            "zero-based southwest grid positions in the admitted cells.", basis | grid,
            grid["original_members"], "m1_era5_scan_to_southwest:v1")

    geometry, initializer = results["native_geometry"], results["initializer"]
    vertical_ok = geometry["state"] == "EQUIVALENT" and initializer["outside_policy"] == 0
    detail = {"native_geometry_sha256": results["artifacts"]["comparison/native-geometry/comparison.json"],
              "initializer_sha256": results["artifacts"]["comparison/initializer-325.json"]}
    fields[audit.FIELD_VERTICAL_COORDINATE] = (audit._equivalent if vertical_ok else audit._mismatch)(
        audit.FIELD_VERTICAL_COORDINATE,
        "All native geometry rows and the shared initializer target pass their existing policies against 11.2."
        if vertical_ok else "Native geometry or the shared initializer exceeds its existing policy against 11.2.",
        basis | detail, {"original_probe": geometry["original_probe"]})
    prepared = results["prepared_wind"]
    evidence = basis | {"prepared_wind_sha256": results["artifacts"]["comparison/prepared-wind/comparison.json"],
                        "first_failure": prepared["first_failure"],
                        "first_sampled_support_failure": prepared["first_sampled_support_failure"]}
    for field_id in (audit.FIELD_METEOROLOGY_CANDIDATE_TRANSFORMATION, audit.FIELD_METEOROLOGY_ORACLE_TRANSFORMATION):
        if prepared["state"] == "INPUT_MISMATCH":
            fields[field_id] = audit._mismatch(
                field_id, "The paired 11.2 original and production GPU prepared winds exceed the existing #294 "
                          "field policy.", evidence, prepared["oracle"])
        else:
            fields[field_id] = audit._equivalent(
                field_id, "Paired 11.2 original and production GPU prepared winds agree on the declared support.",
                evidence, prepared["oracle"])
    fields[audit.FIELD_REPRESENTATION_DIFFERENCES] = audit._not_demonstrated(
        audit.FIELD_REPRESENTATION_DIFFERENCES,
        "The same-point control supports the frozen PBL sampling branch. Boundary actions differ conditionally "
        "(#280), GPU binary32 split placement differs from original binary64 accumulation (#204/#289), and no "
        "preregistered trajectory tolerance exists (#292).",
        basis | {"dispositions": differences}, case["representation_differences"])
    report["fields"] = list(fields.values())
    report["conversions"] = [*report["conversions"], *resolved.CONVERSIONS]
    report["verdict"] = audit._overall_verdict(report["fields"])
    report["oracle_dir"] = f"{RUN_320}/inputs/trajectory/options"
    report["provenance_dependency"] = dict(report["provenance_dependency"])
    report["provenance_dependency"]["note"] += (
        " Evaluation basis: #325 rebaseline against FLEXPART 11.2 d511c8cf (#320). The fixture's #53 run manifest "
        "binds the candidate harness executions and the 11.2 oracle and validation executions.")
    return audit._validate_report(report, expected_case_id=CASE_ID)


def impact_of_314(results):
    """Tabulate the #314 effect: pre-/post-#314 11.1 receipts versus the post-#314 11.2 rebaseline."""
    pressure = load(HISTORICAL_11_1["pressure_314"])
    wind_rows = {}
    for quantity, stats in results["prepared_wind"]["statistics"].items():
        before = pressure["prepared_wind"][quantity]
        wind_rows[quantity] = {
            "pre_314_11_1": {"outside": before["previous"]["outside"],
                             "max_abs": before["previous"]["largest"]["absolute_error"]},
            "post_314_11_1": {"outside": before["fresh"]["outside"],
                              "max_abs": before["fresh"]["largest"]["absolute_error"]},
            "post_314_11_2": {"outside": stats["outside"], "max_abs": stats["largest"]["absolute_error"]}}
    geometry_rows = {}
    for quantity in native.QUANTITIES:
        before = pressure["native_geometry"][quantity]
        geometry_rows[quantity] = {"pre_314_11_1": {"outside": before["previous"]["outside"]},
                                   "post_314_11_1": {"outside": before["fresh"]["outside"]},
                                   "post_314_11_2": {"outside": results["native_geometry"]["statistics"][quantity]["outside"]}}
    old = load(HISTORICAL_11_1["trajectory_288"])
    new = results["trajectory"]
    return {
        "scope": "Context only. Historical 11.1 values are quoted from their committed receipts and never "
                 "re-attributed to 11.2; the 11.2 values are this rebaseline.",
        "native_geometry": geometry_rows, "prepared_wind": wind_rows,
        "initializer_272": {"post_314_11_1": results["initializer"]["historical_11_1_314"],
                            "post_314_11_2": {"max_abs_height_error_m": results["initializer"]["max_abs_error"],
                                              "differing_height_words": results["initializer"]["differing_height_words"]}},
        "same_point_281": {"pre_314_11_1_max_abs_m_s": results["same_point"]["historical_11_1"]["max_absolute_error_m_s"],
                           "post_314_11_2_max_abs_m_s": results["same_point"]["max_abs_error"]},
        "petterssen_x_286": {
            "pre_314_11_1_max_abs": results["petterssen_x"]["historical_11_1"]["max_absolute_error_grid_intervals"],
            "post_314_11_2_max_abs": results["petterssen_x"]["max_abs_error"]},
        "trajectory_288": {
            "pre_314_11_1": {"max_horizontal_m": old["statistics_all_particle_steps"]["horizontal_m"]["max"],
                             "max_vertical_m": old["statistics_all_particle_steps"]["vertical_m"]["max"],
                             "by_step_max_horizontal_m": [s["horizontal_m"]["max"] for s in old["statistics_by_step"]],
                             "first_observed_difference": old["first_observed_difference"]},
            "post_314_11_2": {"max_horizontal_m": new["statistics_all_particle_steps"]["horizontal_m"]["max"],
                              "max_vertical_m": new["statistics_all_particle_steps"]["vertical_m"]["max"],
                              "by_step_max_horizontal_m": [s["horizontal_m"]["max"] for s in new["statistics_by_step"]],
                              "first_observed_difference": new["first_observed_difference"]}},
    }
