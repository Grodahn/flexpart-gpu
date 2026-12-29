#!/usr/bin/env python3
"""Inputs, record and offline check of the original Hanna profiles for small u* (#746).

``inputs`` writes the driver input of the registration. ``record`` keeps two equal original runs.
``report`` applies the registered criteria: finite values, the word of ust after the call, a binary32
replay of the documented formulas and the two negative controls. ``check`` repeats all of it offline.

No device result and no parity verdict.
"""

import argparse
import json
import math
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from convective_pbl import ROOT, Single, hanna, largest, load, require, sha256, sqrt  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/ustar-floor-746-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("ustar_floor_oracle.f90", "ustar_floor_oracle.sh")]
COLUMNS = {"H": ("sigu", "sigv", "sigw", "dsigwdz", "tlu", "tlv", "tlw"), "S": ("sigw", "dsigwdz", "tlw")}
ROUTINES = {"H": "hanna", "S": "hanna_short"}
FLOOR = Single(1.0e-4)


def states(registration):
    """(column, ust, wst, ol, h) in the order of the driver."""
    result = []
    for column in registration["states"]["columns"]:
        for ustar in registration["states"]["ustar_m_s"]:
            length = column["ol"] if "ol" in column else column["ol_per_ustar3"] * ustar ** 3
            result.append((column, *map(Single, (ustar, column["wst"], length, column["h"]))))
    return result


def input_text(registration):
    rows, zetas = states(registration), registration["states"]["zeta"]
    lines = [f"{len(rows)} {len(zetas)}", " ".join(f"{Single(zeta):.9g}" for zeta in zetas)]
    return "\n".join(lines + [" ".join(f"{value:.9g}" for value in row[1:]) for row in rows]) + "\n"


def read_output(path, registration):
    """Rows (kind, state, height) with z, zeta, ust after the call and the results. Keeps nonfinite words."""
    result = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kind, state, height, *words = line.split()
        key = kind, int(state) - 1, int(height) - 1
        require(key not in result and len(words) == 3 + len(COLUMNS[kind]), f"bad original row: {line}")
        result[key] = [Single(struct.unpack(">f", bytes.fromhex(word))[0]) for word in words]
    expected = {(kind, state, height) for kind in COLUMNS for state in range(len(states(registration)))
                for height in range(len(registration["states"]["zeta"]))}
    require(result.keys() == expected, "the original output is not complete")
    return result


def horizontal(state, z, zeta):
    """turbulence_mod::hanna (303-384): sigu, sigv, tlu, tlv."""
    ustar, wstar, length, h = state
    if h / abs(length) < 1:
        ustar = largest(FLOOR, ustar)
        sigw, _, _ = hanna((ustar, wstar, length, h), z, zeta)
        sigu = 1.0e-2 + Single(2.0) * ustar * Single(math.exp(Single(-3.0e-4) * (z / ustar)))
        time_u = 0.5 * z / sigw / (1.0 + Single(1.5e-3) * (z / ustar))
        return sigu, sigw, largest(Single(10.0), time_u), largest(Single(10.0), time_u)
    if length < 0:
        sigu = 1.0e-2 + ustar * (12.0 - Single(0.5) * h / length) ** 0.33333
        time_u = Single(0.15) * h / sigu
        return sigu, sigu, largest(Single(10.0), time_u), largest(Single(10.0), time_u)
    sigu = Single(1.0e-2) + Single(2.0) * ustar * (1.0 - zeta)
    sigv = Single(1.0e-2) + Single(1.3) * ustar * (1.0 - zeta)
    time_u = Single(0.15) * h / sigu * sqrt(zeta)
    return sigu, sigv, largest(Single(10.0), time_u), largest(Single(10.0), Single(0.467) * time_u)


def without_floor(state, z, zeta, short):
    """The neutral branch at the given ust; only for the negative control."""
    ustar = state[0]
    ratio = z / ustar
    decay = Single(1.3) * Single(math.exp(Single(-2.0e-4) * ratio))
    slope = Single(-2.0e-4) * (decay if short else decay * ustar)
    sigw = decay * ustar + 1.0e-2
    time = 0.5 * z / sigw / (1.0 + Single(1.5e-3) * ratio)
    vertical = [sigw, slope if slope != 0 else Single(1.0e-10), largest(Single(30.0), time)]
    if short:
        return vertical
    sigu = 1.0e-2 + Single(2.0) * ustar * Single(math.exp(Single(-3.0e-4) * ratio))
    return [sigu, sigw, *vertical[:2], *[largest(Single(10.0), time)] * 2, vertical[2]]


