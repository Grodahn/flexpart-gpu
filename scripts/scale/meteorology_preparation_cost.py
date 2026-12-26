#!/usr/bin/env python3
"""Attribute the meteorology preparation of ``m1-scale-run`` to its parts (#570).

``run`` starts the ignored test ``preparation_cost::measure_preparation_cost`` in new processes.
``report`` combines the raw files of these processes to one receipt.

The rows of ``exclusive_s`` do not overlap. Their sum is the time of the unchanged production calls
in the same process. A row is a direct time, or the difference that ``ROWS`` states. Two rows are
remainders and show what the parts do not explain. They can be negative, because both sides are
separate measurements. ``device_s`` lies inside the wait and is never added.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import time

TEST = "preparation_cost::measure_preparation_cost"
RAW_SCHEMA = "flexpart-gpu.meteorology-preparation-cost.v1"
STAGED = ("uv", "w")


# ``m1_scale`` has the same helpers but needs numpy, which the offline gate does not have.
def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=1, allow_nan=False)
        stream.write("\n")


def staged(parts, step):
    return sum(parts[f"{name}_{step}"] for name in STAGED)


# Exclusive parts of one analysis: name -> function of (parts, production) in milliseconds.
ROWS = {
    "file_read": lambda p, _: p["file_read_cached"],
    "file_digest": lambda p, _: p["file_digest"],
    "endian_decode": lambda p, _: p["endian_decode"],
    # Since #571 the decoder writes the fields itself, and there are no copies.
    "field_copies": lambda p, _: p.get("field_copies", 0.0),
    "read_remainder": lambda p, t: t["read_and_hash_ms"] - t["identity_part_ms"] - sum(
        p.get(name, 0.0) for name in ("file_read_cached", "file_digest", "endian_decode", "field_copies")),
    "snapshot_identity": lambda _, t: t["identity_part_ms"],
    "motion_identity": lambda p, _: p["motion_identity"],
    # Before #586 two scans in the geometry and one in the U/V upload.
    "three_validations": lambda p, _: scans(p, "geometry") + scans(p, "upload"),
    "geometry_arithmetic": lambda p, t: t["geometry_ms"] - p["motion_identity"] - scans(p, "geometry"),
    "lane_packing": lambda p, _: staged(p, "pack"),
    "lane_digests": lambda p, _: staged(p, "lane_digest"),
    "staging_copies": lambda p, _: staged(p, "staging_copy"),
    "buffer_allocation": lambda p, _: staged(p, "buffer_allocation") + p["output_buffer_allocation"],
    "encoding_and_submission": lambda p, _: encoding(p),
    "upload_remainder": lambda p, t: t["upload_encode_submit_ms"] - scans(p, "upload") - sum(
        staged(p, step) for step in ("pack", "lane_digest", "staging_copy", "buffer_allocation"))
        - p["output_buffer_allocation"] - encoding(p),
    "device_wait_and_status": lambda _, t: t["device_wait_and_status_ms"],
}
# Parts of ``geometry_arithmetic``, from the differences of the public geometry functions.
GEOMETRY = {
    "pressure": lambda p: p["geometry_pressure_with_validate"] - p["snapshot_validate_once"],
    "heights": lambda p: (p["geometry_without_motion"] - scans(p, "repeated_geometry")
                          - (p["geometry_pressure_with_validate"] - p["snapshot_validate_once"])),
    "motion_conversion": lambda p: p["geometry_with_motion"] - p["geometry_without_motion"] - p["motion_identity"],
}
PRODUCTION = ("read_and_hash_ms", "geometry_ms", "upload_encode_submit_ms", "device_wait_and_status_ms")
DEVICE = ("copy_wait", "pass_wait", "status_readback", "device_uv_pass", "device_w_passes")
# Complete validations in the measured calls. Raw files of #586 and later state their own numbers: the first
# geometry of an analysis validates it, and the repeated geometry and the adoption use the proof.
VALIDATIONS_BEFORE_586 = {"geometry": 2, "upload": 1, "repeated_geometry": 2, "adoption": 8}


def scans(parts, call):
    """Time of the complete validations in one measured call."""
    return parts["complete_validations"][call] * parts["snapshot_validate_once"]


def encoding(parts):
    calls = parts["uv_prepare_call"] + parts["w_prepare_call"] - parts["output_buffer_allocation"]
    return calls + parts["encoder_finish"] + parts["copy_submit"] + parts["pass_submit"] + staged(parts, "unmap")


def spread(values):
    return {"n": len(values), "median": statistics.median(values), "min": min(values), "max": max(values)}


def process(raw):
    """Seconds of one process: sum over the analyses, then the median of the repetitions."""
    require(raw["schema"] == RAW_SCHEMA, "raw file of another schema")
    rows = raw["rows"]
    require(len(rows) == raw["analyses"] * raw["repetitions"], "incomplete raw file")

    validations = raw.get("complete_validations", VALIDATIONS_BEFORE_586)
    require(validations.keys() == VALIDATIONS_BEFORE_586.keys(), "other validation counts")

    def counted(row):
        return row["parts_ms"] | {"complete_validations": validations}

    def total(value):
        sums = [sum(value(row) for row in rows if row["repetition"] == repetition)
                for repetition in range(1, raw["repetitions"] + 1)]
        return statistics.median(sums) / 1000

    exclusive = {name: total(lambda r, f=f: f(counted(r), r["production"])) for name, f in ROWS.items()}
    # One adoption for each pair of neighbours, with eight complete scans in it before #586.
    pairs, count = raw["adoptions"], raw["analyses"] - 1
    adoption = {name: statistics.median(p[name] for p in pairs) * count / 1000 for name in pairs[0]}
    return {
        "exclusive_s": exclusive, "production_s": {name: total(lambda r, n=name: r["production"][n]) for name in PRODUCTION},
        "geometry_s": {name: total(lambda r, f=f: f(counted(r))) for name, f in GEOMETRY.items()},
        "device_s": {name: total(lambda r, n=name: r["parts_ms"][n]) for name in DEVICE if name in rows[0]["parts_ms"]},
        "parts_s": {name: total(lambda r, n=name: r["parts_ms"][n]) for name in rows[0]["parts_ms"]},
        "adoption_without_driver_s": {
            "total": adoption["bracket"] + adoption["three_fields"],
            "eight_validations": adoption["two_snapshot_validates"] * validations["adoption"] / 2}}


def runner_times(path):
    """Sums of the uninstrumented runner, for example of the V3 campaign (#574)."""
    report = load(path)
    require(report["state"] == "COMPLETE" and report["mode"] == "performance", f"no complete run: {path}")
    parts = {name: sum(row[name] for row in report["analyses"]) / 1000 for name in (*PRODUCTION, "identity_part_ms")}
    return parts | {"bracket_adoption_ms": sum(row["adoption_ms"] for row in report["steps"]) / 1000,
                    "model_wall_ms": report["integration_wall_ms"] / 1000}


def across(rows):
    return {key: across([row[key] for row in rows]) if isinstance(rows[0][key], dict) else spread([row[key] for row in rows])
            for key in rows[0]}


def summarize(paths):
    raws = [load(path) for path in paths]
    same = ("domain", "preparation_sha256", "analyses", "grid", "adapter", "threads_available", "allocations", "device_timestamps")
    require(all(raw[key] == raws[0][key] for raw in raws for key in same), "runs of different conditions")
    return {key: raws[0][key] for key in same} | {
        "processes": len(raws), "raw_sha256": [digest(path) for path in paths], "seconds": across([process(raw) for raw in raws])}


def report(args):
    arms = {}
    for argument in args.arm:
        name, *paths = argument
        require(paths and name not in arms, "an arm needs a new name and raw files")
        arms[name] = summarize([Path(path) for path in paths])
    document = {"schema": "flexpart-gpu.meteorology-preparation-cost.receipt.v1", "issue": 570,
                "revision": args.revision, "machine": args.machine,
                "statistic": "seconds for all analyses; median of the repetitions of a process, then median and range of the processes",
                "arms": arms}
    if args.runner:
        document["runner_s"] = across([runner_times(path) for path in args.runner])
    write_json(args.output, document)


def run(args):
    args.output.mkdir(parents=True)
    records = []
    for repetition in range(args.processes):
        for executable in args.executable if repetition % 2 == 0 else args.executable[::-1]:
            time.sleep(args.pause)
            name = f"{repetition}-{executable.stem}"
            target = (args.output / f"{name}.json").resolve()
            environment = {k: v for k, v in os.environ.items() if not k.startswith(("FLEXPART_GPU_", "STEP_PROBE_"))}
            environment |= {"WGPU_BACKEND": "vulkan", "FLEXPART_GPU_SOFTWARE": str(int(args.software)),
                            "FLEXPART_GPU_570_PREPARED": str(args.prepared.resolve()), "FLEXPART_GPU_570_OUTPUT": str(target)}
            if args.timestamps:
                environment |= {"STEP_PROBE_GPU": "1", "STEP_PROBE_OUTPUT": str(target.with_suffix(".tsv"))}
            with target.with_suffix(".log").open("xb") as log:
                code = subprocess.run([str(executable.resolve()), "--ignored", "--exact", TEST], stdout=log, stderr=subprocess.STDOUT,
                                      env=environment, cwd=Path(__file__).resolve().parents[2], check=False).returncode
            # The test filter accepts an unknown name with exit code 0. Only the new file proves the run.
            require(code == 0 and target.is_file(), f"{name} failed with exit code {code}")
            raw = load(target)
            expected = "software_wgsl" if args.software else "hardware_gpu"
            require(raw["adapter"]["adapter_class"] == expected, f"wrong adapter: {raw['adapter']}")
            require(raw["device_timestamps"] or not args.timestamps, "the executable has no wgpu probe")
            records.append({"file": target.name, "executable_sha256": digest(executable), "sha256": digest(target)})
            print(json.dumps(records[-1]), flush=True)
    write_json(args.output / "campaign.json", {"prepared": str(args.prepared.resolve()), "runs": records})


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(required=True)
    command = commands.add_parser("run")
    command.add_argument("prepared", type=Path, help="prepared analyses with preparation.json")
    command.add_argument("output", type=Path, help="new directory")
    command.add_argument("executable", type=Path, nargs="+", help="test executable of m1-scale-run")
    command.add_argument("--processes", type=int, default=3)
    command.add_argument("--pause", type=float, default=30, help="seconds before each process")
    command.add_argument("--timestamps", action="store_true", help="device times; needs a build with the wgpu probe of #472")
    command.add_argument("--software", action="store_true", help="software adapter; its times are no GPU evidence")
    command.set_defaults(call=run)
    command = commands.add_parser("report")
    command.add_argument("output", type=Path, help="new JSON file")
    command.add_argument("--arm", nargs="+", action="append", required=True, metavar=("NAME", "RAW"))
    command.add_argument("--runner", type=Path, nargs="+", default=[], help="report.json of uninstrumented runs")
    command.add_argument("--revision", required=True)
    command.add_argument("--machine", required=True)
    command.set_defaults(call=report)
    args = parser.parse_args()
    args.call(args)


if __name__ == "__main__":
    main()
