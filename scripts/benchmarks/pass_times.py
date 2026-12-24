#!/usr/bin/env python3
"""Split the device time of a warm step by compute pass, from one campaign of ``m1_step_cost.py``.

The report of that tool groups the passes. This one keeps each pass label apart, so the mass
audit, the publication and the copies before the first pass can be told from the transport.
"""
import argparse
from collections import defaultdict
from pathlib import Path
import statistics
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scale"))
from m1_scale import load, require, write_json  # noqa: E402
from m1_step_cost import STEP_ENCODER, read_events, split_steps  # noqa: E402


def pass_times(step):
    """Milliseconds of every pass and of the copies and barriers before it, plus those after the last pass."""
    period, ticks = step["ticks"]
    first = next(i for i, event in enumerate(step["events"]) if event[0] == "command_encoder" and event[4] == STEP_ENCODER)
    cost, index = defaultdict(float), 0
    for kind, _, _, _, label in step["events"][first:]:
        if kind == "pass_end":
            cost[f"copies and barriers before {label}"] += (ticks[index + 1] - ticks[index]) * period / 1e6
            cost[label] += (ticks[index + 2] - ticks[index + 1]) * period / 1e6
            index += 2
        elif kind == "finish":
            break
    require(index == len(ticks) - 2, "passes and timestamps do not match")
    cost["copies and barriers after the last pass"] = (ticks[-1] - ticks[-2]) * period / 1e6
    return cost


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("campaign", type=Path, nargs="+")
    parser.add_argument("output", type=Path, help="new JSON file")
    args = parser.parse_args()
    processes, revisions = defaultdict(list), set()
    for campaign in args.campaign:
        document = load(campaign / "campaign.json")
        revisions.add(document["revision"])
        for folder in sorted(campaign.glob("*-gpu-*")):
            steps = split_steps(read_events(folder / "events.tsv"))
            require(len(steps) == 13, "expected 12 steps and the terminal ledger step")
            rows = [pass_times(step) for step in steps[1:12]]
            processes[int(folder.name.split("-")[-1])].append({name: statistics.median(row[name] for row in rows) for name in rows[0]})
    require(len(revisions) == 1, "campaigns of different revisions")
    write_json(args.output, {
        "schema": "flexpart-gpu.step-pass-times.v1", "revision": revisions.pop(),
        "statistic": "ms; median over the 11 warm steps of one process, then median, minimum and maximum over the processes",
        "particles": {count: {"processes": len(rows)} | {name: {"median": statistics.median(row[name] for row in rows),
                                                              "min": min(row[name] for row in rows), "max": max(row[name] for row in rows)}
                                                       for name in rows[0]} for count, rows in sorted(processes.items())}})


if __name__ == "__main__":
    main()
