"""Evaluate the one-key #650 device capture using the registered release statistics.

The capture follows ``device-registration-addendum-1.json``: the first-transport numbers come from the
fused transport kernel. The evaluation binds both groups of numbers to key and counter by calculating
them again. The first results of ``device-results`` belong to the evaluator at ``be86d8b5``.
"""

import argparse
import json
import math
from pathlib import Path

import numpy as np

import release_ensemble as ensemble


SCHEMA = "flexpart-gpu.release-initialization-device-result.v2"
ADDENDUM = ensemble.FIXTURE / "device-registration-addendum-1.json"
# Columns of one record: turbulent state, release numbers, first-transport numbers.
RELEASE, TRANSPORT = slice(3, 6), slice(6, 9)
COLUMNS = 9
# The process domain of the release starts at 2 * 2^64 (src/physics/rng.rs).
RELEASE_DOMAIN = (0, 0, 2, 0)
WORD = np.uint64(0xFFFFFFFF)
HALF = np.uint64(32)
require = ensemble.require


def philox(counter, key):
    """Philox-4x32-10 (Salmon et al. 2011) for arrays of counter words."""
    words = [np.asarray(word, dtype=np.uint64) for word in counter]
    key = [int(word) for word in key]
    for _ in range(10):
        first = np.uint64(0xD2511F53) * words[0]
        second = np.uint64(0xCD9E8D57) * words[2]
        words = [(second >> HALF) ^ words[1] ^ np.uint64(key[0]), second & WORD,
                 (first >> HALF) ^ words[3] ^ np.uint64(key[1]), first & WORD]
        key = [(key[0] + 0x9E3779B9) & 0xFFFFFFFF, (key[1] + 0xBB67AE85) & 0xFFFFFFFF]
    return words


def limited_pair(first, second):
    """Box-Muller with the limit of gasdev1, in binary64 (langevin_update.wgsl)."""
    first, second = ((word >> np.uint64(8)).astype("f8") / 2**24 for word in (first, second))
    radius = np.sqrt(-2 * np.log(np.maximum(first, 2.0**-24)))
    return [np.clip(radius * turn(2 * np.pi * second), -3, 3) for turn in (np.cos, np.sin)]


def numbers(key, base, stride, ids):
    """The u, v and w number of the block ``base + stride * id`` for each logical ID."""
    offsets = np.asarray(ids, dtype=np.uint64) * np.uint64(stride)
    words, carry = [], offsets >> HALF
    total = (offsets & WORD) + np.uint64(base[0])
    words.append(total & WORD)
    carry += total >> HALF
    for word in base[1:]:
        total = carry + np.uint64(word)
        words.append(total & WORD)
        carry = total >> HALF
    block = philox(words, key)
    return np.stack([*limited_pair(block[0], block[1]), limited_pair(block[2], block[3])[0]], axis=1)


def field(metadata, *path):
    """One field of the capture metadata. A missing field ends the evaluation."""
    value = metadata
    for name in path:
        require(isinstance(value, dict) and name in value, f"missing capture metadata: {'.'.join(path)}")
        value = value[name]
    return value


def check_metadata(metadata, device, addendum, particles):
    """Key, counters and range of the dispatches against the registration."""
    step = addendum["observed"]["step"]
    for path, expected in (
        (("particles",), particles),
        (("logical_ids",), [0, particles - 1]),
        (("release", "key"), device["run_key"]),
        (("release", "process_base"), [a + b for a, b in zip(device["base_counter"], RELEASE_DOMAIN)]),
        (("release", "population"), particles),
        (("transport", "route"), "encode_langevin_fused_gpu"),
        (("transport", "state_equals_production_kernel"), True),
        (("transport", "key"), device["run_key"]),
        (("transport", "base_counter"), device["base_counter"]),
        (("transport", "population"), particles),
        (("transport", "vertical_substeps"), device["vertical_substeps"]),
        (("transport", "dt_seconds"), step["dt_seconds"]),
        (("transport", "rho_grad_over_rho"), step["rho_grad_over_rho"]),
    ):
        found = field(metadata, *path)
        require(found == expected, f"capture metadata {'.'.join(path)}: {found} instead of {expected}")
    for path in (("release", "production_shader_sha256"), ("release", "capture_shader_sha256"),
                 ("transport", "production_shader_sha256"), ("transport", "observation")):
        field(metadata, *path)


