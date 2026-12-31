#!/usr/bin/env python3
"""Inputs, comparison and offline check of the vertical substep attribution (#500).

``inputs`` writes the driver input from the registration. ``compare`` applies the registered rules
to the original output and to the raw values that the device test of revision b7bba46e wrote. ``check``
repeats both for the committed files, without Docker and without a GPU.

This classifies differences. It accepts none and gives no parity verdict.
"""

import argparse
import hashlib
from itertools import product
import json
import math
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_routine_probe as probe  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/substep-500-v1"
POINTS = ("P1", "P2", "P3", "P4")
FULL = 15
COLUMNS = {"H": ("z", "zeta", "sigu", "sigv", "sigw", "dsigwdz", "tlu", "tlv", "tlw"),
           "S": ("z", "zeta", "sigw", "dsigwdz", "tlw")}
MASK = 0xFFFFFFFF
SCHEMA = "flexpart-gpu.turbulence-substep-report.v1"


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


def vertical_normals(key, group, step, lane, substeps, normals=normals):
    """The numbers of base counter [0, step, group, 0]. The kernels limit them since #739 (`normal_limit.py`)."""
    blocks = (2 + substeps + 3) // 4
    first = philox([lane * blocks, step, group, 0], key)
    values = list(normals(first[2], first[3]))
    if blocks > 1:
        second = philox([lane * blocks + 1, step, group, 0], key)
        values += normals(second[0], second[1])
    return values[:substeps]


def cases(registration, normals=normals):
    """Lanes and random numbers of every group, in dispatch order."""
    result = []
    for index, group in enumerate(registration["groups"]):
        starts = [(regime, f32(zeta * registration["regimes"][regime]["h"]))
                  for regime in range(len(registration["regimes"])) for zeta in registration["start_zeta"]]
        if group["noise"] == "two_level":
            # Half fraction of a 2^5 design: all moments up to order four are exact for +-1 variables.
            design = [(*signs, math.prod(signs)) for signs in product((-1.0, 1.0), repeat=group["substeps"])]
            lanes = [(regime, z, row[0]) for regime, z in starts for row in design]
            noise = [[row[1:] for _ in starts for row in design]]
        else:
            lanes = [(regime, z, w) for regime, z in starts for w in registration["philox_start_w_over_sigw"]]
            noise = [[vertical_normals(registration["philox_key"], index, step, lane, group["substeps"], normals)
                      for lane in range(len(lanes))] for step in range(group["steps"])]
        result.append((group, lanes, noise))
    return result


def input_text(registration, normals=normals):
    groups = cases(registration, normals)
    lines = [f"{len(registration['regimes'])} {len(registration['profile_zeta'])} {len(groups)}"]
    lines += [" ".join(text(regime[key]) for key in ("ust", "wst", "ol", "h")) for regime in registration["regimes"]]
    lines.append(" ".join(map(text, registration["profile_zeta"])))
    for group, lanes, noise in groups:
        lines.append(f"{group['id']} {group['substeps']} {group['steps']} {len(lanes)} "
                     f"{text(group['dt_s'])} {text(group['rho_gradient_per_m'])}")
        lines += [f"{regime + 1} {text(z)} {text(w)}" for regime, z, w in lanes]
        lines += [" ".join(map(text, values)) for step in noise for values in step]
    return "\n".join(lines) + "\n"


def read_original(path):
    original = {"H": {}, "S": {}, "I": {}, "T": {}, "E": {}}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kind, *fields = line.split()
        size = {"H": 2, "S": 2, "I": 2, "T": 4, "E": 3}[kind]
        key, values = tuple(fields[:size]), [float(value) for value in fields[size:]]
        require(key not in original[kind] and all(map(math.isfinite, values)), f"bad original row: {line}")
        original[kind][key] = values
    return original


def sigma_w(regime, z):
    """sigw in f64, only to form the analytic derivative of property S1 and S2."""
    ust, wst, ol, h = (regime[key] for key in ("ust", "wst", "ol", "h"))
    zeta = z / h
    if h / abs(ol) < 1:
        return 1.3 * ust * math.exp(-2e-4 * z / ust) + 1e-2
    if ol < 0:
        return math.sqrt(1.2 * wst**2 * (1 - 0.9 * zeta) * zeta**0.66666 + (1.8 - 1.4 * zeta) * ust**2) + 1e-2
    return 1e-2 + 1.3 * ust * (1 - zeta)


