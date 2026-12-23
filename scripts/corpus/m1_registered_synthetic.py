"""SYNTHETIC evidence for the negative controls of #446. No program produced any value here.

Both synthetic programs sit at the centre of the registered boxes. The rows have the exact
shape of the decoded original and of the GPU observation, so the controls run the same
normalisation and scoring code as a real run. Nothing below may be used as a result.
"""
import math
import struct

import m1_registered_score as scoring
from m1_registration_budget import GRID
import m1_trajectory as diagnostics

STEP_S = scoring.STEP_S
UNITS = {**scoring.UNITS, "time": "seconds_after_start"}
# Strong enough to leave through the east edge from the last scored box of case D.
WIND = [25.0, 5.0, -0.01]


def centre(box):
    return [(low + high) / 2 for low, high in box]


def track(record):
    """Current, predictor and corrector of every step; None where the case has already left."""
    rows, current = [], list(record["release"]["grid_xyz"])
    for stage in record["stages"]:
        if "exit" in stage:
            rows.append((current, centre(stage["exit"]["box"]), None))
            current = None
        else:
            rows.append((current, centre(stage["predictor"]["box"]), centre(stage["corrector"]["box"])))
            current = rows[-1][2]
    return rows + [(None, None, None)] * (record["steps"] - len(rows))


def geographic(position):
    return [GRID["xlon0_deg"] + GRID["dx_deg"] * position[0], GRID["ylat0_deg"] + GRID["dy_deg"] * position[1], position[2]]


def members(record, step):
    begin = record["release"]["epoch_s"] + (step - 1) * STEP_S
    lower = max(n for n, epoch in enumerate(diagnostics.ANALYSES[:2]) if epoch <= begin)
    return diagnostics.ANALYSES[lower:lower + 2]


def original_modes(record, lanes):
    start, trace = record["release"]["epoch_s"], []
    rows = track(record)
    for step, (current, predictor, corrector) in enumerate(rows, 1):
        if current is None:
            continue
        time = (step - 1) * STEP_S
        pair = [epoch - start for epoch in members(record, step)]
        for particle in range(1, lanes + 1):
            def row(stage, position, **more):
                trace.append({"itime": time, "ipart": particle, "stage": stage,
                              "position": dict(zip(("xlon", "ylat", "z"), position)), **more})
            wind = {"grid": 0, "applied_wind_m_s": WIND, "sampled_wind_m_s": WIND, "member_times_s": pair}
            row("current_above", current, **wind)
            row("predictor_raw_above", current)
            row("predictor_placed", predictor, nstop=corrector is None)
            if corrector:
                row("endpoint", predictor, sample_time_s=time + STEP_S, **wind)
                row("corrector_raw", predictor)
                row("final", corrector, nstop=False)
    times = [epoch - start for epoch in record["checkpoints_epoch_s"][1:]]
    native = []
    for time in times:
        _, predictor, corrector = rows[time // STEP_S - 1]
        # 11.2 dumps a stopped particle once more and then skips it.
        position = corrector or predictor
        native += [{"time_s": time, "particle": particle,
                    "lon_lat_z_mass": [*geographic(position), 1.0] if position else None} for particle in range(1, lanes + 1)]
    units = {"time": scoring._time_unit(start), "lon": "degrees_east", "lat": "degrees_north", "z": "meters", "m001": "kg"}
    dump = {"file": "synthetic", "units": units, "particles": list(range(1, lanes + 1)), "times_s": times, "rows": native}
    modes = {mode: {"native": dump} for mode in (scoring.PRISTINE, *scoring.REPEAT_MODES)}
    return modes | {mode: {"native": dump, "trace": trace} for mode in ("trace", "trace-repeat")}


def scale_words(grid_y):
    latitude = math.radians(GRID["ylat0_deg"] + grid_y * GRID["dy_deg"])
    dxconst = 180.0 / (GRID["dx_deg"] * diagnostics.EARTH_RADIUS_M * math.pi)
    return [struct.unpack("<I", struct.pack("<f", value))[0] for value in (grid_y, latitude, dxconst / math.cos(latitude))]


def ledger(lanes, left):
    total = {"injected_kg": float(lanes), "airborne_kg": float(lanes - left), "horizontal_exit_kg": float(left), "decayed_kg": 0.0,
             "dry_kg": 0.0, "wet_kg": 0.0, "minimum_mass_exit_kg": 0.0, "maximum_age_exit_kg": 0.0,
             "minimum_mass_and_maximum_age_exit_kg": 0.0}
    return {"species": [dict(total)], "total": total}


def observation(record, lanes):
    start, steps = record["release"]["epoch_s"], []
    rows = track(record)
    left = 0
    for step, (current, predictor, corrector) in enumerate(rows, 1):
        begin, pair = start + (step - 1) * STEP_S, members(record, step)
        live, second = current is not None, corrector is not None
        sampling, words = [], []
        for index in range(6):
            epoch = begin + index // 3 * STEP_S
            status = [0] + [2 if (second if index >= 3 else live) else 0] * lanes
            words += status
            sampling.append({
                "field": ("wind_u", "wind_v", "vertical_velocity")[index % 3], "time": {"instantaneous": {"epoch_seconds": epoch}},
                "bracket": {"source_timestamps": {"lower_epoch_seconds": pair[0], "upper_epoch_seconds": pair[1]},
                            "weights": {"dt1_seconds": float(epoch - pair[0]), "dt2_seconds": float(pair[1] - epoch)}},
                "status": status})
        left = lanes if not second else left
        state = [0] * 6 + (scale_words(current[1]) if live else [0] * 3) + (scale_words(predictor[1]) if second else [0] * 3)
        lane = {"current_grid_xyz": current, "predictor_grid_xyz": predictor if second else None, "corrector_grid_xyz": corrector,
                "final_grid_xyz": corrector, "current_query": {"active": int(live)}, "endpoint_query": {"active": int(second)},
                "current_wind_m_s": WIND if live else None, "endpoint_wind_m_s": WIND if second else None,
                "predictor_state_words": state, "stop_word": 0 if second else scoring.HORIZONTAL_EXIT, "active": second,
                "mass_kg": [1.0, 0.0, 0.0, 0.0]}
        steps.append({
            "epoch_seconds": begin, "sources": {"source_times": [{"epoch_seconds": epoch} for epoch in pair]}, "sampling": sampling,
            "device_status": words + [0], "lanes": [lane | {"lane": n, "original_particle": n + 1} for n in range(lanes)],
            "operators": (["release"] if step == 1 else []) + ["resident-petterssen", "ledger-audit", "ledger-publish"],
            "released_slots": list(range(lanes)) if step == 1 else [], "device_ledger": ledger(lanes, left)})
    exports = []
    for epoch in record["checkpoints_epoch_s"]:
        step = (epoch - start) // STEP_S
        position = rows[step - 1][2] if step else rows[0][0]
        exports.append({"epoch_s": epoch, "lanes": [dict(zip(("lon_deg", "lat_deg", "z_m_agl"), geographic(position)), mass_kg=1.0,
                                                         original_particle=n + 1) if position else None for n in range(lanes)]})
    return {"state": "COMPLETE", "steps": steps, "terminal_device_ledger": ledger(lanes, left), "exports": exports}
