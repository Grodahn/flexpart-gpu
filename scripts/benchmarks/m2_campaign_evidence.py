"""Judge the evidence of the M2 hardware campaign (#154, phase F) and write its report.

This module reads files only. It checks one plan or run against the registered protocol, evaluates the
registered criteria and summarizes a campaign folder. It decides nothing about adoption: a hardware gate stays
open until the owner of the issue closes it.
"""
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics

RUN_SCHEMA = "flexpart-gpu.deterministic-run.v1"  # owned by the runner of #612
REPORT_SCHEMA = "flexpart-gpu.m2-hardware-report.v1"
SAMPLE_COLUMNS = ("t_s", "dedicated", "shared", "working_set", "host_free")
# Phases of ``device_allocator_by_phase`` in each batch of a receipt, owned by ``m1-scale-run``.
PHASES = ("cohort_allocation", "first_preparation", "release", "transport", "later_preparations", "confirmation")
WINDOWS = ("before_first_bracket", "first_bracket_with_release", "later_brackets")


class Failed(Exception):
    """A registered requirement does not hold. ``halt`` ends the campaign, not only the series."""

    def __init__(self, cause, halt=False):
        super().__init__(cause)
        self.halt = halt


def require(condition, cause, halt=False):
    if not condition:
        raise Failed(cause, halt)


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(1 << 20):
            value.update(block)
    return value.hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def lookup(value, key):
    """The value at a dotted key. The empty key is the whole; a missing part is a failure."""
    for part in filter(None, key.split(".")):
        require(isinstance(value, dict) and part in value, f"the report has no {key}")
        value = value[part]
    return value


def require_values(value, expected, name):
    for key, wanted in expected.items():
        found = lookup(value, key)
        require(found == wanted, f"{name}: {key} is {found}, registered is {wanted}")


# ---------------------------------------------------------------- one process


def outcome(record, folder, confirmed):
    """How the process ended (#665). The outer record never pretends to be a report of the runner."""
    if record["timed_out"]:
        return "TIMEOUT"
    if record["exit_code"] == 0 and (folder / confirmed).is_file() and not (folder / "failure.json").exists():
        return "CONFIRMED"
    return "FAILURE_RECEIPT" if (folder / "failure.json").is_file() else "NO_REPORT"


def require_confirmed(record, folder, confirmed):
    ended = record["outcome"] = outcome(record, folder, confirmed)
    if ended == "FAILURE_RECEIPT":
        failure = record["failure_receipt"] = load(folder / "failure.json")
        lost = "lost" in str(failure.get("error")).lower()
        raise Failed(f"the runner failed at stage {failure.get('stage')}: {failure.get('error')}", halt=lost)
    require(ended == "CONFIRMED", f"{ended}: exit code {record['exit_code']} without a confirmed report", halt=True)
    return load(folder / confirmed)


def check_identity(report, arm, expected, frozen):
    """The report belongs to the frozen program, adapter, dataset and declaration."""
    require(report["schema"] == RUN_SCHEMA, "unknown report schema")
    require(report["executable_sha256"] == frozen["executable_sha256"], "another program", halt=True)
    for key, value in frozen["adapter"].items():
        require(report["adapter"].get(key) == value, f"another adapter: {key} is {report['adapter'].get(key)}", halt=True)
    require(report["workload"]["sha256"] == arm["sha256"], "another workload file")
    require(report["workload"]["simulation_sha256"] == expected["simulation_sha256"], "another simulation")
    require(report["dataset"]["identity"] == frozen["dataset"], "another dataset")


def check_plan(report, arm, expected, frozen):
    require(report["state"] == "PLANNED", "the plan is not complete")
    check_identity(report, arm, expected, frozen)
    require_values(report["plan"], arm["plan"], "plan")


def check_plans(series, plans):
    """Relations between the plans of all arms."""
    first = next(iter(plans))
    for key in series["equal_plans"]:
        for arm, plan in plans.items():
            require(lookup(plan, key) == lookup(plans[first], key), f"the plans of {first} and {arm} differ in {key or 'a value'}")
    for rule in series["plan_differences"]:
        above = lookup(plans[rule["arm"]], rule["key"]) - lookup(plans[rule["above"]], rule["key"])
        require(above == rule["bytes"], f"{rule['key']} of {rule['arm']} is {above} above {rule['above']}, registered is {rule['bytes']}")


