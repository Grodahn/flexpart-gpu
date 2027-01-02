#!/usr/bin/env python3
"""Check all original R2 observer records and extract registered #55 metrics."""

import argparse
from collections import Counter, defaultdict
import csv
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
from statistics import mean, stdev
import struct
import sys

from observe_original_r2_630 import LOCK, ROOT, decode_restart, observer, require
from summarize_timestep import Ledger, SUBSTEPS, SYNC_SECONDS, distribution, f32
from audit_oracle_stochastic_11_2 import native_view
from oracle_seedable_release import requested_state

sys.path.insert(0, str(ROOT / "scripts/evaluate"))
import distributional as metrics
from evaluate_case import oracle_grid_fields, oracle_output_evidence


def count_distribution(histogram):
    """Report exact nearest ranks without materializing pooled observations."""
    ordered = sorted(histogram.items())
    size = sum(histogram.values())
    require(size > 0, "empty distribution")
    thresholds = {math.ceil(p * size / 100): [] for p in (5, 25, 50, 75, 95, 99)}
    for percentile in (5, 25, 50, 75, 95, 99):
        thresholds[math.ceil(percentile * size / 100)].append(f"p{percentile}")
    found, total = {}, 0
    for value, count in ordered:
        for rank, keys in thresholds.items():
            if total < rank <= total + count:
                found.update(dict.fromkeys(keys, value))
        total += count
    return {"count": size, "min": ordered[0][0], **found, "max": ordered[-1][0],
            "mean": math.fsum(value * count for value, count in ordered) / size,
            "histogram": dict(ordered)}


