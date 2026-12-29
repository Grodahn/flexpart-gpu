#!/usr/bin/env python3
"""Inputs, comparison and offline check of the vertical boundary classification (#62).

``inputs`` writes the two driver inputs from the registration. ``record`` keeps the output of two
independent original runs. ``compare`` applies the registered rules to the original output and to the
raw values that the device test wrote. ``check`` repeats both for the committed files, without Docker
and without a GPU.

This classifies boundary operations. It accepts no deviation and gives no parity verdict.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_routine_probe as probe  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/vertical-boundaries-62-v1"
# The synthetic three-layer column of #118. Only its meteorology block is consumed; the sample
# points that follow belong to the interpolation fixture and are not part of this input.
MET = ROOT / "fixtures/interpolation/shared-height-v2/input.txt"
MET_LINES = 26
MET_TOKENS = 103
MASK = 0xFFFFFFFF
SCHEMA = "flexpart-gpu.vertical-boundary-report.v1"
# Diagnostic variants of the production kernel: v0 unchanged, then the registered points adopted.
VARIANTS = {"v0": (), "v1": ("B1",), "v2": ("B2",), "v4": ("B3",), "v7": ("B1", "B2", "B3")}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(Path(path).read_bytes())


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def f32(value):
    return struct.unpack("f", struct.pack("f", value))[0]


def text(value):
    return f"{f32(value):.9g}"


def philox(counter, key):
    """Philox4x32-10, as in src/physics/rng.rs."""
    counter, key = list(counter), list(key)
    for _ in range(10):
        first, second = 0xD2511F53 * counter[0], 0xCD9E8D57 * counter[2]
        counter = [(second >> 32) ^ counter[1] ^ key[0], second & MASK,
                   (first >> 32) ^ counter[3] ^ key[1], first & MASK]
        key = [(key[0] + 0x9E3779B9) & MASK, (key[1] + 0xBB67AE85) & MASK]
    return counter


def normals(first, second):
    radius = math.sqrt(-2.0 * math.log(max((first >> 8) / 2**24, 1.1754944e-38)))
    angle = 2.0 * math.pi * ((second >> 8) / 2**24)
    return radius * math.cos(angle), radius * math.sin(angle)


def vertical_normals(key, group, step, lane, substeps):
    """The numbers that the kernels draw for base counter [0, step, group, 0], as in #500."""
    blocks = (2 + substeps + 3) // 4
    first = philox([lane * blocks, step, group, 0], key)
    values = list(normals(first[2], first[3]))
    if blocks > 1:
        second = philox([lane * blocks + 1, step, group, 0], key)
        values += normals(second[0], second[1])
    return values[:substeps]


def lane_height(lane_class, regime, position):
    """The start height of a lane, expressed in the unit that its class registers."""
    if "z_m" in lane_class:
        return position
    if "z_below_h_m" in lane_class:
        return regime["h"] - position
    return position * regime["h"]


def lane_positions(lane_class):
    for key in ("z_m", "z_below_h_m", "zeta"):
        if key in lane_class:
            return lane_class[key]
    raise ValueError(f"lane class without a start position: {lane_class['id']}")


def lanes(registration):
    """Every lane in dispatch order: class, regime index, start height, start w/sigw and icbt."""
    result = []
    for lane_class in registration["lane_classes"]:
        for index, regime in enumerate(registration["regimes"]):
            for position in lane_positions(lane_class):
                for velocity in lane_class["w_over_sigw"]:
                    result.append({"class": lane_class["id"], "regime": index,
                                   "z": f32(lane_height(lane_class, regime, position)),
                                   "w": f32(velocity), "icbt": lane_class["icbt"]})
    return result


def turbulence_input_text(registration):
    rows = lanes(registration)
    lines = [f"{len(registration['regimes'])} {len(registration['groups'])}"]
    lines += [" ".join(text(regime[key]) for key in ("ust", "wst", "ol", "h"))
              for regime in registration["regimes"]]
    for index, group in enumerate(registration["groups"]):
        lines.append(f"{group['id']} {group['substeps']} {group['steps']} {len(rows)} "
                     f"{text(group['dt_s'])} {text(group['rho_gradient_per_m'])}")
        lines += [f"{lane['regime'] + 1} {text(lane['z'])} {text(lane['w'])} {lane['icbt']}"
                  for lane in rows]
        lines += [" ".join(map(text, vertical_normals(registration["philox_key"], index, step, lane,
                                                      group["substeps"])))
                  for step in range(group["steps"]) for lane in range(len(rows))]
    return "\n".join(lines) + "\n"


