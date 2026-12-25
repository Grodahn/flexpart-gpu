#!/usr/bin/env python3
"""Let a part of a large population leave the domain of a frozen M1-SCALE stage (#535).

The performance release of #466 keeps all particles inside, so it cannot show the ledger fault that
#487 found and #505 repaired. Here one release box covers nearly the whole domain, on the same
weather, step and production driver, and particles leave in most of the steps. The mode ``exits`` of
``m1-scale-run`` counts the living particles without the device ledger and refuses a changed mass,
species or release and a particle that returns. This tool adds three independent references:

* the ledger must hold exactly this count after every step, and a repeated run must have equal bits;
* the device draws a position from the seed and the logical number of a particle, so the first 1,000
  particles do not depend on the population. The earlier revision computes them in a small
  population, and every step of them must be bit-identical in the large one;
* the original releases the same number of particles in the same box. Its random positions differ, so
  the living shares are compared with the standard error of two independent samples.

The seed is chosen, not arbitrary. A particle that crosses a cell edge by less than 2^-25 of a cell
gets the fraction 1.0, and both revisions refuse the next step. That fault is a finding of #535 and
ended nine of the seeds 1 to 10 at 1,000,000 particles; seed 3 is the one without such a particle.

A refusal by the earlier revision in a large population is a recorded result, not an error of this
tool. The times are no benchmark results.
"""
import argparse
import json
import math
import os
from pathlib import Path
import struct
import subprocess

from m1_scale import CANDIDATE_ENV, ROOT, digest, load, prepared_of, require, write_json
from m1_scale_performance import run_original

RELEASE = {"id": "DOMAIN-BOX", "lon_deg": [-9.5, 19.5], "lat_deg": [40.5, 59.5], "z_m_agl": [50.0, 9000.0], "sampling_seed": 3}
MASS_KG = 0.1  # 1 kg sums exactly in binary32 and hides the ledger fault of #487
SMALL = 1_000
LIMIT_S = 900
[PARTICLE_KG] = struct.unpack("<f", struct.pack("<f", MASS_KG))  # a particle holds binary32


def execute(program, workload_file, prepared, folder, particles):
    """Run one program. A refusal is returned with its message and without a report."""
    folder.mkdir()
    environment = {k: v for k, v in os.environ.items() if not k.startswith("FLEXPART_GPU_")} | CANDIDATE_ENV
    command = [str(program.resolve()), "exits", str(workload_file.resolve()), str(prepared), str((folder / "result").resolve()), str(particles)]
    with (folder / "run.log").open("xb") as log:
        code = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, env=environment, cwd=ROOT, timeout=LIMIT_S, check=False).returncode
    if code:
        message = (folder / "run.log").read_text(encoding="utf-8", errors="replace").strip()
        return {"particles": particles, "accepted": False, "exit_code": code, "message": message[-600:],
                "report_written": (folder / "result/report.json").exists()}, None
    report = load(folder / "result/report.json")
    [ledger] = report["mass_ledgers"].values()
    observed, total = report["exits"], ledger["terminal"]["total"]
    live = observed["live_by_step"]
    return {"particles": particles, "accepted": True, "exit_code": 0, "live_by_step": live,
            "ledger_equals_population_every_step": ledger["airborne_kg_by_step"][:len(live)] == [n * PARTICLE_KG for n in live],
            "terminal": total, "balance_is_exact": (total["injected_kg"], total["horizontal_exit_kg"], total["airborne_kg"])
            == tuple(n * PARTICLE_KG for n in (particles, particles - live[-1], live[-1])), "final_state_sha256": observed["state_sha256_by_step"][-1]}, observed


def census(folder):
    """Living particles of the original after every step; the first line precedes the release."""
    lines = (folder / "stdout.log").read_text(errors="replace").splitlines()
    alive = [int(line.split("alive:")[1].split()[0]) for line in lines if line.strip().startswith("Time:") and "alive:" in line]
    require(alive and alive[0] == 0, "unexpected original particle census")
    return alive[1:]


