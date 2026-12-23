"""Score the registered M1 cases A-E of both programs (#446).

The registration of #292 owns every case, box, budget, ceiling, fate and projection bound.
This module adds no limit. It works in three separate steps:

1. ``normalize_original`` and ``normalize_candidate`` turn the raw traces into one common
   form and reject an incomplete or contradictory trace (``Blocked``).
2. ``score_case`` checks one case: fate, mass, positions, tube, ceiling and projection.
3. ``score`` joins the cases and the repeats into one verdict.

Units: grid X/Y in grid intervals, Z in metres above ground, winds in m/s, mass in kg,
time in UTC epoch seconds. Steps count from 1. Original particle = device lane + 1.
"""
import math
import struct

from m1_execution_permit import Blocked, require
from m1_registration_budget import GRID, metres
import m1_trajectory as diagnostics

SCHEMA = "flexpart-gpu.m1-registered-verdict.v1"
DECODE_SCHEMA = "flexpart-gpu.m1-registered-original-decode.v1"
OBSERVATION_SCHEMA = "flexpart-gpu.m1-registered-observation.v1"
PAIRED = "paired FLEXPART 11.2 oracle validation on hardware"
SYNTHETIC = "SYNTHETIC_CONTROL"
STEP_S, CHECKPOINT_S = 900, 1800
STAGES = ("current", "predictor", "corrector")
AXES = ("x", "y", "z")
# Worst first. The registration defines these outcomes.
OUTCOMES = ("BLOCKED", "FATE_MISMATCH", "MASS_MISMATCH", "SCIENTIFIC_CEILING_EXCEEDED",
            "NUMERICAL_BUDGET_EXCEEDED", "PASS")
PRISTINE, TRACE = "pristine", "trace"
REPEAT_MODES = ("pristine-repeat", "observation", "trace", "trace-repeat")
UNITS = {"horizontal": "grid_interval", "vertical": "m_agl", "wind": "m_s", "mass": "kg"}
HORIZONTAL_EXIT = 4
# Largest relative difference of the recorded device X scale from dxconst/cos: a check that
# the device used the registered control words. It is no trajectory tolerance.
SCALE_CHECK = 1e-6


def unique(rows, key, what):
    """Index rows by their join key. A second row for one key is ambiguous."""
    result = {}
    for row in rows:
        name = tuple(row[part] for part in key)
        require(name not in result, f"duplicate {what} {name}")
        result[name] = row
    return result


def finite(values, what):
    require(len(values) == 3 and all(isinstance(v, (int, float)) and math.isfinite(v) for v in values),
            f"nonfinite or incomplete {what}")
    return [float(v) for v in values]


def edge_of(x, y):
    """The edge that a position left (advance_mod.f90:857-867); None inside the domain."""
    edges = [name for name, outside in (("west", x < 0), ("east", x >= GRID["nx"] - 1),
                                        ("south", y < 0), ("north", y > GRID["ny"] - 1)) if outside]
    require(len(edges) < 2, "ambiguous exit through a corner")
    return edges[0] if edges else None


def analysis_pair(epochs):
    names = dict(zip(diagnostics.ANALYSES, diagnostics.MEMBERS))
    require(all(epoch in names for epoch in epochs), "unknown analysis time")
    return [names[epoch] for epoch in epochs]


def empty_path():
    return {"samples": [], "queries": [], "exits": [], "mass": [], "exports": [], "post_exit_exports": []}


# ---------------------------------------------------------------- original


