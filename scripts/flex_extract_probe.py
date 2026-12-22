#!/usr/bin/env python3
"""Execute unmodified flex_extract 7.1.2 routes inside a producer image (#359).

Container side of ``scripts/flex_extract_environment.py``. It builds the pinned
``calc_etadot`` and reruns the existing owners' inputs and scripts:

* ``etadot``: the #70 installation example and L137 columns, plus the six
  archived #264 analyses when the shared data root is mounted;
* ``precipitation``: the #202 trace, the #207 ``darain`` oracle sections and the
  #266 ERA5 rain preparation;
* ``reanalysis``: the released ``prepare_flexpart.py`` command with the shipped
  ``CONTROL_EA5`` (CLASS EA, FORMAT GRIB2, CWC 1), on fields taken from the EA5
  regression files that the release itself contains.

It records native hashes, decoded metadata and differences. The host side
decides which of them a route needs. No flex_extract source is changed.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import eccodes as ec
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts" / name) for name in ("precipitation", "vertical")]

import darain_member_oracle  # noqa: E402
import flex_extract_member_trace as member_trace  # noqa: E402
import prepare_real_era5_etadot_oracle as column_inputs  # noqa: E402

ECCODES = "/opt/eccodes/2.34.1"
EMOSLIB = "/opt/emoslib/usr/lib/x86_64-linux-gnu/libemosR64.a"
# #355 link override. --discard-sframe drops the stack-trace metadata of the
# EMOSLIB archive, which ld 2.46 cannot merge (see the `linker` record).
MODERN_LIB = (f"-L{ECCODES}/lib -Wl,-rpath,{ECCODES}/lib -leccodes_f90 -leccodes "
              f"{EMOSLIB} -Wl,--discard-sframe -lm")
MAKE_ARGUMENTS = {
    "modern": [f"ECCODES_INCLUDE_DIR={ECCODES}/include", "LIB=" + MODERN_LIB],
    # Unchanged #70 recipe (scripts/etex/build_reader_calc_etadot.sh).
    "historical": ["LIB=-Bstatic -leccodes_f90_static -leccodes_static -Bdynamic -lemosR64 -lm -lpng "
                   "-laec -lopenjp2", "INC=-I. -I/usr/lib/x86_64-linux-gnu/fortran/gfortran-mod-15"],
}
OMP_ENVIRONMENT = {"OMP_NUM_THREADS": "1", "OMP_THREAD_LIMIT": "1", "OMP_DYNAMIC": "FALSE",
                   "OMP_NESTED": "FALSE", "OMP_MAX_ACTIVE_LEVELS": "1", "OMP_SCHEDULE": "static",
                   "OMP_PROC_BIND": "FALSE", "OMP_WAIT_POLICY": "PASSIVE"}
FORT_INPUTS = ("fort.4", "fort.10", "fort.11", "fort.12", "fort.17", "fort.21")
EXAMPLE = "Testing/Installation/Calc_etadot"
COLUMNS = {"real-era5-137": None, "synthetic-72000": "72000", "synthetic-101325": "101325"}
ARCHIVED = ("run-23-15", "run-23-18", "run-23-21", "run-24-00", "run-24-03", "run-24-06")

# Reanalysis route.
EA5_FILES = "Testing/Regression/Compare_gribfiles/7.0.4/EA5"
EA5_DATE = "20181201"
EA5_HOURS = tuple(range(0, 24, 3))
EA5_LEVELS = tuple(range(130, 138))
PPID = "4242"
CONTROL_CHANGES = {
    "START_DATE": EA5_DATE, "GRID": "1.0", "LEFT": "0.", "LOWER": "0.", "UPPER": "5.", "RIGHT": "5.",
    "LEVELIST": "130/to/137", "RESOL": "106", "ECTRANS": "0",
}
FLUXES = (142, 143, 146, 176, 180, 181)
RAIN = (142, 143)
SURFACE = (141, 151, 164, 165, 166, 167, 168, 129, 172)
OROGRAPHY = (160, 27, 28, 244)
CLOUD_WATER = 201031
CLWC, CIWC = 246, 247
ETADOT = 77
# The EA5 files hold prepared Pa/s; this scale gives raw s**-1 of a usual size.
ETADOT_SCALE = 1.0e-5
TIME_KEYS = ("dataDate", "dataTime", "validityDate", "validityTime")
MESSAGE_KEYS = ("edition", "paramId", "shortName", "units", "discipline", "parameterCategory", "parameterNumber",
                "productDefinitionTemplateNumber", "typeOfLevel", "level", "marsClass", "marsType",
                *TIME_KEYS, "stepType", "stepRange", "gridType", "Ni", "Nj", "packingType", "bitsPerValue")
# bitsPerValue is 0 for a constant field, so it varies between analyses.
SCHEMA_KEYS = tuple(key for key in MESSAGE_KEYS if key not in (*TIME_KEYS, "bitsPerValue"))
# The released GRIB2 conversion (EcFlexpart.process_output) forces the
# statistical template 4.8, under which ecCodes calls 0/0/0 at 2 m `mean2t`.
AFTER_CONVERSION = {167: (167, 228004)}


def require(condition, message):
    if not condition:
        raise SystemExit("flex_extract probe failed: " + message)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text(*command, **options):
    return subprocess.run(command, check=True, capture_output=True, text=True, **options).stdout.strip()


def checkout_state(checkout):
    git = ("git", "-c", "safe.directory=*", "-C", str(checkout))
    state = {"commit": text(*git, "rev-parse", "HEAD"),
             "clean": text(*git, "status", "--porcelain", "--untracked-files=all") == ""}
    require(state == {"commit": member_trace.FLEX_EXTRACT_PIN, "clean": True},
            f"checkout is not the clean pin: {state}")
    return state


def export_release(checkout, destination):
    """Write the pinned tree from the git objects, independent of the work tree."""
    destination.mkdir(parents=True)
    archive = subprocess.run(["git", "-c", "safe.directory=*", "-C", str(checkout), "archive",
                              member_trace.FLEX_EXTRACT_PIN, "Source", "Templates", "Run", "Testing"],
                             check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(destination)], input=archive, check=True)
    return destination


def tree_hashes(directory):
    return {path.relative_to(directory).as_posix(): sha256(path)
            for path in sorted(directory.rglob("*")) if path.is_file()}


def linked_libraries(executable):
    paths = [line.split("=>")[1].split()[0] for line in text("ldd", str(executable)).splitlines()
             if "=> /" in line]
    return {os.path.normpath(path): sha256(path) for path in sorted(paths)}


def build(checkout, directory, toolchain):
    release = export_release(checkout, directory)
    fortran = release / "Source/Fortran"
    pristine = tree_hashes(fortran)
    command = ["make", "-f", "makefile_fast", *MAKE_ARGUMENTS[toolchain]]
    log = directory / "build.log"
    with log.open("w") as stream:
        status = subprocess.run(command, cwd=fortran, stdout=stream, stderr=subprocess.STDOUT).returncode
    require(status == 0, f"calc_etadot build failed, see {log}")
    current = tree_hashes(fortran)
    require(all(current[name] == digest for name, digest in pristine.items()), "the build changed a source")
    executable = fortran / "calc_etadot_fast.out"
    return release, {"make": command, "build_log_sha256": sha256(log), "source_sha256": pristine,
                     "executable_sha256": sha256(executable), "linked_libraries": linked_libraries(executable)}


def linker_reproduction(directory):
    """Minimal link of one EMOSLIB routine, without any flex_extract code."""
    directory.mkdir()
    (directory / "minimal.f90").write_text("program minimal\n  external fft99\n  call fft99\nend program\n")
    results = {}
    for name, extra in (("default", []), ("discard_sframe", ["-Wl,--discard-sframe"])):
        command = ["gfortran", "minimal.f90", *extra, EMOSLIB, "-o", name]
        run = subprocess.run(command, cwd=directory, capture_output=True, text=True)
        results[name] = {"command": command, "exit_code": run.returncode, "stderr": run.stderr.splitlines()}
    return {"ld": text("ld", "--version").splitlines()[0], "emoslib_archive_sha256": sha256(EMOSLIB), **results}


def read_messages(path):
    messages = []
    with open(path, "rb") as stream:
        while (handle := ec.codes_grib_new_from_file(stream)) is not None:
            message = {key: ec.codes_get(handle, key) if ec.codes_is_defined(handle, key) else None
                       for key in MESSAGE_KEYS}
            message["values"] = ec.codes_get_values(handle)
            message["packing_error"] = ec.codes_get_double(handle, "packingError")
            message["bytes"] = ec.codes_get_message(handle)
            messages.append(message)
            ec.codes_release(handle)
    return messages


def run_calc_etadot(executable, directory):
    with (directory / "calc-etadot.log").open("w") as stream:
        return subprocess.run([str(executable)], cwd=directory, stdout=stream, stderr=subprocess.STDOUT,
                              env=dict(os.environ, **OMP_ENVIRONMENT)).returncode


def etadot_record(directory, status):
    log = directory / "calc-etadot.log"
    finished = "SUCCESSFULLY FINISHED calc_etadot: CONGRATULATIONS" in log.read_text()
    messages = read_messages(directory / "fort.15") if (directory / "fort.15").is_file() else []
    fields = {}
    for message in messages:
        field = fields.setdefault(str(message["paramId"]), {
            "levels": [], "units": message["units"], "edition": message["edition"], "Ni": message["Ni"],
            "Nj": message["Nj"], "bitsPerValue": message["bitsPerValue"], "validity": [],
            "min": float("inf"), "max": float("-inf"), "max_packing_error": 0.0})
        field["levels"].append(message["level"])
        stamp = [message["validityDate"], message["validityTime"]]
        if stamp not in field["validity"]:
            field["validity"].append(stamp)
        field["min"] = min(field["min"], float(message["values"].min()))
        field["max"] = max(field["max"], float(message["values"].max()))
        field["max_packing_error"] = max(field["max_packing_error"], message["packing_error"])
    for field in fields.values():
        levels = field.pop("levels")
        field["level_count"], field["first_level"], field["last_level"] = len(levels), min(levels), max(levels)
    return {"exit_code": status, "finished": finished,
            "inputs_sha256": {name: sha256(directory / name) for name in FORT_INPUTS},
            "fort15_sha256": sha256(directory / "fort.15") if messages else None,
            "messages": len(messages), "fields": fields}


def first_column(path):
    """Prepared W and pressure of one replicated #70 column, top level first."""
    messages = read_messages(path)
    wind = {m["level"]: m["values"] for m in messages if m["paramId"] == ETADOT}
    [pressure] = [m["values"] for m in messages if m["paramId"] == 134]
    require(all(np.all(v == v[0]) for v in [*wind.values(), pressure]), "a #70 column is not replicated")
    return {"etadot_pa_s": [float(wind[level][0]) for level in sorted(wind)],
            "surface_pressure_pa": float(pressure[0])}