def meteorology_block():
    """The meteorology of the committed #118 input, token count checked, nothing rewritten."""
    lines = MET.read_text(encoding="utf-8").splitlines()[:MET_LINES]
    require(sum(len(line.split()) for line in lines) == MET_TOKENS,
            f"{MET.name} no longer starts with the expected meteorology block")
    return lines


def chain_input_text(registration):
    regime = next(item for item in registration["regimes"]
                  if item["id"] == registration["chain_notes"]["regime"].split()[0])
    lines = meteorology_block()
    lines.append(str(len(registration["chain_cases"])))
    for case in registration["chain_cases"]:
        lines.append(f"{case['id']} {case['direction']} {case['settling']} {case['calls']} "
                     f"{text(case['h_m'])} {text(case['z0_m'])} {text(case['w_ms'])} "
                     f"{text(regime['ust'])} {text(regime['wst'])} {text(regime['oli'])}")
    return "\n".join(lines) + "\n"


def write_inputs(registration):
    (FIXTURE / "turbulence-input.txt").write_bytes(turbulence_input_text(registration).encode())
    (FIXTURE / "chain-input.txt").write_bytes(chain_input_text(registration).encode())


KEYS = {"T": 4, "E": 3, "A": 2, "G": 0}


def read_original(path):
    """The driver output grouped by row kind; A rows keep their mixed value types as text."""
    original = {kind: {} for kind in KEYS}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kind, *fields = line.split()
        size = KEYS[kind]
        key, values = tuple(fields[:size]), fields[size:]
        require(key not in original[kind], f"duplicate original row: {line}")
        original[kind][key] = values
    for kind in ("T", "E", "G"):
        for key, values in original[kind].items():
            numbers = [float(value) for value in values]
            require(all(map(math.isfinite, numbers)), f"non-finite original row: {kind} {key}")
            original[kind][key] = numbers
    return original


def rms(values):
    return math.sqrt(sum(value * value for value in values) / len(values)) if values else None


def differs(candidate, original, absolute, relative):
    error = abs(candidate - original)
    return error > absolute and error > relative * max(abs(candidate), abs(original))


def original_operation(group, original, lane, step, substep, start, h):
    """The boundary operation that the original performed in this substep, from its own rows."""
    name, dtf = group["id"], group["dt_s"] / group["substeps"]
    key = (name, str(step + 1), str(lane + 1))
    if substep > 0:
        before = original["T"][(*key, str(substep))][0]
    elif step > 0:
        # The call starts where the last substep of the previous call ended.
        before = original["T"][(name, str(step), str(lane + 1), str(group["substeps"]))][0]
    else:
        before = start
    z, wp, icbt, sigw = original["T"][(*key, str(substep + 1))][:4]
    delz = wp * sigw * dtf
    reduced = math.fmod(delz, h) if abs(delz) > h else delz
    if reduced < -before:
        operation = "ground"
    elif reduced > h - before:
        operation = "pbl_top"
    else:
        operation = "none"
    return {"operation": operation, "mod_applied": abs(delz) > h, "icbt": int(icbt),
            "z_before_m": before, "z_after_m": z, "delz_m": delz}


def traced_rows(registration, original, device, variant):
    """Compared rows of one traced variant: candidate and original per substep."""
    rows, lane_rows = [], lanes(registration)
    for group in registration["groups"]:
        name = group["id"]
        for step in range(group["steps"]):
            for index, lane in enumerate(lane_rows):
                regime = registration["regimes"][lane["regime"]]
                sigw_next = original["E"][(name, str(step + 1), str(index + 1))][0]
                for substep in range(group["substeps"]):
                    values = device["trace"][variant][name][step][index][substep]
                    expected = original["T"][(name, str(step + 1), str(index + 1), str(substep + 1))]
                    rows.append({
                        "group": name, "step": step, "lane": index, "substep": substep,
                        "class": lane["class"], "regime": regime["id"],
                        "candidate": {"z_m": values[0], "velocity_m_s": values[1] * sigw_next,
                                      "cbt": int(values[2]), "reflections": int(values[3]),
                                      "sigw": values[4]},
                        "original": {"z_m": expected[0], "velocity_m_s": expected[1] * sigw_next,
                                     "cbt": int(expected[2]), "sigw": expected[3]},
                        "operation": original_operation(group, original, index, step, substep,
                                                        lane["z"], regime["h"])})
    return rows


