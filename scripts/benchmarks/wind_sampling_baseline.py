#!/usr/bin/env python3
"""Attribute retained wgpu 31 V3 sampling time without starting a GPU run."""

import argparse
import math
from pathlib import Path
from statistics import median

from integrated_transport_v3 import (
    MASS_KG, SCOPE, WIND_SAMPLING, counts, digest, load,
    read_events, require, split_steps, write_json,
)
from pass_times import STEP_ENCODER, pass_times


def sample_times(step):
    """Read the predictor and corrector from their order in one step encoder."""
    period, ticks = step["ticks"]
    require(math.isfinite(period) and period > 0, "invalid GPU timestamp period")
    require(all(a <= b for a, b in zip(ticks, ticks[1:])), "nonmonotonic timestamps")
    labels = []
    recording = False
    for kind, _, _, _, label in step["events"]:
        if kind == "command_encoder" and label == STEP_ENCODER:
            recording = True
        if recording and kind == "pass_end":
            labels.append(label)
        if recording and kind == "finish":
            break
    require(len(ticks) == 2 * len(labels) + 2, "timestamp count differs from pass count")
    return [
        (ticks[2 * index + 2] - ticks[2 * index + 1]) * period / 1e6
        for index, label in enumerate(labels) if label == WIND_SAMPLING
    ]


def summarize(steps, active_at_start, capacity, start, end):
    """Report one window using step-start activity as a denominator proxy."""
    rows = steps[start:end]
    active = sum(active_at_start[start:end])
    dispatched = len(rows) * capacity
    predictor = sum(row[0] for row in rows)
    corrector = sum(row[1] for row in rows)
    return {
        "first_step": start + 1,
        "last_step": end,
        "active_particle_steps_at_start": active,
        "dispatched_particle_steps": dispatched,
        "predictor_sampling_ms": predictor,
        "corrector_sampling_ms": corrector,
        "sampling_ns_per_active_particle_step_at_start": (predictor + corrector) * 1e6 / active,
        "sampling_ns_per_dispatched_particle_step": (predictor + corrector) * 1e6 / dispatched,
    }


def workload(campaign, name, frozen):
    """Bind the raw timings to the known workload and a matching complete ledger."""
    case = campaign / f"probe-v2-wgpu31-{name}"
    report_path, events_path = case / "result/report.json", case / "events.tsv"
    probe = load(report_path)
    plain = [load(campaign / f"{rep}-{name}-wgpu31/result/report.json") for rep in range(1, 4)]
    for report in [probe, *plain]:
        require(report["state"] == "COMPLETE" and report["particles"] == 1_000_000, "incomplete run")
        require(report["adapter"] == frozen["adapter"], "different adapter")
        require(report["output"] == frozen["output"], "different output mode")
        require(report["workload"] == frozen["workload"], "different frozen workload")
        require(report["simulated_seconds"] == 86_400 and len(report["steps"]) == 96, "different period")
        for key in ("mass_ledgers", "preparation_sha256", "heights_m_agl"):
            require(report[key] == probe[key], f"{name}: mismatching {key}")
        require([a["analysis"] for a in report["analyses"]] == [a["analysis"] for a in probe["analyses"]], "different analyses")
    require(len({report["executable_sha256"] for report in plain}) == 1, "different plain builds")
    (ledger,) = probe["mass_ledgers"].values()
    require(ledger["state"] == "PASS", "ledger did not pass")
    live = counts(ledger, MASS_KG[name])
    require(live == frozen["live_by_step"], "live population differs from V3")
    traces = split_steps(read_events(events_path))
    require(len(traces) == len(live) + 1 and len(live) == 96, "incomplete device trace")
    pairs = [sample_times(trace) for trace in traces]
    require(all(len(row) == 2 for row in pairs[:-1]) and pairs[-1] == [], "unexpected sampling passes")

    def transport_ms(report):
        return sum(row["step_ms"] + row["ledger_readback_ms"] for row in report["steps"])

    starts = [probe["particles"], *live[:-1]]
    times = [transport_ms(report) for report in plain]
    windows = {"day": summarize(pairs, starts, probe["particles"], 0, 96)}
    for index in range(8):
        windows[f"bracket_{index + 1}"] = summarize(
            pairs, starts, probe["particles"], index * 12, (index + 1) * 12
        )
    return {
        "adapter": probe["adapter"],
        "preparation_sha256": probe["preparation_sha256"],
        "probe_executable_sha256": probe["executable_sha256"],
        "probe_report_sha256": digest(report_path),
        "probe_events_sha256": digest(events_path),
        "plain_executable_sha256": plain[0]["executable_sha256"],
        "plain_transport_ms": {"median": median(times), "min": min(times), "max": max(times)},
        "probe_transport_wall_ms": transport_ms(probe),
        "probe_device_ms_including_terminal": sum(sum(pass_times(trace).values()) for trace in traces),
        "windows": windows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path, help="retained #600 W2 paired raw directory")
    parser.add_argument("v3", type=Path, help="versioned v3.json receipt")
    parser.add_argument("output", type=Path, help="new derived JSON receipt")
    args = parser.parse_args()
    frozen = load(args.v3)
    require(frozen["schema"] == "flexpart-gpu.integrated-transport-v3.v1", "unexpected V3 schema")
    rows = {name: workload(args.campaign, name, frozen["workloads"][name]) for name in SCOPE}
    for key in ("adapter", "preparation_sha256", "plain_executable_sha256", "probe_executable_sha256"):
        require(rows["point"][key] == rows["spread"][key], f"point/spread mismatch: {key}")
    write_json(args.output, {
        "schema": "flexpart-gpu.wind-sampling-589-baseline.v1",
        "v3_receipt_sha256": digest(args.v3),
        "workloads": rows,
    })


if __name__ == "__main__":
    main()
