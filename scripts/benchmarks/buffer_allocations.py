#!/usr/bin/env python3
"""List the GPU buffers that one probe campaign of ``m1_step_cost.py`` created, by name.

The sampled memory of a process contains allocator reserve and driver copies. This list has only the
sizes that the program asked for: once before the last warm step, and again in every warm step. The
probe does not record when a named buffer is freed, so the first group is no peak.
"""
import argparse
from collections import Counter
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scale"))
from m1_scale import load, require, write_json  # noqa: E402
from m1_step_cost import read_events, split_steps  # noqa: E402


def buffers(events):
    return Counter((label, int(size)) for kind, _, _, size, label in events if kind == "buffer")


def allocations(events, minimum_bytes=0):
    """Buffers of one warm step, and those that no warm step creates."""
    steps = split_steps(events)
    require(len(steps) == 13, "expected 12 steps and the terminal ledger step")
    warm = [buffers(step["events"]) for step in steps[1:12]]
    require(all(row == warm[0] for row in warm), "the warm steps create different buffers")
    fixed = Counter({key: count for key, count in buffers(events).items() if key not in warm[0]})

    def rows(counter):
        return [{"name": label, "bytes": size, "count": count}
                for (label, size), count in sorted(counter.items(), key=lambda item: (-item[0][1] * item[1], item[0]))
                if size * count >= minimum_bytes]
    return {"every_warm_step": rows(warm[0]), "once_or_per_bracket": rows(fixed),
            "bytes_every_warm_step": sum(size * count for (_, size), count in warm[0].items())}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("output", type=Path, help="new JSON file")
    args = parser.parse_args()
    folders = sorted(args.campaign.glob("0-host-*"), key=lambda folder: int(folder.name.split("-")[-1]))
    require(folders, "no probe run")
    write_json(args.output, {
        "schema": "flexpart-gpu.buffer-allocations.v1", "revision": load(args.campaign / "campaign.json")["revision"],
        "listed_from_bytes": 65536,
        "particles": {folder.name.split("-")[-1]: allocations(read_events(folder / "events.tsv"), 65536) for folder in folders}})


if __name__ == "__main__":
    main()
