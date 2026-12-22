"""The #204 Scenario 8 placement rule, moved unchanged from its original producer.

``differences`` with its limits, admitted envelope and fate assertions decides
#375. ``check_placement_precision.py`` locks this file by hash.
"""

import math
import struct

IDS = (8, 17, 26, 35, 44, 53, 62, 71)
LANES = 130
Z_STEP_ROUNDING = 2**-9 + 4 * 2**-18 + 600 * 2**-26 + 2 * 2**-39


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def scalar(value, encoding="f"):
    require(math.isfinite(value), "Nonfinite position or velocity")
    raw = struct.pack(">" + encoding, value)
    return {"value": struct.unpack(">" + encoding, raw)[0], "bits": raw.hex()}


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
