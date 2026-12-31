"""Rounding rule for air density and its vertical gradient in the evidence of #673 (#760).

FLEXPART 11.2 interpolates both in binary32, so its own density at one height has more than one bit pattern.
The pair therefore counts as equal if the candidate stores and samples the same levels with the same operations
and every difference is inside the rounding of these operations. The registration owns the rule and its origin.
This module applies it for ``field_evidence.py``. Requirements: docs/input-field-evidence.md.

* Levels: candidate against original. The bound of a gradient follows from the density bound of its two nodes.
* Samples: each program against the exact interpolation of its OWN stored levels.

The rule serves two checks. The vertical one covers all heights up to the highest particle. The check of the candidate
fields covers the release height alone. There the original uses the same operations, which has its own registration.
"""

from fractions import Fraction
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RULE = "density_pair_rule"
RELEASE = "density_pair_release_rule"  # Extends the scope of RULE to the release height. It holds no number.
FIXED_PATHS = {RULE: ROOT / "fixtures/corpus/density-pair-760-v1/registration.json",
               RELEASE: ROOT / "fixtures/corpus/density-pair-release-760-v1/registration.json"}
EPSILON = Fraction(1, 2**23)
DENSITY, GRADIENT = QUANTITIES = ("air_density_kg_m3", "density_gradient_kg_m4")


def levels(document, name, count, show):
    """The first ``count`` stored values. Each must be the only value of its level."""
    field = document["levels"][name]
    low, high = field["min"][:count], field["max"][:count]
    show(all(map(math.isfinite, low + high)), f"{document['side']}: {name} has a level that is not finite")
    show(low == high, f"{document['side']}: {name} is not uniform")
    show(name != DENSITY or min(low) > 0, f"{document['side']}: a density is not positive")
    return [Fraction(value) for value in low]


def compare_levels(rule, original, candidate, last, show):
    """Stored levels 0 to ``last`` of both programs."""
    heights = [Fraction(z) for z in original["model_heights_m"]]
    top = len(heights) - 1
    count = min(last + 1, top) + 1  # The difference quotient at the last level also reads the level above it.
    density, gradient = (levels(original, name, count, show) for name in QUANTITIES)
    others = [levels(candidate, name, last + 1, show) for name in QUANTITIES]
    relative, own = (Fraction(str(rule["levels"][name][key]))
                     for name, key in (("density", "relative"), ("gradient", "own_relative")))
    for k in range(last + 1):
        middle = min(k, top - 1)  # The top has the gradient of the level below.
        lower, upper = max(middle, 1) - 1, middle + 1
        bounds = (relative * density[k], relative * (density[upper] + density[lower]) / (heights[upper] - heights[lower])
                  + own * abs(gradient[k]))
        for name, a, b, bound in zip(QUANTITIES, (density[k], gradient[k]), (others[0][k], others[1][k]), bounds):
            show(abs(b - a) <= bound, f"{name} of the stored level {float(heights[k])} m: original {float(a)}, "
                                      f"candidate {float(b)}, registered rounding {float(bound):.3g}")


def compare_samples(rule, document, samples, last, show, quantities=QUANTITIES):
    """Samples of one program against its own stored levels. ``surface_wind_rule.py`` uses it for the wind."""
    side = document["side"]
    operations = Fraction(str(rule["samples"]["operations"][side]))
    heights = [Fraction(z) for z in document["model_heights_m"][:last + 1]]
    for name in quantities:
        stored = levels(document, name, last + 1, show)
        for z, sample in sorted(samples.items()):
            show(math.isfinite(sample[name]), f"{side}: {name} at {z} m is not finite")
            upper = next(k for k in range(1, last + 1) if heights[k] >= z)
            weight = (Fraction(z) - heights[upper - 1]) / (heights[upper] - heights[upper - 1])
            parts = (1 - weight) * stored[upper - 1], weight * stored[upper]
            bound = operations * EPSILON * sum(map(abs, parts))
            show(abs(Fraction(sample[name]) - sum(parts)) <= bound,
                 f"{side}: {name} at {z} m is {sample[name]}, its own levels give {float(sum(parts))}, "
                 f"registered rounding {float(bound):.3g}")


def check(rule, original, candidate, samples, top, show):
    """Apply the rule up to ``top`` [m]. ``samples`` holds the samples of both programs by height, original first."""
    heights = original["model_heights_m"]
    show(heights == candidate["model_heights_m"], "the density rule needs the same stored heights in both programs")
    show(heights[0] == 0 and heights[-1] >= top, "the stored heights do not reach from the ground to the highest particle")
    last = max(1, next(k for k, z in enumerate(heights) if z >= top))
    compare_levels(rule, original, candidate, last, show)
    for document, values in zip((original, candidate), samples):
        compare_samples(rule, document, values, last, show)
    return f"the density pair of {last + 1} stored levels and its samples differ by registered rounding only, NOT by equal bits"
