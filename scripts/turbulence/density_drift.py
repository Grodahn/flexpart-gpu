#!/usr/bin/env python3
"""Inputs, record, replay, bounds and offline check of the density term in the Gaussian drift (#625 D).

``inputs`` writes the driver inputs. ``record`` keeps two equal original runs. ``report`` compares the
original with the documented rule, writes the bound of each row and applies the negative controls.
``check`` repeats all of it for the committed files, without Docker and without a GPU.

``docs/research/density-drift-625.md`` describes the rule and names the source lines.
"""

import argparse
import json
import math
from pathlib import Path
import struct
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import calcpar_device as error  # noqa: E402
import convective_pbl as pbl  # noqa: E402
import density_gradient as density  # noqa: E402
from calcpar_device import UNIT, Bounded, bounded  # noqa: E402
from convective_pbl import ROOT, Single, load, require, sha256  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402

FIXTURE = ROOT / "fixtures/turbulence/density-drift-625-v1"
SOURCES = [ROOT / "scripts/turbulence" / name for name in ("density_drift_oracle.f90", "density_drift_oracle.sh")]
IFINE = 4
WORDS = ("z", "w", "rho", "drhodz", "ust", "wst", "ol", "h", "w_end", "sigw", "dsigwdz", "tlw")
CONTROLS = ("zero_quotient", "quotient_on_grid", "start_height_only", "each_substep")


# ---------------------------------------------------------------- cases

class Column:
    """The original density and gradient of one density case, as far as its lower levels are stored."""

    def __init__(self, name):
        case = density.read_input(density.FIXTURE / f"input/{name}.txt")
        nodes, _, _ = density.read_output(density.FIXTURE / f"output/{name}.txt")
        stored = {key[3] for key in nodes}
        self.levels = next(k for k in range(1, case["nz"] + 2) if k not in stored) - 1
        self.name, self.nx, self.ny, self.interval, self.case = name, case["nx"], case["ny"], case["interval"], case
        self.heights = [nodes[1, 0, 0, k]["height"] for k in range(1, self.levels + 1)]
        self.fields = {field: {column: [nodes[(*column, k)][field] for k in range(1, self.levels + 1)]
                               for column in case["columns"]} for field in ("rho", "drhodz")}
        self.fields["quotient"] = {column: [density.div(b, a) for a, b in zip(rho, self.fields["drhodz"][column])]
                                   for column, rho in self.fields["rho"].items()}

    def sample(self, point, z, *fields, backward=False):
        """Fields at the particle: horizontal position, then time, then height."""
        case, values = self.case, [self.fields[field] for field in fields]
        if backward:
            # The later analysis is the first memory slot; both time differences are negative.
            case = self.case | {"interval": -self.interval}
            point = (point[0] - self.interval, *point[1:])
            values = [{(3 - m, x, y): profile for (m, x, y), profile in value.items()} for value in values]
        return [density.interpolate(case, self.heights, value, point, z)[1] for value in values]

    def quotient_rule(self, rule, point, z):
        """The quotient at the particle with the bound of ``sampling-registration.json``."""
        time, x, y = point
        upper = next((k for k in range(1, self.levels) if self.heights[k] > z), self.levels - 1)
        require(upper + 1 < self.levels, f"{self.name}: the gradient above {z} m is not stored completely")
        low, high = self.heights[upper - 1], self.heights[upper]
        axis = lambda first, weight: [(first, 1 - weight), (first + 1, weight)]  # noqa: E731
        value, allowed = [0.0, 0.0], [0.0, 0.0]
        for m, wt in axis(1, time / self.interval):
            for k, wz in axis(upper - 1, (z - low) / (high - low)):
                for j, wy in axis(int(y), y - int(y)):
                    for i, wx in axis(int(x), x - int(x)):
                        if (weight := wt * wz * wy * wx) == 0:
                            continue
                        rho, slope = (self.fields[field][m, i, j] for field in ("rho", "drhodz"))
                        ends = max(k, 1) - 1, k + 1
                        node = rule["density"] * rho[k], (
                            rule["density"] * (rho[ends[0]] + rho[ends[1]]) / (self.heights[ends[1]] - self.heights[ends[0]])
                            + rule["own"] * abs(slope[k]))
                        for n, v in enumerate((rho[k], slope[k])):
                            value[n] += weight * v
                            allowed[n] += weight * (node[n] + rule["sample"] * abs(v))
        ratio = value[1] / value[0]
        return Bounded(ratio, (allowed[1] + abs(ratio) * allowed[0]) / (value[0] - allowed[0]) + rule["quotient"] * abs(ratio))


