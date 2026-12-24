#!/usr/bin/env python3
"""Compare two revisions of ``bench-canonical`` on the paired workload of #199.

Both programs run the same workload in alternation on the same machine, so the ratio does not
rest on timings of another day. Repetition zero of each program is an excluded warm-up, and the
order reverses with every repetition. The programs must write byte-identical final particles.
Run it on an otherwise idle machine.
"""
import argparse
import os
from pathlib import Path
import statistics
import subprocess

from early_paired import GPU_ENV, GPU_TIMEOUT_SECONDS, MANIFEST, ROOT, digest, load, require, save

PHASES = ("model_wall_seconds", "integration_seconds", "shared_height_and_adoption_seconds", "driver_seconds",
          "meteorology_source_seconds", "final_readback_seconds", "particle_write_seconds")


def spread(values):
    return {"n": len(values), "median": statistics.median(values), "min": min(values), "max": max(values)}


def summarize(runs):
    """Spread per program and the ratio of the medians, without the warm-ups."""
    table = {arm: {name: spread([run["phases"][name] for run in runs if run["arm"] == arm and not run["warmup"]])
                   for name in PHASES} for arm in ("before", "after")}
    identical = len({run["final_state_sha256"] for run in runs}) == 1
    require(identical, "the two revisions end in different particles")
    return table | {"final_particles_identical": identical,
                    "before_over_after": {name: table["before"][name]["median"] / table["after"][name]["median"]
                                          for name in ("model_wall_seconds", "integration_seconds")}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for arm in ("before", "after"):
        parser.add_argument(f"--{arm}", type=Path, required=True)
        parser.add_argument(f"--{arm}-revision", required=True)
    parser.add_argument("--particles", type=int, default=100_000)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("output", type=Path, help="new directory")
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    programs = {"before": args.before.resolve(), "after": args.after.resolve()}
    runs = []
    for repetition in range(args.repetitions + 1):
        for arm in ("before", "after") if repetition % 2 == 0 else ("after", "before"):
            path = args.output.resolve() / f"{arm}-{repetition}.json"
            with path.with_suffix(".log").open("xb") as log:
                subprocess.run([str(programs[arm]), str(MANIFEST), str(args.particles), str(path)], stdout=log,
                               stderr=subprocess.STDOUT, env=os.environ | GPU_ENV, cwd=ROOT, check=True,
                               timeout=GPU_TIMEOUT_SECONDS)
            report = load(path)
            require(report["particles"] == args.particles and report["manifest_sha256"] == digest(MANIFEST), "unexpected workload")
            measured = report["measured"]
            runs.append({"arm": arm, "repetition": repetition, "warmup": repetition == 0,
                         "final_state_sha256": measured["particle_output_sha256"], "adapter": report["adapter"],
                         "step_call_seconds": measured["step_call_seconds"], "phases": {name: measured[name] for name in PHASES}})
            print(arm, repetition, f"{measured['model_wall_seconds']:.3f} s", flush=True)
    save(args.output / "before-after.json", {
        "schema": "flexpart-gpu.paired-before-after.v1", "workload": "early-11.2-paired-v1", "particles": args.particles,
        "manifest_sha256": digest(MANIFEST), "order": "alternating, reversed with every repetition",
        "programs": {arm: {"revision": getattr(args, f"{arm}_revision"), "executable_sha256": digest(programs[arm])}
                     for arm in programs}, "summary": summarize(runs), "runs": runs})


if __name__ == "__main__":
    main()
