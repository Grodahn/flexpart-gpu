#!/usr/bin/env python3
"""Run a population that covers the domain with ten predeclared seeds, without a selection (#538).

A particle that crosses a west or south cell edge by at most 2^-25 of a cell got the fraction 1.0,
and the next step refused the whole run. The chance grows with particles times steps: of the seeds
1 to 10 of the workload of ``m1_scale_exits.py``, nine ended early with 1,000,000 particles over 24 h.

Every seed runs once per program, and every result is recorded, also a refusal. The candidate must
finish all of them with an exact mass balance. Where the earlier program finishes as well, the
particles of every step must be bit-identical. The runs are no benchmark: a run that ends early is
no fast run.
"""
import argparse
from pathlib import Path

from m1_scale import digest, load, prepared_of, require, write_json
from m1_scale_exits import MASS_KG, RELEASE, execute

SEEDS = range(1, 11)


def summarize(runs):
    """Verdict over all seeds. ``runs`` maps a seed to the run and the state hashes of each program."""
    finished = {name: [seed for seed, row in runs.items() if row[name]["accepted"]] for name in ("candidate", "before")}
    exact = all(row["candidate"]["accepted"] and row["candidate"]["balance_is_exact"]
                and row["candidate"]["ledger_equals_population_every_step"] for row in runs.values())
    # A refused run has no state hashes, so only seeds that both programs finish can be compared.
    compared = [seed for seed in finished["before"] if seed in finished["candidate"]]
    return {"finished_seeds": finished, "candidate_finishes_every_seed_with_an_exact_balance": exact,
            "seeds_compared_with_the_earlier_program": compared,
            "compared_seeds_are_bit_identical": all(runs[s]["candidate"]["states"] == runs[s]["before"]["states"] for s in compared)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("stage", type=Path, help="frozen stage of m1_scale.py")
    parser.add_argument("candidate", type=Path, help="m1-scale-run")
    parser.add_argument("before", type=Path, help="the same program on the earlier revision")
    parser.add_argument("output", type=Path, help="new directory")
    parser.add_argument("--particles", type=int, default=1_000_000)
    args = parser.parse_args()
    args.output.mkdir(parents=True)
    prepared, runs = prepared_of(args.stage), {}
    for seed in SEEDS:
        release = RELEASE | {"sampling_seed": seed}
        workload = args.output / f"workload-{seed}.json"
        write_json(workload, load(args.stage / "workload.json") | {"mass_kg_per_particle": MASS_KG, "exits": release})
        runs[seed] = {}
        for name in ("before", "candidate") if seed % 2 else ("candidate", "before"):
            run, observed = execute(getattr(args, name), workload, prepared, args.output / f"{name}-{seed}", args.particles)
            runs[seed][name] = run | {"states": observed and observed["state_sha256_by_step"]}
            print(seed, name, "finished" if run["accepted"] else run["message"].splitlines()[-1:], flush=True)
    result = {"schema": "flexpart-gpu.m1-scale-edge-stress.v1", "release_without_seed": {k: v for k, v in RELEASE.items() if k != "sampling_seed"},
              "particles": args.particles, "stage_sha256": digest(args.stage / "stage.json"),
              "executable_sha256": {name: digest(getattr(args, name)) for name in ("candidate", "before")},
              "summary": summarize(runs), "runs": runs}
    write_json(args.output / "edge-stress.json", result)
    print(result["summary"])
    require(result["summary"]["candidate_finishes_every_seed_with_an_exact_balance"]
            and result["summary"]["compared_seeds_are_bit_identical"], "the candidate failed on a predeclared seed")


if __name__ == "__main__":
    main()
