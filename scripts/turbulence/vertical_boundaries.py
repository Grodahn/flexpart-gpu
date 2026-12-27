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


def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    outputs = {sha256(run / "output.txt") for run in runs}
    require(len(runs) == 2 and len(outputs) == 1, "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    sources = [ROOT / "scripts/turbulence" / name
               for name in ("boundary_oracle.f90", "boundary_oracle.sh", "vertical_boundaries.py")]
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
    args = parser.parse_args()
    try:
        if args.action == "inputs":
            write_inputs(load(FIXTURE / "registration.json"))
        else:
            record(args.view, args.runs)
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"vertical boundary classification failed: {error}")


if __name__ == "__main__":
    main()