def etadot_stage(release, out, data_root):
    executable = release / "Source/Fortran/calc_etadot_fast.out"
    out.mkdir()
    example = out / "installation-example"
    example.mkdir()
    for path in (release / EXAMPLE).glob("fort.*"):
        shutil.copyfile(path, example / path.name)
    directories = [example]
    for name, pressure in COLUMNS.items():
        directory = out / name
        command = [sys.executable, "-I", str(ROOT / "scripts/vertical/prepare_real_era5_etadot_oracle.py"),
                   "--native-dir", str(ROOT / "fixtures/etex/native-mini"),
                   "--flex-extract-checkout", str(release), "--output-dir", str(directory)]
        subprocess.run(command + (["--synthetic-pressure-pa", pressure] if pressure else []), check=True)
        directories.append(directory)
    for name in ARCHIVED if data_root else ():
        directory = out / name
        directory.mkdir()
        for item in FORT_INPUTS:
            shutil.copyfile(data_root / "Target/issue-264" / name / item, directory / item)
        directories.append(directory)
    # Only the programs run in parallel: ecCodes is not thread-safe in this process.
    with ThreadPoolExecutor(3) as pool:
        statuses = list(pool.map(lambda directory: run_calc_etadot(executable, directory), directories))
    cases = {directory.name: etadot_record(directory, status) for directory, status in zip(directories, statuses)}
    for name in COLUMNS:
        cases[name]["column"] = first_column(out / name / "fort.15")
    return cases


