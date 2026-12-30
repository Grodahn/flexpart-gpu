#!/usr/bin/env python3
"""Device rule of the GPU derivation of u*, 1/L, mixing height and w* (#667).

The rule was committed before the first device value. It bounds the difference that rounding can cause
between ``pbl_derivation.wgsl`` and the original words of section P in ``convective-pbl-63-v1``. Each
operation has the accuracy that WGSL documents for the device and that IEEE 754 or the C library gives
for the original. ``check`` derives all numbers again; ``write`` evaluates them for the rule in the document.
"""

import argparse
import json
import math
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import convective_pbl as pbl  # noqa: E402

DOCUMENT = pbl.FIXTURE / "device-registration-667.json"
UNIT = 2.0 ** -23
R_AIR, GA, CPA, KARMAN = 287.05, 9.81, 1004.6, 0.4
SERIES_LIMIT = 0.1


class Bounded:
    """A value and the largest difference between its device and its original evaluation."""

    rule = None        # epsilons of the registration, both evaluations together

    def __init__(self, value, error=0.0):
        self.v, self.e = float(value), float(error)

    @classmethod
    def constant(cls, value):
        """Rounded once by each side, possibly after another constant expression."""
        return cls(value, cls.rule["constant"] * UNIT * abs(value))

    def rounded(self, name):
        return Bounded(self.v, self.e + self.rule[name] * UNIT * (abs(self.v) + self.e))

    def __add__(self, other):
        other = bounded(other)
        return Bounded(self.v + other.v, self.e + other.e).rounded("addition")

    def __sub__(self, other):
        other = bounded(other)
        return Bounded(self.v - other.v, self.e + other.e).rounded("addition")

    def __mul__(self, other):
        other = bounded(other)
        error = abs(self.v) * other.e + abs(other.v) * self.e + self.e * other.e
        return Bounded(self.v * other.v, error).rounded("multiplication")

    def __truediv__(self, other):
        other = bounded(other)
        value, least = self.v / other.v, abs(other.v) - other.e
        pbl.require(least > 0, "a divisor can be zero")
        return Bounded(value, (self.e + abs(value) * other.e) / least).rounded("division")

    __radd__ = __add__
    __rmul__ = __mul__

    def __rsub__(self, other): return bounded(other) - self
    def __rtruediv__(self, other): return bounded(other) / self
    def __neg__(self): return Bounded(-self.v, self.e)
    def __abs__(self): return Bounded(abs(self.v), self.e)


def bounded(value):
    return value if isinstance(value, Bounded) else Bounded(value)


def larger(a, b):
    a, b = bounded(a), bounded(b)
    return Bounded(max(a.v, b.v), max(a.e, b.e))


def smaller(a, b):
    return -larger(-bounded(a), -bounded(b))


def root(x):
    if x.v == 0:
        return Bounded(0.0)
    value = math.sqrt(x.v)
    return Bounded(value, x.e / (value + math.sqrt(x.v - x.e))).rounded("square_root")


def device_log2_error(x):
    """WGSL: 2^-21 absolute in [0.5, 2], otherwise 3 ULP."""
    return 2.0 ** -21 if 0.5 <= x <= 2 else 3 * UNIT * abs(math.log2(x))


def logarithm(x):
    value = math.log(x.v)
    device = 2.0 ** -21 if 0.5 <= x.v <= 2 else 3 * UNIT * abs(value)
    return Bounded(value, x.e / (x.v - x.e) + device + x.rule["library"] * UNIT * abs(value))


def exponential(base, x):
    """base**x as WGSL inherits it: exp2(x * log2(base)); the C library rounds once."""
    base, x = bounded(base), bounded(x)
    value, scale = base.v ** x.v, math.log2(base.v)
    argument = x.v * scale
    inner = (abs(x.v) * (base.e / (base.v - base.e) / math.log(2) + device_log2_error(base.v))
             + x.e * abs(scale) + base.rule["multiplication"] * UNIT * abs(argument))
    relative = math.expm1(math.log(2) * inner) + (3 + 2 * abs(argument) + base.rule["library"]) * UNIT
    return Bounded(value, value * relative)


