#!/usr/bin/env python3
"""Prepare the frozen Europe campaign (#613) and evaluate the receipts of its processes.

``check`` verifies the campaign file against the dataset declaration. ``workload`` writes the input of the
runner of #612 for one arm, once #611 has published the identity of the dataset. ``report`` evaluates
finished processes. ``read_receipt`` is the only function that knows the keys of the runner.
A missing batch, step or boundary, a foreign identity or an open balance is an error, never a pass.
"""
import argparse
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import statistics
import struct

import era5_dataset

ROOT = Path(__file__).resolve().parents[2]
CAMPAIGN = ROOT / "fixtures/scale/europe-48h-50m-613-v1.json"
SCHEMA = "flexpart-gpu.europe-scale-campaign.v1"
WORKLOAD_SCHEMA = "flexpart-gpu.deterministic-workload.v1"  # owned by #612
CHECKPOINTS = ("sample", "close")


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def seconds(text):
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def binary32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def intervals(campaign):
    s = campaign["simulation"]
    return (seconds(s["end_utc"]) - seconds(s["start_utc"])) // s["dt_seconds"]


def check(campaign, root=ROOT):
    """Facts that must hold before the first run. Returns the derived numbers."""
    require(campaign["schema"] == SCHEMA, "unknown campaign schema")
    s, box = campaign["simulation"], campaign["simulation"]["release"]["geometry"]["spread"]
    declaration = era5_dataset.load_json(root / campaign["dataset"]["declaration"])
    plan = era5_dataset.plan(era5_dataset.Dataset(declaration))
    require(plan["request_sha256"] == campaign["dataset"]["request_sha256"], "the campaign names other weather requests")
    require(seconds(declaration["start_utc"]) <= seconds(s["start_utc"]) < seconds(s["end_utc"])
            <= seconds(declaration["end_utc"]), "the run is outside the dataset")
    steps, span = intervals(campaign), seconds(s["end_utc"]) - seconds(s["start_utc"])
    require(steps * s["dt_seconds"] == span, "the step does not divide the run")
    require(s["release"]["time_utc"] == s["start_utc"], "the release is not at the start")
    species = (root / s["species"]["file"]).read_bytes()
    require(hashlib.sha256(species).hexdigest() == s["species"]["sha256"], "the species file changed")
    region = declaration["region"]
    west, east = box["lon_deg"][0] - region["west"], region["east"] - box["lon_deg"][1]
    south, north = box["lat_deg"][0] - region["south"], region["north"] - box["lat_deg"][1]
    require(min(west, east, south, north) > 0, "the release touches the edge of the domain")
    # Shortest way to a lateral edge. A degree of longitude is shortest at the northern edge of the box.
    degree_km = 2 * math.pi * 6371.0 / 360
    distance_km = degree_km * min(min(west, east) * math.cos(math.radians(box["lat_deg"][1])), south, north)
    return {"intervals": steps, "boundaries": steps + 1,
            "analyses_per_pass": span // plan["coverage"]["analysis_interval_seconds"] + 1,
            "grid": [plan["grid"]["nx"], plan["grid"]["ny"]], "particle_mass_kg": s["mass_kg"] / s["particles"],
            "shortest_way_out_km": distance_km, "wind_to_leave_in_first_step_m_s": distance_km * 1000 / s["dt_seconds"]}


def simulation(campaign, dataset_sha256):
    """The physical definition with the identity of the verified dataset."""
    declaration = era5_dataset.load_json(ROOT / campaign["dataset"]["declaration"])
    return {"dataset": {"id": declaration["id"], "dataset_sha256": dataset_sha256}} | campaign["simulation"]


def workload(campaign, arm, dataset_sha256):
    """Input of the runner. The arms differ only in the weather cache."""
    require(era5_dataset.is_sha256(dataset_sha256), "the dataset identity is no SHA-256")
    return {"schema": WORKLOAD_SCHEMA, "id": f"{campaign['id']}-{arm}", "simulation": simulation(campaign, dataset_sha256),
            "resources": campaign["budget"] | {"weather_cache": campaign["weather_cache"][arm], "partition": None},
            "output": campaign["output"]}


