#!/usr/bin/env python3
"""Register the independent ERA5 trajectory precision validation (#292).

Evidence level: field, geometry and arithmetic evidence. No command here advances a
particle, reads a trajectory or scores one. The error budgets follow from the prepared
winds, their gradients and the operation counts (``m1_registration_budget.py``).

Subcommands

* ``collect`` runs the two field probes: unmodified FLEXPART 11.2 routines in the locked
  container and the production preparation and sampler on the hardware adapter.
* ``publish`` derives the registration from one collected run and writes the fixture.
* ``bind`` renews the source binding and the derivation. The raw evidence stays unchanged.
* ``verify`` derives every number again from the committed fixture and verifies the
  archived publication shader against its registered digest (offline, CI).
  ``--for-execution`` also requires the maintainer acceptance of a reviewed revision, the
  bound sources and the ``--identity`` that the runner observed (``m1_registration_binding.py``).

A registration is not an execution permit. Only a maintainer fills ``acceptance``.
"""
import argparse
from array import array
from datetime import datetime, timedelta, timezone
import functools
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(Path(__file__).resolve().parent)]
import input_equivalence as audit  # noqa: E402
import m1_registration_binding as binding  # noqa: E402
import m1_registration_budget as budget  # noqa: E402
from m1_registration_binding import BOUND_SOURCES, PROBE_SOURCES, sha256, source_hash  # noqa: E402
from m1_registration_budget import GRID, require  # noqa: E402

FIXTURE = ROOT / "fixtures/etex/m1-registration-292-v1"
CASE_DIR = ROOT / "fixtures/corpus/cases"
TEMPLATE = CASE_DIR / "M1-ERA5-DET-320.json"
REFERENCE = ROOT / "fixtures/etex/m1-reference-11.2-v1"
SPECIES = ROOT / "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024"
SCHEMA = "flexpart-gpu.m1-trajectory-registration.v1"
STATUS = "AWAITING_MAINTAINER_ACCEPTANCE"
PUBLICATION_SHADER = "src/shaders/forward_mass_commit.wgsl"
PUBLICATION_REVISION = "5fb4339e747f8b4e9a49ea1a287fe8f02c0fd861"
MEMBERS = ("1994102321", "1994102400", "1994102403")
FIRST_ANALYSIS = datetime(1994, 10, 23, 21, tzinfo=timezone.utc)
STEP_S, CHECKPOINT_S, LANES, LEVELS = 900, 1800, 16, 138
NODES = GRID["nx"] * GRID["ny"] * LEVELS
COMPONENTS = ("u", "v", "w")
# Tube margin per step for the local defects, in grid intervals and metres. The proof
# requires every local defect to stay below it.
PAD = (5e-5, 5e-5, 0.02)
# One part in a thousand of one interpolation cell or layer: the largest admitted change of
# one interpolation fraction. It was proposed before any budget existed (PR #297).
CEILING_FRACTION = 0.001
# Relative slack for binary64 functions that differ between platforms.
SLACK = 1e-9

# Suffix, longitude, latitude, height AGL, start and steps. All positions are cell centres.
CASES = {
    "A": (-1.375, 47.625, 10.0, "19941023220000", 4, "near-ground release below the first wind level"),
    "B": (2.125, 48.375, 500.0, "19941023213000", 16, "longest run, across the analysis at midnight"),
    "C": (4.875, 46.875, 3000.0, "19941023233000", 8, "mid-level ascent and descent, across midnight"),
    "D": (6.125, 49.625, 8500.0, "19941023220000", 12, "upper troposphere, exit at the east edge"),
    "E": (5.625, 49.625, 8500.0, "19941023220000", 12, "noncrossing control of D, two cells farther west"),
}
EXITS = {"D": {"step": 10, "stage": "predictor", "edge": "east"}}
# The registration that this one replaces. It stays in the fixture without a change.
SUPERSEDED = {
    "path": "superseded/registration-085afc0f.json",
    "registration_sha256": "085afc0f1fedb16ff898b06a7b58b66d4b080a657d63fd11962ce99b05ae1528",
    "accepted_in": "https://github.com/Grodahn/flexpart-gpu/pull/297",
    "merge_revision": "b318ae28a9a4d1c8d0add36f1a692c9c60b79dda",
    "reason": "#445: exit-stage proof, bound dependencies, execution identity and ceiling rationale. "
              "No case, budget, ceiling, fate or pass rule changed.",
}
# Accepted, but main changed a bound source before a run. Each text stays in its reviewed revision.
ACCEPTED_WITHOUT_EXECUTION = [
    {"registration_sha256": "3ccfe39772932f6ba33a7d3d59288c70032de88f62a554920a1743b177d1cdc9",
     "reviewed_revision": "78dcc2e3fb8ea272ce1250c9c8410e87a4851b59",
     "accepted_in": "https://github.com/Grodahn/flexpart-gpu/pull/450#issuecomment-8002210864",
     "reason": "Three bound sources changed on main (#308, #348). Only the source binding differs."},
    {"registration_sha256": "fe52ac95c9dd81e56aaa278e8c392d35fd6b4af88b21685f10577adfa59219b2",
     "reviewed_revision": "3012dcc5e33156b2418458f6a65625063970be0d",
     "accepted_in": "https://github.com/Grodahn/flexpart-gpu/pull/450#issuecomment-8002412020",
     "reason": "The input audit changed on main (#108). Only the source binding differs."},
    {"registration_sha256": "051592f2e2308b8d71889b64ffb6d3091770b6c083b67f93ccae0484f16e4cbf",
     "reviewed_revision": "28cac255d32888343b691dd2b55bee8ca058d5f0",
     "accepted_in": "https://github.com/Grodahn/flexpart-gpu/pull/450#issuecomment-8009168110",
     "reason": "Five bound sources changed on main after the merge (#460). Only the source binding differs."},
]
OPTION_FILES = ("AGECLASSES", "COMMAND", "OUTGRID", "RECEPTORS", "RELEASES", "SPECIES/SPECIES_024")
RUN_OPTIONS = {
    "generator": "scripts/corpus/generate_fortran_fixtures.py from the registered manifest",
    "output_setting": {"IPOUT": 1},
    "reason": "The generator renders IPOUT=2, a particle dump at the end only. The registered checkpoints need IPOUT=1, as in "
              "the qualified #320 run. In 11.2 both values differ only in output (output_mod.f90:138, timemanager_mod.f90:389).",
    "ancillary": "the four files of fixtures/etex/m1-reference-11.2-v1/preflight-11.2.json",
}
MAINTAINER = "Grodahn"
# An acceptance is one comment or review of the maintainer, not a pull request as a whole.
ACCEPTANCE_URL = re.compile(r"https://github\.com/Grodahn/flexpart-gpu/(issues|pull)/\d+"
                            r"#(issuecomment-|pullrequestreview-|discussion_r)\d+")
