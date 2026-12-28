#!/usr/bin/env python3
"""Original values of the transport above the boundary layer (#643).

``inputs`` writes the driver input from the registration. ``record`` keeps two equal original runs.
``report`` writes the results of the registered rules. ``check`` repeats all of it for the committed
files, without Docker and without a GPU.

The binary32 replay below only audits the original rows and builds the negative controls. The oracle is
the stored output of the unmodified routines. There is no candidate and no parity verdict here.
"""

import argparse
import json
import math
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vertical_boundaries as boundaries  # noqa: E402
from vertical_boundaries import ROOT, differs, f32, load, probe, require, sha256, text  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/above-pbl-643-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("above_pbl_oracle.f90", "above_pbl_oracle.sh")]
SCHEMA = "flexpart-gpu.above-pbl-report.v1"
DOMAIN = 643
NUMBERS_PER_STEP = 7  # turbulence_mod.f90:75,184 with IFINE 4
METRES_PER_DEGREE = 111200.0
STATE = ("u", "v", "w_over_sigw", "icbt")
ROW = ("z", "x", "y", "u", "v", "w_over_sigw", "sigw_next", "icbt", "idt")


def bits(value):
    return struct.unpack("I", struct.pack("f", value))[0]


def neighbour(value, steps):
    """The binary32 number that is ``steps`` away from a positive value."""
    return struct.unpack("f", struct.pack("I", bits(value) + steps))[0]


