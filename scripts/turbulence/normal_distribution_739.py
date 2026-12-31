"""Judge a WGSL capture of the limited normal numbers with the registered rules (#739).

The rules are in fixtures/turbulence/normal-limit-739-v1/registration.json. The judge of the former
unlimited numbers and its captures are in revision 7140d99ef6bd6d99eaade57ee6a6ffb5042a46e0.
"""

from bisect import bisect_right
from hashlib import sha256
from itertools import combinations
import argparse
import json
import math
from pathlib import Path
import struct

from release_ensemble import chi_square_p, class_probabilities, edges, moments, normal_p, upper_tail

REGISTRATION = json.loads(
    (Path(__file__).resolve().parents[2] / "fixtures/turbulence/normal-limit-739-v1/registration.json")
    .read_text(encoding="utf-8"))
SCHEMA = "flexpart-gpu.normal-probe-739.v4"
SAMPLE_SIZE = REGISTRATION["numbers"]["ids"]
FORCED_WORDS = tuple(map(tuple, REGISTRATION["numbers"]["forced_words"]))
FORCED_TOLERANCE = REGISTRATION["numbers"]["forced_tolerance"]
ROUTES = ("fused", "separated")
CONTROLS = ("unlimited", "former_zero", "radius_limit", "native_log")
LEVEL = 0.001 / 264
ATOMS = {f"{lane}/{sign}_atom" for lane in range(6) for sign in ("minus", "plus")}


def expected_pair(words):
    """The registered transform in binary64."""
    radius = math.sqrt(-2 * math.log(max(words[0] >> 8, 1) / 2**24))
    angle = math.tau * (words[1] >> 8) / 2**24
    return tuple(max(-3, min(3, value)) for value in (radius * math.cos(angle), radius * math.sin(angle)))


def forced_pass(pair, expected):
    return all(
        actual == target if abs(target) == 3 else abs(actual - target) <= FORCED_TOLERANCE
        for actual, target in zip(pair, expected, strict=True)
    )


def atom_p(count, n):
    """Two-sided equal-tail binomial p-value under one endpoint's probability."""
    probability = upper_tail(3)
    term = math.exp(n * math.log1p(-probability))
    lower = term
    for k in range(1, count + 1):
        term *= (n - k + 1) * probability / (k * (1 - probability))
        lower += term
    upper = 1 - lower + term
    return max(0, min(1, 2 * min(lower, upper)))


def distribution(rows):
    """Reuse the #650 moments, bins and correlation statistics on six raw lanes."""
    second, fourth = moments()
    boundaries, probabilities = edges(), class_probabilities()
    n = len(rows)
    columns = list(zip(*rows))
    tests, metrics = {}, []
    for lane, values in enumerate(columns):
        squares = [value * value for value in values]
        mean = math.fsum(values) / n
        second_moment = math.fsum(squares) / n
        counts = [0] * len(probabilities)
        for value in values:
            counts[bisect_right(boundaries, value)] += 1
        statistic = sum((count - n * p)**2 / (n * p) for count, p in zip(counts, probabilities))
        lower_atom, upper_atom = values.count(-3), values.count(3)
        neighbour = math.fsum(a * b for a, b in zip(values, values[1:])) / (n - 1)
        tests.update({
            f"{lane}/mean": normal_p(mean * math.sqrt(n / second)),
            f"{lane}/second": normal_p((second_moment - second) * math.sqrt(n / (fourth - second**2))),
            f"{lane}/shape": chi_square_p(statistic, len(counts) - 1),
            f"{lane}/neighbour": normal_p(neighbour * math.sqrt(n - 1) / second),
            f"{lane}/minus_atom": atom_p(lower_atom, n),
            f"{lane}/plus_atom": atom_p(upper_atom, n),
        })
        metrics.append({
            "mean": mean, "second_moment": second_moment, "variance": second_moment - mean**2,
            "minus_atom": lower_atom, "plus_atom": upper_atom, "bins": counts,
            "min": min(values), "max": max(values), "neighbour_product": neighbour,
        })
    for (i, first), (j, second_lane) in combinations(enumerate(columns), 2):
        products = [a * b for a, b in zip(first, second_lane)]
        mean_product = math.fsum(products) / n
        square_product = math.fsum(value**2 for value in products) / n
        tests[f"{i}-{j}/product"] = normal_p(mean_product * math.sqrt(n) / second)
        tests[f"{i}-{j}/square_product"] = normal_p(
            (square_product - second**2) * math.sqrt(n / (fourth**2 - second**4))
        )
    if len(tests) != 66:
        raise ValueError("incomplete distribution metrics")
    return metrics, tests


