#!/usr/bin/env python3
"""Rule and original values of ``calcpar`` for a sample of real ERA5 columns (#667).

``cases`` reads the sample (needs ecCodes and FLEXPART_DATA_ROOT) and writes the admissible results of
each column and, outside the repository, the input of the original. ``record`` keeps two equal original
runs. ``check`` compares the committed original words with the rule, offline.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import calcpar_device as device  # noqa: E402
import convective_pbl as pbl  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402

ROOT = pbl.ROOT
FIXTURE = ROOT / "fixtures/turbulence/calcpar-real-667-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("convective_oracle.f90", "calcpar_real_oracle.sh")]
SURFACE = ("sp", "2t", "2d", "ewss", "nsss", "sshf", "10u", "10v")
NO_LAYER = "no stable layer"
# The driver reads its other sections too. They have no rows here.
EMPTY_SECTIONS = "".join(f"{name} 0\n" for name in "FCRITAO")


def read_analysis(path):
    """Binary32 fields of one prepared analysis, south row first, and its hybrid coefficients."""
    import eccodes
    fields, pv = {}, None
    with open(path, "rb") as handle:
        while (message := eccodes.codes_grib_new_from_file(handle)) is not None:
            name = eccodes.codes_get(message, "shortName")
            if name in (*SURFACE, "t", "q", "u", "v"):
                nx, ny = (eccodes.codes_get(message, key) for key in ("Ni", "Nj"))
                pbl.require(eccodes.codes_get(message, "jScansPositively") == 0, "rows must run from north to south")
                key = name, eccodes.codes_get(message, "level") if name in "tquv" else 0
                pbl.require(key not in fields, f"repeated field {key}")
                fields[key] = eccodes.codes_get_values(message).astype("<f4").reshape(ny, nx)[::-1]
                if name == "t" and pv is None:
                    pv = [pbl.Single(value) for value in eccodes.codes_get_array(message, "pv")]
            eccodes.codes_release(message)
    levels = len(pv) // 2 - 1
    pbl.require(len(fields) == 4 * levels + len(SURFACE), "incomplete analysis")
    return fields, coefficients(pv, levels), levels


def coefficients(pv, levels):
    """readwind (windfields_mod.f90:741-762): the ground, then the level centers from the ground up."""
    a, b = pv[:levels + 1], pv[levels + 1:]
    centers = [[ground] + [pbl.Single(0.5) * (half[k] + half[k - 1]) for k in range(levels, 0, -1)]
               for half, ground in ((a, pbl.Single(0.0)), (b, pbl.Single(1.0)))]
    # The driver of #63 forms the first half level from the first level. It must be that of the file.
    pbl.require(a[levels] == a[levels - 1] == 0 and pbl.f32(2 * centers[1][1]) - 1 == b[levels - 1], "first half level")
    return centers


def column(fields, levels, x, y):
    """Scalars and profiles in the order of the driver. The original has the heat flux positive downward."""
    def at(name, level=0):
        return pbl.Single(fields[name, level][y][x])

    order = range(levels, 0, -1)
    stress = pbl.sqrt(pbl.square(at("ewss")) + pbl.square(at("nsss")))
    profiles = [[ground, *(at(name, k) for k in order)] for name, ground in
                (("t", at("2t")), ("q", pbl.Single(0.0)), ("u", at("10u")), ("v", at("10v")))]
    return at("sp"), at("2t"), at("2d"), stress, at("sshf"), pbl.Single(0.0), *profiles


def sample(registration):
    """Name, column and coefficients of each case, from verified files."""
    dataset = registration["dataset"]
    manifest = pbl.load(ROOT / dataset["manifest"])
    pbl.require(manifest["dataset_sha256"] == dataset["dataset_sha256"], "manifest of another dataset")
    folder = Path(os.environ["FLEXPART_DATA_ROOT"]) / dataset["path"]
    for analysis in manifest["analyses"]:
        path = folder / analysis["file"]
        pbl.require(pbl.sha256(path) == analysis["sha256"], f"{path} is not the declared file")
        fields, levels, count = read_analysis(path)
        for y in registration["sample"]["y"]:
            for x in registration["sample"]["x"]:
                yield f"{path.parent.name} {x} {y}", column(fields, count, x, y), levels


def admissible(case, levels):
    """The paths of one column: level, sublevel, iterations, then the values and their bounds."""
    floats = [[float(value) for value in row] if isinstance(row, list) else float(row) for row in case]
    merged = []
    for result in device.paths(floats, [[float(value) for value in row] for row in levels]):
        if result is None:
            merged += [] if None in merged else [None]
            continue
        selection, values = result
        for index, known in enumerate(merged):
            if known and known[0] == selection and all(abs(a - b) <= 0.01 * bound for (a, _), (b, bound) in zip(values, known[1])):
                # The outcomes differ only on the way to the same layer. One entry covers both.
                merged[index] = selection, [(b, max(error, bound) + abs(a - b)) for (a, error), (b, bound) in zip(values, known[1])]
                break
        else:
            merged.append((selection, values))
    return [NO_LAYER if entry is None else
            [entry[0][key] for key in ("level", "sublevel", "iterations")]
            + [float(f"{value:.10g}") for value, _ in entry[1]] + [device.rounded_up(error) for _, error in entry[1]]
            for entry in merged]


def matching(words, rows):
    """Paths whose bounds the four words meet."""
    return [row for row in rows if row != NO_LAYER and device.meets_rule(words, row[3:7], row[7:])]


def rejected_controls(columns, cases):
    """In how many columns each wrong rule of #63 meets no path. The right rule must meet one everywhere."""
    count = {}
    for wrong in (None, *device.CONTROLS):
        values = ((name, pbl.column(case, levels, False, wrong)) for name, case, levels in columns)
        count[wrong] = sum(not (NO_LAYER in cases[name] if words is None else matching(words, cases[name])) for name, words in values)
    pbl.require(count.pop(None) == 0, "the rule refuses the replay in binary32")
    pbl.require(all(count.values()), f"the rule accepts a wrong derivation: {count}")
    return count