def slope(regime, z):
    step = 1e-4 * regime["h"]
    return (sigma_w(regime, z + step) - sigma_w(regime, z - step)) / (2 * step)


def rms(values):
    return math.sqrt(sum(value * value for value in values) / len(values)) if values else None


def differs(candidate, original, rule):
    error = abs(candidate - original)
    return error > rule["absolute_m_s"] and error > rule["relative"] * max(abs(candidate), abs(original))


def observations(registration, original, device):
    """Compared rows: original and every variant, per group, up to the last step without reflection."""
    rows = {}
    for group, lanes, _ in cases(registration):
        name, dtf, kept, excluded = group["id"], group["dt_s"] / group["substeps"], [], 0
        for lane, (regime, start, _) in enumerate(lanes):
            height = registration["regimes"][regime]["h"]
            for step in range(group["steps"]):
                trace = [original["T"][name, str(step + 1), str(lane + 1), str(sub + 1)]
                         for sub in range(group["substeps"])]
                if any(icbt != 1 or abs(wp * sigw * dtf) > height for _, wp, icbt, sigw, _, _ in trace):
                    excluded += 1
                    break
                elapsed = (step + 1) * group["dt_s"]
                sigw_next = original["E"][name, str(step + 1), str(lane + 1)][0]
                values = {}
                for variant, steps in device["groups"][name].items():
                    z, w = steps[step][lane][:2]
                    normalized = variant.startswith("v") and int(variant[1:]) & 8
                    values[variant] = ((z - start) / elapsed, w * sigw_next if normalized else w)
                kept.append({"regime": regime, "step": step, "lane": lane, "start": start,
                             "original": ((trace[-1][0] - start) / elapsed, trace[-1][1] * sigw_next),
                             "device": values})
        rows[name] = {"rows": kept, "lanes": len(lanes), "excluded": excluded}
    return rows


def summary(registration, rows, first, second):
    """Difference first - second over the compared rows of one group."""
    rule, result = registration["comparison"], {}
    for column, quantity in enumerate(("displacement_velocity", "velocity_memory")):
        pairs = [(row["original"] if first == "original" else row["device"][first],
                  row["original"] if second == "original" else row["device"][second], row["original"]) for row in rows]
        delta = [a[column] - b[column] for a, b, _ in pairs]
        scale = rms([o[column] for _, _, o in pairs])
        result[quantity] = {"max_abs_m_s": max(map(abs, delta)), "rms_m_s": rms(delta),
                            "rms_relative_to_original": rms(delta) / scale,
                            "outside_tolerance": sum(differs(a[column], b[column], rule) for a, b, _ in pairs)}
    return result


def drift(registration, rows):
    """Property S2 for the original and every variant, per regime."""
    result = {}
    for index, regime in enumerate(registration["regimes"]):
        selected = [row for row in rows if row["regime"] == index]
        starts = sorted({row["start"] for row in selected})
        expected = {z: 2 * sigma_w(regime, z) * slope(regime, z) for z in starts}
        duration = next(group["dt_s"] for group in registration["groups"] if group["id"] == "drift")

        def mean(name, z):
            values = [(row["original"] if name == "original" else row["device"][name])[1]
                      for row in selected if row["start"] == z]
            return sum(values) / len(values) / duration

        names = ["original", *selected[0]["device"]]
        result[regime["id"]] = {
            "expected_m_s2": [expected[z] for z in starts],
            "mean_m_s2": {name: [mean(name, z) for z in starts] for name in ("original", "v0", "v15")},
            "deviation": {name: sum(abs(mean(name, z) - expected[z]) for z in starts)
                          / sum(map(abs, expected.values())) for name in names}}
    return result