def sampling_rule():
    nodes = load(density.FIXTURE / "device-registration.json")["criteria"]
    sample = load(density.FIXTURE / "sampling-registration.json")["criteria"]
    return {"density": nodes["density"]["relative"], "own": nodes["gradient"]["own_relative"],
            "sample": sample["sample"]["rounding_relative"], "quotient": sample["quotient"]["rounding_relative"]}


def lanes(registration, name):
    """Regime, point, start height, start velocity and sign of each lane, in the order of the driver."""
    kind = "real" if name.startswith("real") else "synthetic"
    shift, rule, result = float(kind == "real"), registration["lanes"], []
    for regime in registration["regimes"]:
        for time, x, y in registration["density"]["points"][kind]:
            for z in regime["start_heights_m"]:
                n = len(result)
                result.append({"regime": regime, "point": (time, x + shift, y), "z": Single(z),
                               "w": Single(rule["w_over_sigw"][n % len(rule["w_over_sigw"])]),
                               "sign": -1 if n % rule["negative_sign_every"] == 3 else 1})
    return result


def noise(registration, lane, step):
    table = registration["lanes"]["eta"]
    return [Single(table[(5 * lane + 4 * step + i) % len(table)]) for i in range(IFINE)]


def input_text(registration, name):
    column, rows, groups = Column(name), lanes(registration, name), registration["groups"]
    t = density.text
    lines = [f"{column.nx} {column.ny} {column.levels} {column.interval}", " ".join(map(t, column.heights))]
    for m in (1, 2):
        for y in range(column.ny):
            for x in range(column.nx):
                lines += [" ".join(map(t, column.fields[field][m, x, y])) for field in ("rho", "drhodz")]
    lines.append(f"{len(groups)} {len(rows)} {max(g['passes'] for g in groups)}")
    lines += [f"{g['id']} {g['local_step_s']} {g['passes']} {g['direction']} {int(g['gradient'])}" for g in groups]
    for n, row in enumerate(rows):
        state = [row["regime"][key] for key in ("ustar_m_s", "wstar_m_s", "inverse_obukhov_per_m", "h_m")]
        time, x, y = row["point"]
        lines.append(" ".join([*map(t, state), str(time), t(x), t(y), t(row["z"]), t(row["w"]), str(row["sign"])]))
        lines += [" ".join(map(t, noise(registration, n, step))) for step in range(max(g["passes"] for g in groups))]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- the documented rule

class Margins:
    """Smallest distance of a comparison from its bound, in units of the largest rounding difference."""

    smallest = math.inf


def less(a, b):
    """a < b. With bounds, both sides must be apart by more than their errors."""
    if isinstance(a, Bounded) or isinstance(b, Bounded):
        a, b = bounded(a), bounded(b)
        if a.e + b.e > 0:
            Margins.smallest = min(Margins.smallest, abs(a.v - b.v) / (a.e + b.e))
        return a.v < b.v
    return a < b


def exp(x):
    if not isinstance(x, Bounded):
        return pbl.exp(x)
    relative = math.expm1(x.e) + (3 + 2 * abs(x.v) + Bounded.rule["library"]) * UNIT
    return Bounded(math.exp(x.v), math.exp(x.v) * relative)


def root(x):
    return error.root(x) if isinstance(x, Bounded) else pbl.sqrt(x)


def power(x, exponent):
    return error.exponential(x, Bounded.constant(exponent)) if isinstance(x, Bounded) else x ** exponent