def read_trace(trace, count, times, derived):
    """Audit the original #630 ledger with the additional substep, cell and snapshot keys."""
    ledger = Ledger()
    snapshots = defaultdict(dict)
    grid_rows, seen_t, initialized = {}, set(), set()
    local_calls, above, inner = Counter(), Counter(), Counter()
    profile_values = [[], [], [], []]
    geometry = None
    ordinal = 0
    with (trace.open("rb") as stream,
          gzip.GzipFile(derived / "local-limits.csv.gz", "xb", mtime=0) as archive,
          io.TextIOWrapper(archive, encoding="ascii", newline="") as compressed):
        limits = csv.writer(compressed)
        limits.writerow(("particle", "interval_start_s", "local_start_s", "carried_proposal_s",
                         "remaining_s", "used_s", "limit"))
        for raw in stream:
            tag, *fields = raw.split()
            event = tag[4:].decode("ascii")
            require(tag.startswith(b"630:"), "unrecognized observer row")
            if event == "D":
                require(geometry is None, "duplicate native grid geometry")
                geometry = [*map(int, fields[:2]), *(f32(float(value)) for value in fields[2:])]
            elif event == "G":
                particle, start, grid, i, j = map(int, fields[:5])
                key = (start, particle)
                require(key not in grid_rows and geometry is not None, "duplicate or premature cell row")
                require(grid == 0 and 0 <= i < geometry[0] and 0 <= j < geometry[1], "invalid native cell")
                grid_rows[key] = (grid, i, j, float(fields[5]))
            elif event == "P":
                particle, stamp = map(int, fields[:2])
                x, y, z, mass = map(float, fields[2:6])
                require(fields[6] == b"F" and particle not in snapshots[stamp]
                        and all(map(math.isfinite, (x, y, z, mass))) and z >= 0 and mass > 0,
                        "invalid, lost or duplicate particle snapshot")
                snapshots[stamp][particle] = (x, y, z, f32(mass))
            elif event == "Q":
                particle, substep = map(int, fields[:2])
                duration = float(fields[2])
                ordinal += 1
                require(ledger.pending is not None and ledger.pending[0] == particle
                        and substep == ordinal and duration * SUBSTEPS == ledger.pending[3],
                        "substep missing, out of order or wrong duration")
                inner[duration] += 1
            else:
                if event == "I":
                    particle = int(fields[0])
                    require(particle not in initialized, "duplicate turbulence release initialization")
                    initialized.add(particle)
                elif event == "S":
                    particle, start, before, _, proposal = map(int, fields)
                    key = (start, particle)
                    require(key in grid_rows, "local step has no original grid-cell row")
                    local_calls[key] += 1
                    remaining = start + SYNC_SECONDS - before
                    _, driver = ledger.incoming[particle]
                    limits.writerow((particle, start, before, proposal, remaining, min(remaining, proposal),
                                     "remaining_time" if remaining < proposal else driver))
                elif event == "T":
                    key = (ledger.pending[1], ledger.pending[0])
                    seen_t.add(key)
                    ordinal = 0
                elif event == "N":
                    require(ordinal == SUBSTEPS, "missing turbulence substeps")
                    h, _, _, _, _, ol, ust, wst = map(float, fields[4:12])
                    for values, value in zip(profile_values, (h, ust, f32(1 / f32(ol)), wst), strict=True):
                        values.append(value)
                elif event == "A":
                    particle, start, _, duration = map(int, fields)
                    above[start, particle] += duration
                ledger.accept(event, fields)
    keys = {(stamp, particle) for stamp in times[:-1] for particle in range(1, count + 1)}
    above_only = {key for key, row in grid_rows.items() if row[-1] > 1 and above[key] == SYNC_SECONDS}
    require(grid_rows.keys() == keys and seen_t | above_only == keys and not seen_t & above_only,
            "incomplete grid-cell join to first S/T or above-PBL interval")
    ids = set(range(1, count + 1))
    require(snapshots.keys() == set(times) and all(ids == row.keys() for row in snapshots.values()),
            "incomplete particle snapshot coverage")
    require(initialized == ids, "incomplete release initialization coverage")
    for row in snapshots.values():
        require(all(row[p][-1] == snapshots[0][p][-1] for p in ids), "particle mass changed")
    conserved = math.fsum(row[-1] for row in snapshots[0].values())
    require(f32(conserved) == 1.0, "native inert-tracer mass does not close to the registered 1 kg")
    for (stamp, particle), (_, i, j, ratio) in grid_rows.items():
        x, y, _, _ = snapshots[stamp][particle]
        require(i == max(0, min(int(f32(x)), geometry[0] - 1))
                and j == max(0, min(int(f32(y)), geometry[1] - 1))
                and math.isfinite(ratio), "cell row disagrees with the start position")
    report = ledger.report(count)
    report.update({"native_grid": geometry, "grid_rows": len(grid_rows), "particle_rows": count * len(times),
                   "native_mass_kg": conserved, "substep_seconds": count_distribution(inner),
                   "physical_fingerprint_sha256": hashlib.sha256(b"".join(
                       struct.pack("<3df", *row) for _, row in sorted(snapshots[max(times)].items()))).hexdigest(),
                   "local_steps_per_particle_interval": distribution([local_calls[key] for key in keys]),
                   "above_pbl_seconds_per_particle_interval": distribution([above[key] for key in keys]),
                   "hanna_profile_ranges": {name: [min(values), max(values)] for name, values in
                                            zip(("h_m", "u_star_m_s", "inverse_l_per_m", "w_star_m_s"),
                                                profile_values, strict=True)}})
    with (derived / "cells.csv").open("x", encoding="ascii", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("elapsed_s", "particle", "native_grid", "i", "j", "z_over_h"))
        writer.writerows((*key, *row) for key, row in sorted(grid_rows.items()))
    return snapshots, report


def verify_restarts(run, expected, snapshots, count):
    """Match the exact native position and mass words at every restart boundary."""
    seen = set()
    for name in sorted(expected):
        path = run / "output" / name
        require(observer.sha(path) == expected[name], "native restart changed")
        stamp, particles = decode_restart(path, count)
        require(stamp not in seen and stamp > 0 and particles == snapshots[stamp],
                f"snapshot differs from native restart at {stamp} s")
        seen.add(stamp)
    require(seen == snapshots.keys() - {0}, "missing native restart boundary")