def precipitation_stage(checkout, out, data_root):
    out.mkdir()
    scripts = ROOT / "scripts"
    with (out / "trace.log").open("w") as log:
        subprocess.run([sys.executable, "-I", str(scripts / "precipitation/flex_extract_member_trace.py"),
                        "--flex-extract-git", str(checkout), "--out", str(out / "trace")],
                       check=True, stdout=log, stderr=subprocess.STDOUT)
    trace = json.loads((out / "trace/flex-extract-trace.json").read_text())
    decision = {"prepared": json.loads((ROOT / darain_member_oracle.EVIDENCE_PATH).read_text())
                ["prepared_members_rrint0"]}
    darain, _ = darain_member_oracle.load_pinned_darain(str(checkout))
    result = {
        "inputs_sha256": {name: record["sha256"] for name, record in trace["accumulated_inputs"].items()},
        "flux_sha256": {name: {file: record["sha256"] for file, record in variant["flux_files"].items()}
                        for name, variant in trace["variants"].items()},
        "calls": {name: {"darain": len(variant["darain_calls"]), "writes": len(variant["writes"])}
                  for name, variant in trace["variants"].items()},
        "variants_sha256": {name: hashlib.sha256(json.dumps(
            {key: variant[key] for key in ("darain_calls", "writes", "flux_files")},
            sort_keys=True).encode()).hexdigest() for name, variant in trace["variants"].items()},
        "genuine": darain_member_oracle.genuine_section(trace, decision),
        "direct": darain_member_oracle.direct_section(darain),
    }
    if data_root:
        # The #266 preparation needs a clean checkout; the mounted one is read-only.
        with (out / "era5-rain.log").open("w") as log:
            subprocess.run([sys.executable, str(scripts / "etex/prepare_reader_precipitation.py"),
                            str(checkout), str(out / "era5-rain"),
                            *(f"--analysis=19941{stamp}" for stamp in ("02321", "02400", "02403", "02406"))],
                           check=True, stdout=log, stderr=subprocess.STDOUT,
                           env=dict(os.environ, FLEXPART_DATA_ROOT=str(data_root), GIT_CONFIG_COUNT="1",
                                    GIT_CONFIG_KEY_0="safe.directory", GIT_CONFIG_VALUE_0="*"))
        audit = json.loads((out / "era5-rain/audit.json").read_text())
        result["era5_rain"] = {"prepared": audit["prepared"], "cds_responses": audit["cds_responses"]}
    return result