def write_cases(registration, columns_path):
    device.Bounded.rule = pbl.load(device.DOCUMENT)["epsilons"]
    columns = list(sample(registration))
    levels = columns[0][2]
    pbl.require(all(other == levels for _, _, other in columns), "the analyses have different levels")
    text = [f"P {len(columns)}", f"{len(levels[0])} 0", pbl.line(*levels[0]), pbl.line(*levels[1])]
    for _, case, _ in columns:
        text += [pbl.line(*case[:6]), *(pbl.line(*profile) for profile in case[6:])]
    content = ("\n".join(text) + "\n" + EMPTY_SECTIONS).encode()
    columns_path.write_bytes(content)
    cases = {name: admissible(case, levels) for name, case, _ in columns}
    head = {"schema": "flexpart-gpu.calcpar-real-cases.v1", "columns_sha256": hashlib.sha256(content).hexdigest(),
            "order": ["level", "sublevel", "iterations", "ustar", "inverse_obukhov_length", "wstar", "height", "four bounds"],
            "rejected_wrong_rules": rejected_controls(columns, cases)}
    lines = ",\n".join(f"  {json.dumps(name)}: {json.dumps(rows)}" for name, rows in cases.items())
    (FIXTURE / "cases.json").write_bytes(
        (json.dumps(head, indent=1).removesuffix("\n}") + ',\n "cases": {\n' + lines + "\n }\n}\n").encode())


def original_words(path):
    rows = [line.split() for line in path.read_text(encoding="ascii").splitlines()]
    pbl.require([row[:2] for row in rows] == [["P", str(index + 1)] for index in range(len(rows))], "unexpected output")
    return [[struct.unpack(">f", bytes.fromhex(word))[0] for word in row[2:]] for row in rows]


def record(view_path, runs):
    """Keep the output of two independent links and runs with the identity of the linked objects."""
    pbl.require(len(runs) == 2, "two original runs are required")
    pbl.require(len({pbl.sha256(run / "output.txt") for run in runs}) == 1, "the two original runs differ")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    for path in SOURCES:
        pbl.require(pbl.sha256(view_path / "repository" / path.relative_to(ROOT)) == pbl.sha256(path), f"the runs used another {path.name}")
    for run in runs:
        pbl.require(pbl.sha256(run / "columns.txt") == pbl.load(FIXTURE / "cases.json")["columns_sha256"], "the runs used other columns")
    compiler = (runs[0] / "compiler.txt").read_text(encoding="ascii").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output.txt").write_bytes((runs[0] / "output.txt").read_bytes())
    consumed = [*SOURCES, *(FIXTURE / name for name in ("registration.json", "cases.json", "output.txt"))]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.calcpar-real-oracle.v1",
        "claim": "Output of the unmodified calcpar for real columns. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs), "view": view,
        "sha256": {path.relative_to(ROOT).as_posix(): pbl.sha256(path) for path in consumed}})


def check():
    registration, document = pbl.load(FIXTURE / "registration.json"), pbl.load(FIXTURE / "cases.json")
    receipt = pbl.load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        pbl.require(pbl.sha256(ROOT / name) == digest, f"{name} changed after the original run")
    pbl.require(receipt["view"]["reference"]["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], registration["reference"]["environment"])
    cases, words = document["cases"], original_words(FIXTURE / "output.txt")
    pbl.require(len(words) == len(cases) == 11 * 25, "incomplete sample")
    for (name, rows), row in zip(cases.items(), words, strict=True):
        pbl.require(matching(row, rows), f"{name}: the original {row} meets no admissible result")
    single = sum(len(rows) == 1 for rows in cases.values())
    return f"calcpar on real columns: {len(cases)} originals meet the rule, {single} columns have one path"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("check")
    commands.add_parser("cases").add_argument("columns", type=Path, help="input of the original, not committed")
    action = commands.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs=2)
    args = parser.parse_args()
    try:
        if args.action == "cases":
            write_cases(pbl.load(FIXTURE / "registration.json"), args.columns)
        elif args.action == "record":
            record(args.view, args.runs)
        else:
            print(check())
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"calcpar on real columns failed: {type(error).__name__}: {error}")


if __name__ == "__main__":
    main()