def check_run(report, folder, arm, expected, frozen, plan):
    """Every registered requirement of one simulation. The files are hashed again."""
    require(report["state"] == "COMPLETE" and report["ledger"]["state"] == "PASS", "the run is not confirmed")
    check_identity(report, arm, expected, frozen)
    require(report["adapter"] == plan["adapter"], "another adapter than in the plan", halt=True)
    require(report["plan"] == plan["plan"], "another plan than in the mode plan")
    for part, name in (("final_particles", "final_particles_sha256"), ("ledger", "ledger_sha256")):
        require(report[part]["sha256"] == expected[name], f"{part}: digest {report[part]['sha256']} is not the registered one")
        require(digest(folder / report[part]["file"]) == expected[name], f"{part}: the file differs from the receipt")
    require(report["ledger"]["boundaries"] == expected["ledger_boundaries"], "ledger boundaries are missing")
    require_values(report, arm["receipt"], "receipt")
    budget, memory = report["workload"]["resources"], report["memory"]
    require(memory["device_allocator_peak"]["samples"] > 0, "the allocator was not observed")
    require(memory["device_allocator_peak"]["reserved_bytes"] <= budget["gpu_budget_bytes"], "the allocator exceeds the device budget")
    require(memory["host_peak_resident_bytes"] <= budget["host_budget_bytes"], "the process exceeds the host budget")


def check_phases(report, observed):
    """A diagnostic run has the allocator of every phase within the budget. A timed run was not observed."""
    phases = [batch.get("device_allocator_by_phase") for batch in report["batches"]]
    if not observed:
        require(not any(phases), "the allocator was observed in a timed run")
        return
    require(phases and all(phases), "a batch has no allocator values by phase")
    budget = report["workload"]["resources"]["gpu_budget_bytes"]
    for number, batch in enumerate(phases, 1):
        for name in PHASES:
            peak = batch.get(name, {})
            require(peak.get("samples", 0) > 0, f"batch {number}: the allocator was not observed in {name}")
            require(0 < peak["allocated_bytes"] <= peak["reserved_bytes"] <= budget, f"batch {number}: {name} has {peak}, the budget is {budget}")


# ---------------------------------------------------------------- numbers


def summarize_samples(path, marks, end_s, required_gap_ms):
    """Peaks of the outside samples, also by phase. ``marks`` are the times of the bracket lines of the runner.

    The largest gap also counts from the start of the process and to its end, so a sampler that stopped is seen.
    """
    with Path(path).open(encoding="utf-8", newline="") as stream:
        rows = [{key: float(value) for key, value in row.items()} for row in csv.DictReader(stream)]
    if not rows:
        return {"samples": 0, "rate_sufficient": False}
    times = [row["t_s"] for row in rows]
    gap = 1000 * max(b - a for a, b in zip([0.0, *times], [*times, end_s]))
    edges = [0.0, *marks[:2], math.inf]
    windows = {}
    for name, start, end in zip(WINDOWS, edges, edges[1:]) if len(marks) >= 2 else ():
        inside = [row for row in rows if start <= row["t_s"] < end]
        windows[name] = {key: max(row[key] for row in inside) for key in ("dedicated", "shared")} if inside else None
    return {"samples": len(rows), "largest_gap_ms": gap,
            "rate_sufficient": required_gap_ms is None or gap <= required_gap_ms,
            "peak_bytes": {key: max(row[key] for row in rows) for key in ("dedicated", "shared", "working_set")},
            "host_free_min_bytes": min(row["host_free"] for row in rows), "dedicated_by_phase": windows}


def metrics(report, samples, windows):
    """All numbers of one run under flat names."""
    timing, memory, steps = report["timing"], report["memory"], report["particle_steps"]
    values = {"process_wall_ms": report["process_wall_ms"], "model_wall_ms": timing["model_wall_ms"]}
    for part in ("startup", "stages_ms", "weather_parts_ms"):
        values |= {f"{part}.{name}": value for name, value in timing[part].items()}
    ahead = report.get("weather_lookahead")
    if ahead:
        values |= {f"lookahead.{name}": ahead[name] for name in ("worker_ms", "wait_ms", "overlapped_ms")}
    transport_s = timing["stages_ms"]["transport_with_ledger_readback"] / 1000
    values |= {f"{name}_steps_per_s": steps[name] / transport_s for name in ("dispatched", "active")}
    # Only the first batch, as the protocol of #618 says.
    values |= {f"transport_{name}_ms": sum(report["batches"][0]["step_ms"][first:last]) for name, (first, last) in windows.items()}
    values |= {f"allocator_{name}": memory["device_allocator_peak"][name] for name in ("allocated_bytes", "reserved_bytes")}
    values |= {name: memory[name] for name in ("planned_device_peak_bytes", "planned_host_peak_bytes", "host_peak_resident_bytes")}
    return values | {f"sampled_{name}_bytes": value for name, value in samples.get("peak_bytes", {}).items()}