def largest(a, b):
    return error.larger(a, b) if isinstance(b, Bounded) else pbl.largest(Single(a), b)


def hanna(state, z, short):
    """turbulence_mod::hanna (265-384) and hanna_short (525-610): sigw, dsigwdz, tlw, with bounds."""
    zeta = z / state[3]
    if not isinstance(z, Bounded):
        return pbl.hanna(state, z, zeta, short)
    ustar, wstar, length, h = state
    c = Bounded.constant
    if h.v / abs(length.v) < 1:
        corr = z / ustar
        decay = c(1.3) * exp(c(-2.0e-4) * corr)
        slope = c(-2.0e-4) * (decay if short else decay * ustar)
        sigw = decay * ustar + c(1.0e-2)
        tlw = 0.5 * z / sigw / (1.0 + c(1.5e-3) * corr)
    elif length.v < 0:
        rise = power(zeta, 0.66666)
        sigw = root(c(1.2) * wstar * wstar * (1.0 - c(0.9) * zeta) * rise
                    + (c(1.8) - c(1.4) * zeta) * ustar * ustar) + c(1.0e-2)
        slope = 0.5 / sigw / h * (c(-1.4) * ustar * ustar + wstar * wstar * (
            c(0.8) * power(largest(1.0e-3, zeta), -0.33333) - c(1.8) * rise))
        if less(z, abs(length)):
            tlw = c(0.1) * z / (sigw * (c(0.55) - c(0.38) * abs(z / length)))
        elif less(zeta, c(0.1)):
            tlw = c(0.59) * z / sigw
        else:
            tlw = c(0.15) * h / sigw * (1.0 - exp(-5.0 * zeta))
    else:
        sigw = c(1.0e-2) + c(1.3) * ustar * (1.0 - zeta)
        slope = c(-1.3) * ustar / h
        tlw = c(0.1) * h / sigw * power(zeta, 0.8)
    return sigw, slope, largest(30.0, tlw)


def step(state, z, w, sign, eta, duration, quotient, each_substep=None):
    """One call of turbulence_pbl (81-183) for CTL >= 0.1 and CBLFLAG 0, vertical part."""
    h = state[3]
    dtf = duration / float(IFINE)
    sigw, slope, tlw = hanna(state, z, short=False)
    ratio = dtf / tlw
    explicit = less(ratio, 0.5)
    for i in range(IFINE):
        drift = slope + quotient * sigw
        if explicit:
            w = ((1.0 - ratio) * w + root(2.0 * ratio) * eta[i] + dtf * drift) * float(sign)
        else:
            decay = exp(-ratio)
            w = (decay * w + root(1.0 - decay * decay) * eta[i] + tlw * (1.0 - decay) * drift) * float(sign)
        shift = w * sigw * dtf
        require(abs(getattr(shift, "v", shift)) < getattr(h, "v", h), "a displacement needs the mod of #62")
        below, above = less(shift, -z), less(h - z, shift)
        new = -z - shift if below else -z - shift + 2.0 * h if above else z + shift
        sign = -1 if below or above else 1
        if i < IFINE - 1:
            sigw, slope, tlw = hanna(state, z, short=True)
        z = new
        if each_substep and i < IFINE - 1:
            quotient = each_substep(z)
    return z, w, sign, explicit


def ratio_of(pair):
    return Single(density.div(pair[1], pair[0]))


# ---------------------------------------------------------------- original rows

def single(word):
    return Single(struct.unpack(">f", bytes.fromhex(word))[0])