def normals(key, address, count):
    values = []
    for block in range((count + 3) // 4):
        words = boundaries.philox([block, *address, DOMAIN], key)
        values += [*boundaries.normals(*words[:2]), *boundaries.normals(*words[2:])]
    return [f32(value) for value in values[:count]]


# --- Prescribed rows -------------------------------------------------------------------------------

def routine_rows(registration):
    section, rows = registration["routine"], []
    for tropopause in map(f32, section["tropopause_m"]):
        for height in section["heights"]:
            z = height["z_m"] if "z_m" in height else neighbour(tropopause + height["offset_m"], height.get("ulp", 0))
            for dt in section["dt_s"]:
                drawn = normals(registration["philox_key"], [len(rows), 65535], 3)
                for kind in section["numbers"]:
                    scale = {"zero": 0.0, "philox": 1.0, "negated": -1.0}[kind]
                    rows.append({"tropopause": tropopause, "height": height["id"], "z": z, "dt": dt,
                                 "branch": height["branch"], "numbers": [scale * value + 0.0 for value in drawn]})
    return rows


def sampling_rows(registration):
    section = registration["sampling"]
    return [{**time, "x": x, "y": y} for time in section["times"] for x, y in section["points"]]


def lanes(registration, case):
    states = registration["excursion"]["start_states"]
    return [{"z": z, "u": f32(row[0]), "v": f32(row[1]), "w_over_sigw": f32(row[2]), "icbt": sign}
            for z, row in zip(case["z0_m"], states["rows"]) for sign in states["signs"]]


def tape(registration, case_index, pair, call):
    return normals(registration["philox_key"], [call, case_index * 64 + pair], registration["excursion"]["tape"])


def input_text(registration):
    rows = routine_rows(registration)
    lines = [str(len(rows))]
    lines += [" ".join(map(text, (row["tropopause"], row["z"], row["dt"], *row["numbers"]))) for row in rows]
    section = registration["sampling"]
    lines.append(f"{text(section['z_m'])} {text(section['number'])}")
    lines += [" ".join(map(text, line)) for field in section["tropopause_m"] for line in field]
    points = sampling_rows(registration)
    lines.append(str(len(points)))
    lines += [f"{row['memind'][0]} {row['memind'][1]} {row['direction']} {row['itime_s']} {text(row['x'])} {text(row['y'])}"
              for row in points]
    section = registration["excursion"]
    regimes = {row["id"]: row for row in section["regimes"]}
    lines.append(f"{len(section['cases'])} {len(section['arms'])} {section['tape']}")
    lines += [f"{arm['id']} {arm['local_step_s']}" for arm in section["arms"]]
    for index, case in enumerate(section["cases"]):
        start, regime = lanes(registration, case), regimes[case["regime"]]
        lines.append(f"{case['id']} {case['direction']} {case['interval_s']} {len(case['h_m'])} {len(start)} {case['arms']} "
                     + " ".join(map(text, (case["tropopause_m"], *case["wind_m_s"], *(regime[key] for key in ("ust", "wst", "oli"))))))
        lines += [f"{text(h)} {text(w)}" for h, w in zip(case["h_m"], case["w_m_s"], strict=True)]
        lines += [" ".join(map(text, (lane["z"], lane["u"], lane["v"], lane["w_over_sigw"]))) + f" {lane['icbt']}" for lane in start]
        lines += [" ".join(map(text, tape(registration, index, pair, call)))
                  for pair in range(len(start) // 2) for call in range(len(case["h_m"]))]
    return "\n".join(lines) + "\n"


# --- Original output -------------------------------------------------------------------------------

def read_original(path):
    result = {"R": [], "S": [], "L": {}, "X": {}, "A": {}}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kind, *fields = line.split()
        if kind in "RS":
            require(int(fields[0]) == len(result[kind]) + 1, f"missing or repeated row: {line}")
            values = [value == "T" if value in "TF" else float(value) for value in fields[1:]]
            row = [f32(value) for value in values[:3]] + [int(values[3])] if kind == "R" else values
            numbers = row
        else:
            case, arm, lane, call, ordinal, elapsed, *values = fields
            key = (case, arm, int(lane), int(call)) + ((int(ordinal),) if kind == "L" else ())
            require(key not in result[kind], f"repeated row: {line}")
            row = {name: int(value) if name in ("icbt", "idt") else float(value) if name in "zxy" else f32(float(value))
                   for name, value in zip(ROW, values, strict=True)}
            row.update(ordinal=int(ordinal), elapsed=int(elapsed))
            result[kind][key] = row
            numbers = row.values()
        require(all(map(math.isfinite, numbers)), f"non-finite original row: {line}")
        if kind in "RS":
            result[kind].append(row)
    return result


# --- Replay of the documented rule -----------------------------------------------------------------

def branch_of(z, tropopause, wrong=None):
    if z < tropopause or (wrong == "inclusive-lower-edge" and z == tropopause):
        return "troposphere"
    upper = f32(tropopause + 1000.0)
    return "transition" if z < upper or (wrong == "inclusive-upper-edge" and z == upper) else "stratosphere"


def replay(constants, z, tropopause, dt, numbers, wrong=None):
    """turbulence_mod.f90:187-227 in binary32; ``wrong`` replaces one part of the rule."""
    dt = 300.0 if wrong == "fixed-step-300" else dt
    trop, strat = f32(f32(2.0 * constants["d_trop_m2_s"]) / dt), f32(f32(2.0 * f32(constants["d_strat_m2_s"])) / dt)
    drift = f32(f32(constants["d_strat_m2_s"]) / 1000.0)
    branch, (first, second, third) = branch_of(z, tropopause, wrong), numbers

    def noise(number, variance):
        return f32(number * f32(math.sqrt(variance)))

    extra = drift if wrong == "drift-everywhere" else 0.0
    if branch == "troposphere":
        vertical = noise(third, strat) if wrong == "vertical-noise-in-troposphere" else 0.0
        return [noise(first, trop), noise(second, trop), f32(vertical + extra)]
    if branch == "stratosphere":
        horizontal = trop if wrong == "horizontal-noise-in-stratosphere" else 0.0
        vertical = noise(third if wrong == "third-number-in-stratosphere" else first, strat)
        return [noise(first, horizontal), noise(second, horizontal), f32(vertical + extra)]
    weight = f32(f32(z - tropopause) / 1000.0)
    if wrong == "reversed-weight":
        weight = f32(1.0 - weight)
    drift = 0.0 if wrong == "no-drift" else drift
    rest = f32(1.0 - weight)
    if wrong == "velocity-mixture":
        return [f32(rest * noise(first, trop)), f32(rest * noise(second, trop)), f32(f32(weight * noise(third, strat)) + drift)]
    return [noise(first, f32(trop * rest)), noise(second, f32(trop * rest)), f32(noise(third, f32(strat * weight)) + drift)]


def outside(registration, row, original, candidate):
    """Whether a candidate leaves the registered rule of section R."""
    rules, constants = registration["candidate_rules"], registration["constants"]
    vertical, horizontal, edge = rules["vertical_velocity"], rules["horizontal_velocity"], rules["upper_edge"]
    if differs(candidate[2], original[2], vertical["absolute_m_s"], vertical["relative"]):
        return True
    if row["height"] in edge["heights"]:
        return any(abs(c * c - o * o) > edge["variance_share"] * number ** 2 * 2.0 * constants["d_trop_m2_s"] / row["dt"]
                   or c * o < 0 for c, o, number in zip(candidate[:2], original[:2], row["numbers"]))
    return any(differs(c, o, horizontal["absolute_m_s"], horizontal["relative"])
               for c, o in zip(candidate[:2], original[:2]))


# --- Audits ----------------------------------------------------------------------------------------

def relative_error(value, reference):
    return 0.0 if value == reference else abs(value - reference) / max(abs(value), abs(reference))


def audit_routine(registration, original):
    rows = routine_rows(registration)
    require(len(original["R"]) == len(rows), "section R is incomplete")
    constants, consumed = registration["constants"], {"troposphere": 2, "transition": 3, "stratosphere": 1}
    counts, equal, largest = {}, 0, 0.0
    for number, (row, (*velocities, used)) in enumerate(zip(rows, original["R"]), 1):
        require(branch_of(row["z"], row["tropopause"]) == row["branch"], f"R {number}: registered branch")
        require(used == consumed[row["branch"]], f"R {number}: number of random numbers")
        expected = replay(constants, row["z"], row["tropopause"], row["dt"], row["numbers"])
        equal += sum(value == other for value, other in zip(velocities, expected))
        largest = max(largest, *map(relative_error, velocities, expected))
        counts[row["branch"]] = counts.get(row["branch"], 0) + 1
    require(largest <= 1e-6, f"section R does not follow the documented rule: {largest}")
    controls = {}
    for wrong in registration["controls"]["ids"]:
        controls[wrong] = sum(outside(registration, row, values[:3], replay(
            constants, row["z"], row["tropopause"], row["dt"], row["numbers"], wrong)) for row, values in zip(rows, original["R"]))
        require(controls[wrong] > 0, f"the candidate rules accept the wrong rule {wrong}")
    return {"rows": counts, "values": 3 * len(rows), "equal_bits": equal, "largest_relative_difference": largest,
            "rejected_rows_of_wrong_rules": controls}


def audit_sampling(registration, original):
    section, rows = registration["sampling"], sampling_rows(registration)
    require(len(original["S"]) == len(rows), "section S is incomplete")
    fields, constants = section["tropopause_m"], registration["constants"]
    drift, matches, largest = f32(f32(constants["d_strat_m2_s"]) / 1000.0), {}, 0.0
    for number, (row, (z, x, y, idt, stopped)) in enumerate(zip(rows, original["S"]), 1):
        require(not stopped and idt == section["dt_s"] and (x, y) == (row["x"], row["y"]), f"S {number}: unexpected state")
        velocity = (z - section["z_m"]) / section["dt_s"] * row["direction"]
        weight = ((velocity - drift) / section["number"]) ** 2 * section["dt_s"] / (2.0 * constants["d_strat_m2_s"])
        read = section["z_m"] - 1000.0 * weight
        first, second = (fields[index - 1] for index in row["memind"])
        i, j = int(row["x"]), int(row["y"])
        fx, fy, ft = row["x"] - i, row["y"] - j, abs(row["itime_s"]) / section["memory_interval_s"]
        rules = {
            "corner of the first field": first[j][i],
            "nearest point": first[math.floor(row["y"] + 0.5)][math.floor(row["x"] + 0.5)],
            "bilinear": sum(first[min(j + b, 2)][min(i + a, 2)] * (fx if a else 1 - fx) * (fy if b else 1 - fy)
                            for a in (0, 1) for b in (0, 1)),
            "second memory field": second[j][i],
            "time interpolation": first[j][i] * (1 - ft) + second[j][i] * ft}
        for name, value in rules.items():
            matches[name] = matches.get(name, 0) + (abs(read - value) <= section["tolerance_m"])
        largest = max(largest, abs(read - rules["corner of the first field"]))
    require(matches["corner of the first field"] == len(rows), f"another tropopause was read: {matches}")
    require(all(matches[name] < len(rows) for name in registration["controls"]["sampling"]), f"a sampling control passed: {matches}")
    return {"rows": len(rows), "matches": matches, "largest_difference_m": largest}


def expected_displacement(registration, case, numbers, before, dt, h, w):
    """advance_mod.f90:366-447: the vertical displacement of the step above the layer."""
    _, _, wp = replay(registration["constants"], f32(before["z"]), f32(case["tropopause_m"]), float(dt), numbers)
    z = before["z"] + f32(f32(f32(f32(w) + wp) * dt) * case["direction"])
    reflected = z < 0.0
    return (min(h, -z) if reflected else z) - before["z"], reflected


def audit_excursion(registration, original):
    section, rule = registration["excursion"], registration["candidate_rules"]["displacement"]
    horizontal_rule = registration["candidate_rules"]["horizontal_velocity"]
    seen, summary, largest = {"L": 0, "X": 0, "A": 0}, {}, {"vertical_m": 0.0, "horizontal_m_s": 0.0}
    carried, reentries, reentry_steps, reflections, ledger = {}, {}, {}, [], 0
    for case_index, case in enumerate(section["cases"]):
        for arm in section["arms"][:case["arms"]]:
            counts = {"in_layer_steps": 0, "exits_inside_interval": 0, "steps_above": {}, "reentries": 0}
            after = {}
            for lane, start in enumerate(lanes(registration, case), 1):
                first_step = arm["local_step_s"] or 1
                state, last_branch = {**start, "x": 1.0, "y": 1.0, "idt": first_step}, None
                for call, (h, w) in enumerate(zip(case["h_m"], case["w_m_s"]), 1):
                    where, key = f"{case['id']} {arm['id']} {lane} {call}", (case["id"], arm["id"], lane, call)
                    require(key in original["A"], f"{where}: missing interval")
                    end, before = original["A"][key], state
                    starts_above = f32(f32(state["z"]) / h) > 1.0
                    steps = end["ordinal"]
                    require(starts_above == (steps == 0), f"{where}: regime at the start")
                    if steps:
                        first = original["L"][(*key, 1)]
                        require(first["elapsed"] == min(state["idt"], case["interval_s"]), f"{where}: carried proposal")
                        if last_branch is not None:
                            counts["reentries"] += 1
                            reentries[last_branch] = reentries.get(last_branch, 0) + 1
                            reentry_steps.setdefault(arm["id"], set()).add(first["elapsed"])
                            last_branch = None
                    ordinals = [ordinal for ordinal in range(1, steps + 1) if (*key, ordinal) in original["L"]]
                    require(not steps or {1, steps} <= set(ordinals), f"{where}: missing local step")
                    require(not arm["local_step_s"] or len(ordinals) == steps, f"{where}: missing local step")
                    seen["L"] += len(ordinals)
                    counts["in_layer_steps"] += steps
                    dt = case["interval_s"] - end["elapsed"]
                    if dt:
                        if steps:
                            require(key in original["X"], f"{where}: missing exit state")
                            before = original["X"][key]
                            require(f32(before["z"]) > h and before["elapsed"] == end["elapsed"], f"{where}: exit state")
                            seen["X"] += 1
                            counts["exits_inside_interval"] += 1
                        require([bits(before[name]) if name != "icbt" else before[name] for name in STATE]
                                == [bits(end[name]) if name != "icbt" else end[name] for name in STATE],
                                f"{where}: the step above the layer changed the turbulent state")
                        require(end["idt"] == dt, f"{where}: proposal after the step above the layer")
                        numbers = tape(registration, case_index, (lane - 1) // 2, call - 1)
                        numbers = [numbers[(NUMBERS_PER_STEP * steps + offset) % len(numbers)] for offset in range(3)]
                        branch = branch_of(f32(before["z"]), f32(case["tropopause_m"]))
                        expected, reflected = expected_displacement(registration, case, numbers, before, dt, float(h), w)
                        observed = end["z"] - before["z"]
                        require(not differs(observed, expected, rule["absolute_m"], rule["relative"]), f"{where}: displacement")
                        largest["vertical_m"] = max(largest["vertical_m"], abs(observed - expected))
                        if reflected:
                            reflections.append(end["z"])
                        if starts_above:
                            # With local steps before it, windalign (advance_mod.f90:273) mixes both parts.
                            velocity = replay(registration["constants"], f32(before["z"]), f32(case["tropopause_m"]), float(dt), numbers)
                            scale = METRES_PER_DEGREE / dt * case["direction"]
                            moved = ((end["x"] - before["x"]) * scale * math.cos(math.radians(before["y"])), (end["y"] - before["y"]) * scale)
                            for value, turbulent, mean in zip(moved, velocity, case["wind_m_s"]):
                                require(not differs(value, turbulent + mean, horizontal_rule["absolute_m_s"], horizontal_rule["relative"]),
                                        f"{where}: horizontal displacement")
                                largest["horizontal_m_s"] = max(largest["horizontal_m_s"], abs(value - turbulent - mean))
                        counts["steps_above"][branch] = counts["steps_above"].get(branch, 0) + 1
                        carried.setdefault(branch, set()).add(before["icbt"])
                        last_branch = branch
                    seen["A"] += 1
                    ledger += case["interval_s"]
                    after[lane, call] = (starts_above, end)
                    state = end
            audit_pairs(case, arm, after, original)
            summary[f"{case['id']} {arm['id']}"] = counts
    require(all(seen[kind] == len(original[kind]) for kind in seen), "unexpected original rows")
    audit_coverage(section, summary, carried, reentries)
    return {"rows": seen, "particle_seconds": ledger, "largest_difference": largest, "cases": summary,
            "sign_states_carried": {name: sorted(values) for name, values in sorted(carried.items())},
            "reentries_after": dict(sorted(reentries.items())),
            "first_local_step_after_reentry_s": {name: sorted(values) for name, values in reentry_steps.items()},
            "heights_after_ground_reflection_m": sorted(set(reflections))}


def audit_pairs(case, arm, after, original):
    """Lanes that differ only in the sign: equal above the layer, different after the first local step."""
    for lane in range(1, 2 * len(case["z0_m"]), 2):
        for call in range(1, len(case["h_m"]) + 1):
            (above, one), (other_above, other) = after[lane, call], after[lane + 1, call]
            if above and other_above:
                require(all(one[name] == other[name] for name in ("z", "x", "y", "u", "v", "w_over_sigw"))
                        and one["icbt"] == -other["icbt"], f"{case['id']} {arm['id']} {lane} {call}: the sign acts above the layer")
                continue
            require(not above and not other_above, f"{case['id']} {arm['id']} {lane} {call}: the pair separated early")
            steps = [original["L"][case["id"], arm["id"], number, call, 1] for number in (lane, lane + 1)]
            require(steps[0]["w_over_sigw"] != steps[1]["w_over_sigw"] and steps[0]["u"] == steps[1]["u"],
                    f"{case['id']} {arm['id']} {lane} {call}: the carried sign has no effect")
            break


def audit_coverage(section, summary, carried, reentries):
    branches = {"troposphere", "transition", "stratosphere"}
    for arm in section["arms"]:
        found = {branch for name, row in summary.items() if name.endswith(f" {arm['id']}") for branch in row["steps_above"]}
        require(found == branches, f"{arm['id']}: branches {found}")
        if arm["id"] != "F300":
            for case in ("wind-exit", "wind-exit-backward"):
                require(summary[f"{case} {arm['id']}"]["exits_inside_interval"] > 0, f"{case} {arm['id']}: no exit inside an interval")
    require(carried.keys() == branches and all(values == {1, -1} for values in carried.values()), f"carried signs: {carried}")
    require(reentries.keys() == branches, f"re-entries: {reentries}")


def report():
    registration, original = load(FIXTURE / "registration.json"), read_original(FIXTURE / "output.txt")
    return {"schema": SCHEMA, "claim": "Original values and their registered rules. No candidate and no parity verdict.",
            "routine": audit_routine(registration, original), "sampling": audit_sampling(registration, original),
            "excursion": audit_excursion(registration, original)}


def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    require(len(runs) == 2 and len({sha256(run / "output.txt") for run in runs}) == 1,
            "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    files = [*SOURCES, *(FIXTURE / name for name in ("registration.json", "input.txt", "output.txt"))]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.above-pbl-oracle.v1",
        "claim": "Output of unmodified routines with prescribed fields and random numbers. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs),
        "driver_executable_sha256": [(run / "executable.sha256").read_text(encoding="utf-8").split()[0] for run in runs],
        "view": view, "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in files}})


def check():
    registration = load(FIXTURE / "registration.json")
    require((FIXTURE / "input.txt").read_bytes() == input_text(registration).encode(), "input.txt is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    result = report()
    require(boundaries.matches(load(FIXTURE / "report.json"), json.loads(json.dumps(boundaries.rounded(result)))), "report.json is stale")
    rows = result["excursion"]["rows"]
    print(f"above-PBL originals: {len(routine_rows(registration))} direct rows, {result['sampling']['rows']} sampling rows, "
          f"{rows['A']} intervals with {rows['X']} exits inside an interval")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("inputs")
    action = sub.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    sub.add_parser("report")
    sub.add_parser("check")
    args = parser.parse_args()
    try:
        if args.action == "inputs":
            (FIXTURE / "input.txt").write_bytes(input_text(load(FIXTURE / "registration.json")).encode())
        elif args.action == "record":
            record(args.view, args.runs)
        elif args.action == "report":
            (FIXTURE / "report.json").write_bytes((json.dumps(boundaries.rounded(report()), indent=1) + "\n").encode())
        else:
            check()
    except (ValueError, KeyError, TypeError, OSError) as error:
        sys.exit(f"above-PBL originals failed: {type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
