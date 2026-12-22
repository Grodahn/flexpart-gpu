#!/usr/bin/env python3
"""Stage the frozen #312 operand matrix for the original routines and the WGSL probe.

Both sides read the same binary32 words. The original values come from the #320
streams and the candidate values from the #325 observations; nothing is recomputed.
"""

import argparse
import json
from pathlib import Path

import numpy as np

import evidence as ev


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--members", type=Path, required=True, help="hashed #270 candidate members")
    parser.add_argument("--output", type=Path, required=True, help="new directory")
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    targets = ev.frozen_targets()
    heights = ev.frozen_heights()
    original, candidate, native = ev.frozen_wind()
    fields, surface = ev.candidate_inputs(args.members)
    for m, member in enumerate(ev.MEMBERS):
        parts = [targets[1]]
        for c in range(4):
            parts += [heights[1, m, c], fields[0, m, c], fields[1, m, c], surface[m, c]]
        np.concatenate(parts).astype(ev.F32).tofile(args.output / f"{member}.operands.f32")
    # Device layout: targets[2,138], heights[2,3,4,138], native[3,4,2,138], ps[3,4].
    np.concatenate([targets.ravel(), heights.ravel(), native.ravel(), surface[:, :, 0].ravel()]).astype(
        ev.F32).tofile(args.output / "device-operands.f32")
    np.concatenate([original.ravel(), candidate.ravel()]).astype(ev.F32).tofile(args.output / "frozen-uv.f32")
    (args.output / "stage.json").write_text(json.dumps({
        "schema": "flexpart-gpu.v-remap-312-stage.v1",
        "files": {p.name: ev.digest(p) for p in sorted(args.output.glob("*.f32"))}}, indent=2) + "\n",
        encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