def check_addresses(records, device, bound):
    """Bind both groups of numbers to the registered addresses, and to no wrong one.

    ``records`` has one row for each logical ID, in ascending order from zero.
    """
    ids = np.arange(len(records))
    key, base = device["run_key"], device["base_counter"]
    release_base = [a + b for a, b in zip(base, RELEASE_DOMAIN)]
    stride = (2 + device["vertical_substeps"] + 3) // 4
    release = numbers(key, release_base, 1, ids)
    transport = numbers(key, base, stride, ids)
    result = {"bound": bound, "rows": len(records)}
    for name, columns, expected, wrong in (
        ("release", RELEASE, release, {
            "wrong_key": numbers(key[::-1], release_base, 1, ids),
            "counter_plus_one": numbers(key, [release_base[0] + 1, *release_base[1:]], 1, ids),
            "swapped_group": transport}),
        ("transport", TRANSPORT, transport, {
            "wrong_key": numbers(key[::-1], base, stride, ids),
            "counter_plus_one": numbers(key, [base[0] + 1, *base[1:]], stride, ids),
            "release_block": release}),
    ):
        found = records[:, columns].astype("f8")
        gaps = abs(found - expected).max(1)
        agreeing = int((gaps <= bound).sum())
        require(agreeing == len(records),
                f"{name}: {agreeing} of {len(records)} rows have the numbers of the registered address")
        controls = {case: int((abs(found - value).max(1) <= bound).sum()) for case, value in wrong.items()}
        require(not any(controls.values()), f"{name}: rows agree at a wrong address: {controls}")
        result[name] = {"agreeing_rows": agreeing, "largest_gap": float(gaps.max()),
                        "rows_at_wrong_addresses": controls}
    require(np.array_equal(records[:, 2], records[:, 5]), "the vertical state is not its release number")
    return result


def check_release_columns(raw, retained, expected_sha256):
    """State and release numbers have the bytes of the first capture of the same adapter."""
    require(ensemble.sha256(retained) == expected_sha256, "not the registered retained raw file")
    old = np.fromfile(retained, dtype="<u4").reshape(-1, COLUMNS)
    new = np.fromfile(raw, dtype="<u4").reshape(-1, COLUMNS)
    require(np.array_equal(new[:, :6], old[:, :6]), "state or release numbers differ from the retained raw file")
    return {"retained_raw_sha256": expected_sha256, "equal_columns": [0, 1, 2, 3, 4, 5],
            "equal_transport_columns": bool(np.array_equal(new[:, 6:], old[:, 6:]))}


def endpoint_p(count, size):
    """Two-sided equal-tail binomial test, evaluated from the observed atom count."""
    probability = ensemble.upper_tail(3)
    complement = 1 - probability
    log_mass = (
        math.lgamma(size + 1) - math.lgamma(count + 1) - math.lgamma(size - count + 1)
        + count * math.log(probability) + (size - count) * math.log1p(-probability)
    )
    mass = math.exp(log_mass)
    if count <= size * probability:
        tail = mass
        for k in range(count, 0, -1):
            mass *= k * complement / ((size - k + 1) * probability)
            tail += mass
    else:
        tail = mass
        for k in range(count, size):
            mass *= (size - k) * probability / ((k + 1) * complement)
            tail += mass
            if mass == 0:
                break
    return min(1.0, 2 * tail)


def summarize(values):
    squares = values * values
    pairs = np.stack([values[:, 0] * values[:, 1], values[:, 0] * values[:, 2],
                      values[:, 1] * values[:, 2]])
    bounds = ensemble.edges()
    return {
        "n": len(values),
        "largest": abs(values).max(0).tolist(),
        "first": values.sum(0).tolist(),
        "second": squares.sum(0).tolist(),
        "pair": pairs.sum(1).tolist(),
        "squares": (pairs * pairs).sum(1).tolist(),
        "neighbour": (values[1:] * values[:-1]).sum(0).tolist(),
        "bins": [
            np.bincount(np.searchsorted(bounds, column, side="right"),
                        minlength=ensemble.CLASSES).tolist() for column in values.T
        ],
    }