def series_factor(s):
    """ln((1+s)/(1-s)) / (2s), and the relative device error of its evaluation, in epsilons."""
    if s == 0:
        return 1.0, 2.0
    factor = math.log((1 + s) / (1 - s)) / (2 * s)
    if abs(s) <= SERIES_LIMIT:
        return factor, 2.0 + 10.0 * s * s      # one addition, one product, and s*s with three errors of s
    # log((1+s)/(1-s)) with its quotient, then a division by 2s.
    return factor, (2.0 ** -21 / UNIT + 4.5 + 9.0) / abs(2 * s * factor) + 3.5


def logarithm_of_quotient(a, b):
    """ln(a/b): a series on the device, the logarithm of a rounded quotient in the original."""
    s = (a.v - b.v) / (a.v + b.v)
    factor, device = series_factor(s)
    value = 2 * s * factor
    original = 0.5 + a.rule["library"] * abs(value)
    # a-b, a+b, their quotient and two products.
    return Bounded(value, a.e / (a.v - a.e) + b.e / (b.v - b.e)
                   + UNIT * ((1 + 1 + 2.5 + 2 + device) * abs(value) + original))


def mean_temperature(a, b):
    """(a-b)/ln(a/b): one formula for all differences on the device, two branches in the original."""
    difference = a.v - b.v
    s = difference / (a.v + b.v)
    factor, device = series_factor(s)
    value = 0.5 * (a.v + b.v) / factor
    propagated = 0.55 * (a.e + b.e)            # the partial derivatives lie next to 0.5
    decided("mean temperature branch", abs(difference) - 0.2, a.e + b.e)
    if abs(difference) > 0.2:
        original = 0.5 / abs(math.log(a.v / b.v)) + a.rule["library"] + 1.0
        return Bounded(value, propagated + UNIT * value * (4.5 + device + original))
    # The original takes the temperature of the upper level for the mean.
    return Bounded(a.v, a.e)


MARGINS = {}


def decided(kind, distance, error):
    """Record how far a comparison is from its bound, in units of the largest difference."""
    margin = abs(distance) / error if error > 0 else math.inf
    MARGINS[kind] = min(MARGINS.get(kind, math.inf), margin)
    return choose(distance > 0, margin)


class Path:
    """The outcomes of the comparisons that rounding can change, in their order.

    ``registered_cases`` allows none, so it does not use this. ``paths`` follows both outcomes of each.
    """

    forced, taken = None, []


def choose(holds, margin):
    if Path.forced is None or margin > 1:
        return holds
    position = len(Path.taken)
    outcome = Path.forced[position] if position < len(Path.forced) else holds
    Path.taken.append(outcome)
    return outcome


def paths(case, levels):
    """Every result that rounding admits, as pairs of selection and values, or None without a stable layer."""
    results, pending = [], [[]]
    while pending:
        Path.forced, Path.taken = pending.pop(), []
        try:
            result = derivation(case, levels)
            start, taken = len(Path.forced), Path.taken
        finally:
            Path.forced = None
        pending += [taken[:i] + [not taken[i]] for i in range(start, len(taken))]
        key = result and (result[0], [(value.v, value.e) for value in result[1]])
        if key not in results:
            results.append(key)
        pbl.require(len(results) + len(pending) <= 256, "too many admissible results")
    return results


def vapour_pressure(t):
    y = 373.16 / t
    a = Bounded.constant(-7.90298) * (y - 1.0) + Bounded.constant(5.02808) * Bounded.constant(0.43429) * logarithm(y)
    c = (1.0 - 1.0 / y) * Bounded.constant(11.344)
    c = Bounded.constant(-1.3816) * (exponential(10.0, c) - 1.0) / 1.0e7
    d = (1.0 - y) * Bounded.constant(3.49149)
    d = Bounded.constant(8.1328) * (exponential(10.0, d) - 1.0) / 1.0e3
    return Bounded.constant(101324.6) * exponential(10.0, a + c + d)


def richardson(theta, reference, z, wind, lowest, friction):
    du, dv = wind[0] - lowest[0], wind[1] - lowest[1]
    shear = larger(du * du + dv * dv + friction, Bounded.constant(0.1))
    return Bounded.constant(GA) / reference * (theta - reference) * (z - 2.0) / shear


