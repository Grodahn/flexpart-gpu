"""Trajectory diagnostics of the M1 production route; no trajectory tolerance is applied."""

from copy import deepcopy
import json
import math
import struct

START = 782955000
ANALYSES = (782946000, 782956800, 782967600)
MEMBERS = ("1994102321", "1994102400", "1994102403")
STAGES = ("current_pbl", "predictor_raw_pbl", "endpoint", "corrector_raw", "final")
EARTH_RADIUS_M = 6_371_000


def load(path):
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def index_trace(rows):
    indexed = {}
    for row in rows:
        key = (row["itime"], row["ipart"], row["stage"])
        require(key not in indexed, f"duplicate original stage {key}")
        indexed[key] = row
    expected = {(step * 900, lane, stage) for step in range(4)
                for lane in range(1, 17) for stage in STAGES}
    require(expected == set(indexed), "original lane/stage inventory")
    return indexed


def grid_xyz(row):
    return [row["position"][key] for key in ("xlon", "ylat", "z")]


def geographic(xyz):
    x, y, z = xyz
    return [-8 + 0.25 * x, 43 + 0.25 * y, z]


def difference(actual, original):
    require(all(math.isfinite(value) for value in [*actual, *original]), "nonfinite position")
    lon, lat, vertical = (value - expected for value, expected in zip(actual, original, strict=True))
    east = math.radians(lon) * EARTH_RADIUS_M * math.cos(math.radians(original[1]))
    north = math.radians(lat) * EARTH_RADIUS_M
    return {"east_m": east, "north_m": north, "horizontal_m": math.hypot(east, north),
            "vertical_m": vertical, "position_m": math.hypot(east, north, vertical)}


def f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def wind_delta(actual, original):
    require(len(actual) == 3 and all(math.isfinite(value) for value in actual), "nonfinite wind")
    return [value - expected for value, expected in zip(actual, original, strict=True)]