def shares(mine, theirs, count):
    """Difference of two living shares in standard errors, for every step."""
    require(len(mine) == len(theirs), "different number of steps")
    rows = []
    for a, b in zip(mine, theirs):
        pooled = (a + b) / (2 * count)
        error = math.sqrt(2 * pooled * (1 - pooled) / count)
        rows.append((a - b) / count / error if error else 0.0 if a == b else math.inf)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("stage", type=Path, help="frozen stage of m1_scale.py")
    parser.add_argument("candidate", type=Path, help="m1-scale-run with the mode exits")
    parser.add_argument("before", type=Path, help="the same program on the earlier revision")
    parser.add_argument("output", type=Path, help="new directory")
    parser.add_argument("--particles", type=int, nargs="+", default=[100_000, 1_000_000])
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    prepared, largest = prepared_of(args.stage), max(args.particles)
    workload = load(args.stage / "workload.json") | {"mass_kg_per_particle": MASS_KG}
    write_json(args.output / "workload.json", workload | {"exits": RELEASE})
    programs, runs, observed = {"candidate": args.candidate, "before": args.before}, {}, {}
    plan = [(name, count, 0) for count in (SMALL, *args.particles) for name in ("before", "candidate")] + [("candidate", largest, 1)]
    for name, count, repetition in plan:
        key = f"{name}/{count}" + ("/repeat" if repetition else "")
        runs[key], observed[key] = execute(programs[name], args.output / "workload.json", prepared, args.output / key.replace("/", "-"), count)
        print(key, {k: v for k, v in runs[key].items() if k != "live_by_step"}, flush=True)
    folder = args.output / "original"
    folder.mkdir()
    timing = run_original(args.stage, folder, "ledger", largest, 1, workload | {"performance": RELEASE}, load(prepared / "preparation.json"))
    require(timing["exit_code"] == 0, "the original failed")
    alive, mine = census(folder), [f"candidate/{count}" for count in (SMALL, *args.particles)]
    reference, big = observed[f"before/{SMALL}"], f"candidate/{largest}"
    accepted = all(runs[key]["accepted"] for key in (*mine, f"{big}/repeat"))
    result = {"schema": "flexpart-gpu.m1-scale-exits.v1", "workload": workload["id"], "release": RELEASE, "mass_kg_per_particle": MASS_KG,
              "stage_sha256": digest(args.stage / "stage.json"), "executable_sha256": {name: digest(path) for name, path in programs.items()},
              "runs": runs, "original_alive_by_step": alive}
    if accepted and reference:
        exits = sum(track[-1] is None for track in reference["tracks"])
        errors = shares(runs[big]["live_by_step"], alive, largest)
        result["checks"] = {
            "tracked_particles": len(reference["tracks"]), "tracked_particles_that_leave": exits,
            "tracks_equal_the_earlier_revision": {key: json.dumps(observed[key]["tracks"]) == json.dumps(reference["tracks"]) for key in mine},
            "repeat_is_bit_identical": observed[big]["state_sha256_by_step"] == observed[f"{big}/repeat"]["state_sha256_by_step"],
            "steps_with_exits": sum(a > b for a, b in zip([largest, *runs[big]["live_by_step"]], runs[big]["live_by_step"])),
            "living_share_against_original_standard_errors": {"largest": max(map(abs, errors)), "last_step": errors[-1]}}
    write_json(args.output / "exits.json", result)
    require(accepted and reference, "a required run was refused")
    checks = result["checks"]
    print(json.dumps(checks, indent=1))
    require(all(runs[key]["ledger_equals_population_every_step"] and runs[key]["balance_is_exact"] for key in (*mine, f"{big}/repeat"))
            and all(checks["tracks_equal_the_earlier_revision"].values()) and checks["repeat_is_bit_identical"]
            and checks["tracked_particles_that_leave"] > 0, "the candidate failed on the exits")


if __name__ == "__main__":
    main()
