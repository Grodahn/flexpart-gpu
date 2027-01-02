#!/usr/bin/env python3
"""Original values of a release above the boundary layer and of the first steps after it (#650).

``inputs`` writes the driver input from the registration. ``record`` keeps two equal original runs.
``report`` writes the results of the registered questions. ``check`` repeats all of it for the committed
files, without Docker and without a GPU.

The rule below only audits the original rows and builds the wrong rules. The oracle is the stored output
of the unmodified routines. There is no candidate and no parity verdict here.
"""

import argparse
import json
import math
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import above_pbl  # noqa: E402
import vertical_boundaries as boundaries  # noqa: E402
import wind_frame  # noqa: E402
from above_pbl import METRES_PER_DEGREE, bits  # noqa: E402
from vertical_boundaries import ROOT, differs, f32, load, probe, require, sha256, text  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/release-above-650-v1"
SECTION_P = ROOT / "fixtures/turbulence/release-ensemble-650-v1/output.txt"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("release_above_oracle.f90", "release_above_oracle.sh")]
SCHEMA = "flexpart-gpu.release-above-report.v1"
DOMAIN = 650
ROW = ("z", "x", "y", "u", "v", "w_over_sigw", "sigw", "h", "icbt", "idt")
STATE = ("u", "v", "w_over_sigw")
# Rules of section E of above-pbl-643-v1: absolute and relative.
DISPLACEMENT = (1e-3, 1e-4)
VELOCITY = (1e-4, 1e-4)