def read_receipt(raw):
    """Keys of the runner of #612 to names of this file."""
    timing = raw["timing"]
    return {"state": raw["state"], "simulation": raw["workload"]["simulation"], "resources": raw["workload"]["resources"],
            "output": raw["workload"]["output"], "adapter": raw["adapter"], "executable_sha256": raw["executable_sha256"],
            "plan": raw["plan"], "batches": raw["batches"], "process_ms": raw["process_wall_ms"],
            "model_ms": timing["model_wall_ms"], "stages_ms": timing["stages_ms"], "weather_parts_ms": timing["weather_parts_ms"],
            "startup_ms": timing["startup"], "preparations": raw["weather"]["preparations"], "cache": raw["weather"]["cache"],
            "ledger_state": raw["ledger"]["state"], "ledger_sha256": raw["ledger"]["sha256"],
            "steps": raw["particle_steps"], "population": raw["population"], "memory": raw["memory"],
            "ledger_readbacks": raw["cohort_execution"]["ledger_readbacks"], "unmeasured": raw["unmeasured"]}


def population(campaign, steps):
    """Living and exited particles at each boundary from the masses. All particles have the same mass."""
    mass, total = binary32(campaign["simulation"]["mass_kg"] / campaign["simulation"]["particles"]), campaign["simulation"]["particles"]
    dt = campaign["simulation"]["dt_seconds"]
    require([s["time_seconds"] for s in steps] == [dt * i for i in range(intervals(campaign) + 1)], "ledger boundaries are missing")

    def count(kilograms):
        require(math.isfinite(kilograms) and kilograms >= 0, "the ledger holds a negative or nonfinite mass")
        particles = round(kilograms / mass)
        require(abs(kilograms / mass - particles) < 1e-3, "a ledger mass is no whole number of particles")
        return particles

    injected = exited = 0
    live_at_start, live_at_close, exits = [], [], []
    for step in steps:
        require(len(step["species"]) == 1, "one species expected")
        rows = {row["phase"]: row for row in step["species"][0]}
        require(set(CHECKPOINTS) <= rows.keys(), "a boundary has no checkpoint")
        injected += count(rows["release"]["transfer_kg"]) if "release" in rows else 0
        left = count(rows["horizontal_exit"]["transfer_kg"]) if "horizontal_exit" in rows else 0
        exited += left
        others = [r for phase, r in rows.items() if phase not in ("release", "horizontal_exit")]
        require(all(r["transfer_kg"] == 0 for r in others), "mass went into a sink of disabled physics")
        live_at_start.append(count(rows["sample"]["airborne_kg"]))
        live_at_close.append(count(rows["close"]["airborne_kg"]))
        exits.append(left)
        require(injected == total, "not every particle was released at the start")
        require(live_at_close[-1] + exited == total, "living and exited particles do not add up")
    return {"live_at_start": live_at_start, "live_at_close": live_at_close, "exits": exits, "exited": exited}


def evaluate(campaign, dataset_sha256, raw, ledger):
    """One process: acceptance first, then the numbers. ``ledger`` holds the bytes of ``ledger.json``."""
    r = read_receipt(raw)
    steps, total = intervals(campaign), campaign["simulation"]["particles"]
    require(r["state"] == "COMPLETE" and r["ledger_state"] == "PASS", "the run is not confirmed")
    require(r["simulation"] == simulation(campaign, dataset_sha256), "the run simulated something else")
    arm = next((name for name in campaign["weather_cache"]
                if r["resources"] == workload(campaign, name, dataset_sha256)["resources"]), None)
    require(arm is not None and r["output"] == campaign["output"], "the resources or the output belong to no arm")
    ranges = [(c["start"], c["end"]) for batch in r["batches"] for c in batch["cohorts"]]
    require([a for a, _ in ranges] == [0] + [b for _, b in ranges[:-1]] and ranges[-1][1] == total
            and all(a < b for a, b in ranges), "the cohorts do not cover every particle once")
    require(len(r["batches"]) == r["plan"]["batch_count"], "a planned batch is missing")
    require(all(len(batch["step_ms"]) == steps + 1 for batch in r["batches"]), "a batch has not all steps")
    require(hashlib.sha256(ledger).hexdigest() == r["ledger_sha256"], "the ledger file is not the one of the receipt")
    people = population(campaign, json.loads(ledger)["steps"])
    require(r["population"]["active_by_interval"] == people["live_at_start"][:steps]
            and r["population"]["exits_by_interval"] == people["exits"][:steps], "receipt and ledger count differently")

    model = r["model_ms"] / 1000
    parts = {name: value / 1000 for name, value in r["stages_ms"].items()}
    parts["other"] = model - sum(parts.values())
    transport = parts["transport_with_ledger_readback"]
    active, dispatched = sum(people["live_at_start"][:steps]), total * steps
    require((r["steps"]["active"], r["steps"]["dispatched"]) == (active, dispatched), "the particle-steps are incomplete")
    return {"arm": arm, "adapter": r["adapter"], "executable_sha256": r["executable_sha256"],
            "process_s": r["process_ms"] / 1000, "model_s": model, "startup_ms": r["startup_ms"], "parts_s": parts,
            "weather_parts_s": {name: value / 1000 for name, value in r["weather_parts_ms"].items()},
            "preparations": r["preparations"], "cache": r["cache"], "cohorts": len(ranges), "batches": len(r["batches"]),
            "cohort_capacity": r["plan"]["cohort_capacity"], "memory": r["memory"], "ledger_readbacks": r["ledger_readbacks"],
            "dispatched_steps": dispatched, "active_steps": active, "active_share": active / dispatched,
            "ns_per_active_step": transport * 1e9 / active, "ns_per_dispatched_step": transport * 1e9 / dispatched,
            "ledger_sha256": r["ledger_sha256"], "exited": people["exited"],
            "live_at_close": people["live_at_close"], "exits": people["exits"], "unmeasured": r["unmeasured"]}