def edited(message, keys, values=None):
    handle = ec.codes_new_from_message(message)
    for key, value in keys.items():
        ec.codes_set(handle, key, value)
    if values is not None:
        ec.codes_set_values(handle, np.asarray(values, dtype=np.float64))
    result = ec.codes_get_message(handle)
    ec.codes_release(handle)
    return result


def write_reanalysis_inputs(release, directory):
    """Rebuild the retrieval files that EcFlexpart expects from its own EA5 output.

    Unchanged real fields: U, V, T, Q and all surface and orography fields.
    Controlled: raw 77 is the prepared field times ETADOT_SCALE; CLWC and CIWC
    are 3/4 and 1/4 of the real total cloud water; hourly accumulations are the
    real prepared members times a repeating hourly factor; ln(ps) is constant.
    """
    directory.mkdir()
    prepared = {}
    for hour in EA5_HOURS:
        for message in read_messages(release / EA5_FILES / f"EA{EA5_DATE[2:]}{hour:02d}"):
            prepared[hour, message["paramId"], message["level"]] = message
    model, surface, orography, fluxes, spectral = [], [], [], [], []
    pv = None
    for hour in EA5_HOURS:
        for level in EA5_LEVELS:  # MARS order: level outside, parameter inside
            for param in (130, 131, 132, 133):
                model.append(prepared[hour, param, level]["bytes"])
            raw = prepared[hour, ETADOT, level]
            model.append(edited(raw["bytes"], {}, raw["values"] * ETADOT_SCALE))
            total = prepared[hour, CLOUD_WATER, level]
            for param, share in ((CLWC, 0.75), (CIWC, 0.25)):
                model.append(edited(total["bytes"], {"paramId": param, "bitsPerValue": 24},
                                    total["values"] * share))
        if pv is None:
            handle = ec.codes_new_from_message(prepared[hour, 130, EA5_LEVELS[0]]["bytes"])
            pv = np.asarray(ec.codes_get_array(handle, "pv"))
            ec.codes_release(handle)
        pressure = float(prepared[hour, 134, 1]["values"].mean())
        path = directory / "lnsp.tmp"
        column_inputs.write_constant_spectral_lnsp(
            column_inputs.first_message(release / EXAMPLE / "fort.12"), pv, pressure,
            int(EA5_DATE), hour * 100, path, controlled=True)
        spectral.append(edited(path.read_bytes(), {"marsClass": "ea", "marsStream": "oper"}))
        path.unlink()
        surface += [prepared[hour, param, 0]["bytes"] for param in SURFACE]
    orography = [prepared[0, param, 0]["bytes"] for param in OROGRAPHY]
    start = np.datetime64("2018-11-30T00")
    for base in (6, 18, 30, 42):
        run = str(start + np.timedelta64(base, "h"))
        for step in range(1, 13):
            valid = (base + step) % 24
            for param in FLUXES:
                member = prepared[valid // 3 * 3, param, 0]
                unit = 1.0e-3 if param in RAIN else 3600.0
                factor = (1 + (base + step) % 4) / 2.5
                fluxes.append(edited(member["bytes"], {
                    "dataDate": int(run[:10].replace("-", "")), "dataTime": int(run[11:13]) * 100,
                    "stepRange": f"{step - 1}-{step}"}, member["values"] * unit * factor))
    for name, messages in ((f"ANOG__ML.{EA5_DATE}.{PPID}.1.grb", model),
                           (f"ANSH__SL.{EA5_DATE}.{PPID}.1.grb", spectral),
                           (f"ANOG__SL.{EA5_DATE}.{PPID}.1.grb", surface),
                           (f"FCOG_acc_SL.{EA5_DATE}.{PPID}.1.grb", fluxes),
                           (f"OG_OROLSM__SL.{EA5_DATE}.{PPID}.1.grb", orography)):
        (directory / name).write_bytes(b"".join(messages))
    return prepared


def control_file(release, path, **changes):
    """Shipped CONTROL_EA5 with the listed domain, date and transfer changes."""
    lines = (release / "Run/Control/CONTROL_EA5").read_text().splitlines()
    wanted = dict(CONTROL_CHANGES, **changes)
    result = []
    for line in lines:
        key = line.split()[0] if line.split() else ""
        result.append(f"{key} {wanted.pop(key)}" if key in wanted else line)
    require(not wanted, f"CONTROL_EA5 has no {sorted(wanted)}")
    path.write_text("\n".join(result) + "\n")
    return path


def message_key(message):
    return (message["paramId"], message["typeOfLevel"], message["level"], str(message["stepRange"]))


def data_time(message):
    return f"{message['dataDate']}T{message['dataTime']:04d}"


def difference(message, reference):
    return float(np.abs(message["values"] - reference).max())


def run_prepare_flexpart(release, source, out, changes):
    out.mkdir()
    inputs = out / "work"
    shutil.copytree(source, inputs)
    control = control_file(release, out / "CONTROL", **changes)
    command = [sys.executable, str(release / "Source/Python/Mods/prepare_flexpart.py"),
               "--controlfile", str(control), "--inputdir", str(inputs), "--outputdir", str(out / "output"),
               "--ppid", PPID, "--debug", "1"]
    with (out / "prepare_flexpart.log").open("w") as log:
        return subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, cwd=out,
                              env=dict(os.environ, **OMP_ENVIRONMENT)).returncode


