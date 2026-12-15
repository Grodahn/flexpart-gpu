"""Extract the eight Scenario 8 rows after the #180 and #198 auditors pass."""

import argparse
import hashlib
import json
import math
import struct
from pathlib import Path

from check_transport_top import check
from compare_top_boundary_builds import compare

IDS = (8, 17, 26, 35, 44, 53, 62, 71)
CAPACITY = 131
LANES = 130
PARTICLE_BYTES = 96
Z_STEP_ROUNDING = 2**-9 + 4 * 2**-18 + 600 * 2**-26 + 2 * 2**-39


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def scalar(value, encoding="f"):
    require(math.isfinite(value), "Nonfinite position or velocity")
    raw = struct.pack(">" + encoding, value)
    return {"value": struct.unpack(">" + encoding, raw)[0], "bits": raw.hex()}


def particle(register, lane):
    x, y, z, cell_x, cell_y, flags = struct.unpack_from(
        "<fffiiI", register, lane * PARTICLE_BYTES
    )
    return {"cell": [cell_x, cell_y], "fraction": [scalar(x), scalar(y)],
            "height_m": scalar(z), "flags": flags}


def query(device, stage, lane):
    value = device["queries"][stage * CAPACITY + lane]
    return {"cell": [value["cell_x"], value["cell_y"]],
            "fraction": [scalar(value["fraction_x"]), scalar(value["fraction_y"])],
            "height_m": scalar(value["height_agl_m"]), "active": value["active"],
            "wind_m_s": [scalar(device["sampled_values"][(stage * 3 + c) * CAPACITY + lane])
                         for c in range(3)]}


def lane_observation(device, registers, lane):
    initial, corrected = (particle(register, lane) for register in registers)
    return {"initial": initial, "current": query(device, 0, lane),
            "predictor_height_m": scalar(device["predictor_heights"][lane]),
            "endpoint": query(device, 1, lane), "corrected": corrected,
            "stop_word": device["stop_words"][lane]}


def position(stage):
    return [stage["cell"][0] + stage["fraction"][0]["value"],
            stage["cell"][1] + stage["fraction"][1]["value"], stage["height_m"]["value"]]


def original_position(stage):
    return [value["value"] for value in stage["position_f64"]]


def admitted_position(coordinates):
    x, y, z = coordinates
    require(0 < x < 1 and y == 0 and 8192 <= z <= 9000, "Outside placement envelope")


def admitted_wind(wind):
    u, v, w = (component["value"] for component in wind)
    require(abs(u) <= 94 and v == 0 and abs(w) <= 0.08, "Outside wind operand envelope")


def differences(lane, stages, returned, direction):
    start = [0.25, 0, 8521.84375]
    require(position(lane["initial"]) == position(lane["current"]) ==
            original_position(stages["current"]) == start, "Different initial state")
    for gpu, ref in (("current", "current"), ("endpoint", "endpoint")):
        require(lane[gpu]["active"] == 1, "Inactive sampler query")
        admitted_wind(lane[gpu]["wind_m_s"])
        admitted_wind(stages[ref]["wind_f32"])
    for stage in lane["current"], lane["endpoint"], lane["corrected"]:
        admitted_position(position(stage))
    for stage in stages.values():
        admitted_position(original_position(stage))
    require(stages["predictor_raw"]["position_f64"] == stages["endpoint"]["position_f64"],
            "Unexpected original predictor action")
    wind_delta = [
        [a["value"] - b["value"] for a, b in zip(lane[gpu]["wind_m_s"], stages[ref]["wind_f32"])]
        for gpu, ref in (("current", "current"), ("endpoint", "endpoint"))
    ]
    got = position(lane["corrected"])
    delta = [a - b["value"] for a, b in zip(got, returned)]
    predicted = position(lane["endpoint"])
    pred_delta = [a - b["value"] for a, b in zip(predicted, stages["predictor_raw"]["position_f64"])]
    require(lane["predictor_height_m"] == lane["endpoint"]["height_m"], "Unexpected predictor action")
    require(lane["stop_word"] == 0 and lane["initial"]["flags"] == lane["corrected"]["flags"]
            and lane["corrected"]["flags"] & 1, "Unexpected particle fate")
    bounds = []
    residuals = []
    for error_vector, weights, stage_count in ((pred_delta, (1, 0), 1), (delta, (0.5, 0.5), 2)):
        vertical_rounding = 2**-10 + 2 * 2**-18 + 2**-39 if stage_count == 1 else Z_STEP_ROUNDING
        rounding = [2**-20, 0, vertical_rounding]
        scales = [scalar(1 / 111200)["value"], 0, 1]
        contribution = [
            600 * direction * scale * sum(weight * winds[axis] for weight, winds in zip(weights, wind_delta))
            for axis, scale in enumerate(scales)
        ]
        residual = [error - wind for error, wind in zip(error_vector, contribution)]
        require(all(abs(error) <= limit for error, limit in zip(residual, rounding)),
                "Scenario 8 placement residual exceeded its rounding envelope")
        residuals.append(residual)
        bounds.append([
            limit + 600 * scale * sum(weight * abs(winds[axis]) for weight, winds in zip(weights, wind_delta))
            for axis, (scale, limit) in enumerate(zip(scales, rounding))
        ])
    projected = scalar(returned[2]["value"])
    return {"signed_corrected_error_grid_grid_m": delta,
            "signed_predictor_error_grid_grid_m": pred_delta,
            "signed_corrected_height_ulp_from_projected_reference":
                int(lane["corrected"]["height_m"]["bits"], 16) - int(projected["bits"], 16),
            "signed_wind_differences_m_s": wind_delta,
            "signed_placement_residuals_predictor_then_corrector_grid_grid_m": residuals,
            "conditional_limits_predictor_then_corrector_grid_grid_m": bounds,
            "signed_step_seconds": 600 * direction}