def compare(campaign, runs):
    """Judge all processes with the thresholds that were fixed before the first run."""
    rules = campaign["interpretation"]
    require(any(run["arm"] == "uncached" for run in runs), "the baseline without cache is missing")
    for key in ("ledger_sha256", "executable_sha256", "adapter"):
        require(all(run[key] == runs[0][key] for run in runs), f"the processes differ in {key}")
    times = {}
    for run in runs:
        times.setdefault(run["arm"], []).append(run["model_s"])
    medians = {arm: statistics.median(values) for arm, values in times.items()}
    fastest = min(medians, key=medians.get)
    best = [run for run in runs if run["arm"] == fastest]
    result = {"model_s": {arm: {"median": medians[arm], "min": min(v), "max": max(v), "processes": len(v)}
                          for arm, v in times.items()}, "fastest_arm": fastest,
              "sustained_load": runs[0]["active_share"] >= rules["min_active_step_share"],
              "bottlenecks": sorted((name for name in best[0]["parts_s"] if statistics.median(
                  run["parts_s"][name] / run["model_s"] for run in best) >= rules["bottleneck_share"]))}
    if len(times) == 2:
        a, b = times["uncached"], times["cached"]
        change = 1 - medians["cached"] / medians["uncached"]
        apart = max(b) < min(a) or max(a) < min(b)
        result["cache"] = {"time_saved_share": change,
                           "finding": apart and min(len(a), len(b)) > 1
                           and abs(change) >= rules["min_relative_time_difference"]}
    return result


def write(path, value):
    require(not path.exists(), f"{path} exists already")
    path.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    prepare = commands.add_parser("workload")
    prepare.add_argument("arm", choices=("uncached", "cached"))
    report = commands.add_parser("report")
    for command in (prepare, report):
        command.add_argument("output", type=Path)
        command.add_argument("--dataset-sha256", required=True, help="identity that #611 published")
    report.add_argument("runs", type=Path, nargs="+", help="folders with receipt.json and ledger.json")
    arguments = parser.parse_args()
    data = CAMPAIGN.read_bytes()
    campaign, identity = json.loads(data), hashlib.sha256(data).hexdigest()
    facts = check(campaign)
    if arguments.command == "check":
        print(json.dumps({"campaign_sha256": identity} | facts, indent=1))
    elif arguments.command == "workload":
        write(arguments.output, workload(campaign, arguments.arm, arguments.dataset_sha256))
    else:
        receipts = [(folder / "receipt.json").read_bytes() for folder in arguments.runs]
        runs = [evaluate(campaign, arguments.dataset_sha256, json.loads(receipt), (folder / "ledger.json").read_bytes())
                for folder, receipt in zip(arguments.runs, receipts)]
        write(arguments.output, {
            "schema": "flexpart-gpu.europe-scale-report.v1", "campaign": campaign["id"], "campaign_sha256": identity,
            "dataset_sha256": arguments.dataset_sha256, "state": "PASS", "comparison": compare(campaign, runs),
            "receipt_sha256": [hashlib.sha256(receipt).hexdigest() for receipt in receipts], "processes": runs})


if __name__ == "__main__":
    main()