def read_output(path, registration, name):
    """Rows (group, lane, pass), counted from 0. The end height is binary64."""
    result = {}
    for line in Path(path).read_text(encoding="ascii").splitlines():
        group, lane, number, sign, sign_end, z_end, *words = line.split()
        key = group, int(lane) - 1, int(number) - 1
        require(key not in result and len(words) == len(WORDS), f"{name}: bad original row: {line}")
        row = dict(zip(WORDS, map(single, words), strict=True))
        row |= {"sign": int(sign), "sign_end": int(sign_end), "z_end": struct.unpack(">d", bytes.fromhex(z_end))[0]}
        require(all(map(math.isfinite, row.values())), f"{name}: nonfinite original row: {line}")
        result[key] = row
    expected = {(g["id"], lane, number) for g in registration["groups"] for number in range(g["passes"])
                for lane in range(len(lanes(registration, name)))}
    require(result.keys() == expected, f"{name}: the original output is not complete")
    return result


def bounds(registration, rule, column, group, lane, number, row):
    """Largest rounding difference of w/sigw and height after this pass."""
    quotient = column.quotient_rule(rule, lane["point"], row["z"]) if group["gradient"] else Bounded(0.0)
    length = Bounded(row["ol"], 3.0 * UNIT * abs(row["ol"]))      # 1/L is the input of the candidate
    state = Bounded(row["ust"]), Bounded(row["wst"]), length, Bounded(row["h"])
    duration = Bounded(group["local_step_s"], 3.0 * UNIT * group["local_step_s"])     # the kernel divides by IFINE
    Margins.smallest = math.inf
    z, w, sign, explicit = step(state, Bounded(row["z"]), Bounded(row["w"]), row["sign"],
                                noise(registration, lane["index"], number), duration, quotient)
    require(sign == row["sign_end"], "the rule with bounds takes another branch than the original")
    return w, z, Margins.smallest, explicit


def same_layer(row, regime):
    """h is a maximum and keeps its word. The interpolation of a constant field rounds the other three."""
    near = lambda a, b: abs(a - b) <= 4 * UNIT * abs(b)  # noqa: E731
    return row["h"] == regime["h_m"] and near(row["ust"], regime["ustar_m_s"]) and near(
        row["wst"], regime["wstar_m_s"]) and near(row["ol"], 1 / regime["inverse_obukhov_per_m"])


def outside(row, w, z, sign, bound_w, bound_z):
    return abs(w - row["w_end"]) > bound_w or abs(z - row["z_end"]) > bound_z or sign != row["sign_end"]