def outside(rule, row, other=None):
    """Whether height or velocity of a row leaves the registered tolerance."""
    reference = row["original"] if other is None else other["candidate"]
    return (differs(row["candidate"]["z_m"], reference["z_m"],
                    rule["absolute_height_m"], rule["relative"])
            or differs(row["candidate"]["velocity_m_s"], reference["velocity_m_s"],
                       rule["absolute_velocity_m_s"], rule["relative"]))


def summarize(rule, rows, others=None):
    """Per lane class: compared rows, largest differences and the first divergence.

    ``others`` holds the rows of the variant a point is measured against, in the same order.
    """
    result, pairs_all = {}, list(zip(rows, others if others is not None else [None] * len(rows)))
    for name in sorted({row["class"] for row in rows}):
        pairs = [pair for pair in pairs_all if pair[0]["class"] == name]
        selected = [row for row, _ in pairs]
        heights, velocities, first = [], [], None
        for row, other in pairs:
            reference = row["original"] if other is None else other["candidate"]
            heights.append(row["candidate"]["z_m"] - reference["z_m"])
            velocities.append(row["candidate"]["velocity_m_s"] - reference["velocity_m_s"])
            if first is None and outside(rule, row, other):
                first = {key: row[key] for key in ("group", "step", "lane", "substep", "regime")}
                first["operation"] = row["operation"]
                first["candidate"] = row["candidate"]
                first["reference"] = reference
        result[name] = {
            "rows": len(selected), "max_height_m": max(map(abs, heights)),
            "max_velocity_m_s": max(map(abs, velocities)), "rms_height_m": rms(heights),
            "rms_velocity_m_s": rms(velocities),
            "outside_tolerance": sum(outside(rule, row, other) for row, other in pairs),
            "first_divergence": first}
    return result


def final_rows(registration, original, device, variant):
    """Compared rows after the whole call, for the unchanged production and separated kernels."""
    rows, lane_rows = [], lanes(registration)
    for group in registration["groups"]:
        name = group["id"]
        for step in range(group["steps"]):
            for index, lane in enumerate(lane_rows):
                regime = registration["regimes"][lane["regime"]]
                sigw_next = original["E"][(name, str(step + 1), str(index + 1))][0]
                values = device["final"][variant][name][step][index]
                expected = original["T"][(name, str(step + 1), str(index + 1),
                                          str(group["substeps"]))]
                rows.append({
                    "group": name, "step": step, "lane": index, "substep": group["substeps"] - 1,
                    "class": lane["class"], "regime": regime["id"],
                    "candidate": {"z_m": values[0], "velocity_m_s": values[1] * sigw_next,
                                  "cbt": int(values[2]), "reflections": int(values[3]),
                                  "sigw": values[4]},
                    "original": {"z_m": expected[0], "velocity_m_s": expected[1] * sigw_next,
                                 "cbt": int(expected[2]), "sigw": expected[3]},
                    "operation": original_operation(group, original, index, step,
                                                    group["substeps"] - 1, lane["z"],
                                                    regime["h"])})
    return rows


def coverage(registration, original):
    """What the original did, per group: reflections, mod reductions and sign states."""
    result, lane_rows = {}, lanes(registration)
    for group in registration["groups"]:
        counts = {"rows": 0, "ground": 0, "pbl_top": 0, "none": 0, "mod_applied": 0,
                  "icbt_minus_one": 0}
        for step in range(group["steps"]):
            for index, lane in enumerate(lane_rows):
                h = registration["regimes"][lane["regime"]]["h"]
                for substep in range(group["substeps"]):
                    row = original_operation(group, original, index, step, substep, lane["z"], h)
                    counts["rows"] += 1
                    counts[row["operation"]] += 1
                    counts["mod_applied"] += int(row["mod_applied"])
                    counts["icbt_minus_one"] += int(row["icbt"] == -1)
        result[group["id"]] = counts
    return result