def normalize_original(record, modes, units):
    """One case of the decoded original, from its trace run."""
    require(all(units.get(key) == value for key, value in UNITS.items())
            and units.get("time") == "seconds_after_start", "wrong units of the original trace")
    start = record["release"]["epoch_s"]
    rows = unique(modes[TRACE]["trace"], ("itime", "ipart", "stage"), "original row")
    path = empty_path()
    stopped = {}
    groups = {}
    for (time, particle, stage), row in rows.items():
        groups.setdefault((time, particle), {})[stage] = row
    for (time, particle), group in sorted(groups.items()):
        require(time >= 0 and time % STEP_S == 0, f"original row outside a step: {time} s")
        step = time // STEP_S + 1
        where = f"original step {step}, particle {particle}"
        route, = [name for name in ("pbl", "above") if f"current_{name}" in group] or [None]
        require(route and f"predictor_raw_{route}" in group and "predictor_placed" in group,
                f"missing original stage at {where}")
        known = {f"current_{route}", f"predictor_raw_{route}", "predictor_placed", "endpoint", "corrector_raw", "final"}
        require(set(group) <= known, f"mixed original routes at {where}")

        def position(stage):
            return finite([group[stage]["position"][key] for key in ("xlon", "ylat", "z")], f"position at {where}")

        def query(stage, name, epoch):
            row = group[stage]
            require(row["grid"] == 0 and row["sampled_wind_m_s"] == row["applied_wind_m_s"], f"changed wind at {where}")
            path["queries"].append({
                "step": step, "stage": name, "particle": particle, "epoch_s": epoch,
                "members": analysis_pair([start + t for t in row["member_times_s"]]),
                "wind_m_s": finite(row["applied_wind_m_s"], f"wind at {where}")})

        def sample(stage, name):
            path["samples"].append({"step": step, "stage": name, "particle": particle, "grid_xyz": position(stage)})

        sample(f"current_{route}", "current")
        query(f"current_{route}", "current", start + time)
        placed = group["predictor_placed"]
        if placed["nstop"]:
            x, y, _ = position("predictor_placed")
            path["exits"].append({"step": step, "stage": "predictor", "particle": particle, "edge": edge_of(x, y),
                                  "grid_xyz": position("predictor_placed")})
            stopped[particle] = step
        if "endpoint" in group:
            query("endpoint", "endpoint", start + group["endpoint"]["sample_time_s"])
            require(placed["nstop"] or position("endpoint") == position("predictor_placed"),
                    f"the predictor moved before its query at {where}")
            sample("endpoint", "predictor")
        if "final" in group:
            require("corrector_raw" in group, f"missing original stage at {where}")
            if group["final"]["nstop"]:
                x, y, _ = position("final")
                path["exits"].append({"step": step, "stage": "corrector", "particle": particle, "edge": edge_of(x, y),
                                      "grid_xyz": position("final")})
                stopped.setdefault(particle, step)
            else:
                sample("final", "corrector")
    _original_exports(record, modes[PRISTINE]["native"], stopped, path)
    return path


def _original_exports(record, native, stopped, path):
    start, lanes = record["release"]["epoch_s"], record["lanes"]
    require(native["units"] == {"time": _time_unit(start), "lon": "degrees_east", "lat": "degrees_north",
                                "z": "meters", "m001": "kg"}, "wrong units of the native output")
    require(native["particles"] == list(range(1, lanes + 1)), "native particle inventory")
    for (time, particle), row in unique(native["rows"], ("time_s", "particle"), "native particle").items():
        values = row["lon_lat_z_mass"]
        # The dump at the end of step n still belongs to a particle that stopped later.
        gone = particle in stopped and time > (stopped[particle] - 1) * STEP_S
        if values is None:
            require(gone, f"native output misses particle {particle} at {time} s")
            continue
        export = dict(zip(("lon_deg", "lat_deg", "z_m_agl", "mass_kg"), values), epoch_s=start + int(time), particle=particle)
        path["post_exit_exports" if gone else "exports"].append(export)
    for time in native["times_s"]:
        epoch = start + int(time)
        alive = [e["mass_kg"] for e in path["exports"] if e["epoch_s"] == epoch]
        left = [e["mass_kg"] for e in path["post_exit_exports"] if e["epoch_s"] == epoch]
        gone = [p for p, step in stopped.items() if time > (step - 1) * STEP_S]
        path["mass"].append({
            "step": int(time) // STEP_S, "injected_kg": None, "airborne_kg": math.fsum(alive),
            # The original exports a stopped particle for one more interval only.
            "horizontal_exit_kg": math.fsum(left) if len(left) == len(gone) else None, "other_kg": 0.0})


