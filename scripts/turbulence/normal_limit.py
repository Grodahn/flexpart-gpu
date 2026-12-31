#!/usr/bin/env python3
"""Original substeps of #500 for normal numbers that are limited as in FLEXPART 11.2 (#739).

``inputs`` writes the driver input: the cases of #500, with every Philox number beyond 3 replaced by -3
or 3. ``record`` keeps two equal original runs. ``check`` repeats the input and compares the output with
that of #500, without Docker and without a GPU. The device rules run in ``tests/turbulence_substep_500.rs``.
"""

import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import substep_attribution as substep  # noqa: E402
from normal_distribution_739 import expected_pair  # noqa: E402
from substep_attribution import ROOT, load, probe, read_original, require, sha256  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/normal-limit-739-v1"
SOURCES = [ROOT / "scripts/turbulence" / name
           for name in ("substep_oracle.f90", "substep_oracle.sh", "normal_limit_oracle.sh")]


def limited_normals(first, second):
    return expected_pair((first, second))


def input_text():
    """The cases of #500 with limited numbers."""
    return substep.input_text(load(substep.FIXTURE / "registration.json"), limited_normals)


def limited_lanes():
    """First step with a limited number, by group and lane (both from 1)."""
    result = {}
    for group, _, noise in substep.cases(load(substep.FIXTURE / "registration.json"), limited_normals):
        for step, lanes in enumerate(noise):
            for lane, values in enumerate(lanes):
                if any(abs(value) == 3 for value in values):
                    result.setdefault((group["id"], lane + 1), step + 1)
    return result


def record(view_path, runs):
    outputs = {sha256(run / "output.txt") for run in runs}
    require(len(runs) == 2 and len(outputs) == 1, "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.normal-limit-oracle.v1",
        "claim": "Output of unmodified routines with prescribed state and limited random numbers. No model run.",
        "compiler": compiler, "equal_runs": len(runs), "view": view,
        "sha256": {path.relative_to(ROOT).as_posix(): sha256(path)
                   for path in (*SOURCES, *(FIXTURE / name for name in ("input.txt", "output.txt")))}})


def check():
    require((FIXTURE / "input.txt").read_bytes() == input_text().encode(), "input.txt is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == load(FIXTURE / "registration.json")["reference"]["commit"],
            "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    changed = changed_rows(read_original(FIXTURE / "output.txt"), read_original(substep.FIXTURE / "output.txt"))
    print(f"limited substeps: {len(limited_lanes())} limited lanes, {len(changed)} rows differ from #500")


def changed_rows(limited, former):
    """Rows that differ from #500. Only a lane with a limited number may differ, from that step on."""
    lanes = limited_lanes()
    require(all(limited[kind].keys() == former[kind].keys() for kind in former), "other rows than #500")
    changed = [(kind, *key) for kind in former for key in former[kind] if limited[kind][key] != former[kind][key]]
    for kind, *key in changed:
        require(kind in "TE" and int(key[1]) >= lanes.get((key[0], int(key[2])), 10**9),
                f"a row without a limited number differs: {kind} {key}")
    require({(key[1], int(key[3])) for key in changed} == set(lanes), "a limited number has no effect")
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("inputs")
    action = sub.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    sub.add_parser("check")
    args = parser.parse_args()
    try:
        if args.action == "inputs":
            (FIXTURE / "input.txt").write_bytes(input_text().encode())
        elif args.action == "record":
            record(args.view, args.runs)
        else:
            check()
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"limited substeps failed: {error}")


if __name__ == "__main__":
    main()