def profile(registration, original, device):
    """Production profile and property S1; device rows are [regime][height]."""
    rule, result = registration["comparison"]["profile"], {}

    def worst(kind, columns, values):
        errors, outside = [], []
        for (regime, height), row in original[kind].items():
            for column, candidate in zip(columns, values[int(regime) - 1][int(height) - 1]):
                error = abs(candidate - row[column])
                relative = error / max(abs(candidate), abs(row[column])) if error > rule["absolute"] else 0.0
                name = registration["regimes"][int(regime) - 1]["id"]
                errors.append((relative, name))
                if relative > rule["relative"]:
                    outside.append({"regime": name, "z_m": row[0], "column": COLUMNS[kind][column],
                                    "original": row[column], "candidate": candidate})
        return {"max_relative_difference": {
            regime["id"]: max(e for e, name in errors if name == regime["id"])
            for regime in registration["regimes"]}, "outside_tolerance": outside}

    for name, kind, columns in (("hanna", "H", range(2, 9)), ("hanna_short", "S", range(2, 5)),
                                ("hanna_short_P1", "S", range(2, 5))):
        result[name] = worst(kind, columns, device["profile"][name])
    s1 = {}
    for index, regime in enumerate(registration["regimes"]):
        def deviation(value):
            return max(abs(value(j) / slope(regime, original["S"][str(index + 1), str(j + 1)][0]) - 1)
                       for j in range(len(registration["profile_zeta"]))
                       if abs(slope(regime, original["S"][str(index + 1), str(j + 1)][0])) > 1e-5)
        s1[regime["id"]] = {
            "original_hanna": deviation(lambda j: original["H"][str(index + 1), str(j + 1)][5]),
            "original_hanna_short": deviation(lambda j: original["S"][str(index + 1), str(j + 1)][3]),
            "candidate_hanna_short": deviation(lambda j: device["profile"]["hanna_short"][index][j][1]),
            "candidate_hanna_short_P1": deviation(lambda j: device["profile"]["hanna_short_P1"][index][j][1])}
    result["S1_deviation"] = s1
    return result


def report(registration, original, device):
    rows = observations(registration, original, device)
    limit = registration["classification"]["property_change"]
    result = {"schema": SCHEMA, "adapter": device["adapter"], "groups": {}, "points": {},
              "profile": profile(registration, original, device)}
    for name, group in rows.items():
        require(group["rows"], f"no compared row in {name}")
        # The drift group has prescribed numbers only; v0 is the unchanged update.
        pairs = {"production_vs_original": ("v0" if name == "drift" else "production", "original"),
                 "all_points_vs_original": ("v15", "original")}
        if name != "drift":
            pairs |= {"separated_vs_production": ("separated", "production"),
                      "prescribed_noise_vs_production": ("v0", "production")}
        compared = {key: summary(registration, group["rows"], *pair) for key, pair in pairs.items()}
        for position, point in enumerate(POINTS):
            bit = 1 << position
            compared[f"{point}_alone"] = summary(registration, group["rows"], f"v{bit}", "v0")
            compared[f"{point}_last"] = summary(registration, group["rows"], "v15", f"v{FULL ^ bit}")
        # What the four single effects do not explain.
        interaction = [[(row["device"]["v15"][c] - row["device"]["v0"][c])
                        - sum(row["device"][f"v{1 << p}"][c] - row["device"]["v0"][c] for p in range(4))
                        for row in group["rows"]] for c in range(2)]
        total = [[row["device"]["v15"][c] - row["device"]["v0"][c] for row in group["rows"]] for c in range(2)]
        compared["interaction"] = {
            quantity: {"rms_m_s": rms(interaction[c]), "share_of_total_effect": rms(interaction[c]) / rms(total[c])}
            for c, quantity in enumerate(("displacement_velocity", "velocity_memory"))}
        regimes = {}
        for index, regime in enumerate(registration["regimes"]):
            selected = [row for row in group["rows"] if row["regime"] == index]
            if selected:
                regimes[regime["id"]] = {
                    key: summary(registration, selected, *pair)["displacement_velocity"]["rms_relative_to_original"]
                    for key, pair in {"production": ("v0", "original"),
                                      **{f"{p}_{kind}": pair for i, p in enumerate(POINTS) for kind, pair in (
                                          ("alone", (f"v{1 << i}", "v0")), ("last", ("v15", f"v{FULL ^ (1 << i)}")))}}.items()}
        result["groups"][name] = {"lanes": group["lanes"], "lanes_ended_by_reflection": group["excluded"],
                                  "compared_rows": len(group["rows"]), "comparisons": compared,
                                  "displacement_rms_relative_to_original_by_regime": regimes}
    # Before the first new memory enters, one substep of both formulations gives the same displacement.
    first = [row for row in rows["memory"]["rows"] if row["step"] == 0]
    result["memory_first_step"] = summary(registration, first, "production", "original")
    result["S2"] = drift(registration, rows["drift"]["rows"])
    result["closure"] = all(value["outside_tolerance"] == 0 for group in result["groups"].values()
                            for value in group["comparisons"]["all_points_vs_original"].values())
    for position, point in enumerate(POINTS):
        bit = 1 << position
        outside = sum(value["outside_tolerance"] for group in result["groups"].values()
                      for kind in ("alone", "last") for value in group["comparisons"][f"{point}_{kind}"].values())
        change = {"S2": max(abs(regime["deviation"][a] - regime["deviation"][b]) for regime in result["S2"].values()
                            for a, b in ((f"v{bit}", "v0"), ("v15", f"v{FULL ^ bit}"))),
                  "S1": max(abs(row["candidate_hanna_short_P1"] - row["candidate_hanna_short"])
                            for row in result["profile"]["S1_deviation"].values()) if point == "P1" else 0.0}
        classes = (["EQUIVALENT"] if outside == 0 else ["NUMERICALLY_RELEVANT", "SCIENTIFICALLY_RELEVANT"]
                   if max(change.values()) > limit else ["NUMERICALLY_RELEVANT", "NOT_YET_DECIDABLE"])
        result["points"][point] = {"classes": classes, "values_outside_tolerance": outside, "property_change": change}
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
        return committed.keys() == fresh.keys() and all(matches(committed[key], fresh[key]) for key in committed)
    if isinstance(committed, list) and isinstance(fresh, list):
        return len(committed) == len(fresh) and all(map(matches, committed, fresh))
    if isinstance(committed, float) and isinstance(fresh, (int, float)):
        return math.isclose(committed, fresh, rel_tol=1e-4, abs_tol=1e-9)
    return committed == fresh