def vertical_metrics(snapshots, raw, derived, report, case, case_sha, member, contract):
    """Apply the shared #55 native particle and concentration metrics independently."""
    evidence, _ = oracle_output_evidence(raw)
    source_grid = report["native_grid"]
    context = metrics.ExtractionContext(contract, None, case_id=case, case_manifest_sha256=case_sha,
                                        layer_heights_m=evidence["grid"]["heights_m"], layer_reference="agl")
    particle_csv = derived / "particles.csv"
    first_epoch = evidence["chronology"]["start_epoch_s"]
    coordinates = {}
    with particle_csv.open("x", encoding="ascii", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(("elapsed_s", "particle", "native_x", "native_y", "longitude_deg",
                         "latitude_deg", "height_agl_m", "mass_kg"))
        for stamp, particles in sorted(snapshots.items()):
            positions = []
            for particle, (x, y, z, mass) in sorted(particles.items()):
                lon = f32(source_grid[2] + f32(f32(x) * source_grid[4]))
                lat = f32(source_grid[3] + f32(f32(y) * source_grid[5]))
                writer.writerow((stamp, particle, x, y, lon, lat, z, mass))
                positions.append((lon, lat, z, mass))
            coordinates[stamp] = tuple(zip(*positions))
    particle_artifact = {"label": "native_observer_particles", "path": str(particle_csv),
                         "sha256": observer.sha(particle_csv)}
    particle_metrics = {}
    for stamp, (lon, lat, z, mass) in coordinates.items():
        source = metrics.particle_source("oracle", f"{case}/{member}", lons=lon, lats=lat, heights=z,
                                         masses=mass, mass_unit="kg", vertical_reference="agl",
                                         artifacts=[particle_artifact], species="AIRTRACER",
                                         stochastic_identity=int(member), end_epoch_s=first_epoch + stamp)
        records = [row for row in metrics.extract_particle_records(context, source)
                   if row["metric_id"].startswith("particle.vertical.")
                   and row["weighting"] == "particle_mass_kg"]
        values = {row["metric_id"]: row["value"] for row in records if row["status"] == metrics.COMPUTED}
        require(len(values) == 3, "missing particle vertical metrics")
        particle_metrics[str(stamp)] = values
    grid_metrics = {}
    for field in oracle_grid_fields(evidence, "AIRTRACER", (metrics.QUANTITY_CONCENTRATION,)):
        stamp = str(field["window"]["end_epoch_s"] - first_epoch)
        records = metrics.extract_grid_records(context, field)
        values = {row["metric_id"]: row["value"] for row in records
                  if row["metric_id"].startswith("grid.vertical.") and row["status"] == metrics.COMPUTED}
        require(len(values) == 2, "missing gridded vertical metrics")
        grid_metrics[stamp] = values
    require(set(grid_metrics) == {"1800", "3600"}, "wrong concentration boundaries")
    return particle_metrics, grid_metrics


def spread(values):
    """Compute unweighted seed-level spread for each scalar in a matched metric record."""
    first = values[0]
    if isinstance(first, dict):
        return {key: spread([value[key] for value in values]) for key in first}
    if isinstance(first, list):
        return [spread(list(column)) for column in zip(*values, strict=True)]
    return {"mean": mean(values), "sample_sd": stdev(values), "min": min(values), "max": max(values)}


def compare_native_outputs(output, source, target):
    """Keep the strict file comparison and diagnose auxiliary NetCDF metadata."""
    jobs = []
    byte_differences = {}
    for case, case_record in source["cases"].items():
        for seed, row in case_record["members"].items():
            member = output / case / seed
            require(observer.load(member / "receipt.json") == row,
                    f"{case}/{seed}: member receipt differs from campaign")
            observed = row["observed"]["native_sha256"]
            for label, directory in (("observed", "observed"), ("unobserved", "unobserved"), ("repeat", "repeat"),
                                     ("trace_only", "trace-only")):
                if label not in row:
                    continue
                control = row[label]["native_sha256"]
                run = member / directory
                require(row[label]["seed_state"] == requested_state(seed)
                        and observer.sha(run / "trace.txt") == row[label]["trace_sha256"],
                        f"{case}/{seed}/{label}: seed state or trace hash changed")
                actual = {file.name: observer.sha(file) for file in (run / "output").iterdir()
                          if file.is_file()}
                require(actual == control, f"{case}/{seed}/{label}: native output artifact changed")
                changed = {key for key in observed.keys() | control.keys()
                           if observed.get(key) != control.get(key)}
                require(changed <= {"totals.nc"}, f"{case}/{seed}/{label}: native bytes changed: {changed}")
                if label == "observed":
                    continue
                if changed:
                    byte_differences[f"{case}/{seed}/{label}"] = sorted(changed)
                left, right = (Path(case) / seed / variant / "output/totals.nc"
                               for variant in ("observed", directory))
                jobs.append((left.as_posix(), right.as_posix()))
    paths = sorted({"/input/" + name for pair in jobs for name in pair})
    log = target / "totals-netcdf.json"
    observer.docker(source["image"], [(output, "/input", True), (ROOT, "/repository", True)],
                    ["python3", "-B", "/repository/scripts/corpus/inspect_oracle_netcdf.py", *paths],
                    log, cwd="/repository")
    documents, history = {}, {}
    for path, doc in observer.load(log).items():
        documents[path], history[path] = native_view(doc)
    for left, right in jobs:
        require(documents["/input/" + left] == documents["/input/" + right],
                f"auxiliary totals values or non-history metadata changed: {right}")
    return {"pairs": len(jobs), "all_native_files_byte_equal": not byte_differences,
            "raw_byte_differences": byte_differences, "totals_logical_equal_except_history": True,
            "transcript_sha256": observer.sha(log),
            "history_sha256": {name: hashlib.sha256(text.encode("ascii")).hexdigest()
                               for name, text in history.items()}}


def audit_staged_inputs(output, raw, cases, locked):
    """Rehash the actual staged state-control options and locked shared weather."""
    expected = locked["expected_native_options_and_weather_sha256"]
    weather, = [file.parent for file in raw.glob("*/meteo.json")
                if observer.sha(file) == expected["meteo/meteo.json"]]
    consumed_weather = {f"meteo/{file.name}": observer.sha(file) for file in weather.iterdir()}
    require(consumed_weather == {key: value for key, value in expected.items() if key.startswith("meteo/")},
            "registered meteorology changed")
    fixture = ROOT / locked["fortran_fixture"]
    original = (fixture / "COMMAND").read_text(encoding="ascii")
    require(observer.sha(fixture / "COMMAND") == expected["options/COMMAND"], "registered COMMAND changed")
    adjusted, changed = re.subn(r"(?m)^( IPOUT= *)2,$", r"\g<1>0,", original)
    require(changed == 1, "unexpected registered COMMAND")
    control = adjusted.rstrip()[:-1] + "LOUTRESTART= 300,\n /\n"
    expected_control = {key: sha for key, sha in expected.items() if key.startswith("options/")}
    expected_control["options/COMMAND"] = hashlib.sha256(control.encode("ascii")).hexdigest()
    expected_control["pathnames"] = expected["pathnames"]
    for seed, row in cases.items():
        for label, directory in (("observed", "observed"), ("unobserved", "unobserved"),
                                 ("repeat", "repeat"), ("trace_only", "trace-only")):
            if label not in row:
                continue
            run = output / seed / directory
            staged = {path.relative_to(run).as_posix(): observer.sha(path)
                      for path in (run / "options").rglob("*") if path.is_file()}
            staged["pathnames"] = observer.sha(run / "pathnames")
            require(staged == expected_control, f"{run}: state-control Fortran inputs changed")
    return {**expected_control, **consumed_weather}


def summarize(output, target):
    """Reduce only the exact, complete registered campaign, retaining member metrics."""
    data_root = Path(os.environ["FLEXPART_DATA_ROOT"]).resolve(strict=True)
    require(output.resolve().is_relative_to(data_root) and target.resolve().is_relative_to(data_root),
            "keep working files on the shared data drive")
    lock = observer.load(LOCK)
    source = observer.load(output / "receipt.json")
    require(source["input_lock_sha256"] == observer.sha(LOCK)
            and source["reference_revision"] == lock["reference"]["commit"]
            and source["environment_manifest_sha256"] == lock["reference"]["environment_manifest_sha256"],
            "observation uses another input lock or reference")
    contract = metrics.load_contract()
    target.mkdir()
    result = {"schema": "flexpart-gpu.original-r2-630-summary.v1",
              "raw_relative_directory": output.relative_to(data_root).as_posix(),
              "raw_receipt_sha256": observer.sha(output / "receipt.json"),
              "input_lock_sha256": source["input_lock_sha256"],
              "reference": lock["reference"], "builds": source["builds"],
              "metric_contract": metrics.contract_identity(contract),
              "native_output_audit": compare_native_outputs(output, source, target),
              "above_mixing_height": {"status": "UNSUPPORTED", "reason": "MIXING_HEIGHT_UNAVAILABLE"},
              "cases": {}}
    for case, locked in lock["cases"].items():
        cases = source["cases"][case]
        members = cases["members"]
        require(set(map(int, members)) == set(lock["requested_identities"]), f"{case}: incomplete ensemble")
        weather_root = data_root / "Target/oracle-cache" / ("meteo-" + lock["reference"]["environment"])
        state_control_inputs = audit_staged_inputs(output / case, weather_root, members, locked)
        member_reports = {}
        for seed, row in members.items():
            print(f"{case} identity {seed}", flush=True)
            run = output / case / seed / "observed"
            trace = run / "trace.txt"
            observed, control = row["observed"], row["unobserved"]
            require(observer.sha(trace) == observed["trace_sha256"]
                    and observed["restart_sha256"] == control["restart_sha256"], "changed trace or control")
            if int(seed) == lock["repeat_identity_per_case"]:
                require(row["repeat"]["trace_sha256"] == observed["trace_sha256"]
                        and row["trace_only"]["trace_sha256"] == observed["trace_without_cells_sha256"],
                        "missing or failed repeat and grid passivity")
            derived = target / case / seed
            derived.mkdir(parents=True)
            snapshots, report = read_trace(trace, locked["particles"], lock["snapshot_elapsed_s"], derived)
            verify_restarts(run, observed["restart_sha256"], snapshots, locked["particles"])
            particle, grid = vertical_metrics(snapshots, run / "output", derived, report, case,
                                               locked["case_sha256"], seed, contract)
            member_reports[seed] = {
                "whole_member_receipt_sha256": observer.sha(run.parent / "receipt.json"),
                "unobserved_execution_id": row["control_member"]["execution_id"],
                "unobserved_manifest_sha256": row["control_member"]["run_manifest_sha256"],
                "trace_sha256": observed["trace_sha256"],
                "derived_sha256": {file.name: observer.sha(file) for file in derived.iterdir()},
                "timing": report, "particle_vertical": particle, "grid_vertical": grid,
            }
        values = list(member_reports.values())
        require(len({row["timing"]["physical_fingerprint_sha256"] for row in values}) == len(values),
                f"{case}: indistinguishable physical realizations")
        pooled = {}
        for name in ("local_step_seconds", "substep_seconds", "local_steps_per_particle_interval",
                     "substeps_per_particle_interval", "above_pbl_seconds_per_particle_interval"):
            counts = Counter()
            for row in values:
                counts.update(row["timing"][name]["histogram"])
            pooled[name] = count_distribution(counts)
        for name in ("used_step_limits", "proposal_physical_limits", "proposal_minimum_floor",
                     "turbulence_boundary_events"):
            counts = Counter()
            for row in values:
                counts.update(row["timing"][name])
            pooled[name] = dict(counts)
        result["cases"][case] = {"ensemble_index_sha256": cases["ensemble_index_sha256"],
                                  "case_sha256": locked["case_sha256"], "members": member_reports,
                                  "actual_state_control_inputs_sha256": state_control_inputs,
                                  "pooled_timing": pooled,
                                  "particle_vertical_spread": spread([row["particle_vertical"] for row in values]),
                                  "grid_vertical_spread": spread([row["grid_vertical"] for row in values])}
        (target / f"{case}.json").write_text(json.dumps(result["cases"][case], separators=(",", ":"), allow_nan=False)
                                              + "\n", encoding="utf-8", newline="\n")
    (target / "summary.json").write_text(json.dumps(result, separators=(",", ":"), allow_nan=False) + "\n",
                                          encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("observations", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    summarize(args.observations.resolve(), args.output.resolve())