def derivation(case, levels):
    """The rules of ``convective_pbl.column`` with bounds. The caller compares the selection with the replay."""
    ps, t2, td2, stress, flux, _, t, q, u, v = case
    a, b = levels
    kappa, constant = Bounded.constant(R_AIR / CPA), Bounded.constant(R_AIR / GA)
    ps, t2, flux = map(Bounded, (ps, t2, flux))
    # The device forms the magnitude from its components, as registered in zero-surface-stress-649-v1.
    stress = Bounded(stress, 7.0 * UNIT * stress)
    tv2 = t2 * (1.0 + Bounded.constant(0.378) * vapour_pressure(Bounded(td2)) / ps)
    density = ps / (Bounded.constant(R_AIR) * tv2)
    ustar = larger(root(stress / density), Bounded.constant(1.0e-8))
    pressure = [ps] + [Bounded(x) + Bounded(y) * ps for x, y in zip(a[1:], b[1:])]
    potential = [exponential(100000.0 / p, kappa) for p in pressure]
    # The original forms this pressure from the two half levels; one more sum and product.
    theta1 = Bounded(t[1]) * exponential(100000.0 / Bounded(pressure[1].v, 2 * pressure[1].e), kappa)
    thetastar = flux / (density * Bounded.constant(CPA) * ustar)
    if decided("scale temperature", abs(thetastar.v) - 1.0e-10, thetastar.e):
        length = theta1 * (ustar * ustar) / (Bounded.constant(KARMAN) * Bounded.constant(GA) * thetastar)
    else:
        length = Bounded(9999.0)
    inverse = 1.0 / larger(smaller(length, 9999.0), -9999.0)

    virtual = [tv2] + [Bounded(x) * (1.0 + Bounded.constant(0.608) * Bounded(y)) for x, y in zip(t[1:], q[1:])]
    theta = [tv2 * potential[0]] + [x * y for x, y in zip(virtual[1:], potential[1:])]
    height = [Bounded(2.0)]
    for k in range(1, len(t)):
        step = constant * logarithm_of_quotient(pressure[k - 1], pressure[k]) * mean_temperature(virtual[k], virtual[k - 1])
        height.append(height[-1] + step)
    winds = [(Bounded(x), Bounded(y)) for x, y in zip(u, v)]
    friction = 100.0 * (ustar * ustar)
    excess, wstar = Bounded(0.0), Bounded(0.0)
    for iteration in range(1, 4):
        reference = theta[0] + excess
        below = reference
        for k in range(1, len(t)):
            ri = richardson(theta[k], reference, height[k], winds[k], winds[1], friction)
            critical, stable = ri.v > 0.25, below.v < theta[k].v
            if critical or abs(ri.v - 0.25) <= ri.e:
                margins = [abs(ri.v - 0.25) / ri.e, abs(theta[k].v - below.v) / (theta[k].e + below.e)]
                # Both conditions select the level; one that clearly fails is enough to pass on.
                failed = [m for m, holds in zip(margins, (critical, stable)) if not holds]
                kind = "level"
                margin = max(failed) if failed else min(margins)
                MARGINS[kind] = min(MARGINS.get(kind, math.inf), margin)
                selected = choose(critical and stable, margin)
            else:
                selected = False
            if selected:
                break
            below = theta[k]
        else:
            return None
        if k == len(t) - 1:
            return None
        previous = reference if k == 1 else theta[k - 1]
        for i in range(1, 21):
            part = Bounded(i) / 20.0
            at = [low + part * (high - low) for low, high in
                  ((height[k - 1], height[k]), (winds[k - 1][0], winds[k][0]), (winds[k - 1][1], winds[k][1]),
                   (previous, theta[k]))]
            ri = richardson(at[3], reference, at[0], at[1:3], winds[1], friction)
            if decided("sublevel", ri.v - 0.25, ri.e):
                break
        if flux.v >= 0:
            break
        product = -at[0] * Bounded.constant(GA) / reference * flux / Bounded.constant(CPA)
        wstar = exponential(product, Bounded.constant(0.333))
        excess = Bounded.constant(-8.5) * flux / Bounded.constant(CPA) / wstar
    limited = smaller(4500.0, larger(100.0, at[0]))
    distance = min(abs(at[0].v - 100.0), abs(at[0].v - 4500.0))
    if decided("height limit", distance, at[0].e) and limited.v != at[0].v and distance > at[0].e:
        limited = Bounded(limited.v)               # certainly outside, so both sides give the limit
    return {"level": k, "sublevel": i, "iterations": iteration}, (ustar, inverse, wstar, limited)


