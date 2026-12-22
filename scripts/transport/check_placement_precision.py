#!/usr/bin/env python3
"""Audit the Scenario 8 placement precision decision for FLEXPART 11.2 (#375).

The rule is the unchanged #204 check (``placement_rule.differences``) with its
limits, admitted envelope and fate assertions, locked by hash. The audit rebuilds
the original operands and applies the rule to every device row of the committed
decision record (``docs/research/transport-precision-11.2-375/scenario-8.json``).

Original operands come from committed 11.2 evidence; FLEXPART is not executed:

- ``PHYS-TOP-180-V3``/``PHYS-TOP-213-V3``: the ordinary Scenario 8 rows and the
  binary64 stage positions and binary32 W of the flagged link, whose returned
  states equal the ordinary rows bit for bit.
- The U operand is not part of those observations. The pinned binary32
  displacement arithmetic is inverted: every U pair that reproduces the observed
  binary64 X positions is admissible, and the rule must hold for **all** of them.
- ``M1-TRAJ-280-V2``: the genuine 11.2 trajectory must follow the placement
  arithmetic (binary32 increments, binary64 sums) that the rule's limits assume.
  No candidate trajectory is scored; #292 owns that contract.

Usage: python scripts/transport/check_placement_precision.py
"""

from __future__ import annotations

import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parent / "corpus")]

import m1_reference_11_2 as m1  # noqa: E402
from oracle_reference import release_pin  # noqa: E402
import placement_rule as rule  # noqa: E402
from probe_receipt import text_sha256  # noqa: E402
import top_boundary_fixture as top  # noqa: E402

ROOT = HERE.parents[1]
RECORD = ROOT / "docs/research/transport-precision-11.2-375/scenario-8.json"
SCHEMA = {"id": "flexpart-gpu.scenario-8-precision-decision", "version": 2}
TOP = ROOT / "fixtures/transport/top-boundary-v3"
M1 = ROOT / "fixtures/etex/m1-reference-11.2-v1"
# The rule and its decision text, independent of line endings. ``differences`` and
# the limits are those merged by #204 (0118b45); the record names that origin.
RULE_SHA256 = {
    "scripts/transport/placement_rule.py": "8e24c957a3846e19c1ad6cf3d40af5a24028f73d718f1fda807c6cb2ec0f6026",
    "docs/research/transport-precision-204.md":
        "eaf6b55eeb9d40efbee2cf917a6e5d55af9cfb2289556f68ac8a5b2c048d98da",
}
RULE_ORIGIN = "extract_top_trajectory.differences, executed unchanged"
ORIGINAL_FILES = ("manifest.json", "run_manifest.json", "direct-180/output.txt", "direct-180/report.json",
                  "flagged-213/output.txt", "flagged-213/report.json")
STAGES = ("INPUT", "CURRENT_IN", "CURRENT_OUT", "PREDICTOR_RAW", "ADVANCED_IN", "ADVANCED_OUT",
          "CORRECTOR_RAW", "FINAL")
STEP_S = 600
GRID_PER_M = rule.scalar(1 / 111200)["value"]
# The driver forces a uniform U, so interpolation rounding stays within a few steps.
SEARCH_ULPS = 64
M1_STEPS = 64
M1_STEP_S = 900
DECISION = {
    "verdict": "RETAINED",
    "contract": "Split-cell X/Y and binary32 AGL height for the deterministic, non-crossing "
                "Scenario 8 envelope under the conditional #204 placement comparison",
    "particle_abi_change": False,
    "new_tolerances": [],
    "trajectory_acceptance": "NOT_DECIDED (#292)",
    "m1_acceptance": "NOT_IN_SCOPE",
}
require = rule.require


def f32(value):
    return rule.scalar(value)["value"]


def neighbour(value, steps):
    """The binary32 value ``steps`` representable magnitudes away from ``value``."""
    bits = struct.unpack(">I", struct.pack(">f", value))[0]
    return struct.unpack(">f", struct.pack(">I", bits + steps))[0]


def x_increment(speed, direction):
    """advance_mod.f90:431,792-793 at zero latitude: real(((u*dt)*cosfact)*ldirect)."""
    return f32(f32(f32(speed * STEP_S) * GRID_PER_M) * direction)


def correction(current, advanced):
    """advance_mod.f90:751: u=(u-uold)*0.5."""
    return f32(f32(advanced - current) * 0.5)


def admissible_u(x_start, x_predicted, x_final, direction):
    """Every binary32 (current, advanced) U pair reproducing the observed binary64 X."""
    forcing = f32(f32(direction * 0.5) / f32(STEP_S * GRID_PER_M))
    speeds = [neighbour(forcing, step) for step in range(-SEARCH_ULPS, SEARCH_ULPS + 1)]

    def matching(condition):
        found = [index for index, speed in enumerate(speeds) if condition(speed)]
        # Both displacement maps are monotone in U: an interior run is complete.
        require(found and found[0] > 0 and found[-1] < len(speeds) - 1
                and found == list(range(found[0], found[-1] + 1)), "U operand search is not exhaustive")
        return [speeds[index] for index in found]

    return [(current, advanced)
            for current in matching(lambda u: x_start + x_increment(u, direction) == x_predicted)
            for advanced in matching(
                lambda u, old=current: x_predicted + x_increment(correction(old, u), direction) == x_final)]


