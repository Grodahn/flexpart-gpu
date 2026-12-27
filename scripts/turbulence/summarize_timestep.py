#!/usr/bin/env python3
"""Verify the timestep observer ledger and summarize original scheduling work."""

import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import struct
from statistics import mean

from observe_timestep import PARTICLES, load, require, sha


SYNC_SECONDS = 300
TOTAL_SECONDS = 3600
SUBSTEPS = 4
MIN_SECONDS = 1
CTL_RECIPROCAL = 0.2


def f32(value):
    return struct.unpack("f", struct.pack("f", value))[0]


def selector(values, initialization):
    """Classify a proposal from logged operands with FLEXPART binary32 arithmetic."""
    h, tlw, normalized_w, sigw, slope = values[:5]
    denominator = max(f32(2 * abs(f32(normalized_w * sigw))), f32(1e-5))
    terms = {"tlw": tlw, "height_velocity": f32(h / denominator),
             "gradient": f32(0.5 / abs(slope))}
    if initialization:
        terms["initial_600_s"] = 600.0
    smallest = min(terms.values())
    driver = "+".join(key for key, value in terms.items() if value == smallest)
    rounded = int(f32(smallest * f32(CTL_RECIPROCAL)))
    return max(rounded, MIN_SECONDS), driver, rounded < MIN_SECONDS


def histogram(values):
    return dict(sorted(Counter(values).items()))


def distribution(values):
    ordered = sorted(values)
    require(bool(ordered), "Cannot summarize an empty population")
    quantiles = {f"p{p}": ordered[math.ceil(p * len(ordered) / 100) - 1]
                 for p in (5, 25, 50, 75, 95, 99)}
    return {"count": len(ordered), "min": ordered[0], **quantiles, "max": ordered[-1],
            "mean": mean(ordered), "histogram": histogram(ordered)}


def top_percent_share(work):
    ordered = sorted(work)
    if not sum(ordered):
        return None
    top_count = math.ceil(len(ordered) / 100)
    return sum(ordered[-top_count:]) / sum(ordered)