def spread(values):
    return {"n": len(values), "median": statistics.median(values), "min": min(values), "max": max(values), "values": values}


def compare_arms(series, runs):
    """Medians and ranges of each arm, and its ratio to the reference. Gains are never added."""
    arms = {arm: [run["metrics"] for run in runs if run["arm"] == arm] for arm in series["arms"]}
    table = {arm: {key: spread([row[key] for row in rows]) for key in rows[0]} for arm, rows in arms.items()}
    criterion = series["criterion"]
    if criterion["kind"] == "time":
        reference = table[criterion["reference"]][criterion["metric"]]["median"]
        for arm in table:
            table[arm]["ratio_to_reference"] = table[arm][criterion["metric"]]["median"] / reference
    return table


def judge(series, complete, runs, failure=None):
    """The registered criterion: MET, NOT_MET, FAILED or NOT_EVALUATED. It is no adoption decision."""
    rule = series["criterion"]
    if failure:
        return {"verdict": "FAILED", "reason": f"the series stopped: {failure}", "rule": rule}
    if not complete:
        return {"verdict": "NOT_EVALUATED", "reason": "the registered series is not complete", "rule": rule}
    if rule["kind"] == "resources":
        weak = [run["step"] for run in runs if not run["samples"]["rate_sufficient"]]
        if weak:
            return {"verdict": "NOT_EVALUATED", "reason": f"samples too far apart in {', '.join(weak)}", "rule": rule}
        return {"verdict": "MET", "rule": rule, "observed": {run["step"]: {
            "dedicated_bytes": run["samples"]["peak_bytes"]["dedicated"], "device_budget_bytes": run["gpu_budget_bytes"]} for run in runs}}
    require(rule["statistic"] == "median", "unknown statistic")
    table = compare_arms(series, runs)
    ratio = table[rule["arm"]]["ratio_to_reference"]
    met, result = ratio <= rule["max_ratio"], {"rule": rule, "observed_ratio": ratio}
    if rule.get("overlap_required"):
        overlaps = table[rule["arm"]]["lookahead.overlapped_ms"]["values"]
        result["overlapped_ms"], met = overlaps, met and min(overlaps) > 0
    return {"verdict": "MET" if met else "NOT_MET"} | result


# ---------------------------------------------------------------- report


def read_run(campaign, step, series):
    """One recorded run. The receipt must still have the hash of its record."""
    folder = campaign / step["folder"]
    record = load(folder / "record.json")
    row = {"step": step["id"], "arm": step["arm"], "state": step["state"], "folder": step["folder"], "exit_code": record["exit_code"],
           "outcome": record["outcome"], "wall_s": record["wall_s"], "samples": record["samples"], "adapter_sensors": record["sensors"],
           "sampler_cpu_s": record["sampler_cpu_s"]}
    if step["state"] == "COMPLETE":
        path = folder / "result/receipt.json"
        if digest(path) != step["report_sha256"]:
            raise ValueError(f"{path} was changed after its run")
        receipt = load(path)
        row |= {"receipt_sha256": step["report_sha256"], "metrics": metrics(receipt, record["samples"], series.get("step_windows", {})),
                "gpu_budget_bytes": receipt["workload"]["resources"]["gpu_budget_bytes"],
                "digests": {name: receipt[name]["sha256"] for name in ("final_particles", "ledger")}}
        if step["kind"] == "observe":
            row["planned_device_peak_bytes"] = receipt["memory"]["planned_device_peak_bytes"]
            row["allocator_by_phase"] = [batch["device_allocator_by_phase"] for batch in receipt["batches"]]
            del row["metrics"]  # Its times contain the observation.
    return row


def exact_results(expected, runs):
    """Digests of all confirmed runs against the registered ones. No confirmed run gives no statement."""
    found = [run["digests"] for run in runs if "digests" in run]
    required = {name: expected[f"{name}_sha256"] for name in ("final_particles", "ledger")}
    return {"required": required, "compared_runs": len(found), "equal": all(one == required for one in found) if found else None}


