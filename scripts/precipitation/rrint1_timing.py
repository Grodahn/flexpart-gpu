#!/usr/bin/env python3
"""Decide when FLEXPART 11.2 (numpf=3) uses the three RRINT=1 precipitation members (#212).

``run`` executes the original path once: retrieval files with a designed rain history ->
unmodified flex_extract 7.1.2 ``prepare_flexpart.py`` -> final FLEXPART files -> original
``readavailable``, ``getfields`` and ``interpol_rain``. ``numpf=3`` needs a compiled variant
of the pinned source with one changed parameter line; it is an INSTRUMENTED ORIGINAL.
``verify`` derives the decision again from the committed evidence, offline.

The decision compares two times of each member. The physical time follows from conservation
of the raw interval amounts by the prepared members. The use time is the query time at which
``interpol_rain`` returns exactly this member. No candidate code and no GPU take part.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from oracle_environment import differences, sha256, write_json  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402

EVIDENCE = ROOT / "fixtures/accumulation/rrint1-timing-11.2-v1"
DECISION = ROOT / "fixtures/accumulation/rrint1-timing-11.2-v1.json"
SCRIPTS = "/workspace/flexpart-gpu/scripts/precipitation"
TOOLS = ("rrint1_timing_producer.py", "rrint1_timing_consumer.sh", "rrint1_timing_oracle.f90",
         "rrint1_timing_observer.f90")
DIRECTIONS = {"forward": 1, "backward": -1}
CONTROL = "od-3h-grib1-rrint0"
MODEL_CASE = "od-3h-grib1-rrint1"
GRIB2_CASE, GRIB1_TWIN = "ea-1h-grib2-rrint1", "ea-1h-grib1-rrint1"
CASES = (MODEL_CASE, GRIB1_TWIN, GRIB2_CASE)
THIRDS = 3
# Shifts that the evidence must separate, in thirds of the meteorological interval.
CANDIDATES = range(-3, 7)
FLOAT32_EPSILON = 2.0 ** -23
PARAMETERS = ("142", "143")


def require(condition, message):
    if not condition:
        raise ValueError(message)


# --- execution -------------------------------------------------------------------------------

def write_queries(directory):
    """AVAILABLE as the file names say, and queries at every third and next to every file time."""
    for name, dtime in (("od", 3), ("ea", 1)):
        hours, step = range(0, 24, dtime), dtime * 3600
        span = hours[-1] * 3600
        lines = ["XXXXXX EMPTY LINES XXXXXXXXX", "XXXXXX EMPTY LINES XXXXXXXX",
                 "YYYYMMDD HHMMSS   name of the file(up to 80 characters)",
                 *(f"20181201 {hour:02d}0000      EA181201{hour:02d}      ON DISC" for hour in hours)]
        (directory / f"{name}.AVAILABLE").write_bytes(("\n".join(lines) + "\n").encode())
        times = {t for hour in hours for t in (hour * 3600 - 1, hour * 3600 + 1)}
        times = sorted(t for t in times | set(range(0, span + 1, step // THIRDS)) if 0 <= t <= span)
        for direction, sign in DIRECTIONS.items():
            start = 0 if sign > 0 else hours[-1] * 10000
            rows = [f"20181201 {start} {sign * span} {len(times)}", *(str(sign * t) for t in times)]
            (directory / f"{name}.{direction}").write_bytes(("\n".join(rows) + "\n").encode())


def query_hashes(directory):
    return {path.name: sha256(path) for path in sorted(directory.glob("??.*"))}


def hash_list(path):
    return {name.lstrip("./"): digest for digest, name in
            (line.split(maxsplit=1) for line in path.read_text().splitlines())}


def instrument_record(directory, view, build):
    """Prove that the variant differs from the pinned source in the one parameter line."""
    before, after = (hash_list(directory / f"source-{state}.sha256") for state in ("before", "after"))
    changed = [name for name in before if before[name] != after.get(name)]
    diff = (directory / "par_mod.diff").read_text().splitlines()
    require(before.keys() == after.keys() and changed == ["src/par_mod.f90"], f"unexpected source change: {changed}")
    require(len(diff) == 4 and diff[1].startswith("<   integer,parameter :: numpf=1 ")
            and diff[3] == ">" + diff[1][1:].replace("numpf=1", "numpf=3"), "unexpected parameter change")
    products = {path.name: sha256(path) for path in sorted((directory / "artifacts").iterdir())}
    pristine = view["objects_sha256"]
    require(set(products) == {*pristine, "FLEXPART"}, "the variant has other build products")
    return {"kind": "INSTRUMENTED_ORIGINAL", "changed_source": changed, "diff": diff,
            "make_arguments": build["make_arguments"], "products_sha256": products,
            "products_identical_to_the_qualified_build":
                sorted(name for name in pristine if products[name] == pristine[name])}


def execute_all(work, build_status, flex_extract):
    """Run producer and variant build in parallel, then all consumers. ``work`` must be new."""
    import gate_oracle as gate
    require(not work.exists(), f"output directory exists: {work}")
    probe = work / "timing"
    probe.mkdir(parents=True)
    write_queries(probe)
    gate.execute([sys.executable, "scripts/oracle_routine_probe.py", "view", "--build-status", build_status,
                  "--output", work / "view"], work / "logs/view.log")
    build = json.loads(resolve_reference(root=ROOT).manifest_path.read_bytes())["execution_profile"]["build"]
    view = json.loads((work / "view/view.json").read_bytes())
    commit = view["reference"]["pinned_commit"]

    def consumer(*arguments):
        gate.execute([sys.executable, "scripts/oracle_routine_probe.py", "run", "--view", work / "view",
                      "--output", probe, "--", "bash", f"{SCRIPTS}/rrint1_timing_consumer.sh", *arguments],
                     work / f"logs/consumer-{arguments[0]}.log")

    with ThreadPoolExecutor(2) as pool:
        jobs = [pool.submit(gate.flex_extract_run, work, "timing", flex_extract, [
                    f"{SCRIPTS}/rrint1_timing_producer.py", "--checkout", "/workspace/flex_extract",
                    "--out", f"{gate.PROBE}/producer"]),
                pool.submit(consumer, "build", "make", "-f", Path(build["makefile"]).name,
                            *build["make_arguments"], f"GIT_VERSION={commit}")]
        for job in jobs:
            job.result()
    flags = "FFLAGS: " + build["effective_fortran_flags"]
    require(flags in (work / "logs/consumer-build.log").read_text().splitlines(), "variant has other compiler flags")
    consumer("run")
    return view, instrument_record(probe / "numpf3", view, build)


def retain(work, view, instrument, directory):
    """Copy the evidence of one run; the GRIB2 case must equal its GRIB1 twin."""
    probe = work / "timing"
    directory.mkdir(parents=True)
    producer = json.loads((probe / "producer/producer.json").read_bytes())
    cases = producer["cases"]
    for record in cases.values():
        for messages in record["files"].values():
            for message in messages:
                # GRIB1 and GRIB2 packing describe their error differently.
                message["packing_error"] = float(f"{message['packing_error']:.6g}")
    require(all([(m["param"], m["time"], m["step"], m["values"]) for m in cases[GRIB2_CASE]["files"][name]]
                == [(m["param"], m["time"], m["step"], m["values"]) for m in messages]
                for name, messages in cases[GRIB1_TWIN]["files"].items()), "GRIB2 members differ from GRIB1")
    cases[GRIB2_CASE]["files"] = GRIB1_TWIN
    (directory / "producer.json").write_bytes((json.dumps(producer, separators=(",", ":")) + "\n").encode())
    for direction in DIRECTIONS:
        runs = [probe / f"runs/{case}-{direction}.txt" for case in (GRIB1_TWIN, GRIB2_CASE)]
        require(runs[0].read_bytes() == runs[1].read_bytes(), "GRIB2 consumer output differs from GRIB1")
        for name in (MODEL_CASE, CONTROL, GRIB1_TWIN, "model"):
            source = probe / f"runs/{name}-{direction}.txt"
            with (directory / f"{source.name}.gz").open("wb") as stream:
                # No file name and no time stamp: a repeated run gives the same bytes.
                with gzip.GzipFile(filename="", mode="wb", fileobj=stream, mtime=0) as packed:
                    packed.write(source.read_bytes())
    write_json(directory / "receipt.json", {
        "schema": "flexpart-gpu.rrint1-timing-receipt.v1",
        "reference": view["reference"], "qualified_build": view["build"],
        "execution_profile": view["execution_profile"],
        "flex_extract_image": json.loads(
            (ROOT / "docker/oracle-ci-images.resolute-eccodes-2.34.1.json").read_bytes()
        )["images"]["flex_extract"]["reference"],
        "tool_sha256": {name: sha256(work / "view/repository/scripts/precipitation" / name) for name in TOOLS},
        "numpf3_variant": instrument,
        "numpf1_refusal_of_rrint1": (probe / "runs/numpf1-refusal.txt").read_text().strip(),
        "probe_executables_sha256": hash_list(probe / "executables.sha256"),
        "queries_sha256": query_hashes(probe),
        "grib2_output_identical_to_grib1": True,
        "evidence_sha256": {path.name: sha256(path) for path in sorted(directory.iterdir())}})


# --- analysis --------------------------------------------------------------------------------

def read_text(path):
    return gzip.decompress(path.read_bytes()).decode()


def parse_run(text, span):
    """Driver output with times in seconds after the first file; ``span`` is the last file time."""
    lines = [line.split() for line in text.splitlines()]
    require(lines[0][0] == "RUN" and lines[-1][0] == "END", "incomplete driver output")
    numpf, sign = int(lines[0][1]), int(lines[0][2])
    origin = 0 if sign > 0 else span
    run = {"numpf": numpf, "sign": sign, "files": {}, "members": {}, "rates": {}, "memory": {}}
    for word in lines[1:-1]:
        if word[0] == "SLOT":
            run["files"][origin + int(word[2])] = word[3]
        elif word[0] == "MEMBER":
            run["members"][origin + int(word[1]), int(word[2]) - 1] = [float(v) for v in word[3:]]
        else:
            require(word[0] == "RATE", f"unknown record {word[0]}")
            time = origin + int(word[1])
            run["rates"][time] = [float(v) for v in word[4:]]
            run["memory"][time] = (origin + int(word[2]), origin + int(word[3]))
    require(lines[-1][1] == ("T" if numpf > 1 else "F"), "lprecint does not follow numpf")
    return run


def distance(left, right):
    return max(abs(a - b) for a, b in zip(left, right))


def integral(series, start, end):
    """Time integral in mm of a rate series in mm/h, linear between its points; None if not covered."""
    if start not in series or end not in series:
        return None
    times = sorted(t for t in series if start <= t <= end)
    total = [0.0] * len(series[start])
    for t0, t1 in zip(times, times[1:]):
        for node, (a, b) in enumerate(zip(series[t0], series[t1])):
            total[node] += (a + b) / 2 * (t1 - t0) / 3600
    return total


def amount_errors(series, raw, step, scale=1.0):
    """``{shift: (largest error in mm, intervals)}`` if the rain of (T-step, T] is sought ``shift`` later."""
    result = {}
    for shift in CANDIDATES:
        offset = shift * step // THIRDS
        errors = []
        for i, amounts in enumerate(raw):
            total = integral(series, (i - 1) * step + offset, i * step + offset)
            if total is not None:
                errors.append(distance([v / scale for v in total], amounts))
        if errors:
            result[shift] = {"max_error_mm": max(errors), "intervals": len(errors)}
    return result


def conserving_shifts(errors, tolerance):
    return [shift for shift, entry in errors.items() if entry["max_error_mm"] <= tolerance]


def impulse_lags(series, raw, step, margin):
    """Centroid of the rain use minus the centre of the one wet interval, in seconds."""
    lags = {}
    last = max(series)
    for node in range(len(raw[0])):
        wet = [i for i, amounts in enumerate(raw) if amounts[node]]
        if len(wet) != 1:
            continue
        [i] = wet
        # The response must be inside the run, and the first interval has a persistence boundary.
        if i < margin or (i + 1) * step > last:
            continue
        times = sorted(series)
        weight = moment = 0.0
        for t0, t1 in zip(times, times[1:]):
            a, b = series[t0][node], series[t1][node]
            weight += (a + b) / 2 * (t1 - t0)
            moment += (t1 - t0) * (a * (2 * t0 + t1) + b * (t0 + 2 * t1)) / 6
        lags.setdefault(i, []).append(moment / weight - (i - 0.5) * step)
    values = [value for entry in lags.values() for value in entry]
    return {"intervals": sorted(lags), "min_s": round(min(values), 2), "max_s": round(max(values), 2)}


def use_times(run, tolerance, scale):
    """The one query time at which ``interpol_rain`` returns each member; fails if ambiguous."""
    result, unused = {}, []
    for key, member in run["members"].items():
        found = [time for time, rates in run["rates"].items()
                 if distance(rates, [scale * v for v in member]) <= scale * tolerance]
        require(len(found) <= 1, f"member {key} is not unique: {found}")
        if found:
            result[key] = found[0]
        else:
            unused.append(key)
    return result, sorted(unused)


def raw_amounts(case, unit_mm):
    """Raw interval amounts in mm, LSP nodes followed by CP nodes; interval i ends at file i."""
    return [[unit_mm * value for param in PARAMETERS for value in case["raw_units"][param][i]]
            for i in range(24 // case["dtime_hours"])]


def prepared_members(case):
    """``{(file index, step): values}`` after checking labels, order and completeness."""
    members, packing = {}, 0.0
    for index, (name, messages) in enumerate(sorted(case["files"].items())):
        hour = index * case["dtime_hours"]
        require(name == f"EA181201{hour:02d}", f"unexpected file {name}")
        steps = sorted({int(message["step"]) for message in messages})
        labels = [(str(m["param"]), int(m["step"]), m["time"]) for m in messages]
        require(labels == [(param, step, f"20181201T{hour:02d}00") for step in steps for param in PARAMETERS],
                f"{name}: unexpected precipitation labels {labels}")
        for step in steps:
            members[index, step] = [v for m in messages if int(m["step"]) == step for v in m["values"]]
        packing = max([packing, *(m["packing_error"] for m in messages)])
    return members, packing


def analyse_case(case, runs, unit_mm):
    """Physical time, use time and offset of every member of one case."""
    step = case["dtime_hours"] * 3600
    third = step // THIRDS
    raw = raw_amounts(case, unit_mm)
    members, packing = prepared_members(case)
    peak = max(max(values) for values in members.values())
    # Numerical bound only: GRIB packing and a few real32 operations. It is no time tolerance.
    tolerance = packing + 8 * FLOAT32_EPSILON * peak
    numpf = max(step for _, step in members) + 1
    scale = 1.0 if numpf == THIRDS else 3.0
    result = {"dtime_s": step, "files": len(case["files"]), "numpf": numpf, "rate_tolerance_mm_h": tolerance}
    if numpf == THIRDS:
        # Label time of member (i, j) as the consumer reads it; a shift moves the rain to its true time.
        labelled = {(i * THIRDS + j) * third: values for (i, j), values in members.items()}
        errors = amount_errors(labelled, raw, step)
        shifts = conserving_shifts(errors, tolerance * step / 3600)
        result["prepared_members"] = {"amount_errors": errors, "conserving_shifts": shifts,
                                      "ia3": case["ia3"]}
        require(len(shifts) == 1, f"prepared members do not fix one physical time: {shifts}")
        result["prepared_members"]["label_minus_physical_s"] = shifts[0] * third
        physical = {(i, j): (i * THIRDS + j - shifts[0]) * third for i, j in members}
    for direction, run in runs.items():
        require(run["numpf"] == numpf and run["sign"] == DIRECTIONS[direction], "driver ran another configuration")
        require(run["files"] == {i * step: f"EA181201{i * step // 3600:02d}" for i in range(len(case["files"]))},
                "memory times differ from the file names")
        stored = {(time // step, j): values for (time, j), values in run["members"].items()}
        require(stored.keys() == members.keys() and all(
            distance(stored[key], [max(v, 0.0) for v in members[key]]) <= FLOAT32_EPSILON * peak for key in members),
            "stored members differ from the prepared file")
        errors = amount_errors(run["rates"], raw, step, scale)
        record = {"conserving_shifts": conserving_shifts(errors, 2 * tolerance * step / 3600),
                  "amount_errors": errors,
                  "impulse_lag": impulse_lags(run["rates"], raw, step, margin=2)}
        if numpf == THIRDS:
            used, unused = use_times(run, tolerance, scale)
            offsets = {}
            for (time, j), use in used.items():
                offsets.setdefault(str(j), set()).add(use - physical[time // step, j])
            record["members_used"] = len(used)
            record["members_never_used"] = [[f"EA181201{time // 3600:02d}", j] for time, j in unused]
            record["use_minus_physical_s"] = {j: sorted(values) for j, values in sorted(offsets.items())}
        result[direction] = record
    return result


def analyse_model(text, run, span, tolerance):
    """The complete model must sample the same curve as the driver at its own unshifted time."""
    lines = [line.split() for line in text.splitlines()]
    require(lines[0] == ["MODEL", str(run["sign"])], "model ran another direction")
    origin = 0 if run["sign"] > 0 else span
    times = sorted(run["rates"])
    residual, wet, queried = 0.0, 0, set()
    for word in lines[1:]:
        time = origin + int(word[1])
        require(time in range(0, span + 1), "model time outside the run")
        ix, jy, weights = int(word[4]), int(word[5]), [float(v) for v in word[6:10]]
        nodes = [min(jy + dy, 5) * 6 + min(ix + dx, 5) for dy in (0, 1) for dx in (0, 1)]
        right = next(k for k, t in enumerate(times) if t >= time)
        left = right if times[right] == time else right - 1
        share = 0.0 if left == right else (time - times[left]) / (times[right] - times[left])
        for field, value in enumerate(map(float, word[10:12])):
            expected = sum(w * ((1 - share) * run["rates"][times[left]][n + 36 * field]
                                + share * run["rates"][times[right]][n + 36 * field])
                           for w, n in zip(weights, nodes))
            residual = max(residual, abs(value - expected))
            wet += value > 0
        queried.add(time)
    require(residual <= 2 * tolerance, f"the model does not sample at its own time: {residual}")
    return {"calls": len(lines) - 1, "nonzero_rates": wet, "query_times": len(queried),
            "first_s": min(queried), "last_s": max(queried), "max_residual_mm_h": float(f"{residual:.3g}")}


def verdict(cases, control):
    """ALIGNED or MISALIGNED only if the positive control works and every member has one offset."""
    lags = [control[direction]["impulse_lag"][key] for direction in DIRECTIONS for key in ("min_s", "max_s")]
    reasons = []
    if any(abs(lag) > 1.0 for lag in lags):
        reasons.append("the RRINT=0 control does not show its known alignment")
    offsets = {}
    for name, case in cases.items():
        for direction in DIRECTIONS:
            by_step = case[direction]["use_minus_physical_s"]
            if sorted(by_step) != ["0", "1", "2"] or any(len(values) != 1 for values in by_step.values()):
                reasons.append(f"{name} {direction}: a member position has no single offset")
                continue
            offsets.setdefault(direction, set()).add(tuple(
                by_step[j][0] / case["dtime_s"] for j in ("0", "1", "2")))
    if reasons or any(len(values) != 1 for values in offsets.values()):
        return "UNRESOLVED", {}, reasons or ["the cases disagree"]
    offsets = {direction: [round(v, 6) for v in next(iter(values))] for direction, values in offsets.items()}
    aligned = all(value == 0 for values in offsets.values() for value in values)
    return ("ALIGNED" if aligned else "MISALIGNED"), offsets, []


def analyse(directory):
    """Derive the measured part of the decision from one evidence directory."""
    producer = json.loads((directory / "producer.json").read_bytes())
    unit_mm = producer["unit_m"] * 1000
    results, model = {}, {}
    for name in (*CASES, CONTROL):
        case = dict(producer["cases"][name])
        twin = case["files"] if isinstance(case["files"], str) else name
        case["files"] = producer["cases"][twin]["files"]
        span = (len(case["files"]) - 1) * case["dtime_hours"] * 3600
        runs = {direction: parse_run(read_text(directory / f"{twin}-{direction}.txt.gz"), span)
                for direction in DIRECTIONS}
        results[name] = analyse_case(case, runs, unit_mm)
        if name == MODEL_CASE:
            model = {direction: analyse_model(read_text(directory / f"model-{direction}.txt.gz"), run, span,
                                              results[name]["rate_tolerance_mm_h"])
                     for direction, run in runs.items()}
    control = results.pop(CONTROL)
    decision, offsets, reasons = verdict(results, control)
    return json.loads(json.dumps({
        "verdict": decision, "use_minus_physical_in_intervals": offsets, "unresolved_reasons": reasons,
        "cases": results, "control_rrint0_numpf1": control, "complete_model_numpf3": model}))


def verify_receipt(directory):
    """Every evidence byte, the tools and the reference must be those of the receipt."""
    receipt = json.loads((directory / "receipt.json").read_bytes())
    found = {path.name: sha256(path) for path in sorted(directory.iterdir()) if path.name != "receipt.json"}
    require(found == receipt["evidence_sha256"], "evidence differs from its receipt")
    tools = {name: hashlib.sha256((ROOT / "scripts/precipitation" / name).read_bytes().replace(b"\r\n", b"\n"))
             .hexdigest() for name in TOOLS}
    require(tools == receipt["tool_sha256"], "the probe tools changed after the run")
    with tempfile.TemporaryDirectory() as scratch:
        write_queries(Path(scratch))
        require(query_hashes(Path(scratch)) == receipt["queries_sha256"], "the queries changed after the run")
    selection = resolve_reference(root=ROOT)
    require((receipt["reference"]["pinned_commit"], receipt["reference"]["environment"],
             receipt["reference"]["manifest_sha256"])
            == (selection.pinned_commit, selection.environment, selection.manifest_sha256), "evidence of another reference")
    require(receipt["numpf3_variant"]["kind"] == "INSTRUMENTED_ORIGINAL"
            and receipt["numpf3_variant"]["changed_source"] == ["src/par_mod.f90"], "unknown numpf=3 variant")
    require("set numpf=3" in receipt["numpf1_refusal_of_rrint1"], "the unmodified reader did not refuse RRINT 1")
    return receipt


def verify(directory=EVIDENCE, decision_path=DECISION):
    """The committed decision must follow from the committed evidence."""
    receipt = verify_receipt(directory)
    decision = json.loads(decision_path.read_bytes())
    require(decision["evidence"]["receipt_sha256"] == sha256(directory / "receipt.json"), "decision of another run")
    changed = differences(decision["measured"], analyse(directory))
    require(not changed, f"decision differs from the evidence: {changed}")
    require(decision["verdict"] == decision["measured"]["verdict"], "verdict differs from the measurement")
    return decision, receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="action", required=True)
    run = sub.add_parser("run", help="execute the originals into a new directory and analyse them")
    run.add_argument("--build-status", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--flex-extract", type=Path, default=ROOT.parent / "flex_extract")
    sub.add_parser("verify", help="derive the committed decision again")
    args = parser.parse_args()
    try:
        if args.action == "verify":
            decision, _ = verify()
            print(f"RRINT=1 / numpf=3 timing: {decision['verdict']} (evidence verified)")
            return 0
        work = args.output.resolve()
        view, instrument = execute_all(work, args.build_status.resolve(), args.flex_extract.resolve())
        retain(work, view, instrument, work / "evidence")
        measured = analyse(work / "evidence")
        write_json(work / "measured.json", measured)
        print(json.dumps({"verdict": measured["verdict"], "offsets": measured["use_minus_physical_in_intervals"],
                          "evidence": str(work / "evidence")}))
    except (KeyError, OSError, ValueError) as error:
        print(f"RRINT=1 timing failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