def observed(stage, *names):
    """Observed binary64 coordinates, checked against their recorded bit patterns."""
    values = [rule.scalar(stage[key], "d") for key in names]
    for value, key in zip(values, names):
        require(value["bits"] == stage["bits"][key.split("_")[0] + "_f64"].lower(), "observation bits differ")
    return values


def observed_w(stage):
    value = rule.scalar(stage["w_m_s"])
    require(value["bits"] == stage["bits"]["w_f32"].lower(), "observed W bits differ")
    return value


def original_rows():
    """Scenario 8 of the 11.2 fixture with its stage operands and every admissible U pair."""
    direct = json.loads((TOP / "direct-180/report.json").read_text(encoding="utf-8"))["science"]
    flagged = json.loads((TOP / "flagged-213/report.json").read_text(encoding="utf-8"))["science"]
    cases = {(c["geometry"], c["direction"], c["epoch_1200_s"]): c
             for c in flagged["cases"] if c["scenario"] == 8}
    raw = {int(line.split()[1]): line for line in (TOP / "direct-180/output.txt").read_text().splitlines()
           if line.startswith("ADVANCE ")}
    rows = {}
    for row in direct["rows"]["ADVANCE"]:
        row_id, geometry, direction, epoch, scenario = row[:5]
        if scenario != 8:
            continue
        case = cases.pop((geometry, direction, epoch))
        stages = case["stages"]
        returned = [rule.scalar(value, "d") for value in row[9:12]]
        require(tuple(stages) == STAGES, f"row {row_id}: unexpected original boundary action")
        require(row[-1] is False and case["nstop"] is False and not case["predictor_stop"]
                and not case["corrector_stop"], f"row {row_id}: unexpected original stop")
        require(observed(stages["FINAL"], "x_cells", "y_cells", "z_m") == returned,
                f"row {row_id}: flagged link differs from the ordinary original row")
        require(all(stage["settling_m_s"] == 0 for stage in stages.values()),
                f"row {row_id}: nonzero settling velocity")
        # update_z runs before update_xy, so raw X/Y are first observed at the next stage.
        start = observed(stages["CURRENT_IN"], "x_cells", "y_cells", "z_m")
        endpoint = observed(stages["ADVANCED_IN"], "x_cells", "y_cells", "z_m")
        predictor = endpoint[:2] + observed(stages["PREDICTOR_RAW"], "z_m")
        corrector = returned[:2] + observed(stages["CORRECTOR_RAW"], "z_m")
        require(corrector == returned, f"row {row_id}: unexpected original corrector action")
        pairs = admissible_u(start[0]["value"], predictor[0]["value"], corrector[0]["value"], direction)
        rows[row_id] = {
            "id": row_id, "flagged_id": case["id"], "geometry": geometry, "direction": direction,
            "signed_start_seconds": direction * epoch * 1200, "advance_raw": raw[row_id],
            "returned_f64": returned,
            "position_f64": {"current": start, "predictor_raw": predictor, "endpoint": endpoint,
                             "corrector_raw": corrector},
            "w_f32": {"current": observed_w(stages["CURRENT_OUT"]), "endpoint": observed_w(stages["ADVANCED_OUT"])},
            "admissible_u_f32": [[rule.scalar(speed) for speed in pair] for pair in pairs],
        }
    require(tuple(rows) == rule.IDS and not cases, "missing, duplicate or reordered Scenario 8 rows")
    return rows


def rule_stages(row, pair):
    """The operand document of the #204 rule for one admissible U pair; the forced V is zero."""
    stages = {name: {"position_f64": position} for name, position in row["position_f64"].items()}
    for name, speed in zip(("current", "endpoint"), pair):
        stages[name]["wind_f32"] = [speed, rule.scalar(0.0), row["w_f32"][name]]
    return stages


def evaluate(row, observation):
    """Apply the unchanged #204 rule for every admissible original operand pair."""
    return [{"original_u_bits": [speed["bits"] for speed in pair],
             **rule.differences(observation, rule_stages(row, pair), row["returned_f64"], row["direction"])}
            for pair in row["admissible_u_f32"]]


def m1_placement_arithmetic():
    """Bit-exact Z placement of the genuine 11.2 M1 steps: binary64 state plus binary32 increment."""
    m1.verify_handoff(M1)
    steps = {}
    for line in (M1 / "trajectory/frozen-trace.txt").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        steps.setdefault((row["ipart"], row["itime"]), {})[row["stage"]] = row
    require(len(steps) == M1_STEPS, "incomplete 11.2 M1 trajectory")
    beyond_binary32 = 0
    for key, stages in steps.items():
        start, predicted, final = (stages[name]["position"]["z"] for name in ("current_pbl", "endpoint", "final"))
        current, advanced = (stages[name]["applied_wind_m_s"][2] for name in ("current_pbl", "endpoint"))
        require(start + f32(current * M1_STEP_S) == predicted
                and predicted + f32(correction(current, advanced) * M1_STEP_S) == final,
                f"11.2 M1 step {key} does not follow the #204 placement arithmetic")
        beyond_binary32 += f32(final) != final
    return {"family": "M1-TRAJ-280-V2", "handoff_sha256": m1.digest(M1 / "handoff.json"),
            "frozen_trace_sha256": m1.digest(M1 / "trajectory/frozen-trace.txt"),
            "bit_exact_predictor_steps": len(steps), "bit_exact_corrector_steps": len(steps),
            "final_heights_not_representable_in_binary32": beyond_binary32,
            "use": "Original placement arithmetic only; no candidate trajectory is scored"}