def build(campaign, status, series):
    """Report of everything that the folder holds, also failed, interrupted and missing measurements."""
    result = {}
    for name, state in status["series"].items():
        rule, attempts = series[name], []
        for attempt in state["attempts"]:
            steps = attempt["steps"]
            found = {kind: [read_run(campaign, step, rule) for step in steps if step["kind"] == kind and (
                step["folder"] and (campaign / step["folder"] / "record.json").is_file())] for kind in ("observe", "simulate")}
            runs, observed = found["simulate"], found["observe"]
            done = attempt["state"] == "COMPLETE" and all(step["state"] in ("COMPLETE", "REUSED") for step in steps)
            attempts.append({
                "state": attempt["state"], "cause": attempt["cause"], "runs": runs, "observed_runs": observed,
                "steps": [{key: step.get(key) for key in ("id", "kind", "arm", "state", "cause", "reused_from")} for step in steps],
                "not_run": [step["id"] for step in steps if step["state"] == "NOT_RUN"],
                "arms": compare_arms(rule, runs) if done else None, "criterion": judge(rule, done, observed + runs if rule["criterion"]["kind"] == "resources" else runs, attempt["cause"] if attempt["state"] == "FAILED" else None),
                "exact_results": exact_results(rule["expected"], observed + runs)})
        result[name] = {"protocol": rule["protocol"], "state": state["state"], "order": rule["order"], "attempts": attempts,
                        "criterion": attempts[-1]["criterion"] if attempts else judge(rule, False, []),
                        "hardware_gate": "OPEN: the owner of the issue decides"}
    return {"schema": REPORT_SCHEMA, "campaign": status["campaign"], "state": status["state"], "revision": status["revision"],
            "freeze_sha256": status["freeze_sha256"], "registry_sha256": status["registry_sha256"], "series": result,
            "limits": ["Gains of single series are not added; only a measured combination counts.",
                       "Only observed runs have allocator values by phase. Their times contain the observation and are left out.",
                       "A timed run has one allocator peak, sampled once per bracket, which can miss a short one.",
                       "The phases come from the bracket lines of the runner. The release step lies inside the second phase.",
                       "No FLEXPART parity, no adoption decision and no closed hardware gate follows from this report."]}


def text(report):
    """The same report for people."""
    def number(value):
        return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:.3g}"
    lines = [f"# M2 hardware campaign {report['campaign']}", "", f"State: **{report['state']}**, revision `{report['revision']}`"]
    for name, series in report["series"].items():
        criterion = series["criterion"]
        lines += ["", f"## #{name}", "", f"State **{series['state']}**, criterion **{criterion['verdict']}**"
                  + (f" ({criterion['reason']})" if "reason" in criterion else "")
                  + (f", ratio {criterion['observed_ratio']:.4f}, limit {criterion['rule']['max_ratio']}" if "observed_ratio" in criterion else "")
                  + f". Hardware gate {series['hardware_gate']}. Protocol: `{series['protocol']}`"]
        for index, attempt in enumerate(series["attempts"], 1):
            lines += ["", f"### Attempt {index}: {attempt['state']}", ""]
            lines += [f"Cause: {attempt['cause']}", ""] if attempt["cause"] else []
            lines += ["| Step | State | Exit | Process, ms | Transport, ms | Dedicated peak, bytes | Largest sample gap, ms |",
                      "| --- | --- | ---: | ---: | ---: | ---: | ---: |"]
            runs = {run["step"]: run for run in attempt["runs"]}
            for step in attempt["steps"]:
                run = runs.get(step["id"], {})
                values, samples = run.get("metrics", {}), run.get("samples", {})
                cells = [values.get("process_wall_ms"), values.get("stages_ms.transport_with_ledger_readback"),
                         samples.get("peak_bytes", {}).get("dedicated"), samples.get("largest_gap_ms")]
                lines.append(f"| {step['id']} | {step['state']} | {run.get('exit_code', '-')} | "
                             + " | ".join("-" if cell is None else number(cell) for cell in cells) + " |")
            if any("allocator_by_phase" in run for run in attempt["observed_runs"]):
                lines += ["", "| Observed run | Batch | Phase | Allocator used, bytes | Allocator reserved, bytes | Planned peak, bytes |",
                          "| --- | ---: | --- | ---: | ---: | ---: |"]
                lines += [f"| {run['step']} | {number} | {phase} | {batch[phase]['allocated_bytes']:,} | {batch[phase]['reserved_bytes']:,} | "
                          f"{run['planned_device_peak_bytes']:,} |" for run in attempt["observed_runs"]
                          for number, batch in enumerate(run.get("allocator_by_phase", []), 1) for phase in PHASES]
            if attempt["arms"]:
                arms = attempt["arms"]
                lines += ["", "| Median (minimum to maximum) | " + " | ".join(arms) + " |", "| --- |" + " ---: |" * len(arms)]
                keys = dict.fromkeys(key for arm in arms.values() for key in arm if key != "ratio_to_reference")
                for key in keys:
                    cells = [arm.get(key) for arm in arms.values()]
                    lines.append(f"| `{key}` | " + " | ".join("-" if cell is None else
                                 f"{number(cell['median'])} ({number(cell['min'])} to {number(cell['max'])})" for cell in cells) + " |")
    return "\n".join([*lines, "", "## Limits", "", *(f"- {line}" for line in report["limits"]), ""])