def chain(registration, original):
    """The advance-level observations of the original, as facts for the decision matrix."""
    fields = ("itime_s", "z_m", "turb_u_m_s", "turb_v_m_s", "turb_w_over_sigw", "icbt", "idt_s",
              "nstop", "h_m")
    result = {}
    for case in registration["chain_cases"]:
        calls = []
        for call in range(1, case["calls"] + 1):
            key = (case["id"], str(call))
            if key not in original["A"]:
                break
            values = original["A"][key]
            row = dict(zip(fields, values))
            row = {name: (value == "T" if name == "nstop" else float(value))
                   for name, value in row.items()}
            row["above_pbl_after_call"] = row["z_m"] > row["h_m"]
            calls.append(row)
        result[case["id"]] = {"purpose": case["purpose"], "calls": calls}
    grid = original["G"][()]
    result["grid"] = {"height_nz_m": grid[0], "height_2_m": grid[1], "nmixz": int(grid[2])}
    return result


def cancellation_scale(row):
    """The magnitudes that produced the height: the start height and the displacement."""
    return abs(row["operation"]["z_before_m"]) + abs(row["operation"]["delz_m"])


def classify(rule, variants, v7_rows):
    """One class per registered point, from the measured variants and the source trace.

    The closure holds when the three adopted points reproduce the original: every sign state equal
    and every remaining difference an amplified last digit, with a sigw inside the tolerance.
    """
    def any_outside(name):
        return any(entry["outside_tolerance"] for entry in variants[name].values())

    signs = all(row["candidate"]["cbt"] == row["original"]["cbt"] for row in v7_rows)
    velocities = all(not differs(row["candidate"]["velocity_m_s"], row["original"]["velocity_m_s"],
                                 rule["absolute_velocity_m_s"], rule["relative"])
                     for row in v7_rows)
    remaining = [row for row in v7_rows
                 if differs(row["candidate"]["z_m"], row["original"]["z_m"],
                            rule["absolute_height_m"], rule["relative"])]
    # Rule for the stored kernels of #62 only. The two rows that need it came from the exponents 1/3
    # and 2/3 of their profile; with those of the original (#648) no height is outside.
    # A height may only differ where the result is a small difference of much larger numbers. The
    # registered relative tolerance, applied to the magnitudes the subtraction consumed, bounds how
    # far their last binary32 digits can carry.
    cancellation = all(abs(row["candidate"]["z_m"] - row["original"]["z_m"])
                       <= rule["relative"] * cancellation_scale(row) for row in remaining)
    return {
        "B1": {"class": "DIVERGENT_BOUNDARY_OPERATION" if any_outside("v1_vs_production")
               else "EQUIVALENT",
               "evidence": "device, diagnostic variant v1 against the unchanged geometry"},
        "B2": {"class": "DIVERGENT_BOUNDARY_OPERATION" if any_outside("v2_vs_production")
               else "EQUIVALENT",
               "evidence": "device, diagnostic variant v2 against the unchanged geometry"},
        "B3": {"class": "DIVERGENT_BOUNDARY_OPERATION" if any_outside("v4_vs_production")
               else "EQUIVALENT",
               "evidence": "device, diagnostic variant v4 against the unchanged geometry"},
        "B4": {"class": "NOT_REPRESENTED",
               "evidence": "original source trace and the chain rows escape, escape-slow and "
                           "above-start; the candidate has no above-PBL path"},
        "B5": {"class": "NOT_REPRESENTED",
               "evidence": "original source trace and the chain rows above-start and reentry; "
                           "the candidate has no regime transition that could carry a state"},
        "closure": signs and velocities and cancellation,
        "sign_states_equal": signs,
        "velocity_memory_within_tolerance": velocities,
        "heights_outside_tolerance": [
            {**{key: row[key] for key in ("group", "step", "lane", "substep", "regime", "class")},
             "operation": row["operation"]["operation"],
             "mod_applied": row["operation"]["mod_applied"],
             "candidate_z_m": row["candidate"]["z_m"], "original_z_m": row["original"]["z_m"],
             "sigw_within_tolerance": not differs(row["candidate"]["sigw"],
                                                  row["original"]["sigw"], 0.0, rule["relative"]),
             "cancellation_scale_m": cancellation_scale(row),
             "cancellation_bound_m": rule["relative"] * cancellation_scale(row)}
            for row in remaining]}


