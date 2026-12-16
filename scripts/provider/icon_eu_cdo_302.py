#!/usr/bin/env python3
"""External CDO regridding replay and evidence for native ICON-EU (#302).

Why: DWD withdrew the regular lat-lon ICON-EU Open Data product. The current
product is on the native triangular grid 62. #302 qualifies an *external*
CDO preprocessing reference that maps it to a regular lat-lon grid, so later
provider work (#32) can consume regular-grid data without re-deciding the
regridding science. This file is research tooling only. It is never imported
by production code, implements no interpolation of its own, and calls CDO as
an external program.

Subcommands:

``listings``  (host, network)
    Freeze the DWD step listings of every currently published ICON-EU cycle
    for a set of single-level and model-level fields (schedule evidence).

``replay``    (inside the pinned CDO image ``docker/Dockerfile.cdo``)
    Verify the native inputs and the ICON grid file against their pinned
    hashes, extract the DWD-style ``cell_area`` grid, generate interpolation
    weights with CDO, remap every native message with CDO, and write a run
    manifest with the exact commands and SHA-256 of every produced file.

``evaluate``  (inside the pinned CDO image)
    Decode the native messages with two independent decoders (ecCodes and
    the octet reader plus libaec) and the CDO outputs with two independent
    NetCDF readers (netCDF4/netcdf-c and the pure-Python scipy reader), then
    compute the pre-registered checks of the research note and write the
    compact evidence JSON.

Run from the repository root; see ``docs/research/icon-eu-cdo-regridding-302.md``
for the exact commands.
"""

import argparse
import concurrent.futures
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path("fixtures/meteorology/icon-eu-cdo-302-v1")
TARGET_GRID_FILE = FIXTURE / "target-grid-legacy-0p0625.txt"
PROBE_GRID_FILE = FIXTURE / "probe-grid-beyond-domain-0p5.txt"
REQUEST_FILE = FIXTURE / "sample-request.json"

V1_BASE = "https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p"
LISTING_SCHEMA = "flexpart-gpu.icon-eu-cdo-302-listings"
RUN_SCHEMA = "flexpart-gpu.icon-eu-cdo-302-run"
EVIDENCE_SCHEMA = "flexpart-gpu.icon-eu-cdo-302-evidence"

# Pinned native inputs (FLEXPART_DATA_ROOT/ICON-EU). The grid server publishes
# no checksum, so the file hash is pinned here after its content was verified
# against the GRIB octets (UUID, grid number, cell centres).
GRID_DATASET = "icon-grid-0062-R03B08-N02_issue-302"
GRID_FILE_NAME = "icon_grid_0062_R03B08_N02.nc"
GRID_FILE_SHA256 = "432ed645535bd194034399e497991370db8b4290073b9652b3cb267d5674a741"
GRID_UUID = "832c1507fbc73eb384139890094d2c60"
GRID_NUMBER = 62
GRID_CELLS = 768608
GRID_EDGES = 1154162
SAMPLE_DATASET = "native-grid-62_model-surface_2026121600_issue-302"
SAMPLE_CYCLE = "2026121600"
FLUX_244_DATASET = "native-grid-62_flux-averages_2026121500-2026121503_issue-244"
FLUX_244_CYCLE = "2026121500"
COORDINATES_244_DATASET = "native-grid-62_coordinates_2026121506_issue-244"

# Weight sets. Every set is bound to the source grid UUID, the target grid
# description hash, the operator string and the CDO identity (run manifest).
WEIGHT_SETS = {
    # DWD regrid-native-icon-grid (b86c3f86) command; in CDO 2.6.5 gennn is
    # genknn,...,extrapolate=true, so it is recorded but never admitted.
    "nn_dwd_gennn": "gennn,{target}",
    # Admitted profile: nearest neighbour without extrapolation.
    "nn": "genknn,grid={target},k=1,extrapolate=false",
    # Diagnostic only: first-order conservative (YAC).
    "con": "gencon,{target}",
}
PROBE_WEIGHT_SETS = ("nn_dwd_gennn", "nn")
# Fields additionally remapped with the conservative diagnostic weights.
CON_FIELDS = ("P", "T", "QV", "QC", "QI", "HHL", "HSURF", "PS", "FR_LAND", "SOILTYP",
              "RAIN_GSP", "SNOW_GSP", "RAIN_CON", "SNOW_CON", "TOT_PREC",
              "ASHFL_S", "ASOB_S", "AUMFL_S", "AVMFL_S")
