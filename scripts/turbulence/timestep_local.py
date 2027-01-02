#!/usr/bin/env python3
"""Original values of a fixed local step on fields that change with height (#630).

``inputs`` writes the driver input from the registration. ``record`` keeps two equal original runs.
``report`` counts what the rows show. ``check`` repeats all of it for the committed files, without
Docker and without a GPU. There is no candidate and no comparison of arms here.
"""

import argparse
import json
from pathlib import Path
import random
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from vertical_boundaries import ROOT, f32, load, probe, require, sha256  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/timestep-local-steps-630-v1"
SOURCES = [ROOT / "scripts/turbulence" / f"timestep_local_oracle.{suffix}" for suffix in ("f90", "sh")]
TABLE = 211
MEMORY = ("u", "v", "w_over_sigw", "icbt")
ROW = ("z", "x", "y", "u", "v", "w_over_sigw", "sigw_next", "icbt", "idt")


def decimal(value):
    return f"{f32(value):.9g}"


def normal(source):
    return round(max(-3.0, min(3.0, source.gauss(0.0, 1.0))), 4)


def input_text(registration):
    cases, arms = registration["original_cases"], registration["arms"]
    lanes, slopes = cases["lanes"], cases["horizontal_slope_per_deg"]
    levels, count, calls = cases["heights_m"], len(lanes["x"]), cases["intervals"]
    lines = [[len(cases["cases"]), len(arms), count, calls, TABLE, cases["memory_interval_s"],
              cases["first_interval_start_s"], registration["interval_s"]], map(repr, levels)]
    lines += [[arm["id"], arm["local_step_s"], arm["substeps"]] for arm in arms]
    source = random.Random(630)
    for case in cases["cases"]:
        h = case["mixing_height_m"]
        lines.append([case["id"], *(decimal(case[key]) for key in (
            "friction_m_s", "convective_m_s", "inverse_obukhov_per_m", "mixing_height_m", "tropopause_m"))])
        columns = {"u": case["u_m_s"], "v": case["v_m_s"], "w": case["w_m_s"],
                   "density": [case["density_kg_m3"]] * 2, "gradient": [case["gradient_kg_m4"]] * 2}
        for analysis in range(2):
            for level in range(len(levels)):
                for j in range(3):
                    lines.append([decimal(column[analysis][level] * (
                        1.0 + slopes[name][0] * (i - 1) + slopes[name][1] * (j - 1)))
                        for name, column in columns.items() for i in range(3)])
        for lane in range(count):
            lines.append([decimal(value) for value in (
                lanes["x"][lane], lanes["y"][lane], lanes["height_over_h"][case["id"]][lane] * h,
                lanes["along_m_s"][lane], lanes["across_m_s"][lane], lanes["w_over_sigw"][lane])]
                + [lanes["sign"][lane]] + [normal(source) for _ in range(3)])
            lines += [[normal(source) for _ in range(TABLE)] for _ in range(calls)]
    return "".join(" ".join(map(str, line)) + "\n" for line in lines)


def read_original(path):
    """Rows by (kind, case, arm, lane, interval[, local step])."""
    rows = {}
    for line in path.read_text(encoding="ascii").splitlines():
        words = line.split()
        require(len(words) == 16, f"broken row: {line}")
        kind, case, arm = words[:3]
        lane, interval, ordinal, elapsed = map(int, words[3:7])
        key = (kind, case, arm, lane, interval) + ((ordinal,) if kind == "L" else ())
        require(key not in rows, f"double row: {key}")
        rows[key] = {"ordinal": ordinal, "elapsed": elapsed,
                     **{name: (int if name in ("icbt", "idt") else float)(word)
                        for name, word in zip(ROW, words[7:], strict=True)}}
    return rows