def reanalysis_record(out, prepared, status):
    record = {"control_sha256": sha256(out / "CONTROL"), "exit_code": status, "files": {}, "schema": None,
              "schema_identical_in_all_files": True, "real_fields": {}}
    for path in sorted((out / "output").glob("EA*")):
        hour = int(path.name[-2:])
        messages = read_messages(path)
        record["files"][path.name] = {
            "sha256": sha256(path), "bytes": path.stat().st_size, "messages": len(messages),
            # flex_extract copies the invariant fields with their own date.
            "dates": {stamp: sorted({m["paramId"] for m in messages if data_time(m) == stamp})
                      for stamp in sorted({data_time(m) for m in messages})}}
        schema = [{key: message[key] for key in SCHEMA_KEYS} for message in messages]
        record["schema"] = record["schema"] or schema
        record["schema_identical_in_all_files"] &= schema == record["schema"]
        for param in (*SURFACE, *OROGRAPHY, 130, 131, 132, 133, CLOUD_WATER):
            total = record["real_fields"].setdefault(str(param), {
                "count": 0, "max_abs_difference": 0.0, "packing_limit": 0.0, "max_abs_value": 0.0,
                "within_packing": True})
            for message in messages:
                if message["paramId"] not in AFTER_CONVERSION.get(param, (param,)):
                    continue
                reference = prepared[0 if param in OROGRAPHY else hour, param,
                                     message["level"] if message["typeOfLevel"] == "hybrid" else 0]
                change = difference(message, reference["values"])
                # Repacked fields: own packing plus that of the source; the
                # cloud-water sum adds the packing of its two parts.
                limit = 2 * message["packing_error"] + 3 * reference["packing_error"]
                total["count"] += 1
                total["max_abs_difference"] = max(total["max_abs_difference"], change)
                total["packing_limit"] = max(total["packing_limit"], limit)
                total["max_abs_value"] = max(total["max_abs_value"], float(np.abs(message["values"]).max()))
                total["within_packing"] &= change <= limit
    return record