# Fields that DWD's script would write as GRIB2 (`cdo -f grb2 remap`), used to
# measure the re-packing that this output format introduces.
GRIB_OUTPUT_FIELDS = (("T", 74, 6), ("TOT_PREC", None, 6), ("ASOB_S", None, 6), ("U_10M", None, 6))
CDO_COMMON = ("cdo", "-s", "--no_history", "--double")
REMAP_OUTPUT = ("-f", "nc2", "-b", "F64")
WORKERS = 8


class ReplayError(RuntimeError):
    """An input, tool or output failed its identity or consistency check."""


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sha256_lf(path):
    """SHA-256 of a repository text file with LF line endings (checkout-independent)."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def write_json(path, value):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, indent=2, sort_keys=True, allow_nan=False)
        handle.write("\n")


def write_json_rows(path, value, rows_key):
    """Like write_json, but each element of value[rows_key] on one line (compact, diffable)."""
    rows = value[rows_key]
    head = json.dumps({key: item for key, item in value.items() if key != rows_key},
                      indent=2, sort_keys=True, allow_nan=False)
    lines = [json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) for row in rows]
    body = f'  "{rows_key}": [\n    ' + ",\n    ".join(lines) + "\n  ]"
    text = head[:-2] + ",\n" + body + "\n}\n" if len(head) > 2 else "{\n" + body + "\n}\n"
    if json.loads(text) != json.loads(json.dumps(value, allow_nan=False)):
        raise ReplayError("compact JSON writer changed the value")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------------
# listings (host)
# --------------------------------------------------------------------------

STEP_LINK = re.compile(r'href="PT(\d{3})H00M\.grib2"')
CYCLE_LINK = re.compile(r'href="(\d{4}-\d{2}-\d{2}T\d{2})(?::|%3A)(\d{2})/"')


def http_get(url):
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (fixed https host)
        return response.read()


def field_root(field, level):
    if level is None:
        return f"{V1_BASE}/{field}/r/"
    return f"{V1_BASE}/{field}/lvt1/150/lv1/{level}/r/"


def capture_listings(fields):
    """Return cycle and step listings for each (field, level) with raw-byte hashes."""
    records = []
    for field, level in fields:
        root_url = field_root(field, level)
        body = http_get(root_url)
        cycles = sorted({f"{hour}:{minute}" for hour, minute in CYCLE_LINK.findall(body.decode("utf-8"))})
        if not cycles:
            raise ReplayError(f"{root_url}: no cycle directories listed")
        record = {"field": field, "level": level, "cycles_url": root_url,
                  "cycles_listing_sha256": hashlib.sha256(body).hexdigest(),
                  "retrieved_utc": utc_now(), "cycles": []}
        for cycle in cycles:
            url = root_url + cycle.replace(":", "%3A") + "/s/"
            step_body = http_get(url)
            steps = sorted({int(match) for match in STEP_LINK.findall(step_body.decode("utf-8"))})
            if not steps:
                raise ReplayError(f"{url}: listing links no PT<HHH>H00M.grib2 file")
            record["cycles"].append({"cycle": cycle, "url": url,
                                     "listing_sha256": hashlib.sha256(step_body).hexdigest(),
                                     "steps_h": steps})
        records.append(record)
    return records


def command_listings(args):
    fields = []
    for spec in args.field:
        name, _, level = spec.partition(":")
        fields.append((name, int(level) if level else None))
    write_json(args.out, {"schema": LISTING_SCHEMA, "version": 1, "listings": capture_listings(fields)})
    return 0


# --------------------------------------------------------------------------
# replay (container)
# --------------------------------------------------------------------------


def run(command, cwd=None):
    """Run one external command; any non-zero exit is fatal and keeps stderr."""
    completed = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise ReplayError(f"{' '.join(command)} failed ({completed.returncode}): {completed.stderr.strip()}")
    return completed


def load_manifest(dataset_dir):
    """Verify the request binding and every file hash of one retrieval dataset."""
    manifest = json.loads((dataset_dir / "retrieval-manifest.json").read_text(encoding="utf-8"))
    request_bytes = (dataset_dir / "sample-request.json").read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(request_bytes).hexdigest() != manifest["request_sha256"]:
        raise ReplayError(f"{dataset_dir}: sample request does not match its manifest")
    for item in manifest["files"]:
        path = dataset_dir / item["path"]
        if sha256_file(path) != item["grib2_sha256"]:
            raise ReplayError(f"{path}: SHA-256 differs from the retrieval manifest")
    return manifest


def source_entries(manifest):
    """Map manifest paths to (field, level, step) without trusting the file name for science."""
    entries = []
    for item in manifest["files"]:
        parts = item["path"].split("/")
        cycle, field = parts[0], parts[1]
        level = int(parts[2][1:]) if len(parts) == 4 else None
        step = int(parts[-1][2:5])
        entries.append({"cycle": cycle, "field": field, "level": level, "step": step,
                        "path": item["path"], "sha256": item["grib2_sha256"]})
    return entries


def output_name(entry, suffix):
    level = f"_L{entry['level']:03d}" if entry["level"] is not None else ""
    return f"{entry['cycle']}_{entry['field']}{level}_PT{entry['step']:03d}H.{suffix}"


def cdo_version():
    completed = run(["cdo", "--version"])
    return (completed.stdout + completed.stderr).strip()


def prepare_grid(data_root, grid_dir):
    grid_file = data_root / GRID_DATASET / GRID_FILE_NAME
    if sha256_file(grid_file) != GRID_FILE_SHA256:
        raise ReplayError(f"{grid_file}: SHA-256 differs from the pinned grid file")
    import netCDF4  # noqa: PLC0415 (container-only dependency)
    with netCDF4.Dataset(grid_file) as dataset:
        uuid = dataset.getncattr("uuidOfHGrid").replace("-", "")
        number = int(dataset.getncattr("number_of_grid_used"))
        cells = dataset.dimensions["cell"].size
    if (uuid, number, cells) != (GRID_UUID, GRID_NUMBER, GRID_CELLS):
        raise ReplayError(f"grid file identity {(uuid, number, cells)} is not grid 62")
    grid_dir.mkdir(parents=True, exist_ok=True)
    cell_area = grid_dir / "icon_grid_0062_cell_area.nc"
    # DWD regrid-native-icon-grid.sh: `cdo selname,cell_area <grid> <grid>-cell-areas.nc`.
    command = ["cdo", "-s", "--no_history", "selname,cell_area", str(grid_file), str(cell_area)]
    run(command)
    return grid_file, cell_area, [command]


def generate_weights(grid_dir, cell_area, sample, target_file, probe_file):
    commands, weights = [], {}
    for name, operator in WEIGHT_SETS.items():
        path = grid_dir / f"weights_{name}.nc"
        command = ["cdo", "-s", "--no_history", operator.format(target=target_file),
                   f"-setgrid,{cell_area}", str(sample), str(path)]
        run(command)
        commands.append(command)
        weights[name] = path
    for name in PROBE_WEIGHT_SETS:
        path = grid_dir / f"probe_weights_{name}.nc"
        command = ["cdo", "-s", "--no_history", WEIGHT_SETS[name].format(target=probe_file),
                   f"-setgrid,{cell_area}", str(sample), str(path)]
        run(command)
        commands.append(command)
        weights[f"probe_{name}"] = path
    return weights, commands


def remap_command(target_file, weights_file, cell_area, source, output, extra=()):
    return [*CDO_COMMON, *REMAP_OUTPUT, f"remap,{target_file},{weights_file}",
            f"-setgrid,{cell_area}", *extra, str(source), str(output)]


def build_jobs(entries, data_dir, out_dir, target, weights, cell_area, probe_target):
    jobs = []
    for entry in entries:
        if entry["field"] in ("ELAT", "ELON"):
            continue  # edge grid (reference 3): no cell-grid weights apply
        source = data_dir / entry["path"]
        jobs.append(("nn", entry, remap_command(target, weights["nn"], cell_area, source,
                                                 out_dir / "nn" / output_name(entry, "nc"))))
        if entry["field"] in CON_FIELDS and entry["cycle"] == SAMPLE_CYCLE:
            jobs.append(("con", entry, remap_command(target, weights["con"], cell_area, source,
                                                      out_dir / "con" / output_name(entry, "nc"))))
        if entry["field"] == "HSURF":
            for name in PROBE_WEIGHT_SETS:
                jobs.append((f"probe_{name}", entry, remap_command(
                    probe_target, weights[f"probe_{name}"], cell_area, source,
                    out_dir / f"probe_{name}" / output_name(entry, "nc"))))
            jobs.append(("nn_dwd_gennn", entry, remap_command(
                target, weights["nn_dwd_gennn"], cell_area, source,
                out_dir / "nn_dwd_gennn" / output_name(entry, "nc"))))
            # Same NN weights, default (non --double) read precision.
            single = [part for part in remap_command(target, weights["nn"], cell_area, source,
                                                     out_dir / "nn_default_read" / output_name(entry, "nc"))
                      if part != "--double"]
            jobs.append(("nn_default_read", entry, single))
        key = (entry["field"], entry["level"], entry["step"])
        if key in GRIB_OUTPUT_FIELDS and entry["cycle"] == SAMPLE_CYCLE:
            # Verbatim DWD output form: `cdo -f grb2 remap,<target>,<weights> in out`.
            jobs.append(("dwd_grb2", entry, ["cdo", "-s", "-f", "grb2", f"remap,{target},{weights['nn']}",
                                             f"-setgrid,{cell_area}", str(source),
                                             str(out_dir / "dwd_grb2" / output_name(entry, "grib2"))]))
    return jobs


def execute(job):
    _, _, command = job
    Path(command[-1]).parent.mkdir(parents=True, exist_ok=True)
    run(command)
    return command[-1]


def command_replay(args):
    data_root, run_dir = Path(args.data_root), Path(args.run_dir)
    if run_dir.exists() and any(run_dir.iterdir()):
        raise ReplayError(f"run directory {run_dir} is not empty")
    started = utc_now()
    sample_dir = data_root / SAMPLE_DATASET
    flux_dir = data_root / FLUX_244_DATASET
    manifests = {SAMPLE_DATASET: load_manifest(sample_dir), FLUX_244_DATASET: load_manifest(flux_dir)}
    target = (ROOT / TARGET_GRID_FILE).resolve()
    probe = (ROOT / PROBE_GRID_FILE).resolve()
    grid_dir = run_dir / "grid"
    grid_file, cell_area, commands = prepare_grid(data_root, grid_dir)
    sample = sample_dir / SAMPLE_CYCLE / "HSURF" / "PT000H00M.grib2"
    weights, weight_commands = generate_weights(grid_dir, cell_area, sample, target, probe)
    commands += weight_commands
    entries = source_entries(manifests[SAMPLE_DATASET])
    # #244 cycle: ASOB_S only, for the eastern-column re-examination; never mixed with 2026121600.
    flux_entries = [entry for entry in source_entries(manifests[FLUX_244_DATASET])
                    if entry["field"] == "ASOB_S" and entry["cycle"] == FLUX_244_CYCLE]
    jobs = build_jobs(entries, sample_dir, run_dir / "out", target, weights, cell_area, probe)
    jobs += [job for job in build_jobs(flux_entries, flux_dir, run_dir / "out", target, weights,
                                       cell_area, probe) if job[0] == "nn"]
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        list(pool.map(execute, jobs))
    outputs = []
    for method, entry, command in jobs:
        path = Path(command[-1])
        outputs.append({"method": method, "cycle": entry["cycle"], "field": entry["field"],
                        "level": entry["level"], "step": entry["step"], "source_path": entry["path"],
                        "source_sha256": entry["sha256"], "path": path.relative_to(run_dir).as_posix(),
                        "sha256": sha256_file(path),
                        "command": [part.replace(str(run_dir), "$RUN").replace(str(data_root), "$DATA")
                                    .replace(str(ROOT), "$REPO") for part in command]})
    outputs.sort(key=lambda item: item["path"])
    files = {path.relative_to(run_dir).as_posix(): sha256_file(path) for path in sorted(grid_dir.iterdir())}
    manifest = {
        "schema": RUN_SCHEMA, "version": 1, "started_utc": started, "finished_utc": utc_now(),
        "image_id": args.image_id, "cdo_version": cdo_version(),
        "environment": {key: os.environ.get(key) for key in ("CDO_RESET_HISTORY", "OMP_NUM_THREADS")},
        "inputs": {name: {"retrieval_manifest_sha256": sha256_file(data_root / name / "retrieval-manifest.json"),
                          "files": len(manifest["files"])} for name, manifest in manifests.items()},
        "grid_file": {"path": f"$DATA/{GRID_DATASET}/{GRID_FILE_NAME}", "sha256": GRID_FILE_SHA256},
        "target_grid": {"path": TARGET_GRID_FILE.as_posix(), "sha256_lf": sha256_lf(target)},
        "probe_grid": {"path": PROBE_GRID_FILE.as_posix(), "sha256_lf": sha256_lf(probe)},
        "grid_files": files,
        "setup_commands": [[part.replace(str(run_dir), "$RUN").replace(str(data_root), "$DATA")
                            .replace(str(ROOT), "$REPO") for part in command] for command in commands],
        "outputs": outputs,
    }
    write_json(run_dir / "run-manifest.json", manifest)
    print(f"replay: {len(outputs)} outputs in {run_dir}")
    return 0


# --------------------------------------------------------------------------
# evaluate (container) -- implemented in icon_eu_cdo_302_evaluate.py
# --------------------------------------------------------------------------


def command_evaluate(args):
    # python -I leaves the script directory off sys.path.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import icon_eu_cdo_302_evaluate as evaluate  # noqa: PLC0415 (container-only dependencies)
    return evaluate.main(args)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    listings = sub.add_parser("listings")
    listings.add_argument("--out", required=True)
    listings.add_argument("field", nargs="+", help="FIELD or FIELD:LEVEL (generalized vertical 150)")
    replay = sub.add_parser("replay")
    replay.add_argument("--data-root", required=True, help="FLEXPART_DATA_ROOT/ICON-EU mount")
    replay.add_argument("--run-dir", required=True, help="new or empty derived-data directory")
    replay.add_argument("--image-id", required=True)
    replay.add_argument("--workers", type=int, default=WORKERS)
    evaluate = sub.add_parser("evaluate")
    evaluate.add_argument("--data-root", required=True)
    evaluate.add_argument("--run-dir", required=True)
    evaluate.add_argument("--repeat-run-dir", required=True)
    evaluate.add_argument("--listings", required=True)
    evaluate.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    handlers = {"listings": command_listings, "replay": command_replay, "evaluate": command_evaluate}
    return handlers[args.command](args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ReplayError as error:
        print(f"icon_eu_cdo_302: FAILED: {error}", file=sys.stderr)
        sys.exit(1)
