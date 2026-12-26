#!/usr/bin/env python3
"""Run and compare the M1-SCALE workloads of FLEXPART 11.2 and the candidate (#466).

One versioned workload in ``fixtures/scale`` owns releases, species, masses, times and step.
This tool renders the original options from it and hands the same file to ``m1-scale-run``.

  stage        verify the workload against a preparation and freeze both sides in a new run
  fields       original reader and transform fields, compared with the prepared bundle
  original     two pristine and two traced original runs of the science releases
  candidate    two candidate runs of the science releases
  compare      EXPLORATORY trajectory differences; it applies no tolerance
  repeat       bitwise comparison of the candidate with an earlier run of the same workload
"""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SOURCE_OPTIONS = ("AGECLASSES", "RECEPTORS", "IGBP_int1.dat", "sfcdata.t", "sfcdepo.t", "SPECIES/SPECIES_024")
# Constant option files of the accepted M1 runs (#446): land use, surface tables, species.
OPTION_TEMPLATE = "Target/issue-446/run-2/inputs/cases/M1-ERA5-PREC-292-A/options"
OBSERVER, DECODER = "flexpart-415-observer:resolute", "flexpart-gpu-cdo-302:2.6.5"
CACHE_KEY = "c91e31a511a9b484e0912a539173db17e1771323cff7a39556fd44085908055f"
CANDIDATE_ENV = {"FLEXPART_GPU_PROFILE": "0", "FLEXPART_GPU_PBL_CPU": "0", "FLEXPART_GPU_VALIDATION": "0",
                 "FLEXPART_GPU_COMPACTION": "0", "FLEXPART_GPU_SOFTWARE": "0", "WGPU_BACKEND": "vulkan"}
EARTH_RADIUS_M = 6.371e6  # par_mod.f90 r_earth
CHECKPOINT_HOURS = (1, 3, 6, 12, 24, 48)
PARTICLE_FIELDS = ("LONGITUDE", "LATITUDE", "HEIGHT", "MASS")
ALL_PARTICLE_FIELDS = ("LONGITUDE", "LATITUDE", "HEIGHT", "PV", "QV", "DENSITY", "TEMPERATURE", "PRESSURE",
                       "MIXINGHEIGHT", "TROPOPAUSE", "TOPOGRAPHY", "MASS", "U", "V", "W")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while block := stream.read(1 << 20):
            value.update(block)
    return value.hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=1, allow_nan=False)
        stream.write("\n")


def data_root():
    return Path(os.environ["FLEXPART_DATA_ROOT"])


def moment(stamp):
    return datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- original options


def command_file(workload, particle_output):
    start, end, dt = moment(workload["start"]), moment(workload["end"]), workload["dt_seconds"]
    # readcommand rejects LOUTAVER < 2 * LSYNCTIME, so the shortest output interval is two steps.
    interval = workload["checkpoint_interval_seconds"]
    values = dict(LDIRECT=1, IBDATE=f"{start:%Y%m%d}", IBTIME=f"{start:%H%M%S}", IEDATE=f"{end:%Y%m%d}",
                  IETIME=f"{end:%H%M%S}", LOUTSTEP=interval, LOUTAVER=interval, LOUTSAMPLE=dt, ITSPLIT=99999999, LSYNCTIME=dt,
                  CTL="-5.0000000", IFINE=1, IOUT=0, IPOUT=particle_output, LSUBGRID=0, NXSHIFT=0, LNETCDFOUT=0,
                  LCONVECTION=0, LAGESPECTRA=0, IPIN=0, IOUTPUTFOREACHRELEASE=1, IFLUX=0, MDOMAINFILL=0, IND_SOURCE=1,
                  IND_RECEPTOR=1, MQUASILAG=0, NESTED_OUTPUT=0, LINIT_COND=0, SURF_ONLY=0, CBLFLAG=0,
                  OHFIELDS_PATH='"../../flexin/"', LTURBULENCE=0)
    return "&COMMAND\n" + "".join(f" {key}={value},\n" for key, value in values.items()) + " /\n"