def normals(registration, case, height, call, count):
    values = []
    for block in range((count + 3) // 4):
        words = boundaries.philox([block, call, case * 64 + height, DOMAIN], registration["philox_key"])
        values += [*boundaries.normals(*words[:2]), *boundaries.normals(*words[2:])]
    return [f32(value) for value in values[:count]]


def release_numbers(registration, case, height):
    """The three numbers of each lane of one height."""
    drawn = dict(zip("abc", normals(registration, case, height, 0, 3), strict=True))

    def number(word):
        name = word.lstrip("-")
        value = drawn[name] if name in drawn else float(name)
        return -value if word.startswith("-") else value

    return [[number(word) for word in lane] for lane in registration["release_numbers"]["lanes"]]


def lanes(registration, index):
    """Height index, start height and release numbers of each lane of a case."""
    return [(height, z0, numbers) for height, z0 in enumerate(registration["cases"][index]["z0_m"])
            for numbers in release_numbers(registration, index, height)]


def tape(registration, index, height, call):
    return normals(registration, index, height, call, registration["tape"])


def input_text(registration):
    regimes = {row["id"]: row for row in registration["regimes"]}
    lines = [f"{len(registration['cases'])} {registration['tape']}"]
    for index, case in enumerate(registration["cases"]):
        regime, start, calls = regimes[case["regime"]], lanes(registration, index), len(case["h_m"])
        values = (case["tropopause_m"], *case["wind_m_s"], *(regime[key] for key in ("ust", "wst", "oli")))
        lines.append(f"{case['id']} {case['direction']} {case['interval_s']} {calls} {len(case['z0_m'])} {len(start)} "
                     + " ".join(map(text, values)))
        lines += [f"{text(h)} {text(w)}" for h, w in zip(case["h_m"], case["w_m_s"], strict=True)]
        lines += [" ".join(map(text, tape(registration, index, height, call + 1)))
                  for height in range(len(case["z0_m"])) for call in range(calls)]
        lines += [f"{height + 1} " + " ".join(map(text, (z0, *numbers))) for height, z0, numbers in start]
    return "\n".join(lines) + "\n"


def read_original(path):
    result = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        kind, case, lane, call, *values = line.split()
        key = (case, int(lane), int(call))
        require(key not in result and kind == ("A" if key[2] else "I"), f"repeated or unknown row: {line}")
        row = {name: int(value) if name in ("icbt", "idt") else float(value) if name in "zxy" else f32(float(value))
               for name, value in zip(ROW, values, strict=True)}
        require(all(map(math.isfinite, row.values())), f"non-finite original row: {line}")
        result[key] = row
    return result


def same_bits(one, other, names=STATE):
    return all(bits(one[name]) == bits(other[name]) for name in names) and one["icbt"] == other["icbt"]


def velocity_along_ground(case, before, after):
    scale = METRES_PER_DEGREE / case["interval_s"] * case["direction"]
    return ((after["x"] - before["x"]) * scale * math.cos(math.radians(before["y"])), (after["y"] - before["y"]) * scale)


def agrees(one, other, rule=VELOCITY):
    return not any(differs(a, b, *rule) for a, b in zip(one, other, strict=True))


def audit_release(registration, original, seen):
    """Rows I: numbers times 0.3, no vertical velocity, sign one, and the interval as proposal."""
    scale, largest_sigma = f32(registration["constants"]["release_velocity_m_s"]), 0
    for index, case in enumerate(registration["cases"]):
        for lane, (_, z0, numbers) in enumerate(lanes(registration, index), 1):
            row, where = original[case["id"], lane, 0], f"{case['id']} {lane} release"
            require(row["z"] == z0 and f32(z0) > row["h"] == case["h_m"][0], f"{where}: not above the layer")
            expected = {"u": f32(numbers[0] * scale), "v": f32(numbers[1] * scale), "w_over_sigw": 0.0, "icbt": 1}
            require(same_bits(row, expected) and row["sigw"] == 0.0, f"{where}: state")
            require(row["idt"] == case["interval_s"], f"{where}: proposal")
            # Hanna at the top of the layer: max(1e-2, 1e-2) stable and neutral (turbulence_mod.f90).
            largest_sigma += any(differs(value, number * 1e-2, *VELOCITY) for value, number in zip((row["u"], row["v"]), numbers))
            seen["release"] += 1
    return largest_sigma


def audit_steps(registration, original, seen, controls):
    largest = {"along_ground_m_s": 0.0, "vertical_m": 0.0, "memory_m_s": 0.0}
    for index, case in enumerate(registration["cases"]):
        start, per_height = lanes(registration, index), len(registration["release_numbers"]["lanes"])
        wind = case["wind_m_s"]
        for lane, (height, _, numbers) in enumerate(start, 1):
            was_above = True
            for call, (h, w) in enumerate(zip(case["h_m"], case["w_m_s"], strict=True), 1):
                where = f"{case['id']} {lane} {call}"
                before, after = original[case["id"], lane, call - 1], original[case["id"], lane, call]
                moved, drawn = velocity_along_ground(case, before, after), tape(registration, index, height, call)
                pair = (before["u"], before["v"])
                if f32(before["z"]) > h:
                    require(was_above, f"{where}: left the layer again")
                    velocity = above_pbl.replay(registration["constants"], f32(before["z"]), f32(case["tropopause_m"]),
                                                float(case["interval_s"]), drawn[:3])
                    require(same_bits(before, after), f"{where}: the step above the layer changed the state")
                    expected = [turbulent + mean for turbulent, mean in zip(velocity, wind)]
                    rise = (w + velocity[2]) * case["interval_s"] * case["direction"]
                    require(agrees(moved, expected), f"{where}: horizontal displacement above the layer")
                    require(not differs(after["z"] - before["z"], rise, *DISPLACEMENT), f"{where}: vertical displacement")
                    largest["vertical_m"] = max(largest["vertical_m"], abs(after["z"] - before["z"] - rise))
                    controls["released pair moves the particle above the layer"] += not agrees(
                        moved, [value + own for value, own in zip(expected, pair)])
                    seen["above"] += 1
                else:
                    first, was_above = was_above, False
                    require(w == 0.0, f"{where}: a vertical wind in the layer has no verdict")
                    new = (after["u"], after["v"])
                    along = wind_frame.unit_vector(*wind)
                    expected = [turbulent + mean for turbulent, mean in zip(wind_frame.turned(along, new), wind)]
                    require(agrees(moved, expected), f"{where}: horizontal displacement in the layer")
                    seen["in_layer"] += 1
                    if first:
                        seen["first_in_layer"] += 1
                        controls["pair in grid axes"] += not agrees(moved, [value + own for value, own in zip(new, wind)])
                largest["along_ground_m_s"] = max(largest["along_ground_m_s"], *(abs(a - b) for a, b in zip(moved, expected)))
            require(not was_above, f"{case['id']} {lane}: never in the layer")
        for height in range(len(case["z0_m"])):
            audit_memory(registration, original, case, [height * per_height + k + 1 for k in range(per_height)], largest, controls)
    return largest


def audit_memory(registration, original, case, group, largest, controls):
    """The first step in the layer: third number without effect, linear in the released pair, w from zero."""
    calls = range(1, len(case["h_m"]) + 1)
    call = next(call for call in calls if f32(original[case["id"], group[0], call - 1]["z"]) <= case["h_m"][call - 1])
    numbers = registration["release_numbers"]["lanes"]
    zero = group[numbers.index(["0", "0", "c"])]
    plain, mirrored = (group[numbers.index(lane)] for lane in (["a", "b", "c"], ["a", "b", "-c"]))
    for later in range(len(case["h_m"]) + 1):
        one, other = (original[case["id"], lane, later] for lane in (plain, mirrored))
        require(all(one[name] == other[name] for name in ROW), f"{case['id']} {plain} {later}: the third number acts")
    released = {lane: original[case["id"], lane, 0] for lane in group}
    after = {lane: original[case["id"], lane, call] for lane in group}
    for name in ("u", "v"):
        # The lane with the largest released value gives the factor for the others.
        reference = max(group, key=lambda lane: abs(released[lane][name]))
        factor = (after[reference][name] - after[zero][name]) / released[reference][name]
        require(1e-3 < factor < 1.0, f"{case['id']} {name}: no memory of the release: {factor}")
        for lane in group:
            expected = after[zero][name] + factor * released[lane][name]
            require(not differs(after[lane][name], expected, 1e-6, 1e-6), f"{case['id']} {lane} {name}: memory of the release")
            largest["memory_m_s"] = max(largest["memory_m_s"], abs(after[lane][name] - expected))
    # The heights of a group are equal, so w/sigw is equal too if it starts from zero in every lane. A
    # start from the third number would separate the two lanes with opposite signs.
    require(len({(after[lane]["z"], after[lane]["w_over_sigw"], after[lane]["icbt"]) for lane in group}) == 1,
            f"{case['id']}: the vertical state depends on the released numbers")
    controls["third number as vertical velocity"] += 1


def audit_section_p(registration):
    """The earlier single releases above the layer, with the same rule and the proposal of CTL 5."""
    scale, count, edge = f32(registration["constants"]["release_velocity_m_s"]), 0, 0
    for line in SECTION_P.read_text(encoding="utf-8").splitlines():
        if not line.startswith("P "):
            continue
        words = line.split()
        value = [boundaries.struct.unpack(">f", bytes.fromhex(word))[0] for word in words[4:22]]
        z, h, numbers, state = value[2], value[6], value[12:15], value[15:18]
        if z <= h:
            continue
        require([bits(state[0]), bits(state[1]), bits(state[2])] == [bits(f32(n * scale)) for n in numbers[:2]] + [0], line)
        require(words[22:] == ["1", "300"], f"sign or proposal: {line}")
        count, edge = count + 1, edge + (bits(z) == bits(h) + 1)
    require(count == 32 and edge == 16, f"section P: {count} rows above the layer, {edge} at its edge")
    return {"rows": count, "next_number_above_h": edge}


def report():
    registration, original = load(FIXTURE / "registration.json"), read_original(FIXTURE / "output.txt")
    seen = {"release": 0, "above": 0, "in_layer": 0, "first_in_layer": 0}
    controls = dict.fromkeys(registration["original_controls"], 0)
    controls["sigma of the layer top as scale"] = audit_release(registration, original, seen)
    largest = audit_steps(registration, original, seen, controls)
    require(seen["release"] + seen["above"] + seen["in_layer"] == len(original), "unexpected original rows")
    require(all(controls.values()), f"a wrong rule passed: {controls}")
    return {"schema": SCHEMA, "claim": "Original values and the registered questions. No candidate and no parity verdict.",
            "rows": seen, "largest_difference": largest, "rejections_of_wrong_rules": controls,
            "section_p": audit_section_p(registration)}


def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    require(len(runs) == 2 and len({sha256(run / "output.txt") for run in runs}) == 1, "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    files = [*SOURCES, *(FIXTURE / name for name in ("registration.json", "input.txt", "output.txt"))]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.release-above-oracle.v1",
        "claim": "Output of unmodified routines with prescribed fields and random numbers. No model run and no device result.",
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
    result = report()
    require(boundaries.matches(load(FIXTURE / "report.json"), json.loads(json.dumps(boundaries.rounded(result)))), "report.json is stale")
    rows = result["rows"]
    print(f"releases above the layer: {rows['release']} + {result['section_p']['rows']} originals, "
          f"{rows['above']} steps above and {rows['in_layer']} in the layer, {rows['first_in_layer']} of them the first")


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
            (FIXTURE / "report.json").write_bytes((json.dumps(boundaries.rounded(report()), indent=1) + "\n").encode())
        else:
            check()
    except (ValueError, KeyError, TypeError, OSError) as error:
        sys.exit(f"release above the layer failed: {type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
