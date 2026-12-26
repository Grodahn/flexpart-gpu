#!/usr/bin/env python3
"""Compare a partitioned M1-SCALE stage B run with one cohort on the target device (#577).

``run`` starts the mode ``cohorts`` of ``m1-scale-run`` in three arms: the complete population as one
cohort, all cohorts resident together, and one cohort after the other. The timed processes alternate.
One more process per arm samples the device memory and gives no time. ``report`` compares them.

The weather buffers of stage B limit the artificial cohort size from below, to about 226,000
particles. A missing process, sampler or hash is an error and never a pass.

The arms ``cached-part`` and ``cached-all`` (#572) are the arm ``sequential`` with a weather cache for four and
for all nine analyses: ``--arms sequential cached-part cached-all``. They need the same particles and ledgers,
and exactly the preparations that their entries leave.
"""
import argparse
import os
from pathlib import Path
import statistics
import subprocess
import threading

from m1_scale import CANDIDATE_ENV, ROOT, digest, load, prepared_of, require, write_json
from m1_scale_capacity import MIB, SAMPLER

ANALYSES = 9  # Analyses of stage B over 24 h, one every 3 h.
LIMIT_S = 900
ARMS = {"one": None, "resident": True, "sequential": False, "cached-part": False, "cached-all": False}
DEFAULT_ARMS = ("one", "resident", "sequential")
# Analyses that the budget of an arm admits. One analysis of stage B needs 59.5 MB on the host and 16.3 MB on the device.
CACHED = {"cached-part": 4, "cached-all": ANALYSES}
CACHE_BYTES = (60_000_000, 16_400_000)
TIMES = ("weather_ms", "adoption_ms", "transport_with_ledger_readback_ms", "allocation_ms",
         "confirmation_and_particle_readback_ms")


def cohort_arguments(arm, particles, cohort):
    """Largest cohort and number of resident full cohorts of one arm."""
    if ARMS[arm] is None:
        return particles, 1
    # The planner adds a partial cohort only if the budget has room, so count it as a full one.
    return cohort, -(-particles // cohort) if ARMS[arm] else 1


def options(arm):
    return ["--weather-cache", *(str(CACHED[arm] * size) for size in CACHE_BYTES)] if arm in CACHED else []


def start(stage, folder, arm, source, particles, limits):
    environment = {k: v for k, v in os.environ.items() if not k.startswith("FLEXPART_GPU_")} | CANDIDATE_ENV
    command = [str((stage / "m1-scale-run.exe").resolve()), *options(arm), "cohorts", str((stage / "workload.json").resolve()),
               str(prepared_of(stage)), str((folder / "result").resolve()), source, str(particles), *map(str, limits)]
    with (folder / "run.log").open("xb") as log:
        return subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, env=environment, cwd=ROOT)


def finish(process, folder):
    try:
        code = process.wait(LIMIT_S)
    except subprocess.TimeoutExpired:
        process.kill()
        code = process.wait() or 1
    log = (folder / "run.log").read_text(encoding="utf-8", errors="replace")
    require(code == 0, f"{folder} failed: {log[-2000:]}")