def _time_unit(epoch):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("seconds since %Y-%m-%d %H:%M")


# --------------------------------------------------------------- candidate


def _float(word):
    return struct.unpack("<f", struct.pack("<I", word))[0]


def _check_scale(state, first, grid_y, where):
    """Y, latitude operand and X scale that the device used in one stage."""
    y, operand, scale = (_float(word) for word in state[first:first + 3])
    require(all(map(math.isfinite, (y, operand, scale))), f"missing device X scale at {where}")
    radian = math.radians(GRID["ylat0_deg"] + grid_y * GRID["dy_deg"])
    dxconst = 180.0 / (GRID["dx_deg"] * diagnostics.EARTH_RADIUS_M * math.pi)
    require(abs(y - grid_y) <= 1e-5 and abs(operand - radian) <= SCALE_CHECK
            and abs(scale * math.cos(radian) / dxconst - 1.0) <= SCALE_CHECK, f"another device X scale at {where}")
    return scale


def normalize_candidate(record, observation, units):
    """One case of the production observation."""
    require(all(units.get(key) == value for key, value in UNITS.items()) and units.get("time") == "epoch_s",
            "wrong units of the candidate observation")
    require(observation.get("state") == "COMPLETE", "incomplete candidate execution")
    start, lanes, path = record["release"]["epoch_s"], record["lanes"], empty_path()
    steps = observation["steps"]
    require([row["epoch_seconds"] for row in steps] == [start + STEP_S * n for n in range(record["steps"])],
            "missing, duplicate or extra candidate step")
    y_scale = 180.0 / (GRID["dy_deg"] * diagnostics.EARTH_RADIUS_M * math.pi)
    for step, row in enumerate(steps, 1):
        begin = row["epoch_seconds"]
        operators = ["resident-petterssen", "ledger-audit", "ledger-publish"]
        require(row["operators"] == (["release"] if step == 1 else []) + operators, f"wrong device dispatch at step {step}")
        require(row["released_slots"] == (list(range(lanes)) if step == 1 else []), f"wrong release at step {step}")
        require(len(row["sampling"]) == 6 and [lane["original_particle"] for lane in row["lanes"]]
                == [lane["lane"] + 1 for lane in row["lanes"]] == list(range(1, lanes + 1)),
                f"missing, duplicate or reordered candidate lane at step {step}")
        pair = _check_sampling(row, begin, lanes)
        for lane in row["lanes"]:
            _candidate_lane(lane, row["sampling"], step, begin, pair, y_scale, path)
        path["mass"].append(_ledger(row["device_ledger"], step))
    path["mass"].append(_ledger(observation["terminal_device_ledger"], record["steps"] + 1))
    for checkpoint in observation["exports"]:
        require(len(checkpoint["lanes"]) == lanes, "missing candidate export lane")
        for particle, row in enumerate(checkpoint["lanes"], 1):
            if row is not None:
                require(row["original_particle"] == particle, "reordered candidate export")
                path["exports"].append({"epoch_s": checkpoint["epoch_s"], "particle": particle,
                                        **{key: row[key] for key in ("lon_deg", "lat_deg", "z_m_agl", "mass_kg")}})
    return path