def check_rule(recorded):
    """The current rule file is locked, and the record states the limits it implements."""
    for name, expected in RULE_SHA256.items():
        require(text_sha256(ROOT / name) == expected, f"changed #204 decision rule: {name}")
    require(recorded["origin_issue"] == 204 and recorded["implementation"] == RULE_ORIGIN
            and recorded["rounding_limits"] == {
                "x_grid_intervals": 2**-20, "y_grid_intervals": 0,
                "predictor_z_m": 2**-10 + 2 * 2**-18 + 2**-39, "corrector_z_m": rule.Z_STEP_ROUNDING},
            "the record states another rule")


def original_evidence():
    """Everything the decision derives from committed original evidence alone."""
    target = release_pin(root=ROOT)
    top.audit()
    rows = original_rows()
    return rows, {
        "original": {
            "version": target.version, "pinned_commit": target.pinned_commit,
            "families": ["PHYS-TOP-180-V3", "PHYS-TOP-213-V3"],
            "receipt": (TOP / "run_manifest.json").relative_to(ROOT).as_posix(),
            "artifacts_sha256": {(TOP / name).relative_to(ROOT).as_posix(): top.digest(TOP / name)
                                 for name in ORIGINAL_FILES},
            "execution": "Committed 11.2 observations; no FLEXPART build, run or debugger replay",
            "v_operand": "Zero by the driver's explicit forcing; every observed Y stays exactly zero",
            "rows": list(rows.values()),
        },
        "original_placement_arithmetic": m1_placement_arithmetic(),
    }


def summary(devices):
    evaluations = [e for entry in devices for row in entry["rows"] for e in row["evaluations"]]
    axes = {"x_grid_intervals": 0, "z_m": 2}
    return {
        "rows_per_adapter": len(rule.IDS), "lanes_per_row": rule.LANES,
        "evaluated_operand_pairs": len(evaluations),
        "max_absolute_corrected_error": {name: max(abs(e["signed_corrected_error_grid_grid_m"][axis])
                                                   for e in evaluations) for name, axis in axes.items()},
        "max_absolute_residual_predictor_then_corrector": {
            name: [max(abs(e["signed_placement_residuals_predictor_then_corrector_grid_grid_m"][stage][axis])
                       for e in evaluations) for stage in (0, 1)] for name, axis in axes.items()},
    }


def audit(path=RECORD):
    """Offline fail-closed audit: rebuild the original side and re-apply the rule to every stored row."""
    record = json.loads(Path(path).read_text(encoding="utf-8"))
    require(record["schema"] == SCHEMA and record["issue"] == 375 and record["family"] == "PHYS-PREC-204-V2"
            and record["successor_of"] == "PHYS-PREC-204" and record["decision"] == DECISION,
            "wrong decision identity")
    check_rule(record["rule"])
    rows, evidence = original_evidence()
    for name, expected in evidence.items():
        require(record[name] == expected, f"stale or altered {name} evidence")
    classes = [entry["adapter"]["adapter_class"] for entry in record["devices"]]
    require(classes in (["hardware_gpu"], ["hardware_gpu", "software_wgsl"]), "hardware execution required")
    for entry in record["devices"]:
        require(entry["adapter"]["name"] and entry["adapter"]["backend"] and entry["adapter"]["driver_info"]
                and len(entry["candidate_revision"]) == 40 and len(entry["candidate_executable_sha256"]) == 64
                and len(entry["matrix_report_sha256"]) == 64 and entry["source_hashes"] and entry["shader_hashes"],
                "incomplete candidate identity")
        require([row["id"] for row in entry["rows"]] == list(rule.IDS), "missing candidate rows")
        for row in entry["rows"]:
            require(row["identical_active_lanes"] == rule.LANES, "incomplete candidate lanes")
            require(row["evaluations"] == evaluate(rows[row["id"]], row["stages"]),
                    f"row {row['id']}: stored evaluation differs from the #204 rule")
    require(record["summary"] == summary(record["devices"]), "stale decision summary")
    return {"state": "PASS", "decision": DECISION["verdict"], "reference": evidence["original"]["version"],
            "adapters": [entry["adapter"]["name"] for entry in record["devices"]], **record["summary"]}


def main():
    try:
        print(json.dumps(audit()))
        return 0
    except (ValueError, KeyError, OSError) as error:
        print(json.dumps({"state": "FAIL", "error": str(error)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