def report(registration, rows):
    """Counts that show what the cases cover, after an audit of the accounts of the original."""
    cases, outer = registration["original_cases"], registration["interval_s"]
    lanes, margin = len(cases["lanes"]["x"]), registration["comparison"]["exit_margin_m"]
    counts = {}
    for case in cases["cases"]:
        h = case["mixing_height_m"]
        found = dict.fromkeys(("local_steps", "intervals", "starts_above", "exits_with_rest", "exits_at_end",
                               "returns_by_mirror", "corrected"), 0)
        nearest = float("inf")
        for arm in registration["arms"]:
            step = arm["local_step_s"]
            for lane in range(1, lanes + 1):
                height = f32(cases["lanes"]["height_over_h"][case["id"]][lane - 1] * h)
                for interval in range(1, cases["intervals"] + 1):
                    key = (case["id"], arm["id"], lane, interval)
                    whole = rows.pop(("I", *key))
                    steps = [rows.pop(("L", *key, k)) for k in range(1, whole["ordinal"] + 1)]
                    require(all(row["elapsed"] == k * step for k, row in enumerate(steps, 1)), f"{key}: elapsed time")
                    above = [row["z"] > h for row in steps]
                    require(not any(above[:-1]), f"{key}: a local step follows the exit")
                    rest = outer - whole["elapsed"]
                    require((rest > 0) == (not steps or (above[-1] and len(steps) * step < outer)), f"{key}: rest")
                    require(whole["idt"] == (rest or step), f"{key}: length of the last step")
                    if steps:
                        require(all(whole[name] == steps[-1][name] for name in MEMORY), f"{key}: state of the layer")
                    found["local_steps"] += len(steps)
                    found["intervals"] += 1
                    found["starts_above"] += not steps
                    found["exits_with_rest"] += bool(steps) and rest > 0
                    found["exits_at_end"] += bool(steps) and rest == 0 and above[-1]
                    found["returns_by_mirror"] += bool(steps) and above[-1] and whole["z"] <= h
                    found["corrected"] += whole["idt"] == outer
                    require((height > h) == (not steps), f"{key}: regime at the start")
                    nearest = min(nearest, *(abs(row["z"] - h) for row in [*steps, whole]))
                    height = whole["z"]
        require(nearest >= margin, f"{case['id']}: a row lies {nearest} m from the mixing height")
        counts[case["id"]] = {**found, "nearest_to_h_m": round(nearest, 3)}
    require(not rows, f"rows outside of the registration: {sorted(rows)[:3]}")
    return {"schema": "flexpart-gpu.timestep-local-original.v1", "table_numbers": TABLE, "cases": counts}


def current_report():
    return report(load(FIXTURE / "registration.json"), read_original(FIXTURE / "output.txt"))


def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    require(len(runs) == 2 and len({sha256(run / "output.txt") for run in runs}) == 1,
            "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    files = [*SOURCES, *(FIXTURE / name for name in ("registration.json", "input.txt", "output.txt"))]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.timestep-local-oracle.v1",
        "claim": "Output of the unmodified routine advance with prescribed fields, random numbers and a fixed local step. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs),
        "driver_executable_sha256": [(run / "executable.sha256").read_text(encoding="utf-8").split()[0] for run in runs],
        "view": view, "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in files}})


def check():
    registration = load(FIXTURE / "registration.json")
    require((FIXTURE / "input.txt").read_bytes() == input_text(registration).encode(), "input.txt is stale")
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    result = current_report()
    require(load(FIXTURE / "report.json") == result, "report.json is stale")
    total = {name: sum(case[name] for case in result["cases"].values()) for name in ("intervals", "local_steps")}
    print(f"originals of the fixed local steps: {total['intervals']} intervals, {total['local_steps']} local steps")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("inputs")
    action = sub.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    sub.add_parser("report")
    sub.add_parser("check")
    args = parser.parse_args()
    try:
        if args.action == "inputs":
            (FIXTURE / "input.txt").write_bytes(input_text(load(FIXTURE / "registration.json")).encode())
        elif args.action == "record":
            record(args.view, args.runs)
        elif args.action == "report":
            (FIXTURE / "report.json").write_bytes((json.dumps(current_report(), indent=1) + "\n").encode())
        else:
            check()
    except (ValueError, KeyError, TypeError, OSError) as error:
        sys.exit(f"originals of the fixed local steps failed: {type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