SCOPE = {
    "direction": "forward", "mode": "DeterministicAdvectionOnly", "x_scaling": "StageLocalLatitude",
    "dt_s": STEP_S, "particle_checkpoint_s": CHECKPOINT_S, "lanes": LANES, "mass_kg_per_lane": 1,
    # par_mod.f90:61-62, windfields_mod.f90:546-547: 180/(dx*r_earth*pi) in binary32, not 1/111 km.
    "grid_scales_per_m": {"dxconst_binary32": "0x3816e191", "y_binary32": "0x3816e191", "z": 1.0},
    "species": "SPECIES_024", "grid": GRID, "target_levels": LEVELS, "wind_coordinate": "metre (eta=no)",
}
PASS_RULES = {
    "numerical_budget": "For every lane, step and stage: |candidate - original| <= budget on each native axis. "
                        "The verdict uses the maximum over all lanes and times. A mean or a final position is no substitute.",
    "tube": "Every predictor and corrector position of both programs lies in its registered box.",
    "scientific_ceiling": "Reported separately. A result above the budget fails, also below the ceiling.",
    "initial_state": "Both programs start at the exact registered position. The initial encoding error is zero.",
    "lanes": "All 16 lanes of one program are bit-identical. They are consistency checks, not a sample.",
    "fate": "Exact step, stage and edge of the exit. A crossing on one side only fails. "
            "Positions of a stopped lane are not compared.",
    "mass": "Exact stock: active lanes x 1 kg airborne, stopped lanes x 1 kg horizontal exit, closed ledger (docs/mass-ledger.md).",
    "projection": "Each program's exported position is compared with its own internal state. It never enters the position verdict.",
    "outcomes": ["PASS", "NUMERICAL_BUDGET_EXCEEDED", "SCIENTIFIC_CEILING_EXCEEDED", "FATE_MISMATCH", "MASS_MISMATCH", "BLOCKED"],
    "blocked_by": ["missing or stale input", "ambiguous lane, step or stage join", "missing device dispatch or status",
                   "software adapter", "nonfinite value", "missing metric", "unknown fate", "changed bound source"],
}
# output_mod.f90:257,260: xlon0+real(xlon)*dx in binary32. The product with 1/4 is exact.
PROJECTION = {"lon_deg": 2.0**-21 + 2.0**-22, "lat_deg": 2.0**-19 + 2.0**-21, "height_m": 2.0**-11}
EXCLUDED = [
    "other cases, analyses, grids, levels, sync intervals and longer durations; no extrapolation to 24 or 48 hours",
    "600 s sync interval (#292-D600): no admitted original route",
    "ground contact: the original reflects, the GPU clamps at zero (#280)",
    "model top, west, south and north edges, periodic longitude and polar routes",
    "a corrector exit and any tube that touches an edge without a proven crossing",
    "turbulence, convection, settling, deposition, decay, nests, backward runs and restarts",
    "other GPU shader sources, another Y scale or another FLEXPART build",
]
HANDOFF = {
    "original": {
        "revision": "d511c8cf8877a7fd1e57c48308706d0930687a62", "environment": "resolute-eccodes-2.34.1",
        "build": "eta=no; scripts/oracle_ci_images.py fortran; reference/environments/resolute-eccodes-2.34.1.json",
        "route": "full executable, single thread; scripts/corpus/m1_reference_11_2_original.sh trajectory stage with the case options",
        "options": "scripts/corpus/generate_fortran_fixtures.py from the registered manifest",
        "trace_hook": "read-only GDB observer of advance_mod: position, winds, itime and nstop at current_pbl, endpoint and final",
        "native_output": "partoutput NetCDF, decoded by scripts/corpus/decode_m1_reference_11_2.py",
    },
    "candidate": {
        "route": "ForwardTimeLoopDriver, #270 deterministic Petterssen, StageLocalLatitude",
        "observer": "src/gpu/meteorology/m1_paired_production.rs; the execution issue must first let it read case, steps and fate from this file",
        "backend": "Vulkan hardware adapter; software and CPU fallback rejected",
        "dispatch": "operator trace per step: release (first step), resident-petterssen, ledger-audit, ledger-publish",
        "status": "zero error word, one written sample status per active lane, stop word per lane",
    },
    "join": "case id, UTC epoch, step (from 1), stage, original particle = lane + 1",
    "artifacts": [
        "original options, input hashes and executable hash", "original raw trace and partoutput NetCDF",
        "decoded original stages: query, wind, position, nstop", "candidate observation: query, wind, position, stop word per stage",
        "candidate mass ledger per step", "adapter, driver, executable and shader hashes",
        "comparison report with signed differences and the maximum per case, stage and axis", "#53 run manifest",
    ],
}


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def encode(document):
    return (json.dumps(document, indent=1, ensure_ascii=False, allow_nan=False) + "\n").encode()


def floats(data):
    values = array("f")
    values.frombytes(data)
    if sys.byteorder == "big":
        values.byteswap()
    return values


def case_id(name):
    return f"M1-ERA5-PREC-292-{name}"


