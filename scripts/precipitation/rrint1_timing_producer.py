#!/usr/bin/env python3
"""Prepare FLEXPART input with a known precipitation history by unmodified flex_extract 7.1.2 (#212).

Container side of ``rrint1_timing.py``. The released ``prepare_flexpart.py`` runs from the
retrieval files to the final FLEXPART files. Only the precipitation accumulations are designed
here: every raw amount belongs to one accumulation interval ``(T - DTIME, T]``, and most grid
nodes have rain in exactly one interval. The other fields are those of #359, except for a
controlled stable temperature profile.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import flex_extract_probe as probe  # noqa: E402

NX = NY = 6
NODES = NX * NY
# 2**-12 m: accumulations are exact in 24-bit GRIB packing, so a dry interval stays exactly dry.
UNIT_M = 2.0 ** -12
IMPULSE = 16
# The eight lowest levels are too shallow for the original boundary-layer diagnosis in
# getfields. A stable profile puts the boundary-layer top below the eighth level.
TEMPERATURE, WARMING_PER_LEVEL_K = 130, 3.0
START = dt.datetime(2018, 12, 1)
LSP, CP = probe.RAIN
REALISTIC = (0, 2, 11, 21, 14, 7, 3, 0, 0, 4, 10, 17, 15, 6, 1, 0)

# DTIME in hours, forecast base hours after 2018-11-30T00 and the CONTROL changes of a route.
OD = {"dtime": 3, "bases": (0, 12, 24, 36, 48, 60), "control": {
    "CLASS": "OD", "DTIME": "3", "ACCTIME": "00/12", "FORMAT": "GRIB1",
    "TYPE": " ".join(["AN"] * 8), "TIME": " ".join(f"{hour:02d}" for hour in range(0, 24, 3)),
    "STEP": " ".join(["00"] * 8)}}
EA = {"dtime": 1, "bases": (6, 18, 30, 42), "control": {}}
CASES = {
    "od-3h-grib1-rrint1": (OD, {}),
    "od-3h-grib1-rrint0": (OD, {"RRINT": "0"}),
    "ea-1h-grib1-rrint1": (EA, {"FORMAT": "GRIB1"}),
    # The shipped CONTROL_EA5: RRINT 1, hourly, GRIB2.
    "ea-1h-grib2-rrint1": (EA, {}),
}


def patterns(files):
    """Raw amounts per node in UNIT_M; interval ``i`` ends at the time of file ``i``."""
    result = [(f"impulse:{k}", lambda i, k=k: IMPULSE * (i == k)) for k in range(files)] + [
        ("constant", lambda i: 4),
        ("zero", lambda i: 0),
        ("ramp", lambda i: max(0, 3 + 2 * i)),
        ("alternating", lambda i: 12 if i % 2 else 0),
        ("block", lambda i: 10 if i in (3, 4) else 0),
        ("step", lambda i: 9 if i >= 4 else 0),
        ("realistic", lambda i: REALISTIC[i % 16]),
        ("reversed", lambda i: REALISTIC[-1 - i % 16]),
    ]
    # Rain only outside the retrieval period, at interval distance 1 and 2.
    result += [(f"impulse:{k}", lambda i, k=k: IMPULSE * (i == k)) for k in (-1, -2, files, files + 1)]
    while len(result) < NODES:
        seed = len(result)
        result.append((f"mixed:{seed}", lambda i, seed=seed: (7 * i * i + seed * i + 5 * seed) % 23))
    if len(result) != NODES:
        raise SystemExit("the patterns do not fill the grid")
    return result


def amounts(route):
    """``{param: {interval: [amount per reader node]}}``; CP uses the mirrored node order."""
    files = 24 // route["dtime"]
    columns = patterns(files)
    span = range(-24 // route["dtime"], 2 * files + 1)
    lsp = {i: [int(function(i)) for _, function in columns] for i in span}
    return [name for name, _ in columns], {LSP: lsp, CP: {i: row[::-1] for i, row in lsp.items()}}


def grib_order(row):
    """Reader nodes run from south to north, GRIB rows from north to south."""
    return np.asarray(row, dtype=np.float64).reshape(NY, NX)[::-1].ravel()


def flux_messages(route, prepared, rain):
    """Forecast accumulations: since the base for class OD, per hour for class EA."""
    dtime, origin = route["dtime"], START - dt.timedelta(days=1)
    messages = []
    for base in route["bases"]:
        run = origin + dt.timedelta(hours=base)
        for step in range(dtime, 13, dtime):
            interval = (base + step - 24) // dtime
            first = interval if route is EA else interval - step // dtime + 1
            start = step - dtime if route is EA else 0
            for param in probe.FLUXES:
                member = prepared[0, param, 0]
                if param in rain:
                    total = sum(np.asarray(rain[param][i]) for i in range(first, interval + 1))
                    values = grib_order(total) * UNIT_M
                else:
                    values = member["values"] * 3600.0 * (step - start)
                messages.append(probe.edited(member["bytes"], {
                    "dataDate": int(f"{run:%Y%m%d}"), "dataTime": run.hour * 100,
                    "stepRange": f"{start}-{step}", "bitsPerValue": 24}, values))
    return messages


def write_inputs(release, route, directory):
    """#359 retrieval files with this rain and a stable temperature profile.

    An hourly route repeats each 3-hourly analysis.
    """
    prepared = probe.write_reanalysis_inputs(release, directory)
    names, rain = amounts(route)
    [flux_path] = directory.glob("FCOG_acc_SL.*")
    flux_path.write_bytes(b"".join(flux_messages(route, prepared, rain)))
    [model_path] = directory.glob("ANOG__ML.*")
    model_path.write_bytes(b"".join(
        probe.edited(message["bytes"], {}, message["values"]
                     + WARMING_PER_LEVEL_K * (probe.EA5_LEVELS[-1] - message["level"]))
        if message["paramId"] == TEMPERATURE else message["bytes"] for message in probe.read_messages(model_path)))
    if route is EA:
        for pattern in ("ANOG__ML.*", "ANOG__SL.*", "ANSH__SL.*"):
            [path] = directory.glob(pattern)
            path.write_bytes(b"".join(
                probe.edited(message["bytes"], {"dataTime": message["dataTime"] + 100 * later})
                for message in probe.read_messages(path) for later in range(3)))
    return names, rain


def reconstructed(release, series):
    """The pinned ``IA3`` on the interval means, for comparison with the prepared members."""
    sys.path[:0] = [str(release / "Source/Python" / name) for name in ("", "Mods")]
    from Mods import disaggregation
    return disaggregation.IA3(series)


def rain_messages(path):
    """Precipitation messages of one final FLEXPART file in file order."""
    result = []
    for message in probe.read_messages(path):
        if message["paramId"] in probe.RAIN:
            result.append({"param": message["paramId"], "time": probe.data_time(message),
                           "step": str(message["stepRange"]), "packing_error": message["packing_error"],
                           "values": [float(v) for v in grib_order(message["values"])]})
    return result


def ia3_difference(release, route, rain, files):
    """Largest difference of the members from ``IA3``, element 3i+j in file i with step j."""
    worst, packing = 0.0, 0.0
    for param in probe.RAIN:
        for node in range(NODES):
            means = [rain[param][i][node] * UNIT_M * 1000 / route["dtime"] for i in range(len(files))]
            expected = reconstructed(release, means)
            for i, messages in enumerate(files.values()):
                for message in messages:
                    if message["param"] == param:
                        value = message["values"][node]
                        worst = max(worst, abs(value - expected[3 * i + int(message["step"])]))
                        packing = max(packing, message["packing_error"])
    return {"max_abs_difference_mm_h": worst, "max_packing_error_mm_h": packing}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    before = probe.checkout_state(args.checkout)
    work = Path("/tmp/rrint1-timing")
    release, build = probe.build(args.checkout, work / "release", "modern")
    designed = {name: write_inputs(release, route, work / name) for name, route in (("od", OD), ("ea", EA))}

    def prepare(name):
        route, changes = CASES[name]
        return probe.run_prepare_flexpart(release, work / name[:2], work / name, {**route["control"], **changes})

    with ThreadPoolExecutor(4) as pool:
        statuses = dict(zip(CASES, pool.map(prepare, CASES)))
    result = {"unit_m": UNIT_M, "nodes": [NX, NY], "start": START.isoformat(), "cases": {},
              "calc_etadot_sha256": build["executable_sha256"],
              "eccodes": probe.ec.codes_get_api_version(), "python": sys.version.split()[0],
              "source_sha256": {path: probe.sha256(release / path) for path in (
                  "Source/Python/Classes/EcFlexpart.py", "Source/Python/Mods/disaggregation.py",
                  "Source/Python/Mods/prepare_flexpart.py")}}
    for name, (route, _) in CASES.items():
        names, rain = designed[name[:2]]
        probe.require(statuses[name] == 0, f"{name}: prepare_flexpart.py failed")
        outputs = sorted((work / name / "output").iterdir())
        files = {path.name: rain_messages(path) for path in outputs}
        target = args.out / name
        target.mkdir(parents=True)
        for path in [*outputs, work / name / "CONTROL", work / name / "prepare_flexpart.log"]:
            (target / path.name).write_bytes(path.read_bytes())
        result["cases"][name] = {
            "dtime_hours": route["dtime"], "node_patterns": names,
            "retrieval_sha256": probe.tree_hashes(work / name[:2]),
            "control_sha256": probe.sha256(target / "CONTROL"),
            "file_sha256": {path.name: probe.sha256(path) for path in outputs},
            # Intervals of the retrieval period; the padding impulses are in the pattern names.
            "raw_units": {str(p): [rain[p][i] for i in range(24 // route["dtime"])] for p in probe.RAIN},
            "files": files}
        if name.endswith("rrint1"):
            result["cases"][name]["ia3"] = ia3_difference(release, route, rain, files)
    result["checkout"] = {"before": before, "after": probe.checkout_state(args.checkout)}
    (args.out / "producer.json").write_text(json.dumps(result) + "\n")


if __name__ == "__main__":
    main()