def validate_sampling(observed, pair, start):
    for index, sample in enumerate(observed["sampling"]):
        query_time = start + (index // 3) * 900
        bracket = sample["bracket"]
        times = bracket["source_timestamps"]
        expected_weights = (query_time - pair[0], pair[1] - query_time)
        application = ("first_endpoint" if query_time == pair[0] else
                       "last_endpoint" if query_time == pair[1] else "linear_interior")
        require((times["lower_epoch_seconds"], times["upper_epoch_seconds"]) == pair
                and (bracket["weights"]["dt1_seconds"], bracket["weights"]["dt2_seconds"])
                == expected_weights and bracket["application"] == application,
                "device time bracket/weights")
        require(sample["field"] == ("wind_u", "wind_v", "vertical_velocity")[index % 3],
                "resident component order")
        require(len(sample["status"]) == 17 and sample["status"][0] == 0
                and all(status in (0, 2) for status in sample["status"][1:]), "device sample status")
    require(observed["device_status"] == [word for sample in observed["sampling"]
                                          for word in sample["status"]] + [0], "device commit/guard status")


def validate_mass(lanes, balance):
    total = balance["total"]
    require(balance["species"] == [total] and total["injected_kg"] == 16,
            "device kg and species inventory")
    active = [lane["mass_kg"] for lane in lanes if lane["active"]]
    require(all(mass == [1, 0, 0, 0] for mass in active), "unexpected active particle inventory")
    require(total["airborne_kg"] == sum(mass[0] for mass in active),
            "device ledger/particle stock mismatch")


def first_difference(steps, wind_control):
    for step in steps:
        for stage, control_index in (("current_pbl", 0), ("endpoint", 1), ("final", None)):
            rows = [(row["lane"], row["stages"][stage]) for row in step["lanes"]]
            for lane, row in rows:
                if any(row["delta_grid_xyz"]):
                    return {"step":step["step"],"lane":lane,"operation":f"{stage}_position",
                            "delta_grid_xyz":row["delta_grid_xyz"]}
                if control_index is not None and any(row["wind_delta_m_s"]):
                    control = wind_control["queries"][2 * (step["step"] - 1) + control_index]
                    matches = all(row["gpu_wind_m_s"][axis] == proof["gpu_m_s"]
                                  and row["original_wind_m_s"][axis] == proof["original_m_s"]
                                  for axis, proof in enumerate(control["components"]))
                    return {"step":step["step"],"lane":lane,"operation":f"{stage}_wind_sample",
                            "same_f32_query":row["same_f32_query"],"wind_delta_m_s":row["wind_delta_m_s"],
                            "matches_frozen_281_control":matches}
    return None


def compare(observation, trace, native):
    require(observation["state"] == "PASS" and observation["calculation_path"] == "wgsl_device",
            "candidate device path did not complete")
    require(observation["adapter"]["adapter_class"] == "hardware_gpu", "hardware device required")
    replay_payload(observation)
    require(observation["trajectory_policy"] == "DIAGNOSTIC_NO_PREREGISTERED_TOLERANCE",
            "trajectory policy must precede observation")
    require(len(observation["steps"]) == 4, "four production submissions required")
    result = []
    previous = None
    for step, observed in enumerate(observation["steps"]):
        start = START + 900 * step
        pair = ANALYSES[step // 2:step // 2 + 2]
        require(observed["epoch_seconds"] == start, "step clock")
        require(observed["released_slots"] == (list(range(16)) if step == 0 else []),
                "release slot inventory")
        require(len(observed["sampling"]) == 6 and len(observed["lanes"]) == 16, "device lane/stage coverage")
        validate_sampling(observed, pair, start)
        lanes = []
        for lane, device in enumerate(observed["lanes"]):
            require((device["lane"], device["original_particle"]) == (lane, lane + 1),
                    "missing, duplicate or reordered candidate lane")
            require(previous is None or previous[lane]["final_grid_xyz"] == device["current_grid_xyz"],
                    "next current did not consume the committed coordinate")
            original = {stage: trace[step * 900, lane + 1, stage] for stage in STAGES}
            row = {"lane": lane, "original_particle": lane + 1, "stages": {}}
            for stage, cpu in original.items():
                key = {"current_pbl": "current_grid_xyz", "endpoint": "predictor_grid_xyz",
                       "final": "final_grid_xyz"}.get(stage)
                if key is None:
                    continue
                actual, expected = device[key], grid_xyz(cpu)
                stage_row = {"gpu_grid_xyz": actual, "original_grid_xyz": expected,
                             "gpu_geographic": geographic(actual), "original_geographic": geographic(expected),
                             "delta_grid_xyz": [a - b for a, b in zip(actual, expected, strict=True)],
                             "delta": difference(geographic(actual), geographic(expected))}
                if stage != "final":
                    prefix = "current" if stage == "current_pbl" else "endpoint"
                    require(tuple(time + START for time in cpu["member_times_s"]) == pair,
                            "original buffered analysis pair")
                    delta = wind_delta(device[f"{prefix}_wind_m_s"], cpu["applied_wind_m_s"])
                    stage_row.update({"gpu_wind_m_s":device[f"{prefix}_wind_m_s"],
                                      "original_wind_m_s":cpu["applied_wind_m_s"],
                                      "wind_delta_m_s":delta,
                                      "same_f32_query": [f32(x) for x in actual] == [f32(x) for x in expected]})
                row["stages"][stage] = stage_row
            predictor = row["stages"]["endpoint"]
            row["gpu_raw_predictor_z_m"] = device["raw_predictor_z_m"]
            row["original_raw_predictor_z_m"] = original["predictor_raw_pbl"]["position"]["z"]
            row["gpu_corrector_grid_xyz"] = device["corrector_grid_xyz"]
            row["original_raw_corrector_z_m"] = original["corrector_raw"]["position"]["z"]
            row["gpu_stop_word"] = device["stop_word"]
            row["original_nstop"] = original["final"]["nstop"]
            row["gpu_active"] = device["active"]
            row["gpu_mass_kg"] = device["mass_kg"]
            row["observed_lower_boundary"] = device["raw_predictor_z_m"] <= 0 or device["final_grid_xyz"][2] <= 0
            row["upper_boundary_reached_or_placement"] = max(predictor["gpu_grid_xyz"][2], device["final_grid_xyz"][2]) >= (
                observation["ordinary_upper_placement_m_agl"]
            )
            if step % 2:
                column = step // 2
                native_xyz = [native[key][lane][column] for key in ("lon", "lat", "z")]
                final = row["stages"]["final"]
                row["native_output"] = {"original": native_xyz, "original_mass_kg":native["m001"][lane][column],
                                        "gpu_minus_native": difference(final["gpu_geographic"], native_xyz),
                                        "native_minus_original_internal": difference(native_xyz, final["original_geographic"])}
            lanes.append(row)
        validate_mass(observed["lanes"], observed["device_ledger"])
        previous = observed["lanes"]
        result.append({"step": step + 1, "end_epoch_seconds": start + 900,
                       "analysis_pair_epoch_seconds": list(pair), "lanes": lanes,
                       "ledger": observed["device_ledger"]})
    validate_mass(previous, observation["terminal_device_ledger"])
    return result


def replay_payload(observation, members=3):
    """Retain every observed value except wall times and device-context-local handles.

    ``members`` is the number of analyses that the steps of this run sample.
    """
    payload = deepcopy(observation)
    target = payload["target"]["identity"]
    source = target["initial_source"]
    context_digest = source.pop("device_context_identity")
    target_digest = target.pop("identity_sha256")
    require(all(len(digest) == 64 for digest in (context_digest, target_digest)),
            "missing run-local context/target identity")
    uv_handles = {}
    for step in payload["steps"]:
        del step["submit_wall_ms"], step["observed_wall_ms"]
        for sample in step["sampling"]:
            shared = sample["shared_height"]
            require(shared.pop("target_identity_sha256") == target_digest, "foreign shared-height target")
            for upload, wind in zip(shared["source_input_sha256"], shared["corrected_w"], strict=True):
                handle = wind.pop("prepared_uv_sha256")
                require(len(handle) == 64 and uv_handles.setdefault(upload, handle) == handle,
                        "inconsistent run-local prepared U/V handle")
    require(len(uv_handles) == len(set(uv_handles.values())) == members,
            "wrong prepared U/V member inventory")
    # SharedHeightSourceIdentity hashes an in-process device-context address.
    # Its descendant target and prepared U/V handles are process-local as well.
    return payload


def same_device_result(first, second):
    return replay_payload(first) == replay_payload(second)


def statistics(lanes):
    errors = [row["stages"]["final"]["delta"] for row in lanes]
    return {axis: {"max": max(abs(row[axis]) for row in errors),
                   "mean_abs": math.fsum(abs(row[axis]) for row in errors) / len(errors)}
            for axis in ("east_m", "north_m", "horizontal_m", "vertical_m", "position_m")}


def write_json(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as file:
        json.dump(value, file, indent=2, allow_nan=False, sort_keys=True)
        file.write("\n")