def registered_cases(rule):
    registration = pbl.load(pbl.FIXTURE / "registration.json")
    Bounded.rule = rule
    lines = (pbl.FIXTURE / "input.txt").read_text().splitlines()
    pbl.require(lines[0].split()[0] == "P", "section P comes first")
    count = int(lines[0].split()[1])
    numbers = lambda line: [pbl.f32(float(word)) for word in line.split()]  # noqa: E731
    levels = numbers(lines[2]), numbers(lines[3])
    original = [line.split()[2:] for line in (pbl.FIXTURE / "output.txt").read_text().splitlines()
                if line.split()[0] == "P"]
    cases = {}
    for index, name in zip(range(count), registration["columns"]["cases"], strict=True):
        block = [numbers(line) for line in lines[4 + 5 * index:9 + 5 * index]]
        if block[0][5] != 0:
            continue                       # orography excess is an unsupported state
        MARGINS.clear()
        selection, values = derivation((*block[0], *block[1:]), levels)
        words = [struct.unpack(">f", bytes.fromhex(word))[0] for word in original[index]]
        for value, word in zip(values, words):
            pbl.require(abs(value.v - word) <= value.e, f"{name}: {value.v} for the original {word}")
        pbl.require(min(MARGINS.values()) > 1, f"{name}: rounding can change a decision")
        cases[name] = {"column": index, **selection, "bounds": [rounded_up(value.e) for value in values],
                       "smallest_margin": float(f"{min(MARGINS.values()):.2g}")}
        CONTROL_INPUTS[name] = (block, levels, words)
    return cases


CONTROL_INPUTS = {}
CONTROLS = ("wstar_from_limited_height", "no_excess_temperature", "layer_may_be_unstable", "no_friction_in_shear",
            "wstar_with_density")


def rounded_up(value):
    """Four digits, not below the value, so that the committed numbers do not depend on the platform."""
    return float(f"{value * 1.0005:.3e}")


def meets_rule(original, candidate, bounds):
    return all(abs(a - b) <= bound for a, b, bound in zip(original, candidate, bounds, strict=True))


def accepted_controls(cases):
    """The wrong rules of the registration of #63 that this rule accepts in every case."""
    def accepted(wrong, name):
        block, (a, b), words = CONTROL_INPUTS[name]
        single = [[pbl.Single(x) for x in row] for row in (*block, a, b)]
        values = pbl.column((*single[0], *single[1:5]), (single[5], single[6]), False, wrong)
        return values is not None and meets_rule(words, values, cases[name]["bounds"])

    pbl.require(all(accepted(None, name) for name in cases), "the rule refuses the replay in binary32")
    return [wrong for wrong in CONTROLS if all(accepted(wrong, name) for name in cases)]


def document():
    """The hand-written rule with its evaluated cases, one line for each case."""
    committed = pbl.load(DOCUMENT)
    cases = registered_cases(committed["epsilons"])
    pbl.require(accepted_controls(cases) == [], "the rule accepts a wrong derivation")
    lines = ",\n".join(f"    {json.dumps(name)}: {json.dumps(case)}" for name, case in cases.items())
    head = json.dumps({key: value for key, value in committed.items() if key != "cases"}, indent=2)
    return head.removesuffix("\n}") + ',\n  "cases": {\n' + lines + "\n  }\n}\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("write", "check"))
    text = document()
    if parser.parse_args().action == "write":
        DOCUMENT.write_bytes(text.encode())
    elif DOCUMENT.read_bytes() != text.encode():
        print("device rule of #667: the committed numbers do not reproduce", file=sys.stderr)
        return 1
    print("device rule of #667: the committed numbers reproduce")
    return 0


if __name__ == "__main__":
    sys.exit(main())
