#!/usr/bin/env python3
"""Prepare a declared ERA5 dataset with the pinned flex_extract routines (#578).

Runs inside the locked flex_extract image. All science stays in ``prepare_m1_scale.py`` (#466):
``calc_etadot`` writes the interface motion and pressure, ``deacc_fluxes`` the rain, and the
accepted tools check both. This file adds only the order of work for long periods:

* one UTC day at a time, so that memory and scratch space do not grow with the period;
* a finished analysis survives an interruption and is used again if its inputs are the same;
* the output directory appears in one rename, with every analysis and ``dataset.json``.

The declaration can be a supplement (#623). Then ``deacc_fluxes`` also reads the surface flux
files, and every analysis holds the four fields after its rain. The base dataset is only read.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import json
from pathlib import Path
import shutil
import sys

import eccodes as ec
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import era5_dataset as contract  # noqa: E402
import prepare_m1_scale as original  # noqa: E402
from era5_dataset import require  # noqa: E402


def finished(receipt, member, inputs):
    """The record of an analysis from an interrupted run, if inputs and bytes are the same."""
    if not receipt.is_file() or not member.is_file():
        return None
    record = json.loads(receipt.read_text(encoding="utf-8"))
    if record["inputs_sha256"] != inputs or any(
            original.digest(member.with_name(name)) != value for name, value in record["files"].items()):
        return None
    return record


def needed_forecasts(dataset, day):
    """The forecast files with the rain intervals around the analyses of one day."""
    first, last = (time + hours * contract.HOUR
                   for time, hours in ((day[0], contract.RAIN_ENDS[0]), (day[-1], contract.RAIN_ENDS[-1])))
    selected = []
    for date, hour, steps in dataset.forecasts:
        base = contract.datetime.fromisoformat(f"{date}T{hour}:00")
        if base + steps[0] * contract.HOUR <= last and base + steps[-1] * contract.HOUR >= first:
            selected.append((date, hour, steps))
    return selected


def prepare_day(dataset, domain, folders, tools, staging, day, jobs, bundle, inputs):
    """Write the members and receipts of the analyses of one UTC day that are not finished."""
    (raw, flux_raw), (binary, classes) = folders, tools
    work = staging / "work"
    fields = original.analysis_fields(domain, raw, f"{day[0]:%Y-%m-%d}")
    require(sorted(fields) == day, f"the raw files of {day[0]:%Y-%m-%d} hold other analyses: {sorted(fields)}")
    pending = [time for time in day if finished(*paths(staging, time), inputs) is None]
    rain_folder = work / f"rain-{day[0]:%Y%m%d}"
    rain_folder.mkdir()
    with (rain_folder / "deacc_fluxes.log").open("w", encoding="utf-8") as log, redirect_stdout(log):
        checks = original.run_deacc_fluxes(
            domain, raw, classes, rain_folder, pending, needed_forecasts(dataset.base, day), flux_raw)
    for time in pending:
        (work / contract.stamp(time)).mkdir()
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        list(pool.map(lambda time: original.run_calc_etadot(
            domain, binary, work / contract.stamp(time), fields[time]), pending))
    for time in pending:
        name = contract.stamp(time)
        folder = work / name
        member = rain_folder / f"flux{name}"
        parts = [member.with_name(f"{member.name}.{part}") for part in ("rain", "fluxes")] if flux_raw else [member]
        record, hybrid = original.assemble(domain, time, folder, parts[0], bundle, *parts[1:])
        receipt, member = paths(staging, time)
        member.parent.mkdir(parents=True, exist_ok=True)
        files = ["complete.grib"] + bundle * ["member.f32"]
        receipt.unlink(missing_ok=True)
        for file in files:
            (folder / file).replace(member.with_name(file))
        contract.write_json(receipt, {
            "inputs_sha256": inputs, "files": {file: record["sha256"][file] for file in files},
            "bytes": record["bytes"], "hybrid": hybrid.tolist(),
            "evidence": {"w_recurrence": record["w_recurrence"], "fort15_sha256": record["sha256"]["fort.15"]}
            | {key: record[key] for key in ("without_fluxes_sha256",) if key in record} | checks[name]})
        shutil.rmtree(folder)
        print(f"{name} PASS", file=sys.stderr, flush=True)
    shutil.rmtree(rain_folder)


def paths(staging, time):
    name = contract.stamp(time)
    return staging / "receipts" / f"{name}.json", staging / contract.MEMBER.format(name)


def prepare(dataset, binary, checkout, jobs=1, bundle=False, take_over=False):
    root = contract.data_root()
    supplement, target = isinstance(dataset, contract.Supplement), root / dataset.prepared
    folders = root / dataset.base.raw, root / dataset.raw if supplement else None
    if target.exists():
        return contract.verify_manifest(target / contract.MANIFEST_NAME, dataset)
    require(jobs >= 1, "--jobs must be positive")
    require(not (supplement and bundle), "a supplement has no prepared bundle")
    require(ec.codes_get_api_version() == contract.ECCODES_VERSION, f"need ecCodes {contract.ECCODES_VERSION}")
    require(original.digest(binary) == contract.CALC_ETADOT_SHA256, "unqualified calc_etadot executable")
    raw_sha256 = contract.verify_inputs(dataset)
    staging = target.with_name(target.name + ".staging")
    needed = sum(contract.estimate(dataset.base, bundle)[0][name] for name in (
        "prepared_bytes", "preparation_scratch_bytes"))
    if supplement:
        needed += len(dataset.analyses) * len(original.FLUX_UNITS) * (
            2 * dataset.nx * dataset.ny + contract.SURFACE_MESSAGE)
    contract.require_space(target.parent, needed - sum(
        path.stat().st_size for path in staging.glob("members/*/*")))
    with contract.single_writer(staging, take_over):
        manifest = prepare_staged(dataset, binary, checkout, jobs, bundle, folders, raw_sha256, staging)
        for name in ("work", "receipts"):
            shutil.rmtree(staging / name)
        contract.write_json(staging / contract.MANIFEST_NAME, manifest)
        require(contract.verify_manifest(staging / contract.MANIFEST_NAME, dataset) == manifest, "unstable manifest")
        # The lock moves with the folder. Its removal follows, so no second writer can start between.
        staging.rename(target)
        (target / ".lock").unlink()
    return manifest


def prepare_staged(dataset, binary, checkout, jobs, bundle, folders, raw_sha256, staging):
    domain = original.Domain(dataset.id, dataset.base.spec)
    require((domain.nx, domain.ny, domain.analyses()) == (dataset.nx, dataset.ny, dataset.analyses), "grid or time differs")
    work = staging / "work"
    if work.exists():  # Only scratch data of an interrupted run.
        shutil.rmtree(work)
    work.mkdir()
    (staging / "receipts").mkdir(exist_ok=True)
    sources, classes = original.load_deacc_fluxes(checkout, work / "source")
    preparation = contract.preparation_identity(sources, domain.namelist(), surface_fluxes=folders[1] is not None)
    inputs = contract.canonical_sha256({"requests": dataset.extended_requests, "raw": raw_sha256, "preparation": preparation,
                                        "calc_etadot": contract.CALC_ETADOT_SHA256, "bundle": bundle})
    days = {}
    for time in dataset.analyses:
        days.setdefault(time.date(), []).append(time)
    for day in days.values():
        if any(finished(*paths(staging, time), inputs) is None for time in day):
            prepare_day(dataset, domain, folders, (binary, classes), staging, day, jobs, bundle, inputs)
    members, evidence, hybrid = {}, {}, None
    for time in dataset.analyses:
        name = contract.stamp(time)
        record = finished(*paths(staging, time), inputs)
        require(record is not None, f"{name} is not complete")
        require(hybrid in (None, record["hybrid"]), "analyses with different hybrid coefficients")
        hybrid = record["hybrid"]
        members[name] = {"bytes": record["bytes"]["complete.grib"], "sha256": record["files"]["complete.grib"]}
        evidence[name] = record["evidence"] | (
            {"member_f32_sha256": record["files"]["member.f32"]} if bundle else {})
    return contract.build_manifest(dataset, raw_sha256, hybrid, preparation, members, {
        "origin": "prepare_era5_dataset.py", "numpy": np.__version__, "analyses": evidence})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("declaration", type=Path)
    parser.add_argument("calc_etadot", type=Path)
    parser.add_argument("flex_extract", type=Path, help="clean checkout of the pinned release")
    parser.add_argument("--jobs", type=int, default=1, help="parallel calc_etadot processes")
    parser.add_argument("--bundle", action="store_true", help="also write member.f32 for the historical runs")
    parser.add_argument("--take-over", action="store_true", help="the former writer has stopped; continue its work")
    args = parser.parse_args(argv)
    try:
        manifest = prepare(contract.load_declaration(args.declaration), args.calc_etadot.resolve(),
                           args.flex_extract.resolve(), args.jobs, args.bundle, args.take_over)
    except (ValueError, OSError, original.subprocess.CalledProcessError) as error:
        parser.exit(1, f"FAILED {error}\n")
    print(json.dumps({"state": "COMPLETE", "id": manifest["id"], "analyses": len(manifest["analyses"]),
                      "dataset_sha256": manifest["dataset_sha256"]}, indent=1))


if __name__ == "__main__":
    main()
