#!/usr/bin/env python3
"""Prepare the frozen Europe campaigns (#613, #614) and evaluate the receipts of their processes.

``check`` verifies a campaign file against the dataset declaration. ``workload`` writes the input of the
runner of #612 for one arm, once #611 has published the identity of the dataset. ``report`` evaluates
finished processes. ``read_receipt`` is the only function that knows the keys of the runner.
A missing batch, step or boundary, a foreign identity or an open balance is an error, never a pass.

#613 owns its arms and budgets in the campaign file. #614 freezes only the workload. Its program, budgets,
caches and stop limits are in an execution file, which exists after the hardware qualification: ``--execution``.
Its report adds the course of the run, the memory over time and the comparison with #613. Fewer living
particles make a step cheaper. So only the common period with the same population compares performance.
``estimate`` calculates the time of a run from the receipts of #613.
"""
import argparse
import csv
from datetime import datetime
import hashlib
import io
import json
import math
from pathlib import Path
import re
import statistics
import struct
import zipfile

import era5_dataset

ROOT = Path(__file__).resolve().parents[2]
CAMPAIGN = ROOT / "fixtures/scale/europe-48h-50m-613-v1.json"
CAMPAIGN_21D = ROOT / "fixtures/scale/europe-21d-50m-614-v1.json"
SCHEMA = "flexpart-gpu.europe-scale-campaign.v1"
SCHEMA_OPEN = "flexpart-gpu.europe-scale-campaign.v2"  # without arms and budgets
# v1 is the execution of run 1. v2 also names the admission of the dataset (#813) and the plan of the device. Only v2 can start.
EXECUTION_SCHEMA_V1 = "flexpart-gpu.europe-scale-execution.v1"
EXECUTION_SCHEMA = "flexpart-gpu.europe-scale-execution.v2"
PLAN = ("batches", "cohort_capacity", "device_peak_bytes", "host_peak_bytes")
WORKLOAD_SCHEMA = "flexpart-gpu.deterministic-workload.v1"  # owned by #612
CHECKPOINTS = ("sample", "close")
DAY_SECONDS = 86_400
# Columns of ``samples.csv``. ``europe_run.py`` writes them.
SAMPLES = ("seconds", "bracket", "dedicated_bytes", "shared_bytes", "working_set_bytes", "host_free_bytes", "builds",
           "clock_mhz", "temperature_c", "utilisation_percent")
MEMORY_SAMPLES = ("dedicated_bytes", "shared_bytes", "working_set_bytes")
# A trend needs samples from the whole run: at least this many, and no longer gap. #613 had one every 16 s.
MIN_SAMPLES, MAX_SAMPLE_GAP_S = 30, 300


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def seconds(text):
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def binary32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def intervals(campaign):
    s = campaign["simulation"]
    return (seconds(s["end_utc"]) - seconds(s["start_utc"])) // s["dt_seconds"]