def evaluate(registration, name, original):
    """Report and bound rows of one density case."""
    column, rows, rule = Column(name), lanes(registration, name), sampling_rule()
    result = {"rows": 0, "equal_words": 0, "largest_share_of_the_replay": 0.0, "smallest_margin": math.inf,
              "largest_bound_w": 0.0, "largest_bound_z_m": 0.0, "updates": {}, "rejected": {},
              "largest_difference_of_the_controls": {}, "quotient_per_m": [math.inf, -math.inf]}
    lines, effect = [], []
    for group in registration["groups"]:
        for index, lane in enumerate(rows):
            lane["index"], first = index, None
            for number in range(group["passes"]):
                row = original[group["id"], index, number]
                title = f"{name} {group['id']} lane {index + 1} pass {number + 1}"
                before = (lane["z"], lane["w"], lane["sign"]) if number == 0 else (
                    Single(previous["z_end"]), previous["w_end"], previous["sign_end"])
                require((row["z"], row["w"], row["sign"]) == before, f"{title}: another start state")
                require(same_layer(row, lane["regime"]), f"{title}: another boundary layer")
                backward = group["direction"] < 0
                pair = column.sample(lane["point"], row["z"], "rho", "drhodz", backward=backward)
                pair[1] = pair[1] if group["gradient"] else 0.0
                require(pair == [row["rho"], row["drhodz"]], f"{title}: another density pair than sampled at the start height")
                first = first or pair
                state = tuple(row[key] for key in ("ust", "wst", "ol", "h"))
                run = lambda quotient, each=None: step(  # noqa: E731
                    state, row["z"], row["w"], row["sign"], noise(registration, index, number),
                    Single(group["local_step_s"]), Single(quotient), each)
                z, w, sign, explicit = run(ratio_of(pair))
                exact_w, exact_z, margin, _ = bounds(registration, rule, column, group, lane, number, row)
                bound_w, bound_z = error.rounded_up(exact_w.e), error.rounded_up(exact_z.e)
                require(margin > 1, f"{title}: rounding can change a branch ({margin:.2g})")
                require(not outside(row, w, z, sign, bound_w, bound_z), f"{title}: the replay is outside the rule")
                result["rows"] += 1
                result["equal_words"] += w == row["w_end"] and z == row["z_end"]
                share = max(abs(w - row["w_end"]) / bound_w, abs(z - row["z_end"]) / bound_z)
                result["largest_share_of_the_replay"] = max(result["largest_share_of_the_replay"], share)
                result["smallest_margin"] = min(result["smallest_margin"], margin)
                lines.append(f"{group['id']} {index + 1} {number + 1} {bound_w:.3e} {bound_z:.3e}")
                previous = row
                if not group["gradient"]:
                    effect.append((lane["regime"]["id"], original["full", index, 0], row))
                    continue
                result["largest_bound_w"] = max(result["largest_bound_w"], bound_w)
                result["largest_bound_z_m"] = max(result["largest_bound_z_m"], bound_z)
                quotient = ratio_of(pair)
                result["quotient_per_m"] = [min(result["quotient_per_m"][0], quotient), max(result["quotient_per_m"][1], quotient)]
                place = f"{lane['regime']['id']} {'explicit' if explicit else 'exponential'}"
                result["updates"][place] = result["updates"].get(place, 0) + 1
                sample = lambda z: ratio_of(column.sample(lane["point"], z, "rho", "drhodz", backward=backward))  # noqa: E731
                wrong = {"zero_quotient": run(0.0), "each_substep": run(quotient, sample),
                         "quotient_on_grid": run(column.sample(lane["point"], row["z"], "quotient", backward=backward)[0])}
                if number:
                    wrong["start_height_only"] = run(ratio_of(first))
                for control, (z, w, sign, _) in wrong.items():
                    count = result["rejected"].setdefault(control, {}).setdefault(place, [0, 0])
                    count[0] += outside(row, w, z, sign, bound_w, bound_z)
                    count[1] += 1
                    far = result["largest_difference_of_the_controls"].setdefault(control, {"w_over_sigw": 0.0, "height_m": 0.0})
                    far["w_over_sigw"] = max(far["w_over_sigw"], abs(w - row["w_end"]))
                    far["height_m"] = max(far["height_m"], abs(z - row["z_end"]))
    result["effect_of_a_zero_gradient"] = zero_effect(effect)
    return result, "\n".join(lines) + "\n"