def compare(device_path):
    result = report(load(FIXTURE / "registration.json"), read_original(FIXTURE / "output.txt"), load(device_path))
    result["inputs_sha256"] = {name: sha256(FIXTURE / name) for name in ("registration.json", "input.txt", "output.txt")}
    result["device_sha256"] = sha256(device_path)
    return rounded(result)


def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    outputs = {sha256(run / "output.txt") for run in runs}
    require(len(runs) == 2 and len(outputs) == 1, "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    sources = [ROOT / "scripts/turbulence" / name for name in ("substep_oracle.f90", "substep_oracle.sh")]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.turbulence-substep-oracle.v1",
        "claim": "Output of unmodified routines with prescribed state and random numbers. No model run.",
        "compiler": compiler, "equal_runs": len(runs), "view": view,
        "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in (
            *sources, *(FIXTURE / name for name in ("registration.json", "input.txt", "output.txt")))}})


def check():
    registration = load(FIXTURE / "registration.json")
    require((FIXTURE / "input.txt").read_bytes() == input_text(registration).encode(), "input.txt is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    devices = sorted(FIXTURE.glob("device-*.json"))
    require(devices, "no device evidence")
    for device in devices:
        committed = load(device.with_name(device.name.replace("device-", "report-", 1)))
        fresh = compare(device)
        require(matches(committed, fresh), f"report of {device.name} is stale")
        require(fresh["closure"], f"{device.name}: the four points do not explain the original")
    print(f"turbulence substep attribution: {len(devices)} device reports reproduce")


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
            (FIXTURE / "input.txt").write_bytes(input_text(load(FIXTURE / "registration.json")).encode())
        elif args.action == "record":
            record(args.view, args.runs)
        elif args.action == "compare":
            args.output.write_bytes((json.dumps(compare(args.device), indent=1) + "\n").encode())
        else:
            check()
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"turbulence substep attribution failed: {error}")


if __name__ == "__main__":
    main()