def releases_file(workload, releases, count):
    start = moment(workload["start"])
    text = "&RELEASES_CTRL\n NSPEC=1,\n SPECNUM_REL=24,\n /\n"
    for release in releases:
        # A point has one value for each coordinate, a release box has two (#535).
        west, east, south, north, bottom, top = (
            bound for name in ("lon_deg", "lat_deg", "z_m_agl")
            for bound in (release[name] if isinstance(release[name], list) else [release[name]] * 2))
        text += (f"&RELEASE\n IDATE1={start:%Y%m%d},\n ITIME1={start:%H%M%S},\n IDATE2={start:%Y%m%d},\n"
                 f" ITIME2={start:%H%M%S},\n LON1={west},\n LON2={east},\n"
                 f" LAT1={south},\n LAT2={north},\n Z1={bottom},\n"
                 f" Z2={top},\n ZKIND=1,\n MASS={count * workload['mass_kg_per_particle']:.4E},\n"
                 f" PARTS={count},\n COMMENT=\"{release['id']}\",\n /\n")
    return text


def original_case(folder, workload, preparation, releases, count, particle_output):
    """Complete original run directory. Its meteorology is read through /meteo."""
    grid = preparation["grid"]
    source = data_root() / OPTION_TEMPLATE
    options = folder / "options"
    (options / "SPECIES").mkdir(parents=True)
    (folder / "output").mkdir()
    for name in SOURCE_OPTIONS:
        (options / name).write_bytes((source / name).read_bytes())
    require(digest(options / "SPECIES/SPECIES_024") == workload["species_sha256"], "wrong original species file")
    duration = int((moment(workload["end"]) - moment(workload["start"])).total_seconds())
    texts = {
        "options/COMMAND": command_file(workload, particle_output),
        "options/RELEASES": releases_file(workload, releases, count),
        "options/AGECLASSES": f"&AGECLASS\n NAGECLASS=1,\n LAGE={duration},\n /\n",
        "options/OUTGRID": f"&OUTGRID\n OUTLON0={grid['xlon0_deg']},\n OUTLAT0={grid['ylat0_deg']},\n"
                           f" NUMXGRID={grid['nx'] - 1},\n NUMYGRID={grid['ny'] - 1},\n DXOUT={grid['dx_deg']},\n"
                           f" DYOUT={grid['dy_deg']},\n OUTHEIGHTS=100.0,500.0,1000.0,2000.0,5000.0,\n /\n",
        "options/PARTOPTIONS": "&PARTOPTIONS\n" + "".join(
            f" {name}={'.true.' if name in PARTICLE_FIELDS else '.false.'},\n {name}_AVERAGE=.false.,\n"
            for name in ALL_PARTICLE_FIELDS) + " VSETTLING=.false.,\n VSETTLING_AVERAGE=.false.,\n"
            " WETDEPOSITION=.false.,\n DRYDEPOSITION=.false.,\n /\n",
        "pathnames": "./options/\n./output/\n/meteo/\n./AVAILABLE\n",
        "AVAILABLE": "FLEXPART ERA5 Complete\nYYYYMMDD HHMMSS filename\n-------- ------\n" + "".join(
            f"{stamp[:8]} {stamp[8:]}0000      {stamp}/complete.grib \n" for stamp in used_members(workload, preparation)),
    }
    for name, text in texts.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")


def used_members(workload, preparation):
    """Analyses from the exact start on. Both programs take their heights from the first."""
    start = moment(workload["start"]).timestamp()
    stamps = [stamp for stamp, member in preparation["members"].items() if member["epoch_s"] >= start]
    require(preparation["members"][stamps[0]]["epoch_s"] == start, "no analysis at the start")
    return stamps


# ---------------------------------------------------------------- programs


def mount(source, target, read_only=True):
    return ["--mount", f"type=bind,source={Path(source).resolve().as_posix()},target={target}"
            + (",readonly" if read_only else "")]


def container(run, prepared, image, command, log, extra=()):
    line = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "", "-e", "PYTHONDONTWRITEBYTECODE=1",
            *mount(ROOT, "/repo"), *mount(data_root() / f"Target/oracle-cache/flexpart-11.2/{CACHE_KEY}", "/cache"),
            *mount(prepared, "/prepared"), *mount(data_root() / "Target/issue-446/run-2/original", "/observe"),
            *mount(run, "/run", False), *extra, image, *command]
    with log.open("xb") as stream:
        code = subprocess.run(line, stdout=stream, stderr=subprocess.STDOUT, check=False,
                              env=os.environ | {"MSYS_NO_PATHCONV": "1"}).returncode
    tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
    require(code == 0, f"container failed with {code}: {' | '.join(tail)}")