def start_offset(name):
    """Seconds after the first analysis."""
    start = datetime.strptime(CASES[name][3], "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    return int((start - FIRST_ANALYSIS).total_seconds())


def release_grid(name):
    lon, lat, height = CASES[name][:3]
    return ((lon - GRID["xlon0_deg"]) / GRID["dx_deg"], (lat - GRID["ylat0_deg"]) / GRID["dy_deg"], height)


def case_manifest(name):
    """The #51 manifest: the qualified M1 case with another release and duration."""
    lon, lat, height, start, steps, intent = CASES[name]
    document = load(TEMPLATE)
    document["case_id"] = case_id(name)
    document["description"] = f"Independent ERA5 trajectory precision case (#292): {intent}. Registered, not executed."
    document["release"]["geometry"] = {"kind": "point", "lon_deg": lon, "lat_deg": lat, "z_m": height}
    document["release"]["timing"]["at"] = start
    document["integration"] = {"start": start, "dt_s": STEP_S, "steps": steps, "total_s": STEP_S * steps}
    document["representation_differences"] = {
        "vertical_coordinate": "Both programs remap 137 hybrid levels to the 138 AGL levels of the 21 UTC member. The levels are bit-identical (#424).",
        "horizontal_grid": "Same regional 65x41 grid. Both programs reverse the north-to-south GRIB rows.",
        "temporal_resolution": "Same 900 s sync step and linear time weights. The endpoint at midnight uses the old pair, the next step the new pair.",
        "wind_components": "Independent implementations of the non-eta transform from the same fort.15 parameters 77 and 134. The prepared winds differ by rounding.",
        "pbl_diagnostics": "The original selects its PBL route below the mixing height. Without turbulence it interpolates the same field in another order.",
    }
    document["notes"] = [
        "The position is a cell centre and exact in binary32. It was fixed before any budget or trajectory existed; E was added from field evidence only.",
        "Limits, tube, fate and pass rules: fixtures/etex/m1-registration-292-v1/registration.json.",
    ]
    return document


def read_prepared(data):
    """Split one original dump into its 138 heights, two scales and the U/V/W grids."""
    values = floats(data)
    require(len(values) == LEVELS + 2 + 3 * NODES, "incomplete original wind dump")
    return values[:LEVELS], values[LEVELS:LEVELS + 2], values[LEVELS + 2:]


class Evidence:
    """Receipt, geometry and arithmetic constants shared by all cases."""

    def __init__(self, receipt, geometry):
        self.receipt = receipt
        self.heights, self.scales = list(geometry[:LEVELS]), list(geometry[LEVELS:])
        # advection_resident.rs:99 in binary32 steps.
        def single(value):
            return struct.unpack("<f", struct.pack("<f", value))[0]
        pi = single(3.14159265)
        expected = single(180.0 / single(single(0.25 * single(budget.EARTH_RADIUS_M)) * pi))
        registered = [SCOPE["grid_scales_per_m"][key] for key in ("dxconst_binary32", "y_binary32")]
        require(self.scales == [expected] * 2 and registered == [f"0x{struct.pack('>f', v).hex()}" for v in self.scales],
                "different grid scale constants")
        first, last, original = receipt["original"]["cosine"].split()
        angles = [struct.unpack("<i", struct.pack("<f", single(lat * budget.PI180)))[0] for lat in (43.0, 53.0)]
        require([int(first), int(last)] == angles, "the original cosine scan misses latitudes")
        self.cosine = {"candidate_relative": budget.candidate_cosine_error(),
                       "original_relative": float(original) * budget.OUTWARD + 2.0**-52}


def fields_for(evidence, origin, shape, data):
    values = floats(data)
    size = shape[0] * shape[1] * shape[2]
    require(len(values) == 18 * size and all(map(math.isfinite, values)), "incomplete field extract")
    tables = [{(m, c): values[(p * 9 + m * 3 + c) * size:(p * 9 + m * 3 + c + 1) * size]
               for m in range(3) for c in range(3)} for p in range(2)]
    return budget.Fields(evidence.heights, origin, shape, *tables, evidence.scales)


def budget_rows(name, fields, cosine):
    return budget.case_budget(fields, release_grid(name), CASES[name][4], STEP_S, start_offset(name), PAD, cosine)


def stages(rows):
    """Every wind sample: step, stage, box, analysis pair and offset."""
    for step, row in enumerate(rows, 1):
        yield step, "current", row["current_box"], row["bracket"], row["offset_s"]
        if "exit" not in row:
            yield step, "endpoint", row["predictor_box"], row["bracket"], row["offset_s"] + STEP_S


def probe_points(rows):
    """Corners, edges and centre of every stage box, as binary32 values inside the box."""
    for step, stage, box, bracket, offset in stages(rows):
        axes = []
        for low, high in box:
            nearest = [struct.unpack("<i", struct.pack("<f", low + (high - low) * f))[0] for f in (0.0, 0.5, 1.0)]
            values = {struct.unpack("<f", struct.pack("<i", bits + shift))[0] for bits in nearest for shift in (-1, 0, 1)}
            inside = sorted(v for v in values if low <= v <= high)
            axes.append(sorted({inside[0], inside[len(inside) // 2], inside[-1]}) if inside else [])
        require(all(axes), "no binary32 point inside a stage box")
        for z in axes[2]:
            for y in axes[1]:
                for x in axes[0]:
                    yield bracket + 1, bracket * budget.HOUR3 + offset, x, y, z


def read_points(data):
    require(len(data) >= 4 and len(data) == 4 + 32 * struct.unpack("<i", data[:4])[0], "incomplete point list")
    return list(struct.iter_unpack("<ii3d", data[4:]))


def sampling_evidence(fields, rows, samples, name):
    """Independent same-point winds of both programs against the registered rounding bounds."""
    used = {"candidate": 0.0, "original": 0.0}
    count = 0
    for step, stage, box, bracket, offset in stages(rows):
        inside = [s for s in samples if s[0][0] == bracket + 1 and s[0][1] == bracket * budget.HOUR3 + offset
                  and all(low - 1e-9 <= v <= high + 1e-9 for v, (low, high) in zip(s[0][2:], box))]
        require(len(inside) >= (1 if box[0][0] == box[0][1] else 8), f"{name}: no same-point sample at step {step} {stage}")
        count += len(inside)
        records = rows[step - 1]["current_sampling" if stage == "current" else "endpoint_sampling"] \
            if "exit" not in rows[step - 1] else None
        view = fields.view(box, bracket, offset)
        for component in range(3):
            record = records[component] if records else budget.sampling_defect(view, component)
            for point, original, candidate in inside:
                for program, table, values in (("original", fields.original, original[component::3]),
                                               ("candidate", fields.candidate, candidate[component:component + 1])):
                    exact = budget.ideal(fields, table, bracket, offset, point[2:], component)
                    ratio = max(abs(v - exact) for v in values) / record[f"{program}_rounding_m_s"]
                    require(ratio <= 1.0, f"{name}: {program} sample exceeds its rounding bound at step {step} {stage}")
                    used[program] = max(used[program], ratio)
    return {"samples": count, "largest_used_fraction_of_rounding_bound": used}


def physical(errors, box):
    return dict(zip(("east_m", "north_m", "vertical_m"), budget.metres(errors, box[1])))


def coverage(fields, rows):
    """Certified cell transitions, winds and gradients of the complete tube."""
    cells = [[], [], []]
    for row in rows:
        for key in ("current_box", "predictor_box", "corrector_box"):
            if key not in row or (key == "predictor_box" and "exit" in row):
                continue
            for axis, (low, high) in enumerate(row[key]):
                edges = fields.heights if axis == 2 else range(max(GRID["nx"], GRID["ny"]))
                index = [sum(edge <= value for edge in edges) - 1 for value in (low, high)]
                if index[0] == index[1] and (not cells[axis] or cells[axis][-1] != index[0]):
                    cells[axis].append(index[0])
    complete = [row for row in rows if "exit" not in row]
    winds = [[min(row[k][c][0] for row in complete for k in ("current_wind_m_s", "endpoint_wind_m_s")),
              max(row[k][c][1] for row in complete for k in ("current_wind_m_s", "endpoint_wind_m_s"))] for c in range(3)]
    slopes = [[max(row[k][c]["gradient"][axis] for row in complete for k in ("current_sampling", "endpoint_sampling"))
               for axis in range(3)] for c in range(3)]
    return {"cells_in_order": dict(zip(("x", "y", "level"), cells)), "wind_range_m_s": dict(zip(COMPONENTS, winds)),
            "max_gradient_m_s_per_cell_cell_metre": dict(zip(COMPONENTS, slopes))}


def register_case(name, evidence, support, samples):
    """Derive one case: stages, budgets, ceiling, fate and #52 evidence."""
    origin, shape, data = support
    fields = fields_for(evidence, origin, shape, data)
    rows = budget_rows(name, fields, evidence.cosine)
    offset = start_offset(name)
    epoch = int(FIRST_ANALYSIS.timestamp()) + offset
    table = []
    for step, row in enumerate(rows, 1):
        begin = epoch + (step - 1) * STEP_S
        entry = {"step": step, "epoch_s": begin, "members": [MEMBERS[row["bracket"]], MEMBERS[row["bracket"] + 1]],
                 "current_offset_s": row["offset_s"], "endpoint_offset_s": row["offset_s"] + STEP_S}
        if "exit" in row:
            others = budget.clearances(fields, [row["predictor_box"]])
            del others["east_grid"]
            entry["exit"] = {"stage": "predictor", "edge": "east", "box": row["predictor_box"],
                             "margin_grid": row["exit_margin"], "local_defect_native": row["local_predictor"],
                             "tube_margin_native": list(PAD), "clearance_of_other_boundaries": others}
        else:
            for stage in ("predictor", "corrector"):
                entry[stage] = {"epoch_s": begin + STEP_S, "box": row[f"{stage}_box"], "budget_native": row[stage],
                                "budget": physical(row[stage], row[f"{stage}_box"])}
        table.append(entry)
    complete = [row for row in rows if "exit" not in row]
    require(complete, f"{name}: no scored step")
    boxes = [row[f"{stage}_box"] for row in complete for stage in ("predictor", "corrector")] + [complete[0]["current_box"]]
    north = max(box[1][1] for box in boxes)
    layers = {k for box in boxes for k in fields.cells(box)[2]}
    thinnest = min(fields.heights[k + 1] - fields.heights[k] for k in layers)
    ceiling_native = [CEILING_FRACTION, CEILING_FRACTION, CEILING_FRACTION * thinnest]
    last = rows[-1]
    exit_record = {"step": len(rows), "stage": "predictor", "edge": "east"} if "exit" in last else None
    require(exit_record == EXITS.get(name), f"{name}: the tube does not prove the registered fate")
    require("exit" in last or len(rows) == CASES[name][4], f"{name}: incomplete steps")
    clearance = budget.clearances(fields, boxes)
    require(min(clearance.values()) > 0.0, f"{name}: a scored stage touches a boundary")
    maximum = {stage: {"native": [max(row[stage][axis] for row in complete) for axis in range(3)],
                       **{key: max(entry[stage]["budget"][key] for entry in table if stage in entry)
                          for key in ("east_m", "north_m", "vertical_m")}} for stage in ("predictor", "corrector")}
    alive = 0 if exit_record else LANES
    manifest = encode(case_manifest(name))
    return {
        "id": case_id(name), "intent": CASES[name][5],
        "manifest": {"path": f"fixtures/corpus/cases/{case_id(name)}.json", "sha256": sha256(manifest)},
        "release": {"lon_deg": CASES[name][0], "lat_deg": CASES[name][1], "z_m_agl": CASES[name][2],
                    "grid_xyz": list(release_grid(name)), "epoch_s": epoch, "initial_error_native": [0.0, 0.0, 0.0]},
        "steps": CASES[name][4], "end_epoch_s": epoch + CASES[name][4] * STEP_S,
        "checkpoints_epoch_s": [epoch + s for s in range(0, CASES[name][4] * STEP_S + 1, CHECKPOINT_S)],
        "support": {"path": f"fields/{name}.f32", "sha256": sha256(data), "origin": list(origin), "shape": list(shape)},
        "stages": table, "maximum_budget": maximum,
        "scientific_ceiling": {"native": ceiling_native,
                               **physical(ceiling_native, [None, (north, north), None]), "thinnest_layer_m": thinnest},
        "fate": {"exit": exit_record, "clearance_of_scored_stages": clearance,
                 "final_mass_kg": {"airborne": alive, "horizontal_exit": LANES - alive}},
        "coverage": coverage(fields, rows),
        "largest_field_difference_m_s": {
            c: max(row[k][n]["field_difference_m_s"] for row in complete for k in ("current_sampling", "endpoint_sampling"))
            for n, c in enumerate(COMPONENTS)},
        "same_point": sampling_evidence(fields, rows, samples, name),
    }


def rendered_options(name, document=None):
    """The files that the #51 generator renders for one case, as relative path and text."""
    document = document or case_manifest(name)
    files = audit.GEN.validate_and_normalize_case_for_generation(
        document["case_id"], document, CASE_DIR / f"{document['case_id']}.json", SPECIES, None)["files"]
    return {"SPECIES/SPECIES_024" if key == "SPECIES" else key: text for key, text in files.items()
            if text is not None and key not in ("SPECIES_PROVENANCE", "SPECIES_SOURCE")}


def run_options(name, document=None):
    """The option files that the original reads: the rendered files with the #320 output setting."""
    files = {key: text for key, text in rendered_options(name, document).items() if key in OPTION_FILES}
    require(sorted(files) == sorted(OPTION_FILES), f"{name}: incomplete options")
    for key, value in RUN_OPTIONS["output_setting"].items():
        files["COMMAND"], _ = audit.GEN.set_namelist_key(files["COMMAND"], key, str(value))
    return files


def input_audit(name, record, evidence):
    """#52 verdict from the rendered original options and the field evidence of this case."""
    with tempfile.TemporaryDirectory() as folder:
        options = Path(folder) / case_id(name)
        (options / "SPECIES").mkdir(parents=True)
        for key, text in rendered_options(name).items():
            (options / key).write_text(text, encoding="utf-8", newline="\n")
        report = audit.build_report(case_id(name), case_manifest(name), options)
    require(report["verdict"] == audit.VERDICT_NOT_DEMONSTRATED, f"{name}: static #52 audit: {report['verdict']}")
    fields = {row["field_id"]: row for row in report["fields"]}
    receipt = evidence.receipt
    basis = {"evidence": "fixtures/etex/m1-registration-292-v1/registration.json", "case": case_id(name)}
    original = {"probe": "scripts/etex/m1_registration_fields_oracle.f90", "revision": receipt["original"]["revision"]}
    worst = record["maximum_budget"]["corrector"]
    clear = record["fate"]["clearance_of_scored_stages"]

    def equivalent(field, detail, conversion, candidate, oracle=original):
        fields[field] = audit._equivalent(field, detail, basis | candidate, oracle, conversion)

    equivalent(audit.FIELD_METEOROLOGY_IDENTITY,
               "Both field probes read the same three complete envelopes, equal to the qualified #320 members.",
               "m1_era5_member_lineage:v1", {"members": receipt["candidate"]["envelope_sha256"]},
               {"members": receipt["original"]["envelope_sha256"]})
    equivalent(audit.FIELD_METEOROLOGY_COVERAGE,
               "Every current and endpoint time lies inside its analysis pair, without extrapolation.",
               "m1_era5_analysis_brackets:v1",
               {"pairs": [[row["epoch_s"], *row["members"]] for row in record["stages"]]})
    equivalent(audit.FIELD_DOMAIN_GRID,
               "The complete 65x41x138 winds of both programs agree node by node, so origin, spacing and scan order agree.",
               "m1_era5_scan_to_southwest:v1", {"grid": GRID, "difference_m_s": receipt["complete_field_difference_m_s"]})
    equivalent(audit.FIELD_VERTICAL_COORDINATE, "All 138 target heights are bit-identical.",
               "m1_shared_target_heights:v1", {"heights_sha256": receipt["candidate"]["heights_sha256"]},
               {"heights_sha256": receipt["original"]["heights_sha256"]})
    for field in (audit.FIELD_METEOROLOGY_CANDIDATE_TRANSFORMATION, audit.FIELD_METEOROLOGY_ORACLE_TRANSFORMATION):
        equivalent(field, "The prepared winds agree on the complete case support up to the listed rounding difference. "
                   "The registered budget contains it.", "m1_prepared_wind_difference_in_budget:v1",
                   {"difference_m_s": record["largest_field_difference_m_s"], "support_sha256": record["support"]["sha256"]})
    fate = "leaves through the east edge at one proven step and stage" if record["fate"]["exit"] else "touches no edge"
    equivalent(audit.FIELD_REPRESENTATION_DIFFERENCES,
               "Each remaining difference is inactive on the proven tube or has a finite bound inside the budget. "
               "The proof uses fields and arithmetic only, no trajectory.", "m1_registered_error_budget:v1",
               {"dispositions": {
                   "ground reflection or clamp": f"inactive: every position stays at least {clear['ground_m']:.3f} m above ground",
                   "top placement": f"inactive: at least {clear['top_m']:.0f} m below the top",
                   "lateral edge": f"equal predicate; the tube {fate}",
                   "PBL or upper-air route": "same interpolant in real arithmetic; every operation order is inside the rounding bound",
                   "binary64 or split binary32 position": "placement and query rounding of both programs is in every step",
                   "cosine and scales": "equal binary32 constants, registered in scope.grid_scales_per_m; both cosine errors are bounded on all grid latitudes",
                   "prepared wind rounding": "largest node difference of the tube is in every step",
               }, "largest_corrector_budget": worst})
    report["fields"] = list(fields.values())
    report["verdict"] = audit._overall_verdict(report["fields"])
    report["oracle_dir"] = "rendered by scripts/corpus/generate_fortran_fixtures.py"
    return audit._validate_report(report, expected_case_id=case_id(name))


def derive(files):
    """Build the registration and its #52 reports from the raw evidence files."""
    receipt = json.loads(files["receipt.json"])
    evidence = Evidence(receipt, floats(files["geometry.f32"]))
    points = read_points(files["samples/points.bin"])
    original, candidate = floats(files["samples/original.f32"]), floats(files["samples/candidate.f32"])
    require(len(original) == 9 * len(points) and len(candidate) == 3 * len(points)
            and all(map(math.isfinite, original)) and all(map(math.isfinite, candidate)), "incomplete same-point samples")
    samples = [(p, original[9 * n:9 * n + 9], candidate[3 * n:3 * n + 3]) for n, p in enumerate(points)]
    bound = json.loads(files["binding.json"])
    require(bound["schema"] == binding.SCHEMA and list(bound["sources"]) == list(BOUND_SOURCES), "incomplete source binding")
    require(bound["evidence_revision"] == receipt["revision"]
            and all(bound["sources"][path] == receipt["sources"][path] for path in PROBE_SOURCES),
            "the bound sources did not produce the evidence")
    require(all(bound["sources"][path] == change["bound_sha256"] for path, change in binding.REVIEWED_CHANGES.items()),
            "a bound source is not in its reviewed state")
    reports, cases, identities = {}, [], {}
    for name in CASES:
        block = receipt["support"][name]
        record = register_case(name, evidence, (block["origin"], block["shape"], files[f"fields/{name}.f32"]), samples)
        report = input_audit(name, record, evidence)
        path = f"input-equivalence/{name}.json"
        reports[path] = json.loads(encode(report))
        record["input_equivalence"] = {"path": path, "verdict": report["verdict"]}
        cases.append(record)
        identities[record["id"]] = {
            "manifest_sha256": record["manifest"]["sha256"], "support_sha256": record["support"]["sha256"],
            "options_sha256": {key: sha256(text.encode()) for key, text in sorted(run_options(name).items())},
            "start_epoch_s": record["release"]["epoch_s"], "dt_s": STEP_S, "steps": record["steps"],
            "release_words": binding.release_words(release_grid(name))}
    document = {
        "schema": SCHEMA, "issue": 292, "status": STATUS, "acceptance": None, "execution_authorized": False,
        "scope": SCOPE, "cases": cases, "pass_rules": PASS_RULES, "projection_bounds": PROJECTION,
        "scientific_ceiling_rule": {
            "fraction": CEILING_FRACTION,
            "largest_change": {"one_axis_fraction": CEILING_FRACTION, "one_combined_weight": 3 * CEILING_FRACTION,
                               "sum_of_all_weight_changes": 6 * CEILING_FRACTION},
            "reason": "Per axis, a displacement below one thousandth of a cell or of the thinnest layer changes the "
                      "interpolation fraction by at most 0.001. A trilinear weight is a product of three such factors, so it "
                      "can change by up to 0.003 if all axes reach the ceiling. The rule limits the difference between two "
                      "programs in units of the grid. It says nothing about the accuracy of the analysis, of the "
                      "interpolation or of the model. It is independent of the numerical budget."},
        "arithmetic": {"cosine_relative_error": evidence.cosine, "gpu_sampler_steps": budget.GPU_SAMPLER_STEPS,
                       "original_sampler_steps": budget.CPU_SAMPLER_STEPS, "tube_margin_per_step": list(PAD)},
        "excluded_envelope": EXCLUDED, "handoff": HANDOFF,
        "bound_sources": bound["sources"], "reviewed_source_changes": binding.REVIEWED_CHANGES,
        "execution_identity": binding.execution_identity(
            receipt, HANDOFF["original"]["environment"], SCOPE, evidence.scales[1], identities,
            load(REFERENCE / "preflight-11.2.json")["ancillary_options_sha256"]),
        "run_options": RUN_OPTIONS, "unbound_dependencies": binding.NOT_BOUND,
        "supersedes": SUPERSEDED, "accepted_without_execution": ACCEPTED_WITHOUT_EXECUTION,
        "evidence": {path: sha256(files[path]) for path in sorted(files)},
    }
    return json.loads(encode(document)), reports


def same(actual, expected, path="registration"):
    """Exact structure and values. Derived floats may differ by the platform slack."""
    require(type(actual) is type(expected), f"{path}: wrong type")
    if isinstance(expected, dict):
        require(list(actual) == list(expected), f"{path}: missing, extra or reordered fields")
        for key in expected:
            same(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        require(len(actual) == len(expected), f"{path}: wrong length")
        for index, pair in enumerate(zip(actual, expected)):
            same(*pair, f"{path}[{index}]")
    elif isinstance(expected, float):
        require(math.isfinite(actual) and abs(actual - expected) <= SLACK * abs(expected), f"{path}: changed value")
    else:
        require(actual == expected, f"{path}: changed value")


def check_rules(document):
    """Fail closed on the contract itself, before any comparison with derived values."""
    require(document.get("schema") == SCHEMA, "unknown registration schema")
    if document.get("acceptance") is None:
        require(document.get("status") == STATUS and document.get("execution_authorized") is False,
                "execution without maintainer acceptance")
    else:
        require(document.get("status") == "ACCEPTED" and document.get("execution_authorized") is True, "contradictory acceptance")
    cases = document.get("cases")
    require(isinstance(cases, list) and cases, "no registered case")
    ids = [case["id"] for case in cases]
    require(len(set(ids)) == len(ids), "duplicate case id")
    require(document["scope"]["lanes"] == LANES, "wrong lane inventory")
    fates = {bool(case["fate"]["exit"]) for case in cases}
    require(fates == {True, False}, "crossing and noncrossing controls are required")
    for case in cases:
        name = case["id"]
        require(case["input_equivalence"]["verdict"] == audit.VERDICT_EQUIVALENT, f"{name}: inputs are not equivalent")
        exit_record, table = case["fate"]["exit"], case["stages"]
        scored = [row for row in table if "exit" not in row]
        require([row["step"] for row in table] == list(range(1, len(table) + 1)), f"{name}: missing or duplicate step")
        require(len(table) == (exit_record["step"] if exit_record else case["steps"])
                and len(scored) == len(table) - bool(exit_record), f"{name}: missing step or unproven fate")
        ceiling = case["scientific_ceiling"]
        for row in scored:
            for stage in ("predictor", "corrector"):
                require(stage in row, f"{name}: missing {stage} at step {row['step']}")
                record = row[stage]
                require(set(record["budget"]) == {"east_m", "north_m", "vertical_m"}, f"{name}: wrong budget units")
                values = [*record["budget_native"], *record["budget"].values()]
                limits = [*ceiling["native"], *(ceiling[key] for key in record["budget"])]
                require(len(values) == 6 and all(isinstance(v, float) and math.isfinite(v) and v > 0 for v in values),
                        f"{name}: budget is not finite and positive")
                require(all(v <= limit for v, limit in zip(values, limits)), f"{name}: budget exceeds the scientific ceiling")


def fixture_files(root=FIXTURE, optional=()):
    names = ["receipt.json", "binding.json", "geometry.f32", *(f"samples/{n}" for n in ("points.bin", "original.f32", "candidate.f32")),
             *(f"fields/{name}.f32" for name in CASES)]
    missing = [name for name in names if not (root / name).is_file()]
    require(set(missing) <= set(optional), f"missing evidence: {missing}")
    return {name: (root / name).read_bytes() for name in names if name not in missing}


@functools.lru_cache(maxsize=1)
def derived():
    return derive(fixture_files())


def validate(document):
    """Accept only the registration that the committed evidence proves."""
    check_rules(document)
    expected, _ = derived()
    if document["acceptance"] is not None:
        accepted = document["acceptance"]
        require(set(accepted) == {"maintainer", "url", "registration_sha256", "reviewed_revision"}
                and all(isinstance(value, str) for value in accepted.values()), "incomplete maintainer acceptance")
        require(accepted["maintainer"] == MAINTAINER and ACCEPTANCE_URL.fullmatch(accepted["url"])
                and re.fullmatch("[0-9a-f]{40}", accepted["reviewed_revision"]), "acceptance without a maintainer record")
        require(accepted["registration_sha256"] == registration_hash(document), "acceptance of another registration")
        document = draft(document)
    same(document, expected)


def draft(document):
    """The text that a maintainer accepts: the registration without its acceptance."""
    return document | {"status": STATUS, "acceptance": None, "execution_authorized": False}


def registration_hash(document):
    return sha256(encode(draft(document)))


def without_exit_proof(case):
    """One case without the exit evidence that #445 added."""
    stages = [row | {"exit": {key: row["exit"][key] for key in ("stage", "edge", "box", "margin_grid")}}
              if "exit" in row else row for row in case["stages"]]
    return case | {"stages": stages}


def check_superseded(document):
    """Keep the replaced registration, and prove that no limit differs from it."""
    old = load(FIXTURE / SUPERSEDED["path"])
    require(old["acceptance"]["registration_sha256"] == SUPERSEDED["registration_sha256"] == registration_hash(old)
            and old["acceptance"]["url"] == SUPERSEDED["accepted_in"], "changed superseded registration")
    for key in ("scope", "pass_rules", "projection_bounds", "arithmetic", "excluded_envelope", "handoff"):
        same(document[key], old[key], f"superseded.{key}")
    same([without_exit_proof(case) for case in document["cases"]], old["cases"], "superseded.cases")
    require(document["scientific_ceiling_rule"]["fraction"] == old["scientific_ceiling_rule"]["fraction"],
            "changed scientific ceiling")


def check_reviewed_revision(document):
    """The accepted text must already exist, unaccepted, in a reviewed ancestor of this checkout.

    So one commit cannot change the contract and accept it. The URL is the authority: this
    offline check cannot prove that the maintainer wrote it.
    """
    accepted = document["acceptance"]
    path = (FIXTURE / "registration.json").relative_to(ROOT).as_posix()
    try:
        git("merge-base", "--is-ancestor", accepted["reviewed_revision"], "HEAD")
        reviewed = json.loads(git("show", f"{accepted['reviewed_revision']}:{path}"))
    except subprocess.CalledProcessError as error:
        raise ValueError("the reviewed revision is not an ancestor with this registration") from error
    require(reviewed["acceptance"] is None and sha256(encode(reviewed)) == accepted["registration_sha256"],
            "the reviewed revision holds another registration")


def check_archived_publication_shader(document):
    """Verify the retired shader's original M1 binding from the local object database."""
    source = f"{PUBLICATION_REVISION}:{PUBLICATION_SHADER}"
    try:
        contents = git_bytes("--no-replace-objects", "--no-lazy-fetch", "cat-file", "blob", source)
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(f"cannot read historical M1 shader {source}") from error
    require(sha256(contents.replace(b"\r\n", b"\n")) == document["bound_sources"][PUBLICATION_SHADER],
            f"historical M1 shader hash mismatch: {source}")


def verify(for_execution=False, identity=None):
    document = load(FIXTURE / "registration.json")
    validate(document)
    check_superseded(document)
    check_archived_publication_shader(document)
    for path, report in derived()[1].items():
        same(load(FIXTURE / path), report, path)
    for name in CASES:
        path = CASE_DIR / f"{case_id(name)}.json"
        require(path.is_file() and path.read_bytes().replace(b"\r\n", b"\n") == encode(case_manifest(name)),
                f"changed case manifest {path.name}")
    if for_execution:
        changed = []
        for path, digest in document["bound_sources"].items():
            try:
                matches = source_hash(path) == digest
            except FileNotFoundError:
                matches = False
            if not matches:
                changed.append(path)
        require(not changed, f"changed bound sources: {changed}")
        require(document["acceptance"] is not None and document["execution_authorized"] is True,
                "BLOCKED: no maintainer acceptance")
        check_reviewed_revision(document)
        binding.admit(document["execution_identity"], identity)
    return document


def git(*arguments):
    return subprocess.run(["git", "-C", str(ROOT), *arguments], check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def git_bytes(*arguments):
    return subprocess.run(["git", "-C", str(ROOT), *arguments], check=True, capture_output=True).stdout


def data_root():
    root = os.environ.get("FLEXPART_DATA_ROOT")
    require(root and Path(root).is_dir(), "FLEXPART_DATA_ROOT is not configured")
    return Path(root)


def run_original(run, name, points=None):
    """One container run of the original probe in the new directory ``run/name``."""
    work = run / name / "fields"
    for member in MEMBERS:
        (work / "readers" / member).mkdir(parents=True)
        shutil.copyfile(data_root() / "Target/issue-266/reader-review-4" / member / "complete.grib",
                        work / "readers" / member / "complete.grib")
    command = [sys.executable, str(ROOT / "scripts/oracle_routine_probe.py"), "run", "--view", str(run / "view"),
               "--output", str(run / name), "bash", "/workspace/flexpart-gpu/scripts/etex/m1_registration_fields.sh", "fields"]
    if points:
        (work / "points.bin").write_bytes(points)
        command.append("points.bin")
    subprocess.run(command, check=True, env=os.environ | {"MSYS_NO_PATHCONV": "1"})
    return work


def run_candidate(run, name, points=None):
    """One hardware run of the production preparation and sampler, without a particle step."""
    output = run / name
    output.mkdir()
    target = data_root() / "Target"
    env = os.environ | {
        "FLEXPART_GPU_BACKEND": "vulkan", "WGPU_BACKEND": "vulkan", "FLEXPART_GPU_SOFTWARE": "0",
        "WGPU_FORCE_FALLBACK_ADAPTER": "0", "FLEXPART_GPU_VALIDATION": "0", "FLEXPART_GPU_COMPACTION": "0",
        "FLEXPART_270_HANDOFF": str(target / "issue-374/handoff"), "FLEXPART_270_MEMBERS": str(target / "issue-374/members"),
        "FLEXPART_270_ORACLE": str(target / "issue-424/run-1/views/petterssen"),
        "FLEXPART_281_READER": str(target / "issue-266/reader-review-4"), "FLEXPART_292_CANDIDATE": str(output)}
    if points:
        env["FLEXPART_292_QUERIES"] = str(points)
    subprocess.run(["cargo", "test", "--release", "--locked", "--features", "era5-petterssen-replay", "--lib",
                    "test_m1_registration_field_observation", "--", "--ignored", "--test-threads=1"],
                   cwd=ROOT, env=env, check=True)
    require((output / "observation.json").is_file(), "the hardware probe did not run")
    return output


def complete_fields(run):
    """The complete prepared grids of both programs, as one support block."""
    originals = [(run / f"original/fields/output/{m}.prepared.f32").read_bytes() for m in MEMBERS]
    parts = [read_prepared(data) for data in originals]
    require(len({data[:4 * (LEVELS + 2)] for data in originals}) == 1, "different original target heights per member")
    observed = [floats((run / f"candidate/{m}.prepared.f32").read_bytes()) for m in MEMBERS]
    require(all(len(values) == 3 * NODES for values in observed), "incomplete candidate wind dump")
    return originals[0][:4 * (LEVELS + 2)], [part[2] for part in parts], observed


def table_of(grids):
    return {(m, c): grids[m][c * NODES:(c + 1) * NODES] for m in range(3) for c in range(3)}


def screen(run, cosine):
    """Tube and node support of every case, from the complete fields only."""
    geometry, original, candidate = complete_fields(run)
    values = floats(geometry)
    fields = budget.Fields(values[:LEVELS], (0, 0, 0), (GRID["nx"], GRID["ny"], LEVELS),
                           table_of(original), table_of(candidate), list(values[LEVELS:]))
    result = {}
    for name in CASES:
        rows = budget_rows(name, fields, cosine)
        cells = [fields.cells(box) for _, _, box, _, _ in stages(rows)]
        low = [min(c[axis].start for c in cells) for axis in range(3)]
        high = [max(c[axis].stop for c in cells) for axis in range(3)]
        result[name] = rows, low, [b - a + 1 for a, b in zip(low, high)]
    return geometry, original, candidate, result


def cosine_bounds(run):
    text = (run / "original/fields/output/cosine.txt").read_text()
    return {"candidate_relative": budget.candidate_cosine_error(), "original_relative": float(text.split()[2])}


def collect(run, build_status, checkout):
    """Run both probes from a clean commit. ``run`` must be new."""
    require(not git("status", "--porcelain"), "collect needs a clean commit")
    run.mkdir(parents=True)
    subprocess.run([sys.executable, str(ROOT / "scripts/oracle_routine_probe.py"), "view", "--build-status",
                    str(build_status), "--output", str(run / "view"), "--oracle-checkout", str(checkout)], check=True)
    run_original(run, "original")
    run_candidate(run, "candidate")
    points = sorted({p for rows, _, _ in screen(run, cosine_bounds(run))[3].values() for p in probe_points(rows)})
    data = struct.pack("<i", len(points)) + b"".join(struct.pack("<ii3d", *point) for point in points)
    run_original(run, "original-points", data)
    (run / "points.bin").write_bytes(data)
    run_candidate(run, "candidate-points", run / "points.bin")
    (run / "revision.txt").write_text(git("rev-parse", "HEAD"))


def publish(run):
    """Extract the committed evidence from one collected run and derive the registration."""
    revision = (run / "revision.txt").read_text()
    require(not git("diff", "--name-only", revision, "--", *PROBE_SOURCES), "the probe sources changed after the run")
    geometry, original, candidate, cases = screen(run, cosine_bounds(run))
    view = load(run / "view/view.json")
    observations = [load(run / name / "observation.json") for name in ("candidate", "candidate-points")]
    require(observations[0]["input"] == observations[1]["input"] and observations[0]["adapter"] == observations[1]["adapter"]
            and observations[0]["executable_sha256"] == observations[1]["executable_sha256"], "different candidate runs")
    points = (run / "points.bin").read_bytes()
    require(observations[1]["queries_sha256"] == sha256(points), "candidate sampled another point list")
    first = observations[0]
    require(first["target"]["comparison"]["max_absolute_error"] == 0.0, "candidate target heights differ")
    envelopes = [[sha256((run / f"{name}/fields/readers/{m}/complete.grib").read_bytes()) for m in MEMBERS]
                 for name in ("original", "original-points")]
    require(envelopes[0] == envelopes[1] == first["input"]["complete_envelope_sha256"], "different source envelopes")
    qualified = load(REFERENCE / "preflight-11.2.json")["original_reader_members"]
    require(envelopes[0] == [qualified[m]["complete.grib"] for m in MEMBERS], "source is not the qualified #320 member")
    heights = sha256(geometry[:4 * LEVELS])
    difference = [max(abs(a - b) for old, new in zip(original, candidate)
                      for a, b in zip(old[c * NODES:(c + 1) * NODES], new[c * NODES:(c + 1) * NODES])) for c in range(3)]
    receipt = {
        "schema": "flexpart-gpu.m1-registration-receipt.v1", "revision": revision,
        "sources": {path: source_hash(path) for path in PROBE_SOURCES},
        "original": {
            "revision": view["reference"]["pinned_commit"], "build": view["build"],
            "execution_profile": view["execution_profile"],
            "linked_routines": (run / "original/fields/build/linked-routines.txt").read_text().split()[2::3],
            "envelope_sha256": envelopes[0], "heights_sha256": heights,
            "prepared_sha256": [sha256((run / f"original/fields/output/{m}.prepared.f32").read_bytes()) for m in MEMBERS],
            "cosine": (run / "original/fields/output/cosine.txt").read_text().strip()},
        "candidate": {
            "adapter": first["adapter"], "executable_sha256": first["executable_sha256"],
            "calculation_path": first["calculation_path"], "envelope_sha256": first["input"]["complete_envelope_sha256"],
            "input": {key: value for key, value in first["input"].items() if key.endswith("_sha256") and isinstance(value, str)},
            "heights_sha256": sha256(struct.pack(f"<{LEVELS}f", *first["target"]["heights_m_agl"])),
            "dispatches": first["target"]["dispatches"],
            "prepared_sha256": [first["members"][m]["prepared_sha256"] for m in MEMBERS]},
        "complete_field_difference_m_s": dict(zip(COMPONENTS, difference)),
        "support": {name: {"origin": low, "shape": shape} for name, (_, low, shape) in cases.items()},
    }
    files = {"receipt.json": encode(receipt), "geometry.f32": geometry, "samples/points.bin": points,
             "samples/original.f32": (run / "original-points/fields/output/samples.f32").read_bytes(),
             "samples/candidate.f32": (run / "candidate-points/samples.f32").read_bytes()}
    for name, (_, low, shape) in cases.items():
        block = array("f")
        for grids in (original, candidate):
            for member in range(3):
                for component in range(3):
                    for k in range(low[2], low[2] + shape[2]):
                        for j in range(low[1], low[1] + shape[1]):
                            at = component * NODES + low[0] + GRID["nx"] * (j + GRID["ny"] * k)
                            block.extend(grids[member][at:at + shape[0]])
        if sys.byteorder == "big":
            block.byteswap()
        files[f"fields/{name}.f32"] = block.tobytes()
    write_fixture(files)


def bind():
    """Renew the source binding of the committed evidence, without a new probe run."""
    write_fixture(fixture_files(optional=("binding.json",)))


def write_fixture(files):
    """Bind the current sources to the evidence and write the unaccepted registration."""
    revision = json.loads(files["receipt.json"])["revision"]
    changed = git("diff", "--name-only", revision, "--", *binding.EVIDENCE_SOURCES).split()
    binding.check_reviewed_changes(changed, lambda path: sha256(git_bytes("show", f"{revision}:{path}").replace(b"\r\n", b"\n")),
                                   source_hash)
    files["binding.json"] = encode({"schema": binding.SCHEMA, "evidence_revision": revision,
                                    "sources": {path: source_hash(path) for path in BOUND_SOURCES}})
    document, reports = derive(files)
    check_rules(document)
    files["registration.json"] = encode(document)
    files |= {path: encode(report) for path, report in reports.items()}
    for name, data in files.items():
        (FIXTURE / name).parent.mkdir(parents=True, exist_ok=True)
        (FIXTURE / name).write_bytes(data)
    for name in CASES:
        (CASE_DIR / f"{case_id(name)}.json").write_bytes(encode(case_manifest(name)))


def summary(document):
    lines = [f"{document['status']}; execution authorized: {document['execution_authorized']}; "
             f"registration sha256 {registration_hash(document)}"]
    for case in document["cases"]:
        corrector, ceiling = case["maximum_budget"]["corrector"], case["scientific_ceiling"]
        lines.append(f"{case['id']}: {case['input_equivalence']['verdict']}, "
                     + ", ".join(f"{key} {corrector[key]:.3g}/{ceiling[key]:.3g}" for key in ("east_m", "north_m", "vertical_m"))
                     + f", exit {case['fate']['exit']}")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    gather = commands.add_parser("collect")
    gather.add_argument("--run", type=Path, required=True)
    gather.add_argument("--build-status", type=Path, required=True)
    gather.add_argument("--oracle-checkout", type=Path, required=True)
    commands.add_parser("publish").add_argument("--run", type=Path, required=True)
    commands.add_parser("bind")
    check = commands.add_parser("verify")
    check.add_argument("--for-execution", action="store_true")
    check.add_argument("--identity", type=Path, help="execution identity that the runner observed (JSON)")
    args = parser.parse_args()
    if args.command == "collect":
        collect(args.run.resolve(), args.build_status.resolve(), args.oracle_checkout.resolve())
        return
    if args.command == "publish":
        publish(args.run.resolve())
    if args.command == "bind":
        bind()
    identity = getattr(args, "identity", None)
    print(summary(verify(getattr(args, "for_execution", False), load(identity) if identity else None)))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"error: {error}")