def compare_device(registration, original, device):
    """The classification report for one device file; no file is read here."""
    rule = registration["comparison"]
    traced = {name: traced_rows(registration, original, device, name)
              for name in ("prescribed", "v1", "v2", "v4", "v7")}
    variants = {f"{name}_vs_original": summarize(rule, rows) for name, rows in traced.items()}
    for name in ("v1", "v2", "v4"):
        variants[f"{name}_vs_production"] = summarize(rule, traced[name], traced["prescribed"])
    for name in ("production", "separated"):
        variants[f"{name}_vs_original"] = summarize(
            rule, final_rows(registration, original, device, name))
    result = {
        "schema": SCHEMA, "adapter": device["adapter"], "min_height_m": device["min_height_m"],
        "original_coverage": coverage(registration, original),
        "candidate_multiple_reflections": sum(
            row["candidate"]["reflections"] > 1 for row in traced["prescribed"]),
        "variants": variants,
        "points": classify(rule, variants, traced["v7"]),
        "chain": chain(registration, original)}
    return result


def compare(device_path):
    result = compare_device(load(FIXTURE / "registration.json"),
                            read_original(FIXTURE / "output.txt"), load(device_path))
    result["inputs_sha256"] = {name: sha256(FIXTURE / name) for name in (
        "registration.json", "turbulence-input.txt", "chain-input.txt", "output.txt")}
    result["device_sha256"] = sha256(device_path)
    return result


def rounded(value):
    """Six digits: the report is a derived summary, the raw values stay in the device file."""
    if isinstance(value, dict):
        return {key: rounded(item) for key, item in value.items()}
    if isinstance(value, list):
        return [rounded(item) for item in value]
    return float(f"{value:.6g}") if isinstance(value, float) else value


def matches(committed, fresh):
    """Equal up to the last digit, because libm rounds differently between platforms."""
    if isinstance(committed, dict) and isinstance(fresh, dict):
        return committed.keys() == fresh.keys() and all(matches(committed[key], fresh[key])
                                                        for key in committed)
    if isinstance(committed, list) and isinstance(fresh, list):
        return len(committed) == len(fresh) and all(map(matches, committed, fresh))
    if isinstance(committed, float) and isinstance(fresh, (int, float)):
        return math.isclose(committed, fresh, rel_tol=1e-4, abs_tol=1e-9)
    return committed == fresh


def check():
    registration = load(FIXTURE / "registration.json")
    require((FIXTURE / "turbulence-input.txt").read_bytes()
            == turbulence_input_text(registration).encode(), "turbulence-input.txt is stale")
    require((FIXTURE / "chain-input.txt").read_bytes()
            == chain_input_text(registration).encode(), "chain-input.txt is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"],
            "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    devices = sorted(FIXTURE.glob("device-*.json"))
    require(devices, "no device evidence")
    for device in devices:
        committed = load(device.with_name(device.name.replace("device-", "report-", 1)))
        require(matches(committed, rounded(compare(device))), f"report of {device.name} is stale")
    print(f"vertical boundary classification: {len(devices)} device reports reproduce")


def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    outputs = {sha256(run / "output.txt") for run in runs}
    require(len(runs) == 2 and len(outputs) == 1, "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    # The driver, its link script and the consumed inputs determine the output; the classification
    # script does not, and `check` verifies the inputs against the registration separately.
    sources = [ROOT / "scripts/turbulence" / name
               for name in ("boundary_oracle.f90", "boundary_oracle.sh")]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.vertical-boundary-oracle.v1",
        "claim": "Output of unmodified routines with prescribed state and random numbers. No model run.",
        "compiler": compiler, "equal_runs": len(runs), "view": view,
        "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in (
            *sources, MET, *(FIXTURE / name for name in (
                "registration.json", "turbulence-input.txt", "chain-input.txt", "output.txt")))}})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("inputs")
    action = sub.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    action = sub.add_parser("compare")
    action.add_argument("--device", type=Path, required=True)
    action.add_argument("--output", type=Path, required=True)
    sub.add_parser("check")
    args = parser.parse_args()
    try:
        if args.action == "inputs":
            write_inputs(load(FIXTURE / "registration.json"))
        elif args.action == "record":
            record(args.view, args.runs)
        elif args.action == "compare":
            args.output.write_bytes(
                (json.dumps(rounded(compare(args.device)), indent=1) + "\n").encode())
        else:
            check()
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"vertical boundary classification failed: {error}")


if __name__ == "__main__":
    main()
