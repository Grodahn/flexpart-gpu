"""Judge a deferred #739 raw-normal WGSL capture using the registered rules."""

from bisect import bisect_right
from hashlib import sha256
from itertools import combinations
import argparse
import json
import math
from pathlib import Path
import struct

from release_ensemble import chi_square_p, class_probabilities, edges, moments, normal_p, upper_tail

SAMPLE_SIZE = 65_536
ROUTES = ("fused", "separated")
FORCED_WORDS = (
    (0, 0), (0, 1 << 26), (0, 1 << 29), (0, 1 << 30), (0, 1 << 31),
    (0, 3 << 30), (1 << 8, 1 << 26), (2**32 - 1, 2**32 - 1), (1 << 31, 0),
)
LEVEL = 0.001 / 264
FORCED_TOLERANCE = 2e-5


def expected_pair(words):
    """Analytic control for the proposed zero-only mapping and component clamp."""
    radius = math.sqrt(-2 * math.log(max(words[0] >> 8, 1) / 2**24))
    angle = math.tau * (words[1] >> 8) / 2**24
    return tuple(max(-3, min(3, value)) for value in (radius * math.cos(angle), radius * math.sin(angle)))


def unbounded_pair(words):
    """Analytic control for the unbounded baseline and its binary32 minimum guard."""
    radius = math.sqrt(-2 * math.log(max((words[0] >> 8) / 2**24, 2**-126)))
    angle = math.tau * (words[1] >> 8) / 2**24
    return radius * math.cos(angle), radius * math.sin(angle)