def analyses_per_pass(campaign):
    hours = era5_dataset.load_json(ROOT / campaign["dataset"]["declaration"])["analysis_interval_hours"]
    s = campaign["simulation"]
    return int((seconds(s["end_utc"]) - seconds(s["start_utc"])) // (hours * 3600)) + 1


def frozen(root, file, identity):
    """Bytes of a file that another one names with its SHA-256."""
    data = (root / file).read_bytes()
    require(sha256(data) == identity, f"{file} has another identity")
    return data


def check(campaign, root=ROOT):
    """Facts that must hold before the first run. Returns the derived numbers."""
    require(campaign["schema"] in (SCHEMA, SCHEMA_OPEN), "unknown campaign schema")
    if campaign["schema"] == SCHEMA_OPEN:
        base = json.loads(frozen(root, campaign["baseline"]["campaign"], campaign["baseline"]["campaign_sha256"]))
        same = {"end_utc": base["simulation"]["end_utc"]}
        require(campaign["simulation"] | same == base["simulation"] and campaign["output"] == base["output"],
                "the workload differs from the baseline in more than its end")
        require(campaign["dataset"]["request_sha256"] == base["dataset"]["request_sha256"], "other weather than the baseline")
        require(not {"budget", "resources", "weather_cache", "stop"} & campaign.keys(),
                "the execution does not belong into the workload")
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


# The runner decides on these from its budgets, its batch loop and the run since #573, #662, #663 and #618 were adopted.
AUTOMATIC_RESOURCES = ("weather_lookahead", "weather_host_cache", "preparation_between_steps", "transport_order")


def bind_execution(campaign, execution):
    """The campaign with its qualified execution. Everything open in the template must be decided."""
    require(campaign["schema"] == SCHEMA_OPEN, "this campaign owns its execution")
    require(execution["schema"] in (EXECUTION_SCHEMA_V1, EXECUTION_SCHEMA), "unknown execution schema")
    parts = {"schema", "id", "campaign", "program", "adapter", "resources", "stop", "decisions"}
    require(execution.keys() == parts | ({"admission", "plan"} if execution["schema"] == EXECUTION_SCHEMA else set()),
            "the execution has missing or unknown parts")
    require(isinstance(execution["id"], str) and re.fullmatch(r"[A-Za-z0-9._-]+", execution["id"]), "the execution has no name")
    require(execution["decisions"].keys() == campaign["open_until_qualification"].keys(), "other decisions than the open ones")
    for name, decision in execution["decisions"].items():
        require(isinstance(decision, str) and decision.strip(), f"{name} is not decided")
    require(execution["program"].keys() == {"executable_sha256", "source_revision"}
            and era5_dataset.is_sha256(execution["program"]["executable_sha256"])
            and re.fullmatch(r"[0-9a-f]{40}", execution["program"]["source_revision"] or ""), "the program is not identified")
    require(execution["adapter"].keys() == {"name", "driver_info"} and all(execution["adapter"].values()),
            "the adapter is not identified")
    if execution["schema"] == EXECUTION_SCHEMA:
        admission = execution["admission"]
        require(admission.keys() == {"receipt", "identity"} and admission["receipt"].keys() == {"file", "sha256"},
                "the admission of the dataset is not identified")
        require(admission["identity"].get("executable_sha256") == execution["program"]["executable_sha256"],
                "the admission is for another program")
        require(admission["identity"].get("dataset_sha256") == campaign["dataset"]["dataset_sha256"],
                "the admission is for another dataset")
        require(execution["plan"].keys() == set(PLAN) and all(type(value) is int and value > 0 for value in execution["plan"].values()),
                f"the plan needs {', '.join(PLAN)}")
    resources, stop = execution["resources"], execution["stop"]
    for name in campaign["excluded_resources"]:
        require(resources.get(name) is None, f"{name} is excluded: {campaign['excluded_resources'][name]}")
    for name in AUTOMATIC_RESOURCES:
        require(name not in resources, f"{name} is no resource: the runner plans it (docs/dataset-simulations.md#memory-policy)")

    def positive(value):
        return type(value) is int and value > 0
    for place in ("host", "gpu"):
        budget, reserve = resources.get(f"{place}_budget_bytes"), resources.get(f"{place}_reserve_bytes")
        require(positive(budget) and positive(reserve) and reserve < budget, f"the {place} budget is not fixed")
    require(stop.keys() == {"process_seconds", "stalled_bracket_seconds", "available_host_bytes_at_start",
                            "available_host_bytes_min", "free_disk_bytes_at_start"} and all(map(positive, stop.values())),
            "the stop limits are not fixed")
    return campaign | {"execution": execution}


def arms(campaign):
    """Name and memory policy of each arm. #614 has one arm, its qualified execution."""
    if campaign["schema"] == SCHEMA:
        return {arm: campaign["budget"] | {"weather_cache": cache, "partition": None}
                for arm, cache in campaign["weather_cache"].items()}
    require("execution" in campaign, "the execution is open until the hardware qualification")
    return {campaign["execution"]["id"]: campaign["execution"]["resources"]}


def workload(campaign, arm, dataset_sha256):
    """Input of the runner. The arms differ only in their resources."""
    require(era5_dataset.is_sha256(dataset_sha256), "the dataset identity is no SHA-256")
    require(dataset_sha256 == campaign["dataset"].get("dataset_sha256", dataset_sha256), "another dataset than declared")
    require(arm in arms(campaign), f"unknown arm {arm}")
    return {"schema": WORKLOAD_SCHEMA, "id": f"{campaign['id']}-{arm}", "simulation": simulation(campaign, dataset_sha256),
            "resources": arms(campaign)[arm], "output": campaign["output"]}


def selected(resources):
    """The runner leaves options out of its receipt that are off."""
    return {name: value for name, value in resources.items() if value is not None and value is not False}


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
    arm = next((name for name, resources in arms(campaign).items() if selected(r["resources"]) == selected(resources)), None)
    require(arm is not None and r["output"] == campaign["output"], "the resources or the output belong to no arm")
    if "execution" in campaign:
        qualified = campaign["execution"]
        require(r["executable_sha256"] == qualified["program"]["executable_sha256"], "another program than qualified")
        require({name: r["adapter"].get(name) for name in qualified["adapter"]} == qualified["adapter"],
                "another adapter or driver than qualified")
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
    if campaign["schema"] == SCHEMA:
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


def spread(values):
    return {"min": min(values), "median": statistics.median(values), "max": max(values)}


def ratio(value, unit):
    return value / unit if unit else None


def transport_by_interval(raw):
    """Seconds of each transport interval, summed over the batches. The closing boundary moves nothing."""
    return [sum(column) / 1000 for column in zip(*(batch["step_ms"][:-1] for batch in raw["batches"]))]


def course(campaign, raw, run):
    """Population, exits and cost of each simulated day."""
    total, per_day = campaign["simulation"]["particles"], DAY_SECONDS // campaign["simulation"]["dt_seconds"]
    active, transport, days = raw["population"]["active_by_interval"], transport_by_interval(raw), []
    for first in range(0, len(active), per_day):
        part = slice(first, first + per_day)
        steps, spent, dispatched = sum(active[part]), sum(transport[part]), total * len(active[part])
        days.append({"day": first // per_day + 1, "active_steps": steps, "dispatched_steps": dispatched,
                     "active_share": steps / dispatched, "living_at_end": run["live_at_close"][part][-1],
                     "exits": sum(run["exits"][part]), "transport_s": spent,
                     "ns_per_active_step": ratio(spent * 1e9, steps), "ns_per_dispatched_step": spent * 1e9 / dispatched})
    limit = campaign["interpretation"]["min_active_step_share"] * total
    loaded = next((i for i, living in enumerate(active) if living < limit), len(active))
    return {"days": days, "hours_above_the_load_limit": loaded * campaign["simulation"]["dt_seconds"] / 3600}


def batch_costs(raw):
    """Parts of each batch in seconds. Equal batches at the start and at the end show a drift."""
    rows = []
    for batch in raw["batches"]:
        particles = sum(c["end"] - c["start"] for c in batch["cohorts"])
        rows.append({"cohorts": len(batch["cohorts"]), "particles": particles, "horizon_s": batch["horizon_ms"] / 1000,
                     "weather_s": batch["weather_ms"] / 1000, "adoption_s": batch["adoption_ms"] / 1000,
                     "transport_s": batch["transport_with_ledger_readback_ms"] / 1000,
                     "allocation_s": batch["allocation_ms"] / 1000,
                     "confirmation_s": batch["confirmation_and_particle_readback_ms"] / 1000})
    full = [row["horizon_s"] for row in rows if row["particles"] == rows[0]["particles"]]
    return {"batches": rows, "full_batch_s": spread(full), "last_to_first_full_batch": full[-1] / full[0]}


def weather_costs(campaign, raw):
    """Preparations and caches. The counters must explain every analysis of every batch."""
    weather, batches, per_pass = raw["weather"], raw["batches"], analyses_per_pass(campaign)
    records, cache, total = weather["records"], weather["cache"], weather["cache"]["total"]
    first, span = seconds(campaign["simulation"]["start_utc"]), seconds(campaign["simulation"]["end_utc"])
    interval = (span - first) // (per_pass - 1)
    require(sorted({r["epoch_s"] for r in records}) == list(range(first, span + 1, interval)),
            "the prepared analyses do not cover the period")
    passes = [batch["weather_cache"] for batch in batches]
    require(all(p["hits"] + p["misses"] == per_pass for p in passes), "a batch did not get all analyses")
    require(all(sum(p[name] for p in passes) == total[name] for name in ("hits", "misses", "prepared")),
            "the cache counters do not add up")
    require(len(records) == weather["preparations"] == total["prepared"] == total["misses"],
            "the preparations do not agree with the cache counters")
    requested, parts = per_pass * len(batches), raw["timing"]["weather_parts_ms"]
    host = raw.get("weather_host_cache")
    if host:
        served = host["statistics"]["total"]
        require(served["hits"] + served["misses"] == len(records) and host["avoided_host_preparations"] == served["hits"],
                "the host cache does not explain the preparations")
    stood = raw["timing"]["stages_ms"]["weather"] / 1000
    return {"analyses_per_pass": per_pass, "requested": requested, "device_preparations": len(records),
            "host_preparations": len(records) - (host["avoided_host_preparations"] if host else 0),
            "repeated_device_preparations": len(records) - per_pass, "transport_stood_still_s": stood,
            "stood_still_s_per_requested_analysis": stood / requested,
            "parts_s": {name: value / 1000 for name, value in parts.items()},
            "parts_overlap_the_transport": "weather_lookahead" in raw, "cache": cache,
            "host_cache": host, "lookahead": raw.get("weather_lookahead")}


def read_samples(text):
    rows = list(csv.reader(io.StringIO(text)))
    require(rows and tuple(rows[0]) == SAMPLES, "the samples have other columns")
    return [dict(zip(SAMPLES, map(float, row), strict=True)) for row in rows[1:]]


def memory_course(campaign, raw, samples):
    """Memory of the process, sampled from outside, in the three thirds of the run.

    The median hides the short peaks of preparations and releases, which one sample in 16 s hits by chance.
    """
    memory = {"receipt": raw["memory"], "state": "UNMEASURED"}
    end = raw["process_wall_ms"] / 1000
    times = [0.0, *(row["seconds"] for row in samples), end]
    if len(samples) < MIN_SAMPLES or max(b - a for a, b in zip(times, times[1:])) > MAX_SAMPLE_GAP_S:
        return memory
    thirds = [[row for row in samples if end * i / 3 <= row["seconds"] < end * (i + 1) / 3 or (i == 2 and row["seconds"] >= end)]
              for i in range(3)]
    if not all(thirds) or not any(row["dedicated_bytes"] for row in samples):
        return memory
    medians = {name: [statistics.median(row[name] for row in third) for third in thirds] for name in MEMORY_SAMPLES}
    # Shared device memory is part of the working set or small, so it has no verdict of its own.
    growth = {name: medians[name][2] / medians[name][0] - 1 for name in ("dedicated_bytes", "working_set_bytes")}
    limit = campaign["interpretation"]["max_memory_growth_share"]
    return memory | {
        "state": "GROWING" if max(growth.values()) > limit else "STEADY", "samples": len(samples),
        "median_by_third": medians, "growth_share": growth,
        "sampled_peak": {name: max(row[name] for row in samples) for name in MEMORY_SAMPLES},
        "host_free_bytes_min": min(row["host_free_bytes"] for row in samples),
        "samples_with_a_compiler": sum(row["builds"] > 0 for row in samples),
        "temperature_c_max": max(row["temperature_c"] for row in samples),
        "clock_mhz_median": statistics.median(row["clock_mhz"] for row in samples),
        "utilisation_percent_mean": statistics.fmean(row["utilisation_percent"] for row in samples)}


def baseline_runs(campaign, root=ROOT):
    """The accepted processes of #613, evaluated by the same code: (campaign, [(receipt, run), ...])."""
    named = campaign["baseline"]
    base = json.loads(frozen(root, named["campaign"], named["campaign_sha256"]))
    runs = []
    with zipfile.ZipFile(io.BytesIO(frozen(root, named["runs"], named["runs_sha256"]))) as files:
        for name in named["processes"]:
            raw = json.loads(files.read(f"{name}/receipt.json"))
            runs.append((raw, evaluate(base, campaign["dataset"]["dataset_sha256"], raw, files.read(f"{name}/ledger.json"))))
    return base, runs


def unit_costs(raw, run):
    """Seconds for each unit of work, for a run of any length and partition."""
    parts, brackets = run["parts_s"], raw["cohort_execution"]["adopted_brackets"]
    requested = sum(batch["weather_cache"]["hits"] + batch["weather_cache"]["misses"] for batch in raw["batches"])
    transport = parts["transport_with_ledger_readback"]
    return {"transport_ns_per_active_step": transport * 1e9 / run["active_steps"],
            "transport_ns_per_dispatched_step": transport * 1e9 / run["dispatched_steps"],
            "weather_s_per_requested_analysis": parts["weather"] / requested,
            "other_s_per_adopted_bracket": (run["model_s"] - transport - parts["weather"]) / brackets}


def against_baseline(campaign, candidates):
    """Compare with #613. ``candidates`` are pairs of receipt and evaluated run.

    Exited particles still take a slot, but cost little. A longer run has fewer living particles, so its cost for a
    dispatched step falls without any faster code. A finding therefore needs the common period and equal populations.
    """
    rules, (base, reference) = campaign["interpretation"], baseline_runs(campaign)
    window = intervals(base)

    def start(run):
        return run["live_at_close"][:window], run["exits"][:window]
    equal = all(start(run) == start(reference[0][1]) for _, run in candidates)
    times = [[sum(transport_by_interval(raw)[:window]) for raw, _ in runs] for runs in (reference, candidates)]
    change = 1 - statistics.median(times[1]) / statistics.median(times[0])
    apart = max(times[1]) < min(times[0]) or max(times[0]) < min(times[1])
    enough = min(map(len, times)) >= rules["min_processes_for_a_time_finding"]
    finding = equal and enough and apart and abs(change) >= rules["min_relative_time_difference"]
    costs = [{name: statistics.median(unit_costs(raw, run)[name] for raw, run in runs)
              for name in unit_costs(*runs[0])} for runs in (reference, candidates)]
    shares = [runs[0][1]["active_share"] for runs in (reference, candidates)]
    return {
        "common_period": {
            "hours": window * base["simulation"]["dt_seconds"] / 3600, "equal_population": equal,
            "transport_s": {"baseline": times[0], "candidate": times[1]}, "transport_time_saved_share": change if equal else None,
            "finding": ("faster" if change > 0 else "slower") if finding else "none"},
        "whole_run": {
            "active_share": {"baseline": shares[0], "candidate": shares[1]},
            "comparable_load": abs(shares[1] - shares[0]) < rules["min_relative_time_difference"] * shares[0],
            "unit_costs": {"baseline": costs[0], "candidate": costs[1]},
            "relative_to_baseline": {name: costs[1][name] / costs[0][name] for name in costs[0]},
            "note": "no performance finding: a dispatched step of an exited particle costs almost nothing"}}


def estimate(campaign, batches):
    """Seconds of a run without any cache or overlap, from the cost of each unit in #613.

    Upper: no particle leaves. Lower: every particle has left after the period of #613.
    """
    base, reference = baseline_runs(campaign)
    costs = [unit_costs(raw, run) for raw, run in reference]
    steps, window, total = intervals(campaign), intervals(base), campaign["simulation"]["particles"]
    passes = analyses_per_pass(campaign)
    weather = batches * passes * max(c["weather_s_per_requested_analysis"] for c in costs)
    other = batches * (passes - 1) * max(c["other_s_per_adopted_bracket"] for c in costs)
    full = max(day["ns_per_active_step"] for raw, run in reference for day in course(base, raw, run)["days"])
    # The first step contains the start of the program. The others lie on a line over the living particles.
    empty = min(statistics.linear_regression(raw["population"]["active_by_interval"][1:],
                                             transport_by_interval(raw)[1:]).intercept for raw, _ in reference)
    require(empty > 0, "the baseline gives no cost of an empty step")
    least = min(sum(transport_by_interval(raw)) for raw, _ in reference) + (steps - window) * empty
    most = full * total * steps / 1e9
    return {"batches": batches, "weather_s": weather, "other_s": other, "transport_s": [least, most],
            "model_s": [weather + other + least, weather + other + most]}


def load_run(campaign, folder):
    """Receipt, ledger and samples of one process. #614 also needs the accepted end of the process."""
    if campaign["schema"] == SCHEMA:
        return (folder / "receipt.json").read_bytes(), (folder / "ledger.json").read_bytes(), None
    outcome = json.loads((folder / "outcome.json").read_bytes())
    require(outcome["state"] == "ACCEPTED" and outcome["exit_code"] == 0, f"{folder} has no accepted process")
    receipt = (folder / "run/receipt.json").read_bytes()
    require(outcome["receipt_sha256"] == sha256(receipt), f"{folder} has another receipt than its process")
    samples = (folder / "samples.csv").read_bytes()
    require(outcome["samples_sha256"] == sha256(samples), f"{folder} has other samples than its process")
    return receipt, (folder / "run/ledger.json").read_bytes(), samples.decode()


def long_report(campaign, runs):
    """What #614 needs in addition. ``runs`` are tuples of receipt, evaluated run and samples.

    The state is PASS only for a complete run whose memory was seen and did not grow, without a build beside it.
    """
    details = [{"course": course(campaign, raw, run), "costs": batch_costs(raw), "weather": weather_costs(campaign, raw),
                "memory": memory_course(campaign, raw, read_samples(samples))} for raw, run, samples in runs]
    memory = [detail["memory"] for detail in details]
    limits = []
    if any(m["state"] == "GROWING" for m in memory):
        limits.append("the memory of the process grew")
    if any(m["state"] == "UNMEASURED" for m in memory):
        limits.append("the memory over time was not measured")
    if any(m.get("samples_with_a_compiler") for m in memory):
        limits.append("a build ran beside the process, so the times are not exclusive")
    state = "FAIL" if any(m["state"] == "GROWING" for m in memory) else "INCOMPLETE" if limits else "PASS"
    if any(run["active_share"] < campaign["interpretation"]["min_active_step_share"] for _, run, _ in runs):
        limits.append("the load was not sustained: this run proves duration and stability, a sustained load needs its own case")
    return {"state": state, "limitations": limits, "details": details,
            "against_baseline": against_baseline(campaign, [(raw, run) for raw, run, _ in runs])}


def write(path, value):
    require(not path.exists(), f"{path} exists already")
    path.write_text(json.dumps(value, indent=1) + "\n", encoding="utf-8", newline="\n")


def load_campaign(path, execution=None):
    """A campaign file with its identity. An execution names its own campaign."""
    if execution:
        declared = json.loads(execution.read_bytes())
        data = frozen(ROOT, declared["campaign"]["file"], declared["campaign"]["sha256"])
        campaign = bind_execution(json.loads(data), declared)
    else:
        data = path.read_bytes()
        campaign = json.loads(data)
    return campaign, sha256(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--campaign", type=Path, default=CAMPAIGN, help="campaign file, default #613")
    parser.add_argument("--execution", type=Path, help="qualified execution of #614; it names its campaign")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    commands.add_parser("estimate").add_argument("batches", type=int, help="batch count of the plan")
    prepare = commands.add_parser("workload")
    prepare.add_argument("arm", help="uncached or cached for #613, the name of the execution for #614")
    report = commands.add_parser("report")
    for command in (prepare, report):
        command.add_argument("output", type=Path)
        command.add_argument("--dataset-sha256", help="identity that #611 published, if the campaign does not name it")
    report.add_argument("runs", type=Path, nargs="+", help="folders with receipt.json and ledger.json, or of europe_run.py")
    arguments = parser.parse_args()
    campaign, identity = load_campaign(arguments.campaign, arguments.execution)
    facts = check(campaign)
    if arguments.command == "check":
        print(json.dumps({"campaign_sha256": identity} | facts, indent=1))
        return
    if arguments.command == "estimate":
        print(json.dumps(estimate(campaign, arguments.batches), indent=1))
        return
    dataset = arguments.dataset_sha256 or campaign["dataset"].get("dataset_sha256")
    if arguments.command == "workload":
        write(arguments.output, workload(campaign, arguments.arm, dataset))
        return
    files = [load_run(campaign, folder) for folder in arguments.runs]
    receipts = [json.loads(receipt) for receipt, _, _ in files]
    runs = [evaluate(campaign, dataset, raw, ledger) for raw, (_, ledger, _) in zip(receipts, files)]
    result = {
        "schema": "flexpart-gpu.europe-scale-report.v1", "campaign": campaign["id"], "campaign_sha256": identity,
        "dataset_sha256": dataset, "state": "PASS", "comparison": compare(campaign, runs),
        "receipt_sha256": [sha256(receipt) for receipt, _, _ in files], "processes": runs}
    if "execution" in campaign:
        result |= {"schema": "flexpart-gpu.europe-scale-report.v2", "execution": campaign["execution"],
                   "execution_sha256": sha256(arguments.execution.read_bytes())}
        result |= long_report(campaign, [(raw, run, samples) for raw, run, (_, _, samples) in zip(receipts, runs, files)])
    write(arguments.output, result)
    require(result["state"] == "PASS", f"{result['state']}: {'; '.join(result.get('limitations', []))}")


if __name__ == "__main__":
    main()