def evaluate(raw, retained, capture_log, executable, revision, adapter):
    registration = ensemble.load(ensemble.FIXTURE / "registration.json")
    device_path = ensemble.FIXTURE / "device-registration.json"
    device = ensemble.load(device_path)
    addendum = ensemble.load(ADDENDUM)
    require(addendum["amends"]["sha256"] == ensemble.sha256(device_path), "the addendum amends another file")
    ensemble.check_calibration(registration)
    reference = ensemble.read_original(ensemble.FIXTURE / "output.txt")
    cell_count = len(ensemble.cells(registration))
    cell_size = registration["ensemble"]["particles_per_cell"]
    records = np.fromfile(raw, dtype="<f4")
    require(records.size == cell_count * cell_size * COLUMNS, "incomplete capture")
    require(np.isfinite(records).all(), "non-finite raw data")
    records = records.reshape(cell_count, cell_size, COLUMNS)
    metadata_lines = [line.split("RELEASE-650 CAPTURE ", 1)[1]
                      for line in capture_log.read_text(encoding="utf-8-sig").splitlines()
                      if "RELEASE-650 CAPTURE " in line]
    require(len(metadata_lines) == 1, "missing or repeated device capture metadata")
    metadata = json.loads(metadata_lines[0])
    identity = metadata["adapter"]
    check_metadata(metadata, device, addendum, cell_count * cell_size)
    require(identity["backend"].lower() == "vulkan", "the registration requires Vulkan")
    if adapter == "mx150":
        require("MX150" in identity["name"] and identity["adapter_class"] == "hardware_gpu",
                         "capture is not from MX150 hardware")
    else:
        require("llvmpipe" in identity["name"].lower()
                         and identity["adapter_class"] == "software_wgsl",
                         "capture is not from Lavapipe software Vulkan")
    addresses = check_addresses(records.reshape(-1, COLUMNS), device, addendum["address_check"]["bound"])
    release_columns = check_release_columns(raw, retained, addendum["release_columns"]["retained_raw_sha256"][adapter])
    cells = []
    cross = np.zeros((3, 3))
    for index, cell in enumerate(records, 1):
        original_sigma = [*reference["G"][index][5:7], 1]
        normalized = cell[:, :3].astype("f8") / original_sigma
        cells.append(summarize(normalized))
        cross += normalized.T @ cell[:, TRANSPORT].astype("f8")
    first = cross.T.ravel().tolist()
    verdict = ensemble.judge(registration, cells, first)
    raw_normals = records[:, :, RELEASE].reshape(-1, 3)
    raw_lo = raw_normals.min(0).tolist()
    raw_hi = raw_normals.max(0).tolist()
    raw_support = min(raw_lo) >= -3 and max(raw_hi) <= 3
    endpoint_level = 0.001 / 12
    endpoints = []
    for component, values in zip(ensemble.COMPONENTS, raw_normals.T, strict=True):
        for endpoint in (-3, 3):
            count = int(np.count_nonzero(values == endpoint))
            p = endpoint_p(count, len(values))
            endpoints.append({"component": component, "endpoint": endpoint, "count": count, "p": p})
    return {
        "schema": SCHEMA,
        "claim": "Device release stage, and the numbers that the fused transport kernel consumes after it.",
        "revision": revision,
        "executable_sha256": ensemble.sha256(executable),
        "raw_sha256": ensemble.sha256(raw),
        "capture_log_sha256": ensemble.sha256(capture_log),
        "registration_sha256": ensemble.sha256(ensemble.FIXTURE / "registration.json"),
        "device_registration_sha256": ensemble.sha256(device_path),
        "reference_output_sha256": ensemble.sha256(ensemble.FIXTURE / "output.txt"),
        "addendum_sha256": ensemble.sha256(ADDENDUM),
        "capture": metadata,
        "addresses": addresses,
        "release_columns": release_columns,
        "statistics": verdict,
        "metrics": ensemble.tests(cells, first),
        "cells": cells,
        "raw_support": {"min": raw_lo, "max": raw_hi, "passed": raw_support},
        "endpoint_level": endpoint_level,
        "endpoints": endpoints,
        "passed": ensemble.passes(verdict) and raw_support
        and all(row["p"] >= endpoint_level for row in endpoints),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--retained-raw", type=Path, required=True,
                        help="raw file of the first capture of this adapter")
    parser.add_argument("--capture-log", type=Path, required=True)
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--adapter", choices=["mx150", "lavapipe"], required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = evaluate(args.raw, args.retained_raw, args.capture_log, args.executable, args.revision, args.adapter)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2, allow_nan=False)
        output.write("\n")
    print(json.dumps({"statistics": result["statistics"], "endpoints": result["endpoints"],
                      "addresses": result["addresses"], "release_columns": result["release_columns"],
                      "passed": result["passed"]}))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