def original(run, prepared, *command, log):
    container(run, prepared, OBSERVER, ["bash", "/repo/scripts/scale/m1_scale_original.sh", *map(str, command)], log)


def candidate_command(run, mode, target, *extra):
    return [str((run / "m1-scale-run.exe").resolve()), mode, str((run / "workload.json").resolve()), str(prepared_of(run)), str(target.resolve()), *extra]


def prepared_of(run):
    return Path(load(run / "stage.json")["prepared"])


def stage(args):
    workload, preparation = load(args.workload), load(args.prepared / "preparation.json")
    require(preparation["state"] == "PASS" and preparation["domain"] == workload["domain"], "wrong preparation")
    require(preparation["grid"] == workload["grid"], "the workload is for another grid")
    for stamp in used_members(workload, preparation):
        for name in ("complete.grib", "member.f32"):
            require(digest(args.prepared / "members" / stamp / name) == preparation["members"][stamp]["sha256"][name],
                    f"prepared member changed: {stamp}/{name}")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    changed = subprocess.check_output(["git", "status", "--porcelain", "--", "src", "vendor", "Cargo.toml", "Cargo.lock"],
                                      cwd=ROOT, text=True).splitlines()
    require(not changed, f"commit the candidate source before a campaign: {changed}")
    args.run.mkdir(parents=True)
    (args.run / "workload.json").write_bytes(Path(args.workload).read_bytes())
    (args.run / "m1-scale-run.exe").write_bytes(args.executable.read_bytes())
    original_case(args.run / "case", workload, preparation, workload["science"], 1, 1)
    write_json(args.run / "stage.json", {
        "schema": "flexpart-gpu.m1-scale-stage.v1", "workload_sha256": digest(args.workload),
        "preparation_sha256": digest(args.prepared / "preparation.json"), "prepared": str(args.prepared.resolve()),
        "candidate_revision": head, "candidate_executable_sha256": digest(args.executable),
        "staged_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "original_case_sha256": {path.relative_to(args.run / "case").as_posix(): digest(path)
                                 for path in sorted((args.run / "case").rglob("*")) if path.is_file()}})


# ---------------------------------------------------------------- comparison of fields


def compare_fields(args):
    run, prepared = args.run, prepared_of(args.run)
    workload, preparation = load(run / "workload.json"), load(prepared / "preparation.json")
    grid, stamps = preparation["grid"], used_members(workload, preparation)
    original(run, prepared, "fields", grid["nx"], grid["ny"], *stamps, log=run / "fields.log")
    cells, model = grid["nx"] * grid["ny"], preparation["model_levels"]
    report = {}
    for stamp in stamps:
        mine = np.fromfile(prepared / "members" / stamp / "member.f32", "<f4")
        theirs = np.fromfile(run / "fields" / f"{stamp}.native.f32", "<f4")
        require(mine.size == theirs.size == cells * (6 + 5 * model + 1), f"wrong field size: {stamp}")
        rows, cursor = {}, 0
        layout = ([(name, 1) for name in preparation["bundle"]["surface"]]
                  + [(name, model) for name in preparation["bundle"]["model_level"]] + [("interface_motion", model + 1)])
        for name, levels in layout:
            a = mine[cursor:cursor + levels * cells].reshape(levels, cells)
            b = theirs[cursor:cursor + levels * cells].reshape(levels, cells)[::-1]
            rows[name] = {"different_words": int(np.count_nonzero(a.view("<u4") != b.view("<u4"))),
                          "max_abs_difference": float(np.max(np.abs(a.astype("f8") - b)))}
            cursor += levels * cells
        report[stamp] = rows
    write_json(run / "fields.json", {"schema": "flexpart-gpu.m1-scale-fields.v1", "members": report})
    print(json.dumps({name: max(rows[name]["different_words"] for rows in report.values()) for name in report[stamps[0]]}))