def candidate(path, software, oracle, rows, trace):
    audit = check(path, software=software, hardware=not software, oracle_run=oracle)
    report = read(path)
    entries = {row["oracle_id"]: row for row in report["rows"] if row["oracle_id"] in IDS}
    result = []
    for row_id, source in rows.items():
        row = entries[row_id]
        device = read(path.with_name(row["device_file"]))
        registers = [bytes(device[name]) for name in ("initial_bytes", "corrected_bytes")]
        observation = lane_observation(device, registers, 0)
        require(all(lane_observation(device, registers, lane) == observation for lane in range(1, LANES)),
                f"Row {row_id} has distinct active lanes")
        result.append({"id": row_id, "input_sha256": row["input_sha256"],
                       "device_sha256": row["device_sha256"],
                       "sample_epochs_s": [device["metadata"][i]["time"]["instantaneous"]["epoch_seconds"]
                                           for i in (0, 3)],
                       "identical_active_lanes": LANES, "stages": observation,
                       "diagnostic": differences(observation, trace[str(row_id)],
                                                 source["returned_f64"], source["direction"])})
    return {"adapter": entries[IDS[0]]["adapter"], "matrix_report_sha256": sha(path),
            "candidate_revision": report["candidate_revision"],
            "candidate_executable_sha256": report["candidate_executable_sha256"],
            "source_hashes": report["source_hashes"], "shader_hashes": report["shader_hashes"],
            "boundary_scientific_verdict": audit["scientific_verdict"], "rows": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("oracle", "oracle-second", "oracle-pair", "debugger-log", "debugger-output",
                 "debugger-image", "software", "hardware", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    require(sha(args.debugger_output) == sha(args.oracle / "output.txt"),
            "The debugger replay changed raw oracle output")
    pair = read(args.oracle_pair)
    require(pair == compare(args.oracle, args.oracle_second), "Two-build oracle audit differs")
    original = read(args.oracle / "report.json")
    trace, = (json.loads(line.removeprefix("TOP_204 ")) for line in
              args.debugger_log.read_text(encoding="utf-8-sig").splitlines() if line.startswith("TOP_204 "))
    require(set(trace) == {str(row_id) for row_id in IDS}, "Incomplete original intermediate trace")
    raw_rows = {int(line.split()[1]): line for line in args.debugger_output.read_text().splitlines()
                if line.startswith("ADVANCE ")}
    rows = {}
    for row in original["science"]["rows"]["ADVANCE"]:
        row_id, geometry, direction, epoch, scenario = row[:5]
        if scenario != 8:
            continue
        stages = trace[str(row_id)]
        for stage in ("current", "endpoint"):
            stages[stage]["derived_query_projection_f32"] = [
                scalar(value["value"]) for value in stages[stage]["position_f64"]
            ]
        returned = [scalar(coordinate, "d") for coordinate in row[9:12]]
        require(stages["corrector_raw"]["position_f64"] == returned and row[-1] is False,
                f"Unexpected oracle corrector action in row {row_id}")
        rows[row_id] = {"id": row_id, "geometry": geometry, "direction": direction,
                        "signed_start_seconds": direction * epoch * 1200, "advance_raw": raw_rows[row_id],
                        "stages": stages, "returned_f64": returned,
                        "returned_projection_f32": [scalar(v["value"]) for v in returned], "nstop": row[-1]}
    require(tuple(rows) == IDS, "Missing, duplicate or reordered Scenario 8 rows")
    hardware = candidate(args.hardware, False, args.oracle, rows, trace)
    software = candidate(args.software, True, args.oracle, rows, trace)
    summary = {"schema": "flexpart-gpu.scenario-8-precision-research.v1",
               "scope": "Conditional placement arithmetic and observed device comparisons",
               "oracle": {"revision": original["provenance"]["pinned_commit"],
                          "compiler": original["provenance"]["compiler"],
                          "image": original["provenance"]["image_id"],
                          "debugger_image": args.debugger_image.read_text().strip(),
                          "debugger_log_sha256": sha(args.debugger_log),
                          "second_report_sha256": pair["runs"][1]["report_sha256"],
                          "pair_report_sha256": sha(args.oracle_pair),
                          "raw_output_sha256": sha(args.debugger_output),
                          "first_report_sha256": sha(args.oracle / "report.json"),
                          "artifacts_sha256": original["provenance"]["artifacts_sha256"],
                          "rows": list(rows.values())},
               "devices": [hardware, software]}
    with args.output.open("x", encoding="utf-8", newline="\n") as output:
        json.dump(summary, output, allow_nan=False, indent=2)
        output.write("\n")


if __name__ == "__main__":
    main()
