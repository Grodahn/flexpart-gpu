#!/usr/bin/env python3
"""Reproduce the registered #825 analytical proxies from the archived #630 traces."""

import argparse
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from statistics import correlation, mean, median
from zipfile import ZipFile

from observe_timestep import PARTICLES, REVISION, ROOT, load, require, sha
from summarize_timestep import Ledger, SUBSTEPS, SYNC_SECONDS, TOTAL_SECONDS, f32


SOURCE = ROOT / "fixtures/turbulence/timestep-630-v1"
WIDTHS = (32, 64)
FIXED_EDGES = {4: (4, 8, 16), 8: (2, 3, 4, 6, 9, 14, 24)}
SLICES = (4, 8, 16)
CADENCES = {"initial": TOTAL_SECONDS // SYNC_SECONDS, "every_2": 2, "every_1": 1}
PERCENTILES = (5, 50, 95, 99)


@dataclass(frozen=True)
class Lane:
    particle: int
    proposal: int
    z: float
    h: float
    ol: float
    substeps: int
    events: bytes

    @property
    def normalized_height(self):
        return self.z / self.h

    @property
    def regime(self):
        if f32(self.h / abs(self.ol)) < 1:
            return "neutral"
        return "unstable" if self.ol < 0 else "stable"

    @property
    def predicted_steps(self):
        return (SYNC_SECONDS + self.proposal - 1) // self.proposal

    def slice(self, count):
        return max(0, min(count - 1, math.floor(count * self.normalized_height)))


class EventTrace(Ledger):
    """Retain the immutable event identity and entry fields alongside the #630 audit."""

    def __init__(self):
        super().__init__()
        self.event_hashes = {}
        self.entry_proposals = {}
        self.entry_z = {}
        self.profiles = {}
        self.all_proposals = Counter()
        self.active = None

    def record(self, raw):
        tag, *fields = raw.decode("ascii").split()
        require(tag.startswith("630:") and tag[4:] in ("I", "S", "T", "R", "N"),
                f"Unregistered observer event: {tag}")
        event = tag[4:]
        particle = int(fields[0])
        first_step = event == "S" and fields[1] == fields[2]
        super().accept(event, fields)
        if event == "I":
            key = (int(fields[1]), particle)
            self.all_proposals[int(fields[2])] += 1
        elif event == "S":
            key = self.active = (int(fields[1]), particle)
            if first_step:
                self.entry_proposals[key] = int(fields[4])
        else:
            key = self.active
            require(key is not None and key[1] == particle, "Event lost its active particle")
            if event == "T" and key not in self.entry_z:
                self.entry_z[key] = f32(float(fields[4]))
            if event == "N":
                h, ol = (f32(float(fields[index])) for index in (4, 9))
                require(self.profiles.setdefault(key, (h, ol)) == (h, ol),
                        f"Nonconstant outer profile: {key}")
                self.all_proposals[int(fields[3])] += 1
        if key not in self.event_hashes:
            self.event_hashes[key] = hashlib.sha256()
        self.event_hashes[key].update(raw)

    def intervals(self, count):
        self.report(count)
        particle_ids = list(range(1, count + 1))
        order = {time: [] for time in range(0, TOTAL_SECONDS, SYNC_SECONDS)}
        for time, particle in self.entry_proposals:
            order[time].append(particle)
        intervals = []
        for time, ids in order.items():
            require(ids == particle_ids, f"Original execution order differs from #630 at {time}")
            lanes = {}
            for particle in ids:
                key = (time, particle)
                h, ol = self.profiles[key]
                lanes[particle] = Lane(particle, self.entry_proposals[key], self.entry_z[key],
                                       h, ol, self.substeps[key], self.event_hashes[key].digest())
            intervals.append(lanes)
        return intervals


def read_trace(source, case, expected_digest):
    path = source / f"{case}-original-trace.zip"
    member = f"{case}/observer/trace.txt"
    digest = hashlib.sha256()
    trace = EventTrace()
    with ZipFile(path) as archive:
        require(archive.namelist() == [member], f"Unexpected trace inventory for {case}")
        with archive.open(member) as stream:
            for number, line in enumerate(stream, start=1):
                digest.update(line)
                try:
                    trace.record(line)
                except (ValueError, KeyError, TypeError, IndexError) as error:
                    raise ValueError(f"{case}, observer row {number}: {error}") from error
    require(digest.hexdigest() == expected_digest, f"Changed trace bytes for {case}")
    return trace, {"archive": path.name, "archive_sha256": sha(path),
                   "member": member, "trace_sha256": expected_digest}


def nearest_rank(ordered, percentile):
    return ordered[(len(ordered) * percentile + 99) // 100 - 1]


def distribution(values):
    ordered = sorted(values)
    return {"min": ordered[0],
            **{f"p{p}": nearest_rank(ordered, p) for p in PERCENTILES},
            "max": ordered[-1]}


def ranks(values):
    ranked = [0.0] * len(values)
    ordered = sorted(range(len(values)), key=values.__getitem__)
    start = 0
    while start < len(ordered):
        end = start + 1
        while end < len(ordered) and values[ordered[end]] == values[ordered[start]]:
            end += 1
        average = (start + 1 + end) / 2
        for index in ordered[start:end]:
            ranked[index] = average
        start = end
    return ranked


def spearman(left, right):
    if len(set(left)) < 2 or len(set(right)) < 2:
        return None
    return round(correlation(ranks(left), ranks(right)), 8)


def correlation_range(values):
    defined = [value for value in values if value is not None]
    return {
        "defined_pairs": len(defined),
        "min": min(defined, default=None),
        "median": round(median(defined), 8) if defined else None,
        "max": max(defined, default=None),
    }


def proposal_class(lane, count):
    return bisect_left(FIXED_EDGES[count], lane.predicted_steps)


def summarize_entries(intervals, proposals):
    lanes = [lane for interval in intervals for lane in interval.values()]
    work = [lane.substeps // SUBSTEPS for lane in lanes]
    predicted = [lane.predicted_steps for lane in lanes]
    errors = [estimate - actual for estimate, actual in zip(predicted, work)]
    return {
        "entry_proposal_seconds": distribution(lane.proposal for lane in lanes),
        "entry_proposal_histogram": dict(sorted(Counter(lane.proposal for lane in lanes).items())),
        "all_proposal_seconds": distribution(proposals.elements()),
        "all_proposal_histogram": dict(sorted(proposals.items())),
        "entry_z_m": distribution(lane.z for lane in lanes),
        "entry_z_over_h": distribution(lane.normalized_height for lane in lanes),
        "outer_h_m": distribution(lane.h for lane in lanes),
        "entry_regime_counts": dict(Counter(lane.regime for lane in lanes)),
        "actual_local_steps": distribution(work),
        "actual_inner_substeps": distribution(lane.substeps for lane in lanes),
        "predicted_local_steps": distribution(predicted),
        "rank_vs_actual_work": {
            "entry_proposal_seconds": spearman([lane.proposal for lane in lanes], work),
            "predicted_steps": spearman(predicted, work),
            "entry_z_m": spearman([lane.z for lane in lanes], work),
            "entry_z_over_h": spearman([lane.normalized_height for lane in lanes], work),
        },
        "local_step_prediction_mae": round(mean(map(abs, errors)), 8),
        "local_step_prediction_bias": round(mean(errors), 8),
    }


def persistence(intervals, lag):
    fields = {
        "proposal": lambda lane: lane.proposal,
        "work": lambda lane: lane.substeps,
        "z_over_h": lambda lane: lane.normalized_height,
    }
    categories = {
        "work_class_8": lambda lane: proposal_class(lane, 8),
        "height_slice_8": lambda lane: lane.slice(8),
        "hanna_regime": lambda lane: lane.regime,
    }
    correlations = {key: [] for key in fields}
    same = Counter()
    pairs = 0
    for left, right in zip(intervals, intervals[lag:]):
        require(left.keys() == right.keys(), "Persistence requires the same logical population")
        for key, value in fields.items():
            correlations[key].append(spearman([value(left[id_]) for id_ in left],
                                             [value(right[id_]) for id_ in left]))
        for key, value in categories.items():
            same[key] += sum(value(left[id_]) == value(right[id_]) for id_ in left)
        pairs += len(left)
    return {
        "spearman_by_interval_pair": correlations,
        "spearman_ranges": {key: correlation_range(values) for key, values in correlations.items()},
        "particle_pairs": pairs,
        "unchanged_category_counts": dict(same),
    }


def merge_small_bins(bins, width):
    """Merge occupied adjacent bins, with the final remainder joining its neighbor."""
    merged = []
    pending = []
    for bin_ids in bins:
        pending.extend(bin_ids)
        if len(pending) >= width:
            merged.append(pending)
            pending = []
    if pending and merged:
        merged[-1].extend(pending)
    elif pending:
        merged.append(pending)
    return [sorted(bin_ids) for bin_ids in merged]


def ordering(lanes, variant, width, case):
    ids = list(lanes)
    if variant == "A":
        return [ids]
    if variant == "control":
        return [sorted(ids, key=lambda id_: (id_hash(f"control:{case}:{id_}"), id_))]
    if variant == "oracle":
        return [sorted(ids, key=lambda id_: (-lanes[id_].substeps, id_))]
    if variant == "oracle_ascending":
        return [sorted(ids, key=lambda id_: (lanes[id_].substeps, id_))]
    if variant == "D_exact":
        return [sorted(ids, key=lambda id_: (lanes[id_].predicted_steps, id_))]
    count = int(variant.split("_")[1])
    bins = [[] for _ in range(count)]
    for id_, lane in lanes.items():
        key = lane.slice(count) if variant.startswith("V_") else proposal_class(lane, count)
        bins[key].append(id_)
    if variant == "D_8_merged":
        return merge_small_bins(bins, width)
    return [bin_ids for bin_ids in bins if bin_ids]


def id_hash(key):
    return hashlib.sha256(key.encode("ascii")).digest()


def subset(intervals, case, percent):
    ids = sorted(intervals[0], key=lambda id_: (id_hash(f"{case}:{id_}"), id_))
    selected = sorted(ids[: (percent * len(ids) + 99) // 100])
    return [{id_: interval[id_] for id_ in selected} for interval in intervals]


def ordered_digest(lanes, ids):
    require(len(ids) == len(set(ids)) and set(ids) == lanes.keys(),
            "Grouping lost or duplicated a particle")
    digest = hashlib.sha256()
    for id_ in sorted(ids):
        lane = lanes[id_]
        require(lane.particle == id_, "Grouping reassigned a particle's events")
        digest.update(id_.to_bytes(4, "little"))
        digest.update(lane.events)
    return digest.digest()


def group_maxima(ids, lanes, width):
    return [max(lanes[id_].substeps for id_ in ids[start:start + width])
            for start in range(0, len(ids), width)]


def score(intervals, digests, variant, cadence, width, case):
    padded_by_interval, maxima, spans, occupied_slices = [], [], [], []
    built_occupancies = []
    bins = []
    builds = split_padded = tail_slots = 0
    binned = variant.startswith("V_") or variant in {"D_4", "D_8", "D_8_merged"}
    for index, (lanes, digest) in enumerate(zip(intervals, digests, strict=True)):
        if index % cadence == 0:
            bins = ordering(lanes, variant, width, case)
            builds += 1
            if binned:
                built_occupancies.extend(map(len, bins))
        ids = [id_ for bucket in bins for id_ in bucket]
        require(ordered_digest(lanes, ids) == digest, "Changed per-ID event sequence")
        interval_maxima = group_maxima(ids, lanes, width)
        maxima.extend(interval_maxima)
        padded_by_interval.append(width * sum(interval_maxima))
        tail_slots += width * len(interval_maxima) - len(ids)
        if binned:
            split_padded += width * sum(sum(group_maxima(bucket, lanes, width)) for bucket in bins)
        for start in range(0, len(ids), width):
            group = [lanes[id_] for id_ in ids[start:start + width]]
            heights = [lane.normalized_height for lane in group]
            spans.append(max(heights) - min(heights))
            occupied_slices.append(len({lane.slice(8) for lane in group}))

    useful = sum(lane.substeps for interval in intervals for lane in interval.values())
    padded = sum(padded_by_interval)
    entries = builds * len(intervals[0])
    spans.sort()
    occupied_slices.sort()
    return {
        "padded_substep_slots": padded,
        "padded_by_interval": padded_by_interval,
        "useful_lane_fraction": round(useful / padded, 8),
        "tail_lane_slots": tail_slots,
        "group_max_substeps": [nearest_rank(sorted(maxima), 95), max(maxima)],
        "group_z_over_h_span": [round(nearest_rank(spans, p), 8) for p in (50, 95)],
        "group_distinct_height_slices": [nearest_rank(occupied_slices, p) for p in (50, 95)],
        "builds": builds,
        "index_entries_built": entries,
        **({"bin_occupancy_histogram": dict(sorted(Counter(built_occupancies).items())),
            "undersized_bins": sum(count < width for count in built_occupancies),
            "extra_padded_slots_separate_bins": split_padded - padded} if binned else {}),
    }


def score_population(intervals, case):
    digests = [ordered_digest(interval, list(interval)) for interval in intervals]
    variants = ["D_exact", "D_4", "D_8", "D_8_merged", *(f"V_{count}" for count in SLICES)]
    variants_and_cadences = {
        "A": "initial", "control": "initial", "oracle": "every_1", "oracle_ascending": "every_1",
    }
    scores = {}
    for width in WIDTHS:
        results = {
            variant: {cadence: score(intervals, digests, variant, CADENCES[cadence], width, case)}
            for variant, cadence in variants_and_cadences.items()
        }
        for variant in variants:
            results[variant] = {label: score(intervals, digests, variant, cadence, width, case)
                                for label, cadence in CADENCES.items()}
        baseline = results["A"]["initial"]["padded_substep_slots"]
        bound = results["oracle"]["every_1"]["padded_substep_slots"]
        for variant, cadences in results.items():
            for row in cadences.values():
                padded = row["padded_substep_slots"]
                require(bound <= padded, f"Oracle bound exceeded in {variant}")
                row["padded_reduction_fraction"] = round((baseline - padded) / baseline, 8)
                if variant in variants:
                    row["key_evaluations"] = row["index_entries_built"]
                    row["saved_slots_per_entry_built"] = round(
                        (baseline - padded) / row["index_entries_built"], 8)
        scores[str(width)] = results
    return {
        "particles": len(intervals[0]),
        "useful_substeps": sum(lane.substeps for interval in intervals for lane in interval.values()),
        "nominal_key_and_index_bytes": 8 * len(intervals[0]),
        "per_id_event_ledger_sha256": hashlib.sha256(b"".join(digests)).hexdigest(),
        "lanes": scores,
    }


def analyze(source):
    receipt = load(source / "summary.json")
    raw = receipt["raw_evidence"]
    require(raw["reference_revision"] == REVISION and raw["cases"].keys() == PARTICLES.keys(),
            "Unexpected original revision or case inventory")
    report = {
        "evidence": "Analytical offline trace analysis",
        "reference_revision": REVISION,
        "reference_environment": raw["environment"],
        "observer_executable_sha256": raw["observer_executable_sha256"],
        "summary_sha256": sha(source / "summary.json"),
        "blocked": {arm: "No horizontal coordinates or grid/cell keys in the #630 trace"
                    for arm in ("B", "C", "E")},
        "cases": {},
    }
    for case, count in PARTICLES.items():
        trace, provenance = read_trace(source, case, raw["cases"][case]["trace_sha256"])
        intervals = trace.intervals(count)
        samples = {str(percent): score_population(subset(intervals, case, percent), case)
                   for percent in (25, 50, 100)}
        original = receipt["cases"][case]
        full = samples["100"]
        require(full["useful_substeps"] == original["substeps_total"]
                and all(results["A"]["initial"]["padded_substep_slots"]
                        == original["padded_lane_substeps"][width]
                        for width, results in full["lanes"].items()),
                f"{case}: failed #630 baseline accounting")
        report["cases"][case] = {
            "source": provenance,
            "entry": summarize_entries(intervals, trace.all_proposals),
            "persistence": {str(lag): persistence(intervals, lag) for lag in (1, 2)},
            "samples_percent": samples,
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", type=Path, help="Compare against a saved analytical result")
    args = parser.parse_args()
    report = json.dumps(analyze(SOURCE), allow_nan=False, separators=(",", ":"))
    if args.check:
        require(load(args.check) == json.loads(report), f"Analytical result differs from {args.check}")
        print("Verified #825 analytical result and #630 baselines")
    else:
        print(report)


if __name__ == "__main__":
    main()