def compare_winds(run, folder):
    """Prepared U, V, W and heights of the device against the original transform."""
    report = load(folder / "report.json")
    rows = {}
    for entry in report["prepared_winds"]:
        stamp = entry["file"].split(".")[0]
        theirs = np.fromfile(run / "fields" / f"{stamp}.prepared.f32", "<f4")
        mine = np.fromfile(folder / entry["file"], "<f4")
        heights, winds = theirs[:138], theirs[138:]
        require(winds.size == mine.size, f"wrong prepared size: {stamp}")
        rows[stamp] = {"heights_identical": np.array_equal(heights, np.array(report["heights_m_agl"], "<f4"))}
        for name, a, b in zip("uvw", mine.reshape(3, -1).astype("f8"), winds.reshape(3, -1).astype("f8")):
            error = np.abs(a - b)
            rows[stamp][name] = {"max_abs_m_s": float(error.max()), "rms_m_s": float(np.sqrt(np.mean(error ** 2))),
                                 "p99_9_abs_m_s": float(np.quantile(error, 0.999)), "max_original_m_s": float(np.abs(b).max())}
    return rows


# ---------------------------------------------------------------- trajectories


def read_trace(path):
    rows = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        require(not line.startswith("M1_TRACE_ERROR"), line)
        if line.startswith("M1_TRACE "):
            row = json.loads(line[len("M1_TRACE "):])
            rows.setdefault(row["ipart"], {}).setdefault(row["itime"], {})[row["stage"]] = row
    return rows


def original_track(steps, dt, count):
    """End position of every step in internal coordinates, or None after the exit."""
    track, exited = [], None
    for index in range(count):
        stages = steps.get(index * dt)
        if stages is None:
            require(exited is not None, f"missing original step {index}")
            track.append(None)
            continue
        require(exited is None, "original step after its exit")
        last = stages.get("final", stages.get("predictor_placed"))
        if last["nstop"]:
            exited = index
            track.append(None)
        else:
            position = stages["final"]["position"]
            track.append([position["xlon"], position["ylat"], position["z"]])
    return track, exited


def summary(values):
    array = np.abs(np.array(values, "f8"))
    return {"n": array.size, "median": float(np.median(array)), "p90": float(np.quantile(array, 0.9)),
            "max": float(array.max())} if array.size else {"n": 0}


def separation(mine, theirs, grid):
    """Signed candidate minus original in metres: east, north, up."""
    metres = math.radians(1.0) * EARTH_RADIUS_M
    latitude = grid["ylat0_deg"] + theirs[1] * grid["dy_deg"]
    return [(mine[0] - theirs[0]) * grid["dx_deg"] * metres * math.cos(math.radians(latitude)),
            (mine[1] - theirs[1]) * grid["dy_deg"] * metres, mine[2] - theirs[2]]


def path_length(track, grid):
    points = [point for point in track if point is not None]
    return sum(math.hypot(*separation(b, a, grid)[:2]) for a, b in zip(points, points[1:]))