class Ledger:
    def __init__(self):
        self.clocks = {}
        self.incoming = {}
        self.substeps = defaultdict(int)
        self.above_seconds = 0
        self.above_calls = 0
        self.proposals = Counter()
        self.used = Counter()
        self.floor = Counter()
        self.regime_steps = defaultdict(list)
        self.reflections = Counter()
        self.boundary_lanes = set()
        self.pending = None
        self.steps = []
        self.start_h = []
        self.start_ol = []

    def advance(self, particle, start, before, step):
        key = (start, particle)
        require(start % SYNC_SECONDS == 0 and 0 <= start < TOTAL_SECONDS,
                f"Invalid interval clock: {key}")
        require(self.clocks.get(key, start) == before
                and 0 < step <= start + SYNC_SECONDS - before,
                f"Missing, overlapping or overlong step: {key}, {before}, {step}")
        self.clocks[key] = before + step

    def propose(self, ids, values, initialization):
        particle, start, proposal = ids[:3]
        fvalues = [f32(float(value)) for value in values]
        require(all(math.isfinite(value) for value in fvalues), "Nonfinite profile operand")
        h, tlw, _, sigw, slope, ol = fvalues[:6]
        require(h > 0 and tlw >= 30 and sigw > 0 and slope != 0 and ol != 0,
                "Invalid selector profile")
        derived, driver, floor = selector(fvalues, initialization)
        require(proposal == derived, f"Original proposal differs from logged operands: {ids}, {values}")
        self.incoming[particle] = (proposal, "minimum_floor" if floor else driver)
        self.proposals["initial" if initialization else "local", driver] += 1
        if floor:
            self.floor["initial" if initialization else "local"] += 1
        if initialization:
            require(start == 0, "Unexpected initialization time")
            return
        regime = "neutral" if f32(h / abs(ol)) < 1 else ("unstable" if ol < 0 else "stable")
        self.start_h.append(h)
        self.start_ol.append(ol)
        return regime

    def accept(self, event, fields):
        if event == "I":
            require(self.pending is None and len(fields) == 12, "Invalid initialization row")
            self.propose(list(map(int, fields[:3])), fields[3:], True)
        elif event == "S":
            require(self.pending is None and len(fields) == 5, "Invalid start row")
            particle, start, before, direction, incoming = map(int, fields)
            require(direction == 1, "This campaign expects forward integration")
            expected, driver = self.incoming[particle]
            require(expected == incoming, "The original did not carry the logged proposal")
            remaining = start + SYNC_SECONDS - before
            step = min(remaining, incoming)
            self.advance(particle, start, before, step)
            self.used["remaining_time" if remaining < incoming else driver] += 1
            self.pending = [particle, start, before + step, step, None]
        elif event == "T":
            require(self.pending is not None and len(fields) == 6, "Unexpected substep row")
            particle, count = map(int, fields[:2])
            duration, tlw, height = map(float, fields[2:5])
            require(particle == self.pending[0] and self.pending[4] is None
                    and count == SUBSTEPS and duration * count == self.pending[3]
                    and math.isfinite(height) and tlw >= 30, "Invalid turbulence duration or profile")
            self.pending[4] = int(fields[5])
        elif event == "R":
            require(self.pending is not None and self.pending[4] is not None,
                    "Boundary event outside a turbulence call")
            particle, substep, kind = map(int, fields)
            require(particle == self.pending[0] and 1 <= substep <= SUBSTEPS
                    and kind in (0, 1, 2), "Invalid boundary event")
            self.reflections[("modulo", "ground", "mixing_height")[kind]] += 1
            self.boundary_lanes.add((self.pending[1], particle))
        elif event == "N":
            require(self.pending is not None and len(fields) == 17, "Invalid next-step row")
            particle, start, after, proposal = map(int, fields[:4])
            require([particle, start, after] == self.pending[:3]
                    and self.pending[4] is not None
                    and int(fields[-1]) == self.pending[4] + SUBSTEPS + 1,
                    "Turbulence sequence or Gaussian table index changed")
            regime = self.propose([particle, start, proposal], fields[4:-1], False)
            step = self.pending[3]
            self.steps.append(step)
            self.regime_steps[regime].append(step)
            self.substeps[start, particle] += SUBSTEPS
            self.pending = None
        elif event == "A":
            require(self.pending is None and len(fields) == 4, "Invalid above-PBL row")
            particle, start, before, step = map(int, fields)
            require(before + step == start + SYNC_SECONDS, "Incomplete above-PBL remainder")
            self.advance(particle, start, before, step)
            self.incoming[particle] = (step, "above_pbl_carry")
            self.above_seconds += step
            self.above_calls += 1
            self.boundary_lanes.add((start, particle))
        else:
            raise ValueError(f"Unknown observer event: {event}")

    def report(self, particle_count):
        slots = range(1, particle_count + 1)
        times = range(0, TOTAL_SECONDS, SYNC_SECONDS)
        expected = {(time, particle): time + SYNC_SECONDS for time in times for particle in slots}
        require(self.pending is None and self.clocks == expected, "Incomplete particle/time coverage")
        work = [[self.substeps[time, particle] for particle in slots] for time in times]
        flat = [value for interval in work for value in interval]
        useful = sum(flat)
        require(sum(self.steps) + self.above_seconds == len(flat) * SYNC_SECONDS,
                "Particle-seconds do not close")
        require(useful > 0, "No executed PBL substeps")
        padded = {str(width): sum(
            width * max(interval[first:first + width])
            for interval in work for first in range(0, particle_count, width)
        ) for width in (32, 64)}
        return {
            "particles": particle_count, "modeled_seconds": TOTAL_SECONDS,
            "verified_particle_seconds": len(flat) * SYNC_SECONDS,
            "pbl_particle_seconds": sum(self.steps), "above_pbl_particle_seconds": self.above_seconds,
            "above_pbl_calls": self.above_calls, "boundary_particle_intervals": len(self.boundary_lanes),
            "turbulence_boundary_events": dict(self.reflections),
            "local_step_seconds": distribution(self.steps),
            "local_step_seconds_by_realized_hanna_regime": {
                regime: distribution(steps) for regime, steps in self.regime_steps.items()
            },
            "substeps_per_particle_interval": distribution(flat),
            "substeps_per_particle_hour": distribution([sum(column) for column in zip(*work)]),
            "substeps_total": useful, "padded_lane_substeps": padded,
            "useful_lane_fraction": {width: useful / count for width, count in padded.items()},
            "top_1_percent_hour_work_share": top_percent_share(list(map(sum, zip(*work)))),
            "top_1_percent_interval_work_share": top_percent_share(flat),
            "proposal_physical_limits": {f"{stage}/{driver}": count
                                         for (stage, driver), count in self.proposals.items()},
            "proposal_minimum_floor": dict(self.floor), "used_step_limits": dict(self.used),
            "mixing_height_m_range": [min(self.start_h), max(self.start_h)],
            "obukhov_length_m_range": [min(self.start_ol), max(self.start_ol)],
        }


def summarize(output):
    receipt = load(output / "receipt.json")
    cases = {}
    for case, particles in PARTICLES.items():
        ledger = Ledger()
        for variant in ("observer", "repeat"):
            trace = output / case / variant / "trace.txt"
            require(sha(trace) == receipt["cases"][case]["trace_sha256"],
                    f"{case}/{variant}: unverified trace")
        with (output / case / "observer" / "trace.txt").open(encoding="ascii") as stream:
            for line_number, line in enumerate(stream, start=1):
                tag, *fields = line.split()
                try:
                    require(tag.startswith("630:"), "Invalid observer tag")
                    ledger.accept(tag[4:], fields)
                except (ValueError, KeyError) as error:
                    raise ValueError(f"{case}, trace line {line_number}: {error}") from error
        cases[case] = ledger.report(particles)
    return {"raw_evidence": receipt, "cases": cases}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_directory", type=Path)
    args = parser.parse_args()
    print(json.dumps(summarize(args.run_directory), indent=2, allow_nan=False))