def zero_effect(rows):
    """Largest and median change of one 300 s step if the gradient is zero. Both sides are original values."""
    result = {}
    for regime in dict.fromkeys(name for name, _, _ in rows):
        pairs = [(a, b) for name, a, b in rows if name == regime and a["sign_end"] == b["sign_end"]]
        for key, values in {"w_over_sigw": [abs(b["w_end"] - a["w_end"]) for a, b in pairs],
                            "height_m": [abs(b["z_end"] - a["z_end"]) for a, b in pairs]}.items():
            values.sort()
            result.setdefault(regime, {"compared_lanes": len(pairs)})[key] = {
                "median": values[len(values) // 2], "largest": values[-1]}
    return result


def require_controls(registration, cases):
    """Every wrong rule must leave the bounds where the registration demands it."""
    regimes = [regime["id"] for regime in registration["regimes"]]
    for name, result in cases.items():
        rejected = result["rejected"]
        places = [f"{regime} {form}" for regime in regimes for form in ("explicit", "exponential")]
        require(set(places) == set(result["updates"]), f"{name}: a form of the update has no row")
        require(all(rejected["zero_quotient"][place][0] > 0 for place in places), f"{name}: the rule accepts zero_quotient")
        for control in ("start_height_only", "each_substep", "quotient_on_grid"):
            if control == "quotient_on_grid" and name != "order":
                continue
            count = {regime: sum(n for place, (n, _) in rejected[control].items() if place.startswith(regime)) for regime in regimes}
            # A real cell can be so smooth that one regime shows no difference; the synthetic cases must.
            require(all(count.values()) or name.startswith("real"), f"{name}: the rule accepts {control}: {count}")


def report(registration):
    Bounded.rule = registration["epsilons"]
    cases, files = {}, {}
    for name in registration["density"]["cases"]:
        original = read_output(FIXTURE / f"output/{name}.txt", registration, name)
        cases[name], files[f"bounds/{name}.txt"] = evaluate(registration, name, original)
    require_controls(registration, cases)
    head = {"schema": "flexpart-gpu.density-drift-report.v1",
            "verdict": "Original values, replay of the documented rule and bounds. No device result."}
    return density.rounded(head | {"cases": cases}), files


# ---------------------------------------------------------------- actions

def write_inputs(registration):
    (FIXTURE / "input").mkdir(exist_ok=True)
    for name in registration["density"]["cases"]:
        (FIXTURE / f"input/{name}.txt").write_bytes(input_text(registration, name).encode())


def record(registration, view_path, runs):
    names = registration["density"]["cases"]
    outputs = {tuple(sha256(run / f"output/{name}.txt") for name in names) for run in runs}
    require(len(runs) == 2 and len(outputs) == 1, "two equal original runs are required")
    view = probe.load_view(view_path)
    receipt = probe.require_committed_build(view, view["reference"]["environment"])
    compiler = (runs[0] / "compiler.txt").read_text(encoding="utf-8").strip()
    probe.require_compiler(compiler, receipt)
    (FIXTURE / "output").mkdir(exist_ok=True)
    for name in names:
        (FIXTURE / f"output/{name}.txt").write_bytes((runs[0] / f"output/{name}.txt").read_bytes())
    files = [FIXTURE / "registration.json", *(FIXTURE / f"{kind}/{name}.txt" for kind in ("input", "output") for name in names)]
    probe.write_json(FIXTURE / "oracle.json", {
        "schema": "flexpart-gpu.density-drift-oracle.v1",
        "claim": "Output of unmodified routines for prescribed columns and states. No model run and no device result.",
        "compiler": compiler, "equal_runs": len(runs), "view": view,
        "sha256": {path.relative_to(ROOT).as_posix(): sha256(path) for path in (*SOURCES, *files)}})


def write_report(registration):
    fresh, files = report(registration)
    (FIXTURE / "bounds").mkdir(exist_ok=True)
    for name, content in files.items():
        (FIXTURE / name).write_bytes(content.encode())
    probe.write_json(FIXTURE / "report.json", fresh)


def check(registration):
    receipt = load(FIXTURE / "oracle.json")
    for name, digest in receipt["sha256"].items():
        require(sha256(ROOT / name) == digest, f"{name} changed after the original run")
    for name in registration["density"]["cases"]:
        require((FIXTURE / f"input/{name}.txt").read_bytes() == input_text(registration, name).encode(), f"input {name} is stale")
    reference = receipt["view"]["reference"]
    require(reference["pinned_commit"] == registration["reference"]["commit"], "original of another commit")
    probe.require_committed_build(receipt["view"], reference["environment"])
    fresh, files = report(registration)
    require(density.matches(load(FIXTURE / "report.json"), json.loads(json.dumps(fresh))), "report.json is stale")
    for name, content in files.items():
        require((FIXTURE / name).read_bytes() == content.encode(), f"{name} is stale")
    return fresh


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("inputs", "report", "check"):
        sub.add_parser(name)
    action = sub.add_parser("record")
    action.add_argument("--view", type=Path, required=True)
    action.add_argument("runs", type=Path, nargs="+")
    args = parser.parse_args()
    registration = load(FIXTURE / "registration.json")
    try:
        if args.action == "record":
            record(registration, args.view, args.runs)
        else:
            {"inputs": write_inputs, "report": write_report, "check": check}[args.action](registration)
    except (ValueError, OSError) as failure:
        print(f"density drift of #625: {failure}", file=sys.stderr)
        return 1
    print(f"density drift of #625: {args.action} done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