def converted_differences(control, converted):
    """Compare GRIB2 products with the same products before the conversion."""
    groups, counts = {}, {}
    for path in sorted(converted.glob("EA*")):
        before, after = read_messages(control / path.name), read_messages(path)
        counts[path.name] = [len(before), len(after)]
        for old, new in zip(before, after):
            # The GRIB1 identification is not comparable with the GRIB2 triple.
            changed = {key: [old[key], new[key]] for key in MESSAGE_KEYS
                       if old[key] != new[key] and key != "bitsPerValue" and old[key] is not None}
            group = groups.setdefault(json.dumps([old["paramId"], changed]), {
                "paramId": old["paramId"], "changed": changed, "messages": 0, "max_abs_difference": 0.0})
            group["messages"] += 1
            group["max_abs_difference"] = max(group["max_abs_difference"], difference(new, old["values"]))
    return {"messages": counts, "groups": sorted(groups.values(), key=lambda item: item["paramId"])}


def reanalysis_stage(release, out):
    out.mkdir()
    source = out / "retrieved"
    prepared = write_reanalysis_inputs(release, source)
    # CONTROL_EA5 as shipped is RRINT 1; RRINT 0 is the #202/#207 darain route.
    cases = {"grib2-rrint1": {}, "grib2-rrint0": {"RRINT": "0"},
             "grib1-rrint1": {"FORMAT": "GRIB1"}, "grib1-rrint0": {"FORMAT": "GRIB1", "RRINT": "0"}}
    result = {"source_files": {path.name: sha256(path) for path in sorted((release / EA5_FILES).glob("EA*"))},
              "inputs_sha256": tree_hashes(source), "control_changes": CONTROL_CHANGES,
              "shipped_control_sha256": sha256(release / "Run/Control/CONTROL_EA5")}
    with ThreadPoolExecutor(4) as pool:
        statuses = list(pool.map(lambda name: run_prepare_flexpart(release, source, out / name, cases[name]), cases))
    result["cases"] = {name: reanalysis_record(out / name, prepared, status) for name, status in zip(cases, statuses)}
    result["conversion"] = {rrint: converted_differences(out / f"grib1-{rrint}/output", out / f"grib2-{rrint}/output")
                            for rrint in ("rrint0", "rrint1")}
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("build", "etadot", "precipitation", "reanalysis"))
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="new directory of this stage")
    parser.add_argument("--toolchain", choices=tuple(MAKE_ARGUMENTS), default="modern")
    parser.add_argument("--data-root", type=Path)
    args = parser.parse_args()
    before = checkout_state(args.checkout)
    args.out.mkdir(parents=True)
    # Work inside the container: a bind mount from Windows is several times slower.
    # The path is fixed because the debug information records it.
    work = Path("/tmp/flex-extract-probe")
    work.mkdir()
    release, build_record = build(args.checkout, work / "release", args.toolchain)
    result = {"stage": args.stage, "toolchain": args.toolchain, "build": build_record,
              "runtime": {"python": sys.version.split()[0], "numpy": np.__version__,
                          "eccodes": ec.codes_get_api_version(),
                          "compiler": text("gfortran", "--version").splitlines()[0]}}
    if args.stage == "build" and args.toolchain == "modern":
        result["linker"] = linker_reproduction(work / "linker")
    elif args.stage == "etadot":
        result["cases"] = etadot_stage(release, work / "etadot", args.data_root)
    elif args.stage == "precipitation":
        result["precipitation"] = precipitation_stage(args.checkout, work / "precipitation", args.data_root)
    elif args.stage == "reanalysis":
        result["reanalysis"] = reanalysis_stage(release, work / "reanalysis")
    result["checkout"] = {"before": before, "after": checkout_state(args.checkout)}
    for name in ("build.log", "Source/Fortran/calc_etadot_fast.out"):
        shutil.copy(release / name, args.out)
    for name in ("linker", "etadot", "precipitation", "reanalysis"):
        if (work / name).is_dir():
            shutil.copytree(work / name, args.out / name)
    (args.out / "result.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