def sample(process, folder):
    """Largest sampled device memory and host working set [bytes]. A short peak can be missed."""
    sampler = subprocess.Popen(["powershell", "-NoProfile", "-Command", SAMPLER.format(pid=process.pid)],
                               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    rows = []

    def collect():
        for line in sampler.stdout:
            values = line.split()
            if len(values) == 3:
                rows.append([float(value) * MIB for value in values])

    reader = threading.Thread(target=collect, daemon=True)
    reader.start()
    try:
        finish(process, folder)
    finally:
        sampler.kill()
        reader.join(5)
    require(rows and max(row[0] for row in rows) > 0, "the sampler saw no device memory")
    return {"samples": len(rows), "dedicated": max(r[0] for r in rows), "shared": max(r[1] for r in rows),
            "both": max(r[0] + r[1] for r in rows), "host_working_set": max(r[2] for r in rows)}


def run(args):
    args.output.mkdir(parents=True)
    arms = [arm for arm in ARMS if arm in args.arms]
    plan = [(0, arms[0])]
    for repetition in range(1, args.repetitions + 1):
        plan += [(repetition, arm) for arm in (arms if repetition % 2 else arms[::-1])]
    plan += [("memory", arm) for arm in arms]
    records = []
    for index, (repetition, arm) in enumerate(plan):
        folder = args.output / f"{index:02}-{repetition}-{arm}"
        folder.mkdir()
        process = start(args.stage, folder, arm, args.source, args.particles,
                        cohort_arguments(arm, args.particles, args.cohort))
        memory = sample(process, folder) if repetition == "memory" else finish(process, folder)
        (folder / "result/particles.bin").unlink()  # The report has its hash.
        records.append({"repetition": repetition, "arm": arm, "folder": folder.name, "memory_bytes": memory})
        print(folder.name, "complete", flush=True)
    stage = load(args.stage / "stage.json")
    write_json(args.output / "campaign.json", {
        "schema": "flexpart-gpu.m1-scale-cohorts-campaign.v1", "source": args.source, "particles": args.particles,
        "cohort": args.cohort, "arms": arms, "repetitions": args.repetitions, "revision": stage["candidate_revision"],
        "executable_sha256": stage["candidate_executable_sha256"],
        "stage_sha256": digest(args.stage / "stage.json"), "records": records})


def require_preparations(arm, report, name):
    """Without a cache every batch prepares all analyses. Each cached one is prepared by the first batch only."""
    cached, passes = CACHED.get(arm, 0), len(report["completed_batches"])
    require(report["weather_preparations"] == ANALYSES * passes - cached * (passes - 1),
            f"{name}: other number of preparations")
    state = report.get("weather_cache")
    require(state or not cached, f"{name}: no record of the cache")
    if state:
        hits = [batch["weather_cache"]["hits"] for batch in report["batches"]]
        require(hits == [0] + [cached] * (passes - 1) and state["entries"] == cached, f"{name}: other hits")
        require(all(state["peak"][key] <= state["budget"][key] for key in state["budget"]), f"{name}: over the budget")


def summarize(campaign, reports, expected_particles_sha256=None):
    """Check all processes against each other and against the plan, and summarize the arms."""
    records, compared = campaign["records"], campaign.get("arms", DEFAULT_ARMS)
    require(compared and {r["arm"] for r in records} == set(compared), "other arms than declared")
    by_kind = {arm: [r["repetition"] for r in records if r["arm"] == arm] for arm in compared}
    timed = list(range(1, campaign["repetitions"] + 1))
    for arm, kinds in by_kind.items():
        require([k for k in kinds if k not in (0, "memory")] == timed and "memory" in kinds,
                f"processes of the arm {arm} are missing")
    count = -(-campaign["particles"] // campaign["cohort"])
    batches = {arm: {None: [1], True: [count], False: [1] * count}[kind] for arm, kind in ARMS.items()}
    first = reports[records[0]["folder"]]
    if expected_particles_sha256:
        require(first["last_checkpoint"]["sha256"] == expected_particles_sha256, "other particles than the reference")
    for record in records:
        report, name = reports[record["folder"]], record["folder"]
        require(report["state"] == "COMPLETE" and report["mode"] == "cohorts", f"{name}: no complete cohort run")
        for key in ("adapter", "executable_sha256", "preparation_sha256", "workload", "particles", "source"):
            require(report[key] == first[key], f"{name}: other {key}")
        require(report["executable_sha256"] == campaign["executable_sha256"], f"{name}: other program")
        require(report["particles"] == campaign["particles"], f"{name}: other population")
        require(report["last_checkpoint"]["sha256"] == first["last_checkpoint"]["sha256"], f"{name}: other particles")
        require(report["mass_ledger"]["sha256"] == first["mass_ledger"]["sha256"], f"{name}: other ledger")
        ranges = [c for batch in report["completed_batches"] for c in batch["cohorts"]]
        ends = [0] + [c["end"] for c in ranges]
        require([c["start"] for c in ranges] == ends[:-1] and ends[-1] == campaign["particles"], f"{name}: no cover")
        sizes = [len(batch["cohorts"]) for batch in report["completed_batches"]]
        require(sizes == batches[record["arm"]], f"{name}: other partition than requested")
        require_preparations(record["arm"], report, name)
    arms = {}
    for arm in compared:
        runs = [reports[r["folder"]] for r in records if r["arm"] == arm and r["repetition"] in timed]
        memory = next(r["memory_bytes"] for r in records if r["arm"] == arm and r["repetition"] == "memory")
        planned = runs[0]["plan"]["gpu"]["batch_peak_bytes"]

        def seconds(values):
            return {"median": statistics.median(values), "min": min(values), "max": max(values)}
        arms[arm] = {
            "batches": batches[arm], "weather_preparations": runs[0]["weather_preparations"],
            "confirmed_wall_s": seconds([r["confirmed_wall_ms"] / 1000 for r in runs]),
            "process_wall_s": seconds([r["process_wall_ms"] / 1000 for r in runs]),
            "parts_s": {name.removesuffix("_ms"): seconds([sum(b[name] for b in r["batches"]) / 1000 for r in runs])
                        for name in TIMES},
            "planned_batch_peak_bytes": planned, "sampled_bytes": memory,
            "planned_host_peak_bytes": runs[0]["plan"]["host"]["batch_peak_bytes"],
            "sampled_share_of_plan": memory["both"] / planned}
        if "weather_cache" in runs[0]:
            arms[arm]["weather_cache"] = runs[0]["weather_cache"]
            arms[arm]["weather_cache_by_batch"] = [batch["weather_cache"] for batch in runs[0]["batches"]]
            arms[arm]["allocator"] = {key: max(r["allocator"][key] for r in runs) for key in runs[0]["allocator"]}
    return {"schema": "flexpart-gpu.m1-scale-cohorts.v1",
            **{key: campaign[key] for key in ("source", "particles", "cohort", "repetitions", "revision",
                                              "executable_sha256", "stage_sha256")},
            "adapter": first["adapter"], "particles_sha256": first["last_checkpoint"]["sha256"],
            "ledger_sha256": first["mass_ledger"]["sha256"],
            "matches_reference": bool(expected_particles_sha256), "arms": arms, "state": "PASS"}


def report(args):
    campaign = load(args.campaign / "campaign.json")
    reports = {r["folder"]: load(args.campaign / r["folder"] / "result/report.json") for r in campaign["records"]}
    write_json(args.output, summarize(campaign, reports, args.particles_sha256))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("run", help="execute the campaign")
    command.add_argument("stage", type=Path, help="frozen stage of m1_scale.py")
    command.add_argument("output", type=Path, help="new directory")
    command.add_argument("--source", choices=("point", "spread"), default="spread")
    command.add_argument("--particles", type=int, default=1_000_000)
    command.add_argument("--cohort", type=int, default=400_000)
    command.add_argument("--repetitions", type=int, default=3)
    command.add_argument("--arms", nargs="+", choices=ARMS, default=DEFAULT_ARMS)
    command.set_defaults(action=run)
    command = commands.add_parser("report", help="check and summarize a campaign")
    command.add_argument("campaign", type=Path)
    command.add_argument("output", type=Path, help="new JSON file")
    command.add_argument("--particles-sha256", help="final particles of the ordinary driver")
    command.set_defaults(action=report)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