def compare_pristine(run, tracks, grid, dt):
    """The untouched original: repeat, agreement with its trace, and rounding of its output coordinates."""
    folder = run / "decode"
    if not folder.exists():
        folder.mkdir()
        container(run, prepared_of(run), DECODER, ["/opt/conda/bin/python3", "/repo/scripts/scale/decode_particles.py",
                                                   "/run", "/run/decode", "pristine", "pristine-repeat"], run / "decode.log")
    first, repeat = (np.load(folder / f"{name}.npz") for name in ("pristine", "pristine-repeat"))
    identical = {name: np.array_equal(first[name], repeat[name], equal_nan=True) for name in first.files}
    require(all(identical.values()), "the pristine original is not reproducible")
    east_north, up, live = [], [], 0
    for lane, track in enumerate(tracks):
        for column, seconds in enumerate(first["time"]):
            point = track[int(seconds) // dt - 1]
            if point is None:
                continue
            live += 1
            longitude = grid["xlon0_deg"] + point[0] * grid["dx_deg"]
            latitude = grid["ylat0_deg"] + point[1] * grid["dy_deg"]
            metres = math.radians(1.0) * EARTH_RADIUS_M
            east_north.append(math.hypot((float(first["lon"][lane, column]) - longitude) * metres * math.cos(math.radians(latitude)),
                                         (float(first["lat"][lane, column]) - latitude) * metres))
            up.append(float(first["z"][lane, column]) - point[2])
    return {"repeat_identical": True, "output_times": int(first["time"].size), "compared_positions": live,
            "output_minus_internal_horizontal_m": summary(east_north), "output_minus_internal_vertical_m": summary(up),
            "note": "The original writes binary32 degrees. This rounding is no trajectory difference."}


def compare(args):
    run = args.run
    workload, stage_record = load(run / "workload.json"), load(run / "stage.json")
    preparation = load(prepared_of(run) / "preparation.json")
    grid, dt = preparation["grid"], workload["dt_seconds"]
    steps = int((moment(workload["end"]) - moment(workload["start"])).total_seconds()) // dt
    first, repeat = (load(run / name / "report.json") for name in ("candidate", "candidate-repeat"))
    traces = [read_trace(run / name / "gdb.log") for name in ("trace", "trace-repeat")]
    require(traces[0] == traces[1], "the original trace is not reproducible")
    require(first["cases"] == repeat["cases"], "the candidate is not reproducible")
    for report in (first, repeat):
        require(report["executable_sha256"] == stage_record["candidate_executable_sha256"], "other candidate executable")
        require(all(row["state"] == "PASS" for row in report["mass_ledgers"].values()), "candidate mass ledger")
    top = first["heights_m_agl"][-1]
    tracks = [original_track(traces[0][lane], dt, steps)[0] for lane in range(1, len(workload["science"]) + 1)]
    cases, growth = {}, {hour: [] for hour in CHECKPOINT_HOURS if hour * 3600 <= steps * dt}
    for lane, release in enumerate(workload["science"], 1):
        theirs, exit_original = original_track(traces[0][lane], dt, steps)
        mine = first["cases"][release["id"]]
        exit_mine = next((i for i, row in enumerate(mine) if row is None), None)
        errors = [None if a is None or b is None else separation(a, b, grid) for a, b in zip(mine, theirs)]
        both = [row for row in errors if row is not None]
        ground = sum(1 for row in traces[0][lane].values() for name, s in row.items()
                     if name.endswith(("raw_pbl", "raw_above", "corrector_raw")) and s["position"]["z"] < 0)
        ceiling = sum(1 for row in traces[0][lane].values() for name, s in row.items()
                      if name.endswith(("raw_pbl", "raw_above", "corrector_raw")) and s["position"]["z"] >= top)
        record = {"release": release, "exit_step_original": exit_original, "exit_step_candidate": exit_mine,
                  "same_fate": exit_original == exit_mine, "original_ground_contacts": ground,
                  "original_top_contacts": ceiling, "compared_steps": len(both),
                  "max_horizontal_m": max((math.hypot(*e[:2]) for e in both), default=None),
                  "max_vertical_m": max((abs(e[2]) for e in both), default=None),
                  "original_path_m": path_length(theirs, grid), "checkpoints": {}}
        for hour in growth:
            index = hour * 3600 // dt - 1
            if errors[index] is not None:
                east, north, up = errors[index]
                row = {"east_m": east, "north_m": north, "up_m": up, "horizontal_m": math.hypot(east, north),
                       "original_z_m": theirs[index][2]}
                record["checkpoints"][hour] = row
                growth[hour].append(row)
        record["signed_error_east_north_up_m"] = errors
        cases[release["id"]] = record
    fates = [row["same_fate"] for row in cases.values()]
    result = {
        "schema": "flexpart-gpu.m1-scale-comparison.v1", "class": "EXPLORATORY",
        "class_reason": "No independently justified budget was registered before the runs. The M1 budgets do not apply.",
        "workload": workload["id"], "stage_sha256": digest(run / "stage.json"),
        "candidate_revision": stage_record["candidate_revision"], "adapter": first["adapter"],
        "steps": steps, "dt_seconds": dt,
        "reproducibility": {"original_traces_identical": True, "candidate_runs_identical": True,
                            "pristine": compare_pristine(run, tracks, grid, dt)},
        "fate": {"cases": len(fates), "same": sum(fates),
                 "exits_original": sum(row["exit_step_original"] is not None for row in cases.values()),
                 "exits_candidate": sum(row["exit_step_candidate"] is not None for row in cases.values())},
        "error_growth": {hour: {key: summary([row[key] for row in rows]) for key in
                                ("horizontal_m", "east_m", "north_m", "up_m")}
                         | {"mean_signed": {key: float(np.mean([row[key] for row in rows])) if rows else None
                                            for key in ("east_m", "north_m", "up_m")}}
                         for hour, rows in growth.items()},
        "mass_ledgers": {name: row["terminal"]["total"] for name, row in first["mass_ledgers"].items()},
        "prepared_winds": compare_winds(run, run / "candidate"), "cases": cases}
    write_json(run / "comparison.json", result)
    print(json.dumps({"fate": result["fate"], "growth": {h: {k: g[k] for k in ("horizontal_m", "up_m")}
                                                          for h, g in result["error_growth"].items()}}, indent=1))


def compare_repeat(args):
    """Require that a changed candidate repeats every recorded device value of an earlier run."""
    names = ("workload", "preparation_sha256", "adapter", "heights_m_agl", "prepared_winds", "cases", "mass_ledgers")
    reference = load(args.reference / "candidate/report.json")
    stages = [load(run / "stage.json") for run in (args.reference, args.run)]
    require(reference["executable_sha256"] == stages[0]["candidate_executable_sha256"], "other reference executable")
    different = {}
    for folder in ("candidate", "candidate-repeat"):
        report = load(args.run / folder / "report.json")
        require(report["state"] == reference["state"] == "COMPLETE", "incomplete run")
        require(report["executable_sha256"] == stages[1]["candidate_executable_sha256"], "other candidate executable")
        # The JSON text of a value is its shortest exact form, so equal text means equal bits.
        different[folder] = [name for name in names if json.dumps(report[name]) != json.dumps(reference[name])]
    result = {"schema": "flexpart-gpu.m1-scale-repeat.v1", "workload": reference["workload"],
              "reference_revision": stages[0]["candidate_revision"], "candidate_revision": stages[1]["candidate_revision"],
              "reference_report_sha256": digest(args.reference / "candidate/report.json"),
              "candidate_report_sha256": digest(args.run / "candidate/report.json"),
              "candidate_executable_sha256": stages[1]["candidate_executable_sha256"], "adapter": reference["adapter"],
              "cases": len(reference["cases"]), "particle_steps": sum(map(len, reference["cases"].values())),
              "compared": names, "different": different, "bit_identical": not any(different.values())}
    write_json(args.run / "repeat.json", result)
    print(json.dumps(result, indent=1))
    require(result["bit_identical"], "the candidate does not repeat the reference")


def run_candidate(args):
    environment = {key: value for key, value in os.environ.items() if not key.startswith("FLEXPART_GPU_")} | CANDIDATE_ENV
    for name in ("candidate", "candidate-repeat"):
        with (args.run / f"{name}.log").open("xb") as log:
            code = subprocess.run(candidate_command(args.run, "science", args.run / name), stdout=log,
                                  stderr=subprocess.STDOUT, env=environment, cwd=ROOT, check=False).returncode
        require(code == 0, f"{name} failed with exit code {code}: see {args.run / name}.log")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    staging = commands.add_parser("stage")
    staging.add_argument("workload", type=Path)
    staging.add_argument("prepared", type=Path)
    staging.add_argument("executable", type=Path)
    staging.add_argument("run", type=Path)
    staging.set_defaults(action=stage)
    for name, action in (("fields", compare_fields), ("candidate", run_candidate), ("compare", compare),
                         ("original", lambda args: original(args.run, prepared_of(args.run), "trajectories",
                                                            log=args.run / "original.log"))):
        sub = commands.add_parser(name)
        sub.add_argument("run", type=Path)
        sub.set_defaults(action=action)
    sub = commands.add_parser("repeat", help="compare the candidate bit by bit with the one of an earlier run")
    sub.add_argument("run", type=Path)
    sub.add_argument("reference", type=Path)
    sub.set_defaults(action=compare_repeat)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