def _check_sampling(row, begin, lanes):
    """Analysis pair of the step; every component must use it with exact weights."""
    pair = [time["epoch_seconds"] for time in row["sources"]["source_times"]]
    words = []
    for index, sample in enumerate(row["sampling"]):
        epoch = begin + (index // 3) * STEP_S
        bracket = sample["bracket"]
        times, weights = bracket["source_timestamps"], bracket["weights"]
        require(sample["field"] == ("wind_u", "wind_v", "vertical_velocity")[index % 3]
                and sample["time"]["instantaneous"]["epoch_seconds"] == epoch
                and [times["lower_epoch_seconds"], times["upper_epoch_seconds"]] == pair
                and (weights["dt1_seconds"], weights["dt2_seconds"]) == (epoch - pair[0], pair[1] - epoch),
                "wrong device time bracket")
        require(len(sample["status"]) == lanes + 1 and sample["status"][0] == 0
                and set(sample["status"][1:]) <= {0, 2}, "device sample status")
        words += sample["status"]
    require(row["device_status"] == words + [0], "missing device status")
    return analysis_pair(pair)


def _candidate_lane(lane, sampling, step, begin, pair, y_scale, path):
    particle, index = lane["original_particle"], lane["lane"]
    where = f"candidate step {step}, particle {particle}"
    current, endpoint = lane["current_query"]["active"], lane["endpoint_query"]["active"]
    for first, active in ((0, current), (3, endpoint)):
        require([sampling[first + axis]["status"][index + 1] for axis in range(3)] == [2 * active] * 3,
                f"device status contradicts the query at {where}")
    require(lane["stop_word"] in (0, HORIZONTAL_EXIT), f"unknown fate at {where}")
    # A stopped lane may keep its stop word. Only a lane with a current query can stop in this step.
    exited = bool(current and lane["stop_word"])
    require(lane["active"] == bool(current and not exited), f"contradictory fate at {where}")
    require(lane["mass_kg"] == [1.0, 0.0, 0.0, 0.0], f"changed particle mass at {where}")

    def sample(stage, key):
        path["samples"].append({"step": step, "stage": stage, "particle": particle,
                                "grid_xyz": finite(lane[key] or [], f"position at {where}")})

    def query(stage, key, epoch):
        path["queries"].append({"step": step, "stage": stage, "particle": particle, "epoch_s": epoch, "members": pair,
                                "wind_m_s": finite(lane[key] or [], f"wind at {where}")})

    if current:
        sample("current", "current_grid_xyz")
        query("current", "current_wind_m_s", begin)
    else:
        require(lane["current_grid_xyz"] is None and lane["final_grid_xyz"] is None, f"position of a stopped lane at {where}")
    if endpoint:
        _check_scale(lane["predictor_state_words"], 6, lane["current_grid_xyz"][1], where)
        _check_scale(lane["predictor_state_words"], 9, lane["predictor_grid_xyz"][1], where)
        sample("predictor", "predictor_grid_xyz")
        query("endpoint", "endpoint_wind_m_s", begin + STEP_S)
    if exited:
        edge = None
        if not endpoint:
            # The device stores no position of a stopped predictor. Its own wind and X scale name the edge.
            x, y, _ = lane["current_grid_xyz"]
            u, v, _ = lane["current_wind_m_s"]
            scale = _check_scale(lane["predictor_state_words"], 6, y, where)
            edge = edge_of(x + u * STEP_S * scale, y + v * STEP_S * y_scale)
        path["exits"].append({"step": step, "stage": "corrector" if endpoint else "predictor", "particle": particle,
                              "edge": edge, "grid_xyz": None})
    elif current:
        require(endpoint, f"missing endpoint query at {where}")
        require(lane["corrector_grid_xyz"] == lane["final_grid_xyz"], f"changed final position at {where}")
        sample("corrector", "final_grid_xyz")


def _ledger(balance, step):
    total = balance["total"]
    require(balance["species"] == [total], "device ledger species")
    known = ("injected_kg", "airborne_kg", "horizontal_exit_kg")
    return {"step": step, **{key: total[key] for key in known},
            "other_kg": math.fsum(value for key, value in total.items() if key not in known)}


# ------------------------------------------------------------------- score


def expected_keys(record, exits):
    """Samples and queries that a program with these exits must have, and no others."""
    samples, queries = set(), set()
    for particle in range(1, record["lanes"] + 1):
        last, stage = exits.get(particle, (record["steps"] + 1, None))[:2]
        for step in range(1, min(last, record["steps"]) + 1):
            here = {None: 3, "predictor": 1, "corrector": 2}[stage if step == last else None]
            samples |= {(step, name, particle) for name in STAGES[:here]}
            queries |= {(step, name, particle) for name in ("current", "endpoint")[:min(here, 2)]}
    return samples, queries


class Findings:
    """Failures of one case. Lanes with the same finding share one entry."""

    def __init__(self):
        self.rows = {}

    def add(self, outcome, check, step=None, stage=None, particle=None, **detail):
        key = (outcome, check, step, stage, repr(detail))
        row = self.rows.setdefault(key, {"outcome": outcome, "check": check, "step": step, "stage": stage,
                                         "particles": [], **detail})
        if particle is not None:
            row["particles"].append(particle)

    def ordered(self):
        order = {stage: n for n, stage in enumerate((None, *STAGES))}
        return sorted(self.rows.values(), key=lambda row: (row["step"] or 0, order.get(row["stage"], 9),
                                                           OUTCOMES.index(row["outcome"])))


def join(record, name, path, findings):
    """Unique, complete rows of one program, relative to its own observed fate."""
    samples = unique(path["samples"], ("step", "stage", "particle"), f"{name} sample")
    queries = unique(path["queries"], ("step", "stage", "particle"), f"{name} wind query")
    exits = {key[0]: (row["step"], row["stage"], row["edge"])
             for key, row in unique(path["exits"], ("particle",), f"{name} exit").items()}
    wanted, sampled = expected_keys(record, exits)
    require(set(exits) <= set(range(1, record["lanes"] + 1)), f"{name}: unknown particle")
    for what, expected, found in (("stage", wanted, set(samples)), ("wind query", sampled, set(queries))):
        missing = sorted(expected - found)
        require(not missing, f"{name}: missing {what} {missing[:3]} ({len(missing)} in total)")
        for step, stage, particle in sorted(found - expected):
            require(particle in exits and step <= record["steps"], f"{name}: unknown {what} {(step, stage, particle)}")
            findings.add("FATE_MISMATCH", f"{name} {what} after its exit", step, stage, particle)
    table = {row["step"]: row for row in record["stages"]}
    for (step, stage, particle), row in queries.items():
        epoch = record["release"]["epoch_s"] + STEP_S * (step - (stage == "current"))
        require(row["epoch_s"] == epoch, f"{name}: wrong time of query {(step, stage, particle)}")
        require(step not in table or row["members"] == table[step]["members"],
                f"{name}: wrong analyses of query {(step, stage, particle)}")
        finite(row["wind_m_s"], f"{name} wind")
    for (step, stage, particle), row in samples.items():
        position = finite(row["grid_xyz"], f"{name} position")
        require(position == samples[step, stage, 1]["grid_xyz"] if (step, stage, 1) in samples else False,
                f"{name}: particle {particle} differs from particle 1 at step {step} {stage}")
        if stage == "current" and step > 1:
            before = samples.get((step - 1, "corrector", particle))
            require(before and before["grid_xyz"] == position, f"{name}: broken state between steps {step - 1} and {step}")
    return samples, queries, exits


def check_initial(record, name, samples, findings):
    """The registered release is exact in both encodings, so its budget is zero."""
    for particle in range(1, record["lanes"] + 1):
        error = [a - b for a, b in zip(samples[1, "current", particle]["grid_xyz"], record["release"]["grid_xyz"])]
        if any(error):
            findings.add("NUMERICAL_BUDGET_EXCEEDED", f"{name} initial encoding", 1, "current", particle, error_native=error)


def check_fate(record, name, exits, findings):
    fate = record["fate"]["exit"]
    expected = (fate["step"], fate["stage"], fate["edge"]) if fate else None
    for particle in range(1, record["lanes"] + 1):
        if exits.get(particle) != expected:
            observed = exits.get(particle)
            findings.add("FATE_MISMATCH", f"{name} exit", (observed or expected)[0], (observed or expected)[1], particle,
                         observed=observed, registered=expected)


def check_mass(record, name, rows, findings, complete):
    """Exact stock of every observed ledger row: 1 kg per lane, nothing outside the two stocks."""
    lanes, fate = record["lanes"], record["fate"]["exit"]
    table = unique(rows, ("step",), f"{name} mass")
    steps = range(1, record["steps"] + 2) if complete else range(2, record["steps"] + 1, CHECKPOINT_S // STEP_S)
    require(sorted(key[0] for key in table) == list(steps), f"{name}: missing mass balance")
    for step in steps:
        row = table[(step,)]
        left = lanes if fate and step >= fate["step"] else 0
        expected = {"airborne_kg": lanes - left, "horizontal_exit_kg": left, "injected_kg": lanes, "other_kg": 0}
        for key, value in expected.items():
            if row[key] is None and not complete:
                continue
            if row[key] != value:
                findings.add("MASS_MISMATCH", f"{name} {key}", step, None, observed_kg=row[key], expected_kg=value)
    if complete:
        final = table[(record["steps"] + 1,)]
        for key, stock in (("airborne", "airborne_kg"), ("horizontal_exit", "horizontal_exit_kg")):
            if final[stock] != record["fate"]["final_mass_kg"][key]:
                findings.add("MASS_MISMATCH", f"{name} final {stock}", None, None, observed_kg=final[stock],
                             expected_kg=record["fate"]["final_mass_kg"][key])


def inside(position, box):
    return [low <= value <= high for value, (low, high) in zip(position, box)]


def compare_positions(record, original, candidate, findings):
    """Signed residual of every registered stage against its tube, budget and ceiling."""
    ceiling = record["scientific_ceiling"]["native"]
    residuals = []
    for row in record["stages"]:
        step = row["step"]
        for stage in STAGES[1:]:
            if stage not in row:
                continue
            limit = row[stage]["budget_native"]
            for particle in range(1, record["lanes"] + 1):
                pair = [table.get((step, stage, particle)) for table in (original, candidate)]
                for name, sample in zip(("original", "candidate"), pair):
                    if sample:
                        for axis, within in zip(AXES, inside(sample["grid_xyz"], row[stage]["box"])):
                            if not within:
                                findings.add("NUMERICAL_BUDGET_EXCEEDED", f"{name} outside its tube", step, stage, particle,
                                             axis=axis, position=sample["grid_xyz"], box=row[stage]["box"])
                if None in pair:
                    # A fate mismatch explains it: join() already required every stage of each program.
                    findings.add("FATE_MISMATCH", "stage of one program only", step, stage, particle)
                    continue
                reference, actual = (sample["grid_xyz"] for sample in pair)
                error = [a - b for a, b in zip(actual, reference)]
                for axis, value, budget, top in zip(AXES, error, limit, ceiling):
                    if abs(value) > top:
                        findings.add("SCIENTIFIC_CEILING_EXCEEDED", "position", step, stage, particle, axis=axis,
                                     signed_error=value, limit=top)
                    if abs(value) > budget:
                        findings.add("NUMERICAL_BUDGET_EXCEEDED", "position", step, stage, particle, axis=axis,
                                     signed_error=value, limit=budget)
                if particle == 1:
                    residuals.append({
                        "step": step, "stage": stage, "epoch_s": row[stage]["epoch_s"], "original_grid_xyz": reference,
                        "candidate_grid_xyz": actual, "signed_error_native": error,
                        "signed_error_m": metres(error, [reference[1]] * 2), "budget_native": limit,
                        "budget_fraction": [abs(e) / b for e, b in zip(error, limit)],
                        "ceiling_fraction": [abs(e) / c for e, c in zip(error, ceiling)]})
    return residuals


def check_exit_box(record, path, findings):
    """The stopped predictor of the original is observed, so it must lie in the registered exit box."""
    for row in path["exits"]:
        for stage in record["stages"]:
            if "exit" in stage and (row["step"], row["stage"]) == (stage["step"], stage["exit"]["stage"]):
                if not all(inside(row["grid_xyz"], stage["exit"]["box"])):
                    findings.add("NUMERICAL_BUDGET_EXCEEDED", "original outside its exit box", row["step"], row["stage"],
                                 row["particle"], position=row["grid_xyz"], box=stage["exit"]["box"])


def check_projection(record, name, path, samples, exits, bounds, initial):
    """Exports of one program against its own internal state. Never part of the position verdict."""
    start = record["release"]["epoch_s"]
    exports = unique(path["exports"], ("epoch_s", "particle"), f"{name} export")
    wanted = set()
    failures, largest = [], {key: 0.0 for key in bounds}
    for epoch in record["checkpoints_epoch_s"][0 if initial else 1:]:
        step = (epoch - start) // STEP_S
        for particle in range(1, record["lanes"] + 1):
            if particle in exits and exits[particle][0] <= step:
                continue
            wanted.add((epoch, particle))
            require((epoch, particle) in exports, f"{name}: missing output checkpoint {epoch}, particle {particle}")
            row = exports[epoch, particle]
            state = samples[(step, "corrector", particle) if step else (1, "current", particle)]["grid_xyz"]
            geographic = (GRID["xlon0_deg"] + GRID["dx_deg"] * state[0], GRID["ylat0_deg"] + GRID["dy_deg"] * state[1], state[2])
            for key, value, internal in zip(bounds, (row["lon_deg"], row["lat_deg"], row["z_m_agl"]), geographic):
                require(isinstance(value, float) and math.isfinite(value), f"{name}: nonfinite export")
                largest[key] = max(largest[key], abs(value - internal))
                if abs(value - internal) > bounds[key]:
                    failures.append({"epoch_s": epoch, "particle": particle, "quantity": key,
                                     "signed_error": value - internal, "bound": bounds[key]})
    require(set(exports) == wanted, f"{name}: unknown or extra output checkpoint")
    return {"state": "FAIL" if failures else "PASS", "checkpoints": len(record["checkpoints_epoch_s"]) - (not initial),
            "largest_error": largest, "bounds": bounds, "failures": failures,
            "exports_after_exit": len(path["post_exit_exports"])}


def maxima(residuals):
    """Largest absolute error per stage and axis, with its sign, step and share of the limits."""
    result = {}
    for stage in STAGES[1:]:
        rows = [row for row in residuals if row["stage"] == stage]
        result[stage] = {}
        for axis, name in enumerate(AXES):
            if rows:
                worst = max(rows, key=lambda row: abs(row["signed_error_native"][axis]))
                result[stage][name] = {
                    "step": worst["step"], "signed_error_native": worst["signed_error_native"][axis],
                    "signed_error_m": worst["signed_error_m"][axis],
                    "largest_budget_fraction": max(row["budget_fraction"][axis] for row in rows),
                    "largest_ceiling_fraction": max(row["ceiling_fraction"][axis] for row in rows)}
    return result


def wind_differences(original, candidate):
    """Diagnostic only. The registration has no separate limit for a sampled wind."""
    result = {}
    for stage in ("current", "endpoint"):
        rows = [[b - a for a, b in zip(original[key]["wind_m_s"], candidate[key]["wind_m_s"])]
                for key in original.keys() & candidate.keys() if key[1] == stage]
        result[stage] = [max((abs(row[axis]) for row in rows), default=None) for axis in range(3)]
    return result


def score_case(record, bounds, original, candidate):
    """Every check of one registered case. ``Blocked`` means that no verdict exists."""
    findings = Findings()
    old, old_winds, old_exits = join(record, "original", original, findings)
    new, new_winds, new_exits = join(record, "candidate", candidate, findings)
    for name, samples, exits in (("original", old, old_exits), ("candidate", new, new_exits)):
        check_initial(record, name, samples, findings)
        check_fate(record, name, exits, findings)
    check_mass(record, "original", [row | {"injected_kg": record["lanes"]} for row in original["mass"]], findings, False)
    check_mass(record, "candidate", candidate["mass"], findings, True)
    residuals = compare_positions(record, old, new, findings)
    check_exit_box(record, original, findings)
    projection = {
        # 11.2 writes no dump at the start (timemanager_mod.f90, itime.ne.0). The release is checked as internal state.
        "original": check_projection(record, "original", original, old, old_exits, bounds, False),
        "candidate": check_projection(record, "candidate", candidate, new, new_exits, bounds, True)}
    failures = findings.ordered()
    outcome = min((row["outcome"] for row in failures), key=OUTCOMES.index, default="PASS")
    return {
        "id": record["id"], "outcome": outcome, "reason": None, "scored_stage_lanes": len(residuals) * record["lanes"],
        "first_failure": failures[0] if failures else None, "failures": failures,
        "first_difference": next((row for row in residuals if any(row["signed_error_native"])), None),
        "maxima": maxima(residuals), "residuals": residuals, "largest_wind_difference_m_s": wind_differences(old_winds, new_winds),
        "fate": {"registered": record["fate"]["exit"],
                 "original": sorted({exit_ for exit_ in old_exits.values()}),
                 "candidate": sorted({exit_ for exit_ in new_exits.values()}, key=repr)},
        "final_mass_kg": candidate["mass"][-1], "projection": projection}


def blocked_case(name, reason):
    return {"id": name, "outcome": "BLOCKED", "reason": str(reason), "first_failure": None, "failures": [], "projection": None}


def score(registration, original, candidate, repeats, evidence_level, registration_sha256):
    """One verdict over all registered cases. ``original`` and ``candidate`` map case ids to paths."""
    lanes = registration["scope"]["lanes"]
    ids = [record["id"] for record in registration["cases"]]
    cases = []
    for record in registration["cases"]:
        name = record["id"]
        try:
            for program, table in (("original", original), ("candidate", candidate)):
                require(name in table, f"no {program} result")
                require(not isinstance(table[name], Blocked), f"{program}: {table[name]}")
            cases.append(score_case(record | {"lanes": lanes}, registration["projection_bounds"], original[name], candidate[name]))
        except (KeyError, TypeError, IndexError, ValueError) as error:
            cases.append(blocked_case(name, error if isinstance(error, Blocked) else f"malformed evidence: {error!r}"))
    unknown = sorted((set(original) | set(candidate)) - set(ids))
    outcome = min((case["outcome"] for case in cases), key=OUTCOMES.index)
    reasons = [f"{case['id']}: {case['reason'] or case['first_failure']['check']}" for case in cases if case["outcome"] != "PASS"]
    if unknown:
        outcome = "BLOCKED"
        reasons.append(f"unregistered cases: {unknown}")
    if not (set(repeats) == {"original", "candidate"} and all(value is True for value in repeats.values())):
        outcome = "BLOCKED"
        reasons.append("a repeat is missing or differs")
    projection = "BLOCKED" if any(case["projection"] is None for case in cases) else "PASS" if all(
        row["state"] == "PASS" for case in cases for row in case["projection"].values()) else "FAIL"
    if projection == "FAIL":
        reasons.append("an exported position is outside its projection bound")
    gate = "BLOCKED" if outcome == "BLOCKED" else "PASS" if (outcome, projection) == ("PASS", "PASS") else "FAIL"
    return {
        "schema": SCHEMA, "issue": 446, "registration_sha256": registration_sha256, "evidence_level": evidence_level,
        "gate": gate, "outcome": outcome, "projection": projection, "repeatability": repeats, "reasons": reasons, "cases": cases}


# ----------------------------------------------------------------- repeats


def original_repeats(modes):
    """Pristine, repeated and observed runs must agree in every native value and trace row."""
    native = modes[PRISTINE]["native"]
    return (all(modes[mode]["native"] == native for mode in REPEAT_MODES)
            and modes["trace"]["trace"] == modes["trace-repeat"]["trace"] != [])


def candidate_payload(observation, name):
    """All device words of one case without wall times and process-local handles."""
    case = observation["cases"][name]
    members = {epoch["epoch_seconds"] for step in case["steps"] for epoch in step["sources"]["source_times"]}
    return diagnostics.replay_payload({"target": observation["target"], **case}, len(members))


def candidate_repeats(first, second):
    return all(candidate_payload(first, name) == candidate_payload(second, name) for name in first["cases"]) \
        and set(first["cases"]) == set(second["cases"])