def forced_pass(pair, expected):
    return all(
        actual == target if abs(target) == 3 else abs(actual - target) <= FORCED_TOLERANCE
        for actual, target in zip(pair, expected)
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


def checked_bytes(path, expected_hash):
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected_hash:
        raise ValueError(f"{path}: hash mismatch")
    return data


def trace_row(words, observed, normal):
    """Compare each observed stage with binary64 arithmetic and preserve the original bits."""
    uniform, clamped, radius_log, radius = observed
    if not all(math.isfinite(value) for value in observed) or not 0 < clamped <= 1 or radius_log > 0:
        raise ValueError(f"{words}: invalid intermediate readback")
    expected_uniform = (words[0] >> 8) / 2**24
    expected_clamped = min(max(expected_uniform, 2**-126), 1 - 2**-24)
    log_reference = math.log(clamped)
    radius_reference = math.sqrt(-2 * log_reference)
    radius_from_observed_log = math.sqrt(-2 * radius_log)
    normal_magnitude = math.hypot(*normal)
    return {
        "words": words,
        "uniform": uniform,
        "clamped_uniform": clamped,
        "log": radius_log,
        "radius": radius,
        "bits": [f"{bits:08x}" for bits in struct.unpack("<4I", struct.pack("<4f", *observed))],
        "reference_uniform": expected_uniform,
        "reference_clamped_uniform": expected_clamped,
        "reference_log_at_observed_input": log_reference,
        "reference_radius_at_observed_input": radius_reference,
        "binary64_radius_from_observed_log": radius_from_observed_log,
        "unmodified_normal_magnitude": normal_magnitude,
        "log_absolute_error": abs(radius_log - log_reference),
        "radius_error_given_observed_log": abs(radius - radius_from_observed_log),
        "magnitude_difference_from_trace_radius": abs(normal_magnitude - radius),
    }


def paired_sample_changes(rows, baseline):
    """Measure value changes for the same IDs and lanes, with no new threshold."""
    counts = [0] * 6
    largest = [0.0] * 6
    for row, original in zip(rows, baseline, strict=True):
        for lane, (value, previous) in enumerate(zip(row, original, strict=True)):
            delta = abs(value - previous)
            counts[lane] += value != previous
            largest[lane] = max(largest[lane], delta)
    return {"changed_by_lane": counts, "max_absolute_change_by_lane": largest}


def evaluate(directory, adapter_class, revision, stable=False):
    manifest = json.loads((directory / "capture.json").read_text(encoding="utf-8"))
    adapter = manifest["adapter"]
    schema = manifest["schema"]
    if (
        schema not in (
            "flexpart-gpu.normal-probe-739.v1", "flexpart-gpu.normal-probe-739.v2",
            "flexpart-gpu.normal-probe-739.v3",
        )
        or (stable and schema != "flexpart-gpu.normal-probe-739.v3")
        or manifest["revision"] != revision
        or manifest["sample_size"] != SAMPLE_SIZE
        or manifest["forced_words"] != [list(pair) for pair in FORCED_WORDS]
        or set(manifest["routes"]) != set(ROUTES)
        or adapter["adapter_class"] != adapter_class
        or adapter["backend"] != "vulkan"
        or adapter["software_fallback_requested"] != (adapter_class == "software_wgsl")
        or not adapter["name"]
        or (adapter_class == "software_wgsl" and "llvmpipe" not in adapter["name"].lower())
    ):
        raise ValueError("capture does not match the registered probe or requested adapter")

    report = {"capture": manifest, "level": LEVEL, "stable_near_one": stable, "routes": {}}
    output_hashes = []
    for route in ROUTES:
        baseline_hashes = manifest["routes"][route]
        hashes = baseline_hashes["stable_near_one"] if stable else baseline_hashes
        stem = f"{route}-stable" if stable else route
        checked_bytes(directory / f"{stem}.wgsl", hashes["shader_sha256"])
        data = checked_bytes(directory / f"{stem}.f32le", hashes["output_sha256"])
        output_hashes.append(hashes["output_sha256"])
        sample_bytes = SAMPLE_SIZE * 24
        if len(data) != sample_bytes + 8 * len(FORCED_WORDS):
            raise ValueError(f"{route}: incomplete readback")
        rows = list(struct.iter_unpack("<6f", data[:sample_bytes]))
        forced = list(struct.iter_unpack("<2f", data[sample_bytes:]))
        if not all(math.isfinite(value) for row in rows + forced for value in row):
            raise ValueError(f"{route}: non-finite readback")
        metrics, tests = distribution(rows)
        controls = [
            {"words": words, "actual": pair, "expected": target, "passed": forced_pass(pair, target)}
            for words, pair in zip(FORCED_WORDS, forced)
            for target in [expected_pair(words)]
        ]
        failures = sorted(name for name, p in tests.items() if not math.isfinite(p) or p < LEVEL)
        range_pass = all(-3 <= lane["min"] <= lane["max"] <= 3 for lane in metrics)
        report["routes"][route] = {
            "lanes": metrics, "p_values": tests, "failed_tests": failures,
            "range_pass": range_pass, "forced": controls,
            "passed": range_pass and not failures and all(row["passed"] for row in controls),
        }
        if stable:
            baseline = checked_bytes(directory / f"{route}.f32le", baseline_hashes["output_sha256"])
            if len(baseline) != len(data):
                raise ValueError(f"{route}: incomplete baseline readback")
            baseline_rows = list(struct.iter_unpack("<6f", baseline[:sample_bytes]))
            if not all(math.isfinite(value) for row in baseline_rows for value in row):
                raise ValueError(f"{route}: non-finite baseline readback")
            report["routes"][route]["paired_sample_changes"] = paired_sample_changes(rows, baseline_rows)
        if schema != "flexpart-gpu.normal-probe-739.v1":
            checked_bytes(directory / f"{stem}-trace.wgsl", hashes["trace_shader_sha256"])
            trace = checked_bytes(directory / f"{stem}-trace.f32le", hashes["trace_output_sha256"])
            if len(trace) != 16 * len(FORCED_WORDS):
                raise ValueError(f"{route}: incomplete intermediate readback")
            report["routes"][route]["forced_intermediates"] = [
                trace_row(words, observed, normal)
                for words, observed, normal in zip(FORCED_WORDS, struct.iter_unpack("<4f", trace), forced)
            ]
    report["routes_equal_bits"] = output_hashes[0] == output_hashes[1]
    report["passed"] = report["routes_equal_bits"] and all(row["passed"] for row in report["routes"].values())
    return report


def observes_unbounded_baseline(report):
    """Require the registered incompatibilities after a complete device capture."""
    if report["passed"] or not report["routes_equal_bits"]:
        return False
    atoms = {f"{lane}/{sign}_atom" for lane in range(6) for sign in ("minus", "plus")}
    for route in report["routes"].values():
        if route["range_pass"] or not atoms.issubset(route["failed_tests"]):
            return False
        if not all(
            lane["min"] < -3 and lane["max"] > 3 and lane["minus_atom"] == lane["plus_atom"] == 0
            for lane in route["lanes"]
        ):
            return False
        if any(row["passed"] for row in route["forced"][:7]):
            return False
        for row in route["forced"][:7]:
            if not all(
                abs(actual - expected) <= FORCED_TOLERANCE
                for actual, expected in zip(row["actual"], unbounded_pair(row["words"]))
            ):
                return False
    return True


def passes_stable_log_experiment(report):
    """Keep the unbounded-law controls and require the upper-grid arithmetic to pass."""
    return observes_unbounded_baseline(report) and all(
        len(route["failed_tests"]) == 12 and all(row["passed"] for row in route["forced"][7:])
        for route in report["routes"].values()
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--adapter-class", choices=("hardware_gpu", "software_wgsl"), required=True)
    parser.add_argument("--revision", required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--expect-unbounded-baseline", action="store_true")
    mode.add_argument("--expect-stable-near-one", action="store_true")
    args = parser.parse_args()
    report = evaluate(args.directory, args.adapter_class, args.revision, args.expect_stable_near_one)
    if args.expect_unbounded_baseline:
        report["expected_unbounded_baseline_observed"] = observes_unbounded_baseline(report)
        report["additional_baseline_forced_failures"] = {
            name: [index for index, row in enumerate(route["forced"]) if index >= 7 and not row["passed"]]
            for name, route in report["routes"].items()
        }
    if args.expect_stable_near_one:
        report["stable_log_experiment_passed"] = passes_stable_log_experiment(report)
    output = args.directory / ("stable-verdict.json" if args.expect_stable_near_one else "verdict.json")
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("Clipped-law PASS" if report["passed"] else "Clipped-law FAIL", output)
    for name, route in report["routes"].items():
        for row in route.get("forced_intermediates", ()):
            if row["words"][0] == 2**32 - 1:
                print(f"{name} maximum radial word: uniform={row['uniform']:.9g}, "
                      f"clamped={row['clamped_uniform']:.9g}, "
                      f"log={row['log']:.9g} (reference {row['reference_log_at_observed_input']:.9g}), "
                      f"radius={row['radius']:.9g} (from observed log "
                      f"{row['binary64_radius_from_observed_log']:.9g}), "
                      f"normal magnitude={row['unmodified_normal_magnitude']:.9g}")
    if args.expect_stable_near_one:
        for name, route in report["routes"].items():
            upper = route["forced"][7]
            changes = route["paired_sample_changes"]
            print(f"{name}: upper-grid {'PASS' if upper['passed'] else 'FAIL'}, "
                  f"{len(route['failed_tests'])} failed statistical tests, "
                  f"{sum(changes['changed_by_lane'])} changed sample components, "
                  f"maximum sample change {max(changes['max_absolute_change_by_lane']):.9g}")
        return 0 if report["stable_log_experiment_passed"] else 1
    if args.expect_unbounded_baseline:
        observed = report["expected_unbounded_baseline_observed"]
        additional = report["additional_baseline_forced_failures"]
        print("Expected unbounded baseline signature observed" if observed else "Expected baseline signature missing")
        for name, indices in additional.items():
            if indices:
                print(f"{name}: additional forced-control failures at zero-based indices {indices}")
        for name, route in report["routes"].items():
            print(f"{name}: range [{min(lane['min'] for lane in route['lanes']):.8g}, "
                  f"{max(lane['max'] for lane in route['lanes']):.8g}], "
                  f"{len(route['failed_tests'])} failed statistical tests, "
                  f"{sum(not row['passed'] for row in route['forced'])} failed forced controls")
        return 0 if observed and not any(additional.values()) else 1
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
