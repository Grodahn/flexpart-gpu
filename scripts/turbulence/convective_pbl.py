#!/usr/bin/env python3
"""Inputs, record, replay and offline check of the original unstable and convective PBL routines (#63).

``inputs`` writes the driver input of the registration. ``record`` keeps two equal original runs.
``report`` and ``check`` replay the documented 11.2 rules in binary32 and compare each word.
``docs/research/convective-pbl-63.md`` describes the rules and names the source lines.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures/turbulence/convective-pbl-63-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("convective_oracle.f90", "convective_oracle.sh")]
SECTIONS = {"P": "columns", "F": "flux profile", "C": "closure", "R": "new velocity", "I": "release",
            "T": "turbulence step", "A": "local time step", "O": "options"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_bytes())


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------- binary32 arithmetic

ROUNDING = True       # False: the same rules in binary64, only to measure how much rounding changes a result


def f32(value):
    if not ROUNDING:
        return float(value)
    try:
        return struct.unpack("<f", struct.pack("<f", value))[0]
    except OverflowError:
        return math.copysign(math.inf, value)


class Single(float):
    """A binary32 number (with ROUNDING): each operation rounds its exact or binary64 result once more."""

    def __new__(cls, value):
        return super().__new__(cls, f32(float(value)))

    def __add__(self, other): return Single(float(self) + f32(other))
    def __radd__(self, other): return Single(f32(other) + float(self))
    def __sub__(self, other): return Single(float(self) - f32(other))
    def __rsub__(self, other): return Single(f32(other) - float(self))
    def __mul__(self, other): return Single(float(self) * f32(other))
    def __rmul__(self, other): return Single(f32(other) * float(self))
    def __truediv__(self, other): return Single(quotient(float(self), f32(other)))
    def __rtruediv__(self, other): return Single(quotient(f32(other), float(self)))
    def __neg__(self): return Single(-float(self))
    def __abs__(self): return Single(abs(float(self)))
    def __pow__(self, other): return Single(power(float(self), f32(other)))


def quotient(a, b):
    if b != 0:
        return a / b
    if a == 0 or math.isnan(a):
        return math.nan
    return math.copysign(math.inf, a) * math.copysign(1.0, b)


def power(a, b):
    if math.isnan(a):
        return math.nan
    if a == 0 and b < 0:
        return math.inf
    if a < 0 and b != int(b):
        return math.nan
    try:
        return a ** b
    except OverflowError:
        return math.inf


def apply(function, x):
    if math.isnan(x):
        return Single(math.nan)
    try:
        return Single(function(float(x)))
    except OverflowError:
        return Single(math.inf)
    except ValueError:                    # logarithm or root outside its range
        return Single(-math.inf if x == 0 and function is not math.sqrt else math.nan)


def exp(x): return apply(math.exp, x)
def sin(x): return apply(math.sin, x)
def log(x): return apply(math.log, x)
def log10(x): return apply(math.log10, x)
def sqrt(x): return apply(math.sqrt, x)
def erf(x): return apply(math.erf, x)
def square(x): return x * x
def cube(x): return x * x * x


def largest(a, b): return b if b > a else a      # the original keeps its lower limit for a NaN b
def smallest(a, b): return a if a < b else b


# ---------------------------------------------------------------- the documented 11.2 rules
# ``wrong`` names one negative control. Every other name leaves the rule of the original.

PI, R_AIR, GA, CPA, KARMAN = map(Single, (3.14159265, 287.05, 9.81, 1004.6, 0.4))


def vapour_pressure(t):
    """qvsat_mod::ew (149-206)."""
    y = 373.16 / t
    a = Single(-7.90298) * (y - 1.0) + (Single(5.02808) * 0.43429 * log(y))
    c = (1.0 - (1.0 / y)) * 11.344
    c = Single(-1.3816) * (Single(-1.0) + Single(10.0) ** c) / 1.0e7
    d = (1.0 - y) * 3.49149
    d = Single(8.1328) * (Single(-1.0) + Single(10.0) ** d) / 1.0e3
    return 101324.6 * (Single(10.0) ** (a + c + d))


def column(case, levels, orography, wrong=None):
    """getfields_mod::calcpar (975-1050) with scalev, obukhov and richardson, ECMWF branch."""
    ps, tt2, td2, stress, flux, excess_orography, t, q, u, v = case
    a, b = levels
    kappa = R_AIR / CPA
    vapour = vapour_pressure(td2)
    tv2 = tt2 * (1.0 + Single(0.378) * vapour / ps)
    rho = ps / (R_AIR * tv2)
    ustar = largest(sqrt(abs(stress) / rho), Single(1.0e-8))
    pressure1 = (Single(0.0) + 0.0) * 0.5 + (Single(1.0) + (2.0 * b[1] - 1.0)) * 0.5 * ps
    theta1 = t[1] * (100000.0 / pressure1) ** kappa
    thetastar = flux / (rho * CPA * ustar)
    length = theta1 * square(ustar) / (KARMAN * GA * thetastar) if abs(thetastar) > Single(1.0e-10) else Single(9999.0)
    length = largest(smallest(length, Single(9999.0)), Single(-9999.0))
    oli = 1.0 / length

    excess = Single(0.0)
    for _ in range(1 if wrong == "no_excess_temperature" else 3):
        pold, tvold, zold, zref = ps, tt2 * (1.0 + Single(0.378) * vapour / ps), Single(2.0), Single(2.0)
        thetaref = tvold * (100000.0 / pold) ** kappa + excess
        thetaold = thetaref
        friction = Single(0.0) if wrong == "no_friction_in_shear" else Single(100.0) * square(ustar)
        for k in range(1, len(t)):
            pint = a[k] + b[k] * ps
            tv = t[k] * (1.0 + Single(0.608) * q[k])
            if abs(tv - tvold) > Single(0.2):
                z = zold + R_AIR / GA * log(pold / pint) * (tv - tvold) / log(tv / tvold)
            else:
                z = zold + R_AIR / GA * log(pold / pint) * tv
            theta = tv * (100000.0 / pint) ** kappa
            ri = GA / thetaref * (theta - thetaref) * (z - zref) / largest(
                square(u[k] - u[1]) + square(v[k] - v[1]) + friction, Single(0.1))
            if ri > 0.25 and (thetaold < theta or wrong == "layer_may_be_unstable"):
                break
            tvold, pold, thetaold, zold = tv, pint, theta, z
        else:
            return None
        if k == len(t) - 1:                       # the original refuses the last level too
            return None
        z1, below = zold, thetaold
        for i in range(1, 21):
            part = Single(i) / 20.0
            zl = zold + part * (z - zold)
            ul = u[k - 1] + part * (u[k] - u[k - 1])
            vl = v[k - 1] + part * (v[k] - v[k - 1])
            above = thetaold + part * (theta - thetaold)
            ril = GA / thetaref * (above - thetaref) * (zl - zref) / largest(
                square(ul - u[1]) + square(vl - v[1]) + friction, Single(0.1))
            z2 = zl
            if ril > 0.25 or i == 20:
                break
            z1, below = zl, above
        height = zl
        stability = GA / (0.5 * (below + above)) * (above - below) / (z2 - z1)
        kinetic = Single(9999.0) if stability <= 0 else sqrt(square(ul) + square(vl)) / sqrt(stability) * 2.0
        if flux >= 0:
            wstar = Single(0.0)
            break
        mixed = largest(Single(100.0), smallest(Single(4500.0), height)) if wrong == "wstar_from_limited_height" else height
        product = -mixed * GA / thetaref * flux / CPA
        wstar = (product / rho if wrong == "wstar_with_density" else product) ** 0.333
        excess = Single(-8.5) * flux / CPA / wstar
    if orography:
        height = height + (excess_orography if wrong == "excess_beyond_kinetic_limit" else smallest(excess_orography, kinetic))
    height = smallest(Single(4500.0), largest(Single(100.0), height))
    return ustar, oli, wstar, height


def psim(z, length):
    """pbl_profile_mod::psim (66-94)."""
    zeta = z / length
    if zeta > 0:
        return Single(-4.7) * zeta
    x = (1.0 - Single(15.0) * zeta) ** 0.25
    return log(square((1.0 + x) * 0.5) * ((1.0 + square(x)) * 0.5)) - 2.0 * apply(math.atan, x) + PI * 0.5


def psih(z, length):
    """pbl_profile_mod::psih (11-64); its guard against |L| < 1e-20 is not reached here."""
    zeta = z / length
    if zeta > 0:
        b, c, d = Single(0.667), Single(5.0), Single(0.35)
        return -((1.0 + Single(0.667) * zeta) ** 1.5) - b * (zeta - c / d) * exp(-d * zeta) - b * c / d + 1.0
    x = (1.0 - Single(16.0) * zeta) ** 0.25
    return 2.0 * log((1.0 + x * x) * 0.5)


def flux_profile(case, wrong=None):
    """pbl_profile_mod::pbl_profile (96-215): stress and heat flux without flux records."""
    ps, td2, z1, t2, t1, wind10, wind1 = case
    rho = ps / (R_AIR * (t2 * (1.0 + Single(0.378) * vapour_pressure(td2) / ps)))
    shear = wind1 - wind10
    if shear <= Single(0.001):
        return Single(0.01) * Single(0.01) * rho, Single(0.0)
    warming = t1 - t2 + Single(0.0098) * (z1 - 2.0)

    def friction(length):
        return KARMAN * shear / (log(z1 * 0.1) - psim(z1, length) + psim(Single(10.0), length))

    def scale(length):
        return KARMAN * warming / 0.74 / (log(z1 * 0.5) - psih(z1, length) + psih(Single(2.0), length))

    if abs(warming) <= Single(0.03) or wrong == "neutral_profile":
        ustar = friction(Single(9999.0))
        return ustar * ustar * rho, Single(0.0)
    mean = 0.5 * (t2 + t1)
    critical = Single(0.0219) * mean * (z1 - 2.0) * square(shear) / (warming * square(z1 - 10.0))
    if warming > 0 and critical <= 1:
        ustar, thetastar = friction(Single(50.0)), scale(Single(50.0))
        return ustar * ustar * rho, rho * CPA * ustar * thetastar
    length = Single(9999.0)
    for _ in range(10):
        previous = length
        ustar, thetastar = friction(length), scale(length)
        length = mean * square(ustar) / (GA * KARMAN * thetastar)
        if abs((length - previous) / previous) < Single(0.01):
            break
    return ustar * ustar * rho, rho * CPA * ustar * thetastar


def hanna(state, z, zeta, short=False):
    """turbulence_mod::hanna (241-384) and hanna_short (525-625): sigw, dsigwdz, tlw."""
    ustar, wstar, length, h = state
    if h / abs(length) < 1:
        ustar = largest(Single(1.0e-4), ustar)
        if short:
            sigw = Single(1.3) * exp(Single(-2.0e-4) * z / ustar)
            slope = Single(-2.0e-4) * sigw
            sigw = sigw * ustar + 1.0e-2
            tlw = 0.5 * z / sigw / (1.0 + Single(1.5e-3) * z / ustar)
        else:
            corr = z / ustar
            sigw = Single(1.3) * ustar * exp(Single(-2.0e-4) * corr)
            slope = Single(-2.0e-4) * sigw
            sigw = sigw + 1.0e-2
            tlw = 0.5 * z / sigw / (1.0 + Single(1.5e-3) * corr)
    elif length < 0:
        sigw = sqrt(Single(1.2) * square(wstar) * (1.0 - Single(0.9) * zeta) * zeta ** 0.66666
                    + (Single(1.8) - Single(1.4) * zeta) * square(ustar)) + 1.0e-2
        slope = 0.5 / sigw / h * (Single(-1.4) * square(ustar) + square(wstar) * (
            Single(0.8) * largest(zeta, Single(1.0e-3)) ** -0.33333 - Single(1.8) * zeta ** 0.66666))
        if z < abs(length):
            tlw = Single(0.1) * z / (sigw * (Single(0.55) - Single(0.38) * abs(z / length)))
        elif zeta < Single(0.1):
            tlw = Single(0.59) * z / sigw
        else:
            tlw = Single(0.15) * h / sigw * (1.0 - exp(Single(-5.0) * zeta))
    else:
        sigw = Single(1.0e-2) + Single(1.3) * ustar * (1.0 - zeta)
        slope = Single(-1.3) * ustar / h
        tlw = Single(0.1) * h / sigw * zeta ** 0.8
    return sigw, slope if slope != 0 else Single(1.0e-10), largest(Single(30.0), tlw)


def transition(h, length):
    ratio = -h / length
    return sin((ratio + 10.0) / 10.0 * PI) * 0.5 + 0.5 if ratio < 15 else Single(1.0)


def plumes(state, z, sigw, wrong=None):
    """Weights and standard deviations of up- and downdraft and their mean factor (cbl_mod.f90:276-306)."""
    _, wstar, length, h = state
    z = z / h
    factor = Single(1.0) if wrong == "no_transition" else transition(h, length)
    w2 = sigw * sigw
    w3 = (Single(1.2) * z * ((1.0 - z) ** 1.5) + 1.0e-6) * cube(wstar) * factor
    skew = w3 / (w2 ** 1.5)
    m = Single(0.66667) * skew ** 0.333333333333333
    m2 = m * m
    r = (1.0 + m2) ** 3.0 * (skew * skew) / (square(3.0 + m2) * m2)
    up = 0.5 * (1.0 - r ** 0.5 / (4.0 + r) ** 0.5)
    down = 1.0 - up
    return up, sigw * (down / (up * (1.0 + m2))) ** 0.5, sigw * (up / (down * (1.0 + m2))) ** 0.5, m


def closure(state, z, w, profile, density, gradient, direction, wrong=None):
    """cbl_mod::cbl (13-224): ptot, Q, Phi, drift, diffusion and the flag of a velocity outside both plumes."""
    _, wstar, length, h = state
    sigw, slope, tlw = profile
    c0 = Single(3.0)
    z = z / h
    factor = Single(1.0) if wrong == "no_transition" else transition(h, length)
    w2, dw2 = sigw * sigw, 2.0 * sigw * slope
    alfa = 2.0 * w2 / (c0 * tlw)
    w = direction * w
    w3 = (Single(1.2) * z * ((1.0 - z) ** 1.5) + 1.0e-6) * cube(wstar) * factor
    dw3 = Single(1.2) * ((1.0 - z) ** 1.5 + z * 1.5 * (1.0 - z) ** 0.5 * -1.0) * cube(wstar) * (1.0 / h) * factor
    skew = w3 / w2 ** 1.5
    skew2 = skew * skew
    dskew = (dw3 * w2 ** 1.5 - w3 * 1.5 * w2 ** 0.5 * dw2) / cube(w2)
    radw2 = w2 ** 0.5
    dradw2 = 0.5 * w2 ** -0.5 * dw2
    m = Single(0.66667) * root3(skew)
    m2 = m * m
    if skew != 0:
        dm = Single(0.66667) * (Single(1.0) / 3.0) * root3(skew ** -2.0) * dskew
        r = (1.0 + m2) ** 3.0 * skew2 / (square(3.0 + m2) * m2)
        x = (1.0 + m2) ** 1.5 * skew / ((3.0 + m2) * m)
        dr = ((3.0 * square(1.0 + m2) * (2.0 * m * dm) * skew2 + cube(1.0 + m2) * 2.0 * skew * dskew)
              * square(3.0 + m2) * m2
              - cube(1.0 + m2) * skew2 * (2.0 * (3.0 + m2) * (2.0 * m * dm) * m2 + square(3.0 + m2) * 2.0 * m * dm)
              ) / square(square(3.0 + m2) * m2)
        dx = ((1.5 * (1.0 + m2) ** 0.5 * (2.0 * m * dm) * skew + (1.0 + m2) ** 1.5 * dskew) * (3.0 + m2) * m
              - (1.0 + m2) ** 1.5 * skew * (3.0 * dm + 3.0 * m2 * dm)) / square((3.0 + m2) * m)
    else:
        dm = r = dr = x = dx = Single(0.0)
    up = 0.5 * (1.0 - x / (4.0 + r) ** 0.5)
    down = 1.0 - up
    dup = Single(-0.5) * (dx * (4.0 + r) ** 0.5 - 0.5 * x * (4.0 + r) ** -0.5 * dr) / (4.0 + r)
    ddown = -dup

    def plume(own, other, down_own, down_other):
        base = own * (1.0 + m2)
        deviation = radw2 * (other / base) ** 0.5
        change = dradw2 * (other / base) ** 0.5 + radw2 * (
            0.5 * (other / base) ** -0.5 * ((down_other * base - other * (down_own * (1.0 + m2) + own * 2.0 * m * dm)) / square(base)))
        return deviation, change, m * deviation, dm * deviation + m * change

    sa, dsa, wa, dwa = plume(up, down, dup, ddown)
    sb, dsb, wb, dwb = plume(down, up, ddown, dup)
    da, db = w - wa, w + wb
    flag = int(abs(da) > 6.0 * sa and abs(db) > 6.0 * sb)
    normal = Single(0.3989422804)
    pa = normal * (1.0 / sa) * exp(-(0.5 * square(da / sa)))
    pb = normal * (1.0 / sb) * exp(-(0.5 * square(db / sb)))
    ptot = density * up * pa + density * down * pb
    phi = (Single(-0.5) * (up * density * dwa + density * wa * dup + up * wa * gradient) * erf(da * 0.7071067812 / sa)
           + sa * (up * density * dsa * (w * w / (sa * sa) + 1.0) + sa * density * dup + sa * gradient * up
                   + up * w * density / (sa * sa) * (sa * dwa - wa * dsa)) * pa
           + 0.5 * (down * density * dwb + wb * density * ddown + wb * down * gradient) * erf(db * 0.7071067812 / sb)
           + sb * (down * density * dsb * (w * w / (sb * sb) + 1.0) + sb * density * ddown + sb * gradient * down
                   + down * w * density / (sb * sb) * (-sb * dwb + wb * dsb)) * pb)
    q = direction * (up * density * da / (sa * sa) * pa + down * density * db / (sb * sb) * pb)
    drift = 1.0 / ptot * (-(c0 / 2.0) * alfa * q + phi)
    return ptot, q, phi, drift, sqrt(c0 * alfa), flag


def root3(x):
    return Single(math.copysign(float(abs(x) ** 0.333333333), x)) if not math.isnan(x) else x


def new_velocity(state, z, sigw, w, noise, draw, direction, wrong=None):
    """cbl_mod::reinit_particle (237-330): same side as w, by rejection. Returns w and the last draw."""
    _, sa, sb, m = plumes(state, z, sigw, wrong)
    side = math.copysign(1.0, w) * direction
    draw += 1
    while True:
        eta = noise(draw)
        value = eta * sa + m * sa if side > 0 else eta * sb - m * sb
        if (value < 0 if side > 0 else value > 0):
            draw += 1
            continue
        return value * direction, draw


def release_velocity(state, z, sigw, uniform, normal, direction):
    """cbl_mod::init_cbl_vel (332-412): one plume by its weight, one normal number."""
    up, sa, sb, m = plumes(state, z, sigw)
    return direction * (normal * sa + m * sa if uniform <= up else normal * sb - m * sb)


def is_overflow(w):
    return math.isnan(w) or w - 1.0 == w


def turbulence(state, z, w, icbt, group, noise, wrong=None):
    """turbulence_mod::turbulence_pbl (89-184) without the horizontal part. Yields one tuple for each substep."""
    ustar, wstar, length, h = state
    dtf, density, gradient = map(Single, (group["dtf_s"], group["density"], group["gradient"]))
    direction, option = group["direction"], group["option"] == 1 and wrong != "option_ignored"
    profile = hanna(state, z, z / h)
    fixed = dtf / profile[2]
    ratio = -h / length
    skewed = ratio >= 5 if wrong == "threshold_included" else ratio > 5
    draw, resets = 3, 0
    for sub in range(1, group["substeps"] + 1):
        sigw, slope, tlw = profile
        sign = 1.0 if wrong == "no_sign" else float(icbt)
        noise_ratio = dtf / tlw if wrong == "refreshed_noise_scale" else fixed
        if fixed < 0.5 and option:
            draw += 1
            old = w
            if skewed:
                *_, drift, diffusion, flag = closure(state, z, w, profile, density, gradient, direction)
                w = (w + drift * dtf + diffusion * noise(draw) * sqrt(dtf)) * sign
                if flag or is_overflow(w):
                    w, draw = new_velocity(state, z, sigw, old, noise, draw, direction)
                    w = w * sign if wrong == "sign_in_reinit" else w
                    resets += 1
            else:
                quadratic = Single(0.0) if wrong == "gaussian_without_quadratic_term" else w * w / sigw * slope
                drift = -w / tlw + sigw * slope + quadratic + sigw * sigw / density * gradient
                w = (w + drift * dtf + sigw * noise(draw) * sqrt(2.0 * noise_ratio)) * sign
                if is_overflow(w):
                    draw += 1
                    w = sigw * noise(draw)
                    resets += 1
            delz = w * sigw * dtf if wrong == "normalized_displacement" else w * dtf
        else:
            eta = noise(3 + sub)
            if fixed < 0.5:
                w = ((1.0 - fixed) * w + eta * sqrt(2.0 * noise_ratio) + dtf * (slope + gradient / density * sigw)) * sign
            else:
                memory = exp(-fixed)
                w = (memory * w + eta * sqrt(1.0 - square(memory))
                     + tlw * (1.0 - memory) * (slope + gradient / density * sigw)) * sign
            delz = w * sigw * dtf
        if abs(delz) > h:
            delz = Single(math.fmod(delz, h))
        if delz < -z:
            icbt, new = -1, -z - delz
        elif delz > h - z:
            icbt, new = -1, -z - delz + 2.0 * h
        else:
            icbt, new = 1, z + delz
        counter = draw if option else 3 + sub + 1        # without the option the counter moves after the loop
        yield new, w, icbt, counter, resets, *profile
        profile = hanna(state, z, z / h, short=True)
        z = new


def next_step(option, w, tlw, sigw, slope, h, wrong=None):
    """advance_mod.f90:558-575 for CTL >= 0.1. The factor sigw also stands with CBLFLAG = 1."""
    speed = w if wrong == "physical_velocity_step" and option else w * sigw
    limit = smallest(smallest(tlw, h / largest(2.0 * abs(speed), Single(1.0e-5))), 0.5 / abs(slope))
    return max(int(limit * (Single(1.0) / 5.0)), 1)


def options(case, wrong=None):
    """readoptions_mod.f90:624-655 and 786-794."""
    option, control, fine_steps, sync = case[0], Single(case[1]), max(case[2], 1), case[3]
    if option == 1:
        switch, sync = True, min(sync, 1200)
        control = largest(control, Single(5.0))
        if fine_steps * control < 50 and wrong != "fixed_substeps":
            fine_steps = int(50.0 / control) + 1
    else:
        switch = control >= Single(0.1)
        fine_steps = fine_steps if switch else 1
    control = 1.0 / control
    method = int(control > 0)
    return switch, option, method, 1 if method else sync, sync, fine_steps, control, 1.0 / Single(fine_steps)


# ---------------------------------------------------------------- cases of the registration

def neighbour(value, step):
    bits = struct.unpack("<i", struct.pack("<f", value))[0]
    return Single(struct.unpack("<f", struct.pack("<i", bits + step))[0])


def regime(registration, name):
    """u*, w*, L and h of a registered state."""
    definition = registration["regimes"]
    ratio, side = definition["states"][name]
    h = Single(definition["h_m"])
    length = h / ratio
    require(float(h / length) == f32(ratio), f"{name}: L does not give the ratio")
    while side and (abs(h / length) <= abs(ratio) if side == "+" else abs(h / length) >= abs(ratio)):
        length = neighbour(length, -1 if side == "+" else 1)
    wstar = round(definition["ustar"] * (-ratio / 0.4) ** (1 / 3), 3) if ratio < 0 else 0.0
    return Single(definition["ustar"]), Single(wstar), length, h


def column_case(registration, case):
    definition = registration["columns"]
    temperature = [Single(round(theta * eta ** 0.2857, 2)) for theta, eta in zip(case["theta"], definition["eta"], strict=True)]
    temperature[0] = Single(case["t2"])
    vectors = [[Single(x) for x in case.get(key, definition[key])] for key in ("humidity", "wind_u", "wind_v")]
    scalars = [Single(x) for x in (definition["surface_pressure_pa"], case["t2"], case["td2"], case["stress"],
                                   case["flux"], case.get("excess", 0.0))]
    return *scalars, temperature, *vectors


def closure_cases(registration):
    """Rows of section C: state name, height, velocity, density, gradient, direction."""
    definition = registration["closure"]
    density, gradient = map(Single, definition["density"])

    def rows(states, zetas, speeds, rho, slope, direction):
        for name in states:
            for zeta in zetas:
                for w in speeds:
                    yield name, Single(zeta) * registration["regimes"]["h_m"], Single(w), rho, slope, direction

    speeds = definition["w_m_s"]
    yield from rows(definition["states"], definition["zeta"], speeds, density, gradient, 1)
    yield from rows(definition["backward"]["states"], definition["backward"]["zeta"], speeds, density, gradient, -1)
    for rho, slope in ((density, gradient), (density * 2.0, gradient * 2.0), (Single(1.0), gradient / density)):
        yield from rows(definition["scaled"]["states"], definition["scaled"]["zeta"], speeds, rho, slope, 1)
    outside = definition["outside"]
    yield from rows(outside["states"], outside["zeta"], outside["w_m_s"], density, gradient, 1)


def reinit_cases(registration):
    definition = registration["reinit"]
    for name in definition["states"]:
        for zeta in definition["zeta"]:
            for w in definition["w_m_s"]:
                for noise in definition["noise"].values():
                    for direction in definition["directions"]:
                        yield name, Single(zeta) * registration["regimes"]["h_m"], Single(w), [Single(x) for x in noise], direction


def release_cases(registration):
    definition = registration["release"]
    for name in definition["states"]:
        for zeta in definition["zeta"]:
            for seed in definition["seeds"]:
                for direction in definition["directions"]:
                    yield name, Single(zeta) * registration["regimes"]["h_m"], direction, seed


def turbulence_lanes(registration):
    for name in registration["regimes"]["states"]:
        for lane in registration["turbulence"]["lanes"]:
            yield name, Single(lane["zeta"]) * registration["regimes"]["h_m"], Single(lane["w"]), lane["icbt"], lane["purpose"]


def lane_noise(registration, step, lane):
    """The registered numbers, started at another place for each lane and step."""
    numbers = registration["turbulence"]["noise"]
    start = (5 * lane + 3 * step) % len(numbers)
    return [Single(x) for x in numbers[start:] + numbers[:start]]


def line(*values):
    return " ".join(str(v) if isinstance(v, (int, str)) else f"{float(v):.9g}" for v in values)


def expected_inputs(registration):
    definition = registration["columns"]
    zero = [Single(0.0)] * len(definition["eta"])

    def columns(cases, orography):
        rows = [line("P", len(cases)), line(len(zero), orography), line(*zero), line(*map(Single, definition["eta"]))]
        for case in cases:
            *scalars, t, q, u, v = column_case(registration, case)
            rows += [line(*scalars), line(*t), line(*q), line(*u), line(*v)]
        return rows

    rows = columns(list(definition["cases"].values()), 1)
    profile = list(registration["flux_profile"]["cases"].values())
    rows += [line("F", len(profile)), *(line(*map(Single, case)) for case in profile)]
    cases = list(closure_cases(registration))
    rows += [line("C", len(cases)), *(line(*regime(registration, name), *rest) for name, *rest in cases)]
    cases = list(reinit_cases(registration))
    rows.append(line("R", len(cases)))
    for name, z, w, noise, direction in cases:
        rows += [line(*regime(registration, name), z, w, direction, len(noise)), line(*noise)]
    cases = list(release_cases(registration))
    rows += [line("I", len(cases)), *(line(*regime(registration, name), *rest) for name, *rest in cases)]
    groups, lanes = registration["turbulence"]["groups"], list(turbulence_lanes(registration))
    rows.append(line("T", len(groups)))
    for group in groups:
        rows.append(line(group["id"], *(group[k] for k in ("option", "direction", "substeps", "steps", "dtf_s", "density", "gradient")),
                         len(lanes), len(registration["turbulence"]["noise"])))
        rows += [line(*regime(registration, name), *rest[:3]) for name, *rest in lanes]
        for step in range(group["steps"]):
            rows += [line(*lane_noise(registration, step, lane)) for lane in range(len(lanes))]
    local = registration["local_step"]
    state = [Single(local[key]) for key in ("ustar", "wstar", "obukhov_m", "h_m")]
    cases = [(option, *state, *map(Single, case), local["sync_s"], local["ifine"])
             for option in (0, 1) for case in local["cases"].values()]
    rows += [line("A", len(cases)), *(line(*case) for case in cases)]
    cases = list(registration["options"]["cases"].values())
    rows += [line("O", len(cases)), *(line(*case) for case in cases)]
    return {"input.txt": "\n".join(rows) + "\n",
            "failure-input.txt": "\n".join(columns([definition["failure"]], 0)) + "\n"}


# ---------------------------------------------------------------- comparison

def words(fields):
    return [Single(struct.unpack(">f", bytes.fromhex(field))[0]) for field in fields]


def read_output(path):
    result = {section: [] for section in SECTIONS}
    for text in path.read_text(encoding="ascii").splitlines():
        section, *fields = text.split()
        result[section].append(fields)
    return result


class Comparison:
    """Counts and largest differences of one section under the registered rule."""

    def __init__(self, registration):
        self.absolute = registration["criteria"]["absolute"]
        self.rows = self.values = self.equal = 0
        self.relative, self.failures = 0.0, []

    def exact(self, label, replay, original):
        if replay != original:
            self.failures.append(f"{label}: {replay} instead of {original}")

    def value(self, label, replay, original, quantity="other"):
        replay, original = float(replay), float(original)
        self.values += 1
        if replay == original or (math.isnan(replay) and math.isnan(original)):
            self.equal += 1
            return
        difference, size = abs(replay - original), max(abs(replay), abs(original))
        if not math.isfinite(difference) or (difference > 1e-4 * size and difference > self.absolute[quantity]):
            self.failures.append(f"{label}: {replay!r} instead of {original!r}")
        elif difference > self.absolute[quantity]:
            self.relative = max(self.relative, difference / size)


def compare_section(registration, output, section, wrong=None):
    rows, result = output[section], Comparison(registration)
    result.rows = len(rows)
    globals()[f"compare_{SECTIONS[section].replace(' ', '_')}"](registration, rows, result, wrong)
    return result


def compare_columns(registration, rows, result, wrong):
    definition = registration["columns"]
    levels = [Single(0.0)] * len(definition["eta"]), [Single(x) for x in definition["eta"]]
    for (name, case), (_, *fields) in zip(definition["cases"].items(), rows, strict=True):
        replay = column(column_case(registration, case), levels, True, wrong)
        require(replay is not None, f"{name}: the replay finds no height")
        for quantity, a, b in zip(("ustar", "oli", "wstar", "h"), replay, words(fields), strict=True):
            result.value(f"{name} {quantity}", a, b)


def compare_flux_profile(registration, rows, result, wrong):
    for (name, case), (_, *fields) in zip(registration["flux_profile"]["cases"].items(), rows, strict=True):
        for a, b in zip(flux_profile([Single(x) for x in case], wrong), words(fields), strict=True):
            result.value(name, a, b)


def compare_closure(registration, rows, result, wrong):
    names = ("sigw", "dsigwdz", "tlw", "ptot", "Q", "Phi", "drift", "diffusion")
    for case, (index, *fields, flag) in zip(closure_cases(registration), rows, strict=True):
        name, z, w, density, gradient, direction = case
        state = regime(registration, name)
        profile = hanna(state, z, z / state[3])
        *replay, outside = closure(state, z, w, profile, density, gradient, direction, wrong)
        label = f"row {index} {name} z={float(z):g} w={float(w):g}"
        for quantity, a, b in zip(names, (*profile, *replay), words(fields), strict=True):
            result.value(f"{label} {quantity}", a, b, "gradient_per_s" if quantity == "dsigwdz" else "other")
        result.exact(f"{label} outside", outside, int(flag))


def compare_new_velocity(registration, rows, result, wrong):
    for case, (index, word, draw) in zip(reinit_cases(registration), rows, strict=True):
        name, z, w, noise, direction = case
        state = regime(registration, name)
        sigw = hanna(state, z, z / state[3])[0]
        replay, last = new_velocity(state, z, sigw, w, lambda k: noise[k - 2] if k - 2 < len(noise) else Single(0.0), 1, direction, wrong)
        result.value(f"row {index} {name}", replay, words([word])[0], "velocity_m_s")
        result.exact(f"row {index} {name} draws", last, int(draw))


def compare_release(registration, rows, result, _wrong):
    for case, (index, *fields) in zip(release_cases(registration), rows, strict=True):
        name, z, direction, _seed = case
        state = regime(registration, name)
        uniform, normal, w = words(fields)
        replay = release_velocity(state, z, hanna(state, z, z / state[3])[0], uniform, normal, direction)
        result.value(f"row {index} {name}", replay, w, "velocity_m_s")


def turbulence_rows(registration, rows, wrong=None):
    """Pairs of a label, the replayed and the original substep. Each step starts from the original state."""
    iterator, lanes = iter(rows), list(turbulence_lanes(registration))
    for group in registration["turbulence"]["groups"]:
        start = [lane[1:4] for lane in lanes]
        for step in range(group["steps"]):
            for lane, (name, *_, purpose) in enumerate(lanes):
                numbers = lane_noise(registration, step, lane)
                replay = turbulence(regime(registration, name), *start[lane], group,
                                    lambda k: numbers[k - 4] if k - 4 < len(numbers) else Single(0.0), wrong)
                for sub, values in enumerate(replay, start=1):
                    fields = next(iterator)
                    require(fields[:4] == [group["id"], str(step + 1), str(lane + 1), str(sub)], "other order of the turbulence rows")
                    z, w, sigw, slope, tlw = words(fields[4:6] + fields[9:])
                    original = z, w, *map(int, fields[6:9]), sigw, slope, tlw
                    yield (group["id"], name, purpose, step + 1, sub), values, original
                start[lane] = original[:3]
    require(next(iterator, None) is None, "more turbulence rows than registered")


def compare_turbulence_step(registration, rows, result, wrong):
    quantities = ("height_m", "velocity_m_s", None, None, None, "velocity_m_s", "gradient_per_s", "other")
    for label, replay, original in turbulence_rows(registration, rows, wrong):
        for quantity, a, b in zip(quantities, replay, original, strict=True):
            if quantity is None:
                result.exact(str(label), a, b)
            else:
                result.value(f"{label} {quantity}", a, b, quantity)


def compare_local_time_step(registration, rows, result, wrong):
    local = registration["local_step"]
    names = [(option, name) for option in (0, 1) for name in local["cases"]]
    for (option, name), (_, step, *fields) in zip(names, rows, strict=True):
        _z, w, _length, sigw, slope, tlw = words(fields)
        result.values += 1
        replay = next_step(option, w, tlw, sigw, slope, Single(local["h_m"]), wrong)
        result.equal += replay == int(step)
        result.exact(f"CBLFLAG {option} {name}", replay, int(step))


def compare_options(registration, rows, result, wrong):
    for (name, case), (_, switch, *fields) in zip(registration["options"]["cases"].items(), rows, strict=True):
        replay = options(case, wrong)
        result.exact(name, replay[:6], (switch == "T", *map(int, fields[:5])))
        for a, b in zip(replay[6:], words(fields[5:]), strict=True):
            result.value(name, a, b)


def density_result(registration, output):
    """The registered density expectation. The part about the quotient is reported, met or not."""
    definition = registration["closure"]
    size = len(definition["scaled"]["states"]) * len(definition["scaled"]["zeta"]) * len(definition["w_m_s"])
    before = (len(definition["states"]) * len(definition["zeta"]) + len(definition["backward"]["states"])
              * len(definition["backward"]["zeta"])) * len(definition["w_m_s"])
    base, doubled, normalized = (output["C"][before + k * size:before + (k + 1) * size] for k in range(3))
    outside, largest_difference = [], 0.0
    for one, two, three in zip(base, doubled, normalized, strict=True):
        require(one[7:9] == two[7:9], f"row {two[0]}: twice the density changes drift or diffusion")
        require(one[8] == three[8], f"row {three[0]}: the quotient changes the diffusion")
        a, b = map(float, words([one[7], three[7]]))
        difference = abs(a - b) / max(abs(a), abs(b))
        largest_difference = max(largest_difference, difference)
        if difference > 1e-4:
            outside.append(int(three[0]))
    return {"rows": size, "doubled": "equal bits", "quotient_diffusion": "equal bits",
            "quotient_drift_expectation": "NOT MET" if outside else "met", "quotient_drift_rows_outside_the_rule": outside,
            "quotient_largest_relative_drift_difference": float(f"{largest_difference:.2g}")}


def drift_rounding(registration, output):
    """Difference of the original drift from the same rule in binary64, by distance to the nearer plume."""
    global ROUNDING
    groups = {name: {"rows": 0, "rows_above_1e-4": 0, "largest_relative_difference": 0.0}
              for name in ("below_4_sigma", "4_to_6_sigma", "outside_both_plumes")}
    for case, fields in zip(closure_cases(registration), output["C"], strict=True):
        name, z, w, density, gradient, direction = case
        state = regime(registration, name)
        profile = hanna(state, z, z / state[3])
        original = float(words([fields[7]])[0])
        if not math.isfinite(original) or transition(state[3], state[2]) == 0:
            continue                                   # overflow, or no skewness: other branch of the original
        ROUNDING = False
        try:
            exact = float(closure(state, z, w, profile, density, gradient, direction)[3])
            _, sa, sb, m = plumes(state, z, profile[0])
            distance = min(abs(direction * w - m * sa) / sa, abs(direction * w + m * sb) / sb)
        finally:
            ROUNDING = True
        group = groups["outside_both_plumes" if fields[9] == "1" else "below_4_sigma" if distance < 4 else "4_to_6_sigma"]
        difference = abs(original - exact) / max(abs(original), abs(exact))
        group["rows"] += 1
        group["rows_above_1e-4"] += difference > 1e-4
        group["largest_relative_difference"] = max(group["largest_relative_difference"], float(f"{difference:.2g}"))
    return groups


def report(registration):
    output = read_output(FIXTURE / "output.txt")
    sections = {}
    for section, title in SECTIONS.items():
        result = compare_section(registration, output, section)
        require(not result.failures, f"section {section}: {len(result.failures)} replay failures, first: {result.failures[:3]}")
        sections[section] = {"title": title, "rows": result.rows, "values": result.values, "equal_words": result.equal,
                             "largest_relative_difference": float(f"{result.relative:.2g}")}
    controls = {}
    for wrong, section in registration["negative_controls"].items():
        controls[wrong] = {"section": section, "failures": len(compare_section(registration, output, section, wrong).failures)}
        require(controls[wrong]["failures"] > 0, f"the wrong rule {wrong} is not rejected")
    nonfinite, resets, paths = {}, {}, {}
    for (group, name, purpose, step, sub), _replay, original in turbulence_rows(registration, output["T"]):
        if not math.isfinite(original[0]):
            nonfinite[f"{group} {name}"] = nonfinite.get(f"{group} {name}", 0) + 1
        if original[4] and sub == next(g["substeps"] for g in registration["turbulence"]["groups"] if g["id"] == group):
            resets[group] = resets.get(group, 0) + original[4]
    for case, fields in zip(release_cases(registration), output["I"], strict=True):
        if math.isnan(words(fields[3:])[0]):
            paths[case[0]] = paths.get(case[0], 0) + 1
    levels = [Single(0.0)] * 12, [Single(x) for x in registration["columns"]["eta"]]
    require(column(column_case(registration, registration["columns"]["failure"]), levels, False) is None,
            "the replay accepts the column without a stable layer")
    require(len((FIXTURE / "failure.txt").read_text(encoding="ascii").splitlines()) == 2, "the original did not refuse the column")
    names = list(registration["columns"]["cases"])
    return {
        "schema": "flexpart-gpu.convective-pbl-report.v1",
        "verdict": "The documented rules give the original inside the registered rule. No candidate and no device result.",
        "sections": sections,
        "negative_controls": controls,
        "density": density_result(registration, output),
        "drift_against_binary64": drift_rounding(registration, output),
        "columns": {name: dict(zip(("ustar_m_s", "oli_per_m", "wstar_m_s", "h_m"), (float(f"{x:.6g}") for x in words(fields[1:]))))
                    for name, fields in zip(names, output["P"], strict=True)},
        "new_velocities_at_the_end_of_a_call": resets,
        "substeps_with_nonfinite_height": nonfinite,
        "nonfinite_release_velocities": paths,
        "next_local_step_s": {f"CBLFLAG {option} {name}": int(fields[1]) for (option, name), fields in zip(
            ((option, name) for option in (0, 1) for name in registration["local_step"]["cases"]), output["A"], strict=True)},
        "options": {name: dict(zip(("turbswitch", "cblflag", "method", "mintime", "lsynctime", "ifine"),
                                   (fields[1] == "T", *map(int, fields[2:7])))) for name, fields in zip(
            registration["options"]["cases"], output["O"], strict=True)},
    }


# ---------------------------------------------------------------- actions

FILES = ("registration.json", "input.txt", "failure-input.txt", "output.txt", "failure.txt")


def write_json(path, document):
    path.write_bytes((json.dumps(document, indent=2, sort_keys=True) + "\n").encode())


def record(view_path, runs):
    require(len(runs) == 2, "two original runs are required")
    for name in ("output.txt", "failure.txt"):
        contents = [(run / name).read_bytes() for run in runs]
        require(contents[0] == contents[1], f"{name}: the two original runs differ")
        (FIXTURE / name).write_bytes(contents[0])
    view = load(view_path / "view.json")
    write_json(FIXTURE / "oracle.json", {
        "claim": "Output of unmodified routines for prescribed arguments. No model run and no device result.",
        "reference": view["reference"], "build": view["build"], "execution_profile": view["execution_profile"],
        "compiler": (runs[0] / "compiler.txt").read_text(encoding="ascii").strip(), "equal_runs": 2,
        "files_sha256": {name: sha256(FIXTURE / name) for name in FILES},
        "sources_sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in SOURCES}})


def check(registration):
    for name, content in expected_inputs(registration).items():
        require((FIXTURE / name).read_bytes() == content.encode(), f"{name} is not the registered input")
    receipt = load(FIXTURE / "oracle.json")
    for key in ("version", "environment"):
        require(receipt["reference"][key] == registration["reference"][key], f"receipt of another {key}")
    require(receipt["reference"]["pinned_commit"] == registration["reference"]["commit"], "receipt of another commit")
    require(receipt["files_sha256"] == {name: sha256(FIXTURE / name) for name in FILES}, "a fixture file changed after the record")
    require(receipt["sources_sha256"] == {path.relative_to(ROOT).as_posix(): sha256(path) for path in SOURCES},
            "the driver changed after the record")
    require(load(FIXTURE / "report.json") == report(registration), "report.json does not reproduce")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("inputs", "report", "check"):
        commands.add_parser(name)
    action = commands.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs=2)
    args = parser.parse_args()
    registration = load(FIXTURE / "registration.json")
    try:
        if args.action == "inputs":
            for name, content in expected_inputs(registration).items():
                (FIXTURE / name).write_bytes(content.encode())
        elif args.action == "record":
            record(args.view, args.runs)
        elif args.action == "report":
            write_json(FIXTURE / "report.json", report(registration))
        else:
            check(registration)
            print("convective PBL references (#63): stored evidence reproduces")
    except (ValueError, OSError, KeyError) as error:
        print(f"convective PBL check failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