def judge(data):
    """Apply the rule of one route to its raw readback."""
    sample_bytes = SAMPLE_SIZE * 24
    if len(data) != sample_bytes + 8 * len(FORCED_WORDS):
        raise ValueError("incomplete readback")
    rows = list(struct.iter_unpack("<6f", data[:sample_bytes]))
    forced = list(struct.iter_unpack("<2f", data[sample_bytes:]))
    if not all(math.isfinite(value) for row in rows + forced for value in row):
        raise ValueError("non-finite readback")
    metrics, tests = distribution(rows)
    controls = [
        {"words": words, "actual": pair, "expected": expected_pair(words),
         "passed": forced_pass(pair, expected_pair(words))}
        for words, pair in zip(FORCED_WORDS, forced, strict=True)
    ]
    failures = sorted(name for name, p in tests.items() if not math.isfinite(p) or p < LEVEL)
    range_pass = all(-3 <= lane["min"] <= lane["max"] <= 3 for lane in metrics)
    return {
        "lanes": metrics, "p_values": tests, "failed_tests": failures, "range_pass": range_pass,
        "forced": controls, "failed_forced": [i for i, row in enumerate(controls) if not row["passed"]],
        "passed": range_pass and not failures and all(row["passed"] for row in controls),
    }


def control_rejected(name, row):
    """Whether the rule rejects a wrong transform for the registered reason. None: recorded only."""
    failed = set(row["failed_forced"])
    if name == "unlimited":
        return not row["range_pass"] and ATOMS <= set(row["failed_tests"]) and set(range(7)) <= failed
    if name == "former_zero":
        return 1 in failed
    if name == "radius_limit":
        return 2 in failed and ATOMS <= set(row["failed_tests"])
    return None


def evaluate(directory, adapter_class, revision):
    manifest = json.loads((directory / "capture.json").read_text(encoding="utf-8"))
    adapter = manifest["adapter"]
    if (
        manifest["schema"] != SCHEMA
        or manifest["revision"] != revision
        or manifest["sample_size"] != SAMPLE_SIZE
        or manifest["forced_words"] != [list(pair) for pair in FORCED_WORDS]
        or set(manifest["readbacks"]) != {*ROUTES, *CONTROLS}
        or adapter["adapter_class"] != adapter_class
        or adapter["backend"] != "vulkan"
        or adapter["software_fallback_requested"] != (adapter_class == "software_wgsl")
        or not adapter["name"]
        or (adapter_class == "software_wgsl" and "llvmpipe" not in adapter["name"].lower())
    ):
        raise ValueError("capture does not match the registered probe or requested adapter")
    results = {}
    for name, hashes in manifest["readbacks"].items():
        for suffix, key in (("wgsl", "shader_sha256"), ("f32le", "output_sha256")):
            if sha256((directory / f"{name}.{suffix}").read_bytes()).hexdigest() != hashes[key]:
                raise ValueError(f"{name}.{suffix}: hash mismatch")
        results[name] = judge((directory / f"{name}.f32le").read_bytes())
    report = {
        "capture": manifest, "level": LEVEL,
        "routes": {name: results[name] for name in ROUTES},
        "controls": {name: {**results[name], "rejected": control_rejected(name, results[name])} for name in CONTROLS},
        "routes_equal_bits": len({manifest["readbacks"][name]["output_sha256"] for name in ROUTES}) == 1,
    }
    report["passed"] = (
        report["routes_equal_bits"]
        and all(row["passed"] for row in report["routes"].values())
        and all(row["rejected"] is not False for row in report["controls"].values())
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--adapter-class", choices=("hardware_gpu", "software_wgsl"), required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    report = evaluate(args.directory, args.adapter_class, args.revision)
    output = args.directory / "verdict.json"
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("Limited normal numbers", "PASS" if report["passed"] else "FAIL", output)
    for name, row in {**report["routes"], **report["controls"]}.items():
        print(f"{name}: range [{min(lane['min'] for lane in row['lanes']):.8g}, "
              f"{max(lane['max'] for lane in row['lanes']):.8g}], {len(row['failed_tests'])} of 66 tests fail, "
              f"forced pairs that fail: {row['failed_forced']}, rejected as registered: {row.get('rejected', '-')}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
