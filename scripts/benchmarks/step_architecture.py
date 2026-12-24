#!/usr/bin/env python3
"""Campaign driver of the #487 step-architecture probe.

The probe (``src/bin/step-architecture-probe.rs``) measures one warm step of five execution
structures on the device and writes one report per process. This driver repeats it in independent
processes, keeps every report, and aggregates the medians across processes. It also enforces the
claims that make the measurements comparable at all: the same revision and adapter everywhere,
particle results identical to the current production structure, and a rejected step for every
injected fault. A violated claim fails the campaign; it is never reported as a result.

The probe is not the production path and computes no science. Its numbers are architecture costs
of the step structure, not FLEXPART-GPU model performance.
"""
import argparse
import json
from pathlib import Path
import statistics
import subprocess

ROOT = Path(__file__).resolve().parents[2]


def require(condition, message):
    """Reject a campaign instead of reporting an unenforced claim as a result."""
    if not condition:
        raise ValueError(message)


def load(path):
    """Read one JSON report."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    """Write one JSON report, refusing to overwrite an existing receipt."""
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=1, allow_nan=False)
        stream.write("\n")


SCHEMA = "flexpart-gpu.step-architecture-487-campaign.v1"
PROBE_SCHEMA = "flexpart-gpu.step-architecture-487.v1"
# Every neighbouring pair differs by exactly one mechanism.
LADDER = (
    ("A_transaction", "A_coalesced_publish", "the shape of the publication kernel"),
    ("A_transaction", "D_parallel_audit", "the shape of the mass audit reduction"),
    ("D_parallel_audit", "B_terminal", "the two snapshot copies and the publication"),
    ("B_terminal", "C_constructive", "fused exit credit, selective writes, sticky transport status"),
    ("A_transaction", "C_constructive", "the complete step architecture"),
)
# Faults that must leave the step unpublished in every variant whose clean step is accepted.
REJECTED_FAULTS = ("transport_status", "negative_mass", "missing_exit_credit", "double_credit",
                   "non_finite_mass", "lost_particle")
# Faults no variant detects. They are recorded, not required, and the report explains why
# no runtime check can see them.
UNDETECTED_FAULTS = ("out_of_range_store", "skipped_transport")


def spread(values):
    return {"n": len(values), "median": statistics.median(values), "min": min(values), "max": max(values)}


def variant_table(reports, size):
    """Per variant: the spread of every pass and of the whole command buffer, across processes."""
    names = [variant["variant"] for variant in reports[0]["particles"][size]["variants"]]
    table = {}
    for name in names:
        rows = [next(v for v in report["particles"][size]["variants"] if v["variant"] == name)
                for report in reports]
        passes = sorted(rows[0]["pass_ms"])
        require(all(sorted(row["pass_ms"]) == passes for row in rows),
                f"{name}: the processes measured different passes")
        constant = {key: rows[0][key] for key in
                    ("resident_populations", "device_bytes", "full_population_copies_per_step",
                     "record_writes_per_particle", "words_cleared_per_step")}
        require(all({key: row[key] for key in constant} == constant for row in rows),
                f"{name}: the processes report different resources")
        table[name] = constant | {
            "command_buffer_ms": spread([row["command_buffer_ms"] for row in rows]),
            "pass_ms": {key: spread([row["pass_ms"][key] for row in rows]) for key in passes},
        }
    return table


def ladder(table):
    """What each isolated change costs, from the medians of the whole command buffer."""
    rungs = []
    for before, after, isolates in LADDER:
        if before not in table or after not in table:
            continue
        slower = table[before]["command_buffer_ms"]["median"]
        faster = table[after]["command_buffer_ms"]["median"]
        rungs.append({"from": before, "to": after, "isolates": isolates,
                      "saved_ms": slower - faster, "factor": slower / faster})
    return rungs


def agreed(reports, size, key):
    """One value of a per-size record, required to be identical in every process."""
    values = [report["particles"][size][key] for report in reports]
    require(all(value == values[0] for value in values),
            f"{size} particles: the processes disagree about {key}")
    return values[0]


def check_claims(record, size):
    """Fail closed on anything that would make the measurement unusable as evidence."""
    for row in record["equivalence"]["particles"]:
        require(row["identical_to_A_transaction"],
                f"{size} particles: {row['variant']} changes the accepted particles "
                f"({row['differing_words']} differing words)")
    for row in record["faults"]:
        if row["fault"] in REJECTED_FAULTS and row["baseline_accepted"]:
            require(not row["step_accepted"],
                    f"{size} particles: {row['variant']} accepted the step under {row['fault']}")
        require(row["fault"] in REJECTED_FAULTS or row["fault"] in UNDETECTED_FAULTS,
                f"{size} particles: {row['fault']} is in no expectation list")
    seen = {(row["fault"], row["variant"]) for row in record["faults"]}
    variants = set(record["variants"])
    for fault in REJECTED_FAULTS:
        missing = sorted(variants - {variant for name, variant in seen if name == fault})
        require(not missing, f"{size} particles: {fault} was not injected into {missing}")


def summarize(reports):
    """Aggregate the process reports of one campaign."""
    require(reports, "no process reports")
    for report in reports:
        require(report["schema"] == PROBE_SCHEMA, f"unexpected probe schema {report['schema']!r}")
    for key in ("revision", "adapter", "species", "particle_mass_kg", "exit_permille",
                "ledger_relative_tolerance"):
        values = [report[key] for report in reports]
        require(all(value == values[0] for value in values), f"the processes disagree about {key}")
    require(reports[0]["revision"], "the probe did not record a revision")
    sizes = sorted(reports[0]["particles"], key=int)
    require(all(sorted(report["particles"], key=int) == sizes for report in reports),
            "the processes measured different particle counts")
    particles = {}
    for size in sizes:
        table = variant_table(reports, size)
        record = {"variants": table, "ladder": ladder(table)}
        # Every other per-size record is a device result of a fixed configuration and
        # must be identical in each process.
        for key in ("equivalence", "faults", "closure_resolution", "closure_residual",
                    "production_balance", "carried_stock", "exit_share_choice",
                    "reduction_tiles", "probe_device_bytes"):
            record[key] = agreed(reports, size, key)
        check_claims(record, size)
        particles[size] = record
    return {"schema": SCHEMA, "issue": 487, "processes": len(reports),
            "revision": reports[0]["revision"], "adapter": reports[0]["adapter"],
            "timestamp_period_ns": reports[0]["timestamp_period_ns"],
            "species": reports[0]["species"], "exit_permille": reports[0]["exit_permille"],
            "particle_mass_kg": reports[0]["particle_mass_kg"],
            "ledger_relative_tolerance": reports[0]["ledger_relative_tolerance"],
            "statistic": "median over processes of the median warm step of each process",
            "particles": particles}


def process_reports(directory):
    """The process reports of a campaign directory, in order."""
    paths = sorted(directory.glob("process-*.json"))
    require(paths, f"{directory} holds no process reports")
    return [load(path) for path in paths]


def run_probe(binary, report, particles):
    command = [str(binary), str(report), "--particles", *[str(count) for count in particles]]
    with report.with_suffix(".log").open("xb") as stream:
        code = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, cwd=ROOT, check=False).returncode
    require(code == 0, f"the probe failed with exit code {code}; see {report.with_suffix('.log')}")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("directory", type=Path, help="new campaign directory")
    parser.add_argument("--particles", type=int, nargs="+", default=[100_000, 1_000_000])
    parser.add_argument("--processes", type=int, default=3)
    parser.add_argument("--binary", type=Path,
                        default=ROOT / "target/release/step-architecture-probe.exe")
    parser.add_argument("--aggregate", action="store_true",
                        help="aggregate the process reports already in the directory")
    args = parser.parse_args()
    require(args.processes >= 1, "a campaign needs at least one process")
    if args.aggregate:
        reports = process_reports(args.directory)
        require(len(reports) >= args.processes,
                f"{args.directory} holds {len(reports)} process reports, {args.processes} required")
    else:
        require(args.binary.exists(), f"{args.binary} does not exist; build the probe first")
        args.directory.mkdir(parents=True)
        reports = []
        for index in range(args.processes):
            report = args.directory / f"process-{index}.json"
            run_probe(args.binary, report, args.particles)
            reports.append(load(report))
            print(f"process {index}: {report}")
    campaign = summarize(reports)
    write_json(args.directory / "campaign.json", campaign)
    for size, record in campaign["particles"].items():
        for rung in record["ladder"]:
            print(f"{size:>9} {rung['from']} -> {rung['to']}: "
                  f"{rung['saved_ms']:.2f} ms saved, factor {rung['factor']:.2f}")
    print(f"wrote {args.directory / 'campaign.json'}")


if __name__ == "__main__":
    main()