def replay(kind, state, z, zeta, control=None):
    """The documented rule, or one registered wrong rule, in the column order of ``COLUMNS``."""
    if control == "floor_everywhere":
        state = (largest(FLOOR, state[0]), *state[1:])
    elif control == "no_floor" and state[3] / abs(state[2]) < 1:
        return without_floor(state, z, zeta, kind == "S")
    vertical = hanna(state, z, zeta, short=kind == "S")
    if kind == "S":
        return list(vertical)
    sigu, sigv, tlu, tlv = horizontal(state, z, zeta)
    return [sigu, sigv, vertical[0], vertical[1], tlu, tlv, vertical[2]]


def outside(rule, candidate, original):
    """Nonfinite values are always outside."""
    if not (math.isfinite(candidate) and math.isfinite(original)):
        return True
    error = abs(float(candidate) - float(original))
    return not (error <= rule["absolute"]
                or error <= rule["relative"] * max(abs(float(candidate)), abs(float(original))))


def report(registration, original):
    rows, rule = states(registration), registration["comparison"]
    nonfinite, below, subnormal, result = [], 0, 0, {}
    for (kind, index, height), (z, zeta, ustar_after, *values) in original.items():
        column, *state = rows[index]
        name = f"{ROUTINES[kind]} {column['id']} ust={state[0]:.3g} zeta={zeta:.3g}"
        require(z == Single(registration["states"]["zeta"][height]) * state[3] and zeta == z / state[3], f"{name}: other height")
        if not all(map(math.isfinite, (ustar_after, *values))):
            nonfinite.append(name)
            continue
        neutral = state[3] / abs(state[2]) < 1
        require(neutral == (column["branch"] == "neutral"), f"{name}: other branch than registered")
        require(ustar_after == (largest(FLOOR, state[0]) if neutral else state[0]), f"{name}: other floor of ust")
        slope = abs(values[COLUMNS[kind].index("dsigwdz")])
        below += slope < rule["absolute"]
        subnormal += sum(0 < abs(value) < 2.0 ** -126 for value in values)
        require(not any(outside(rule, c, o) for c, o in zip(replay(kind, state, z, zeta), values, strict=True)),
                f"{name}: the replay is outside the rule")
        entry = result.setdefault(ROUTINES[kind], {}).setdefault(
            column["id"], {"profiles": 0, **dict.fromkeys(registration["negative_controls"], 0)})
        entry["profiles"] += 1
        for control in registration["negative_controls"]:
            rejected = any(outside(rule, c, o)
                           for c, o in zip(replay(kind, state, z, zeta, control), values, strict=True))
            require(not (rejected and state[0] >= FLOOR), f"{name}: {control} changes a state at or above the floor")
            entry[control] += rejected
    for routine, columns in result.items():
        for column in registration["states"]["columns"]:
            counts, neutral = columns[column["id"]], column["branch"] == "neutral"
            require((counts["no_floor"] > 0) == neutral, f"{routine} {column['id']}: no_floor")
            weak = routine == "hanna_short" and column["branch"] == "unstable" and column["wst"] > 0
            require(weak or (counts["floor_everywhere"] > 0) != neutral, f"{routine} {column['id']}: floor_everywhere")
    return {"schema": "flexpart-gpu.ustar-floor-report.v1",
            "verdict": "Original values and replay of the documented formulas. No device result.",
            "nonfinite_profiles": nonfinite, "slopes_below_the_absolute_part": below, "subnormal_values": subnormal,
            "profiles_outside_the_rule_by_control": result}


def record(view_path, runs):
    outputs = {sha256(run / "output.txt") for run in runs}
    require(len(runs) == 2 and len(outputs) == 1, "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.ustar-floor-oracle.v1",
        "claim": "Output of unmodified routines for prescribed states. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs), "view": view,
        "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in (
            *SOURCES, *(FIXTURE / name for name in ("registration.json", "input.txt", "output.txt")))}})


def check(registration):
    require((FIXTURE / "input.txt").read_bytes() == input_text(registration).encode(), "input.txt is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    fresh = report(registration, read_output(FIXTURE / "output.txt", registration))
    require(load(FIXTURE / "report.json") == fresh, "report.json is stale")
    return fresh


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
    registration = load(FIXTURE / "registration.json")
    try:
        if args.action == "inputs":
            (FIXTURE / "input.txt").write_bytes(input_text(registration).encode())
        elif args.action == "record":
            record(args.view, args.runs)
        elif args.action == "report":
            fresh = report(registration, read_output(FIXTURE / "output.txt", registration))
            (FIXTURE / "report.json").write_bytes((json.dumps(fresh, indent=1) + "\n").encode())
        else:
            check(registration)
            print("original Hanna profiles for small u*: stored values, replay and controls agree")
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"u* floor evidence failed: {error}")


if __name__ == "__main__":
    main()
