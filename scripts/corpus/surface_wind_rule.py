"""Rounding rules for the surface values and the wind of the R2 cases in the evidence of #673 (#151).

The maintainer decided on 2026-12-31 to compare the candidate with the stored values of FLEXPART 11.2, in the way
that is closest to the original. Two registrations own the rules, their origin and their limits. This module applies
them for ``field_evidence.py``. Requirements: docs/input-field-evidence.md.

* Surface: the four values of each program fit exactly one path of ``calcpar`` (level, sublevel, passes). Both programs
  are on the same path, and they differ by the rounding that #667 registered at most. Where L is certainly at its limit,
  1/L may differ from that of the limit by the rounding of one quotient only.
* Wind: the levels are compared between the programs, each sample with the levels of its OWN program (the code of #760).
  W is zero as a number.

All values are binary32 numbers. The rules cannot see whether a program measured them or copied them from the original.
"""

from fractions import Fraction
import math

import density_pair
import pbl_case_inputs as inputs

FIXTURE = density_pair.ROOT / "fixtures/corpus/surface-wind-rules-151-v1"
SURFACE, WIND = RULES = ("surface_rule", "wind_rule")
LIMIT = "surface_limit_rule"  # Narrows SURFACE, which needs it.
FIXED_PATHS = {SURFACE: FIXTURE / "surface-registration.json", LIMIT: FIXTURE / "surface-limit-registration.json",
               WIND: FIXTURE / "wind-registration.json"}
HORIZONTAL, VERTICAL = ("u_m_s", "v_m_s"), "w_m_s"


def binary32(document, name, values, show):
    """Finite numbers that a program can hold. A rounded text is no value of a program."""
    show(all(map(math.isfinite, values)), f"{document['side']}: {name} is not finite")
    show(all(inputs.pbl.f32(value) == value for value in values), f"{document['side']}: {name} holds a number that is not binary32")


def surface_values(rule, document, show):
    """The four values of one program in the order of the rule. Each must be the only one of its field."""
    values = []
    for name in rule["order"]:
        (low,), (high,) = document["surface"][name]["min"], document["surface"][name]["max"]
        show(math.isfinite(low) and low == high, f"{document['side']}: {name} has no single finite value")
        binary32(document, name, [low], show)
        values.append(low)
    return values


def surface_path(rule, case_id, side, values, show):
    """The path of ``calcpar`` that the values of one program show, or a refusal.

    No program exports its level and sublevel. The height gives them, because the next possible height is far
    outside the bounds (``how_the_path_is_known`` in the registration).
    """
    show(case_id in rule["paths"]["cases"], f"the surface rule has no path for {case_id}")
    fits = [path for path in rule["paths"]["cases"][case_id]
            if all(abs(value - expected) <= bound for value, expected, bound in zip(values, path[3:7], path[7:11], strict=True))]
    show(len(fits) == 1, f"{side}: the surface values {values} fit {len(fits)} paths of calcpar, one is required")
    return fits[0]


def check_length_limit(rule, case_id, side, inverse_length, show):
    """1/L of one program where rounding cannot change that L is limited. Returns whether this is the case."""
    length, error = map(Fraction, rule["length_before_the_limit"]["cases"][case_id])
    if abs(length) - error <= rule["limit_m"]:
        return False
    expected = Fraction(1 if length > 0 else -1, rule["limit_m"])
    bound = Fraction(rule["rule"]["operations"][side]) * density_pair.EPSILON * abs(expected)
    show(abs(Fraction(inverse_length) - expected) <= bound,
         f"{side}: 1/L is {inverse_length}, the limit of L gives {float(expected)}, registered rounding {float(bound):.3g}")
    return True


def check_surface(rule, limit_rule, case_id, original, candidate, show):
    """Apply both surface rules to the resolved inputs of both programs."""
    values = [surface_values(rule, document, show) for document in (original, candidate)]
    paths = [surface_path(rule, case_id, side, row, show) for side, row in zip(("original", "candidate"), values)]
    level, sublevel, passes = paths[0][:3]
    show(paths[0] == paths[1], f"the original has the mixing height at level {level}, sublevel {sublevel}, "
                               f"the candidate at level {paths[1][0]}, sublevel {paths[1][1]}")
    regimes = [inputs.regime(height, 1 / inverse_length) for _, inverse_length, _, height in values]
    show(regimes[0] == regimes[1], f"the original is {regimes[0]}, the candidate {regimes[1]}")
    for name, a, b, bound in zip(rule["order"], *values, paths[0][7:11], strict=True):
        show(abs(b - a) <= bound, f"{name}: original {a}, candidate {b}, registered rounding {bound:.3g}")
    limited = [check_length_limit(limit_rule, case_id, side, row[1], show) for side, row in zip(("original", "candidate"), values)]
    return (f"u*, 1/L, w* and mixing height differ from the original by registered rounding only, NOT by equal bits, "
            f"on the same path (level {level}, sublevel {sublevel}, passes {passes}, {regimes[0]}"
            f"{', L at its limit' if all(limited) else ''})")


def check_wind(rule, original, candidate, samples, show):
    """Apply the wind rule. ``samples`` holds all samples of both programs by height, original first."""
    heights = original["model_heights_m"]
    show(heights == candidate["model_heights_m"], "the wind rule needs the same stored heights in both programs")
    count = len(heights)
    for document, values in zip((original, candidate), samples, strict=True):
        show(values and heights[0] <= min(values) and max(values) <= heights[-1],
             f"{document['side']}: no sample, or one outside the stored heights")
        binary32(document, "a sample height", values, show)
        for name in (*HORIZONTAL, VERTICAL):
            field = document["levels"][name]
            binary32(document, name, [*field["min"], *field["max"], *(sample[name] for sample in values.values())], show)
    relative = sum(Fraction(str(value)) for value in rule["levels"]["operations"].values()) * density_pair.EPSILON
    for name in HORIZONTAL:
        pairs = zip(*(density_pair.levels(document, name, count, show) for document in (original, candidate)), strict=True)
        for k, (a, b) in enumerate(pairs):
            bound = 0 if k in (0, count - 1) else relative * abs(a)  # The end levels are copies of the source.
            show(abs(b - a) <= bound, f"{name} of the stored level {heights[k]} m: original {float(a)}, "
                                      f"candidate {float(b)}, registered rounding {float(bound):.3g}")
    for document, values in zip((original, candidate), samples, strict=True):
        density_pair.compare_samples(rule, document, values, count - 1, show, HORIZONTAL)
        vertical = [*density_pair.levels(document, VERTICAL, count, show), *(sample[VERTICAL] for sample in values.values())]
        show(all(value == 0 for value in vertical), f"{document['side']}: {VERTICAL} is not zero")
    return f"the wind of {count} stored levels and its samples differ by registered rounding only, NOT by equal bits"
