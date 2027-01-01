"""Evaluate the one-key #650 device capture using the registered release statistics."""

import argparse
import json
import math
from pathlib import Path

import numpy as np

import release_ensemble as ensemble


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


def evaluate(raw, capture_log, executable, revision, adapter):
    registration = ensemble.load(ensemble.FIXTURE / "registration.json")
    device_path = ensemble.FIXTURE / "device-registration.json"
    device = ensemble.load(device_path)
    ensemble.check_calibration(registration)
    reference = ensemble.read_original(ensemble.FIXTURE / "output.txt")
    cell_count = len(ensemble.cells(registration))
    cell_size = registration["ensemble"]["particles_per_cell"]
    records = np.fromfile(raw, dtype="<f4")
    ensemble.require(records.size == cell_count * cell_size * 9, "incomplete capture")
    ensemble.require(np.isfinite(records).all(), "non-finite raw data")
    records = records.reshape(cell_count, cell_size, 9)
    metadata_lines = [line.split("RELEASE-650 CAPTURE ", 1)[1]
                      for line in capture_log.read_text(encoding="utf-8-sig").splitlines()
                      if "RELEASE-650 CAPTURE " in line]
    ensemble.require(len(metadata_lines) == 1, "missing or repeated device capture metadata")
    metadata = json.loads(metadata_lines[0])
    identity = metadata["adapter"]
    ensemble.require(metadata["particles"] == cell_count * cell_size, "metadata count differs")
    ensemble.require(identity["backend"].lower() == "vulkan", "the registration requires Vulkan")
    if adapter == "mx150":
        ensemble.require("MX150" in identity["name"] and identity["adapter_class"] == "hardware_gpu",
                         "capture is not from MX150 hardware")
    else:
        ensemble.require("llvmpipe" in identity["name"].lower()
                         and identity["adapter_class"] == "software_wgsl",
                         "capture is not from Lavapipe software Vulkan")
    cells = []
    cross = np.zeros((3, 3))
    for index, cell in enumerate(records, 1):
        original_sigma = [*reference["G"][index][5:7], 1]
        normalized = cell[:, :3].astype("f8") / original_sigma
        cells.append(summarize(normalized))
        cross += normalized.T @ cell[:, 6:].astype("f8")
    first = cross.T.ravel().tolist()
    verdict = ensemble.judge(registration, cells, first)
    raw_normals = records[:, :, 3:6].reshape(-1, 3)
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
        "schema": "flexpart-gpu.release-initialization-device-result.v1",
        "claim": "Device release stage with raw-normal observation and a first-transport draw probe.",
        "revision": revision,
        "executable_sha256": ensemble.sha256(executable),
        "raw_sha256": ensemble.sha256(raw),
        "capture_log_sha256": ensemble.sha256(capture_log),
        "registration_sha256": ensemble.sha256(ensemble.FIXTURE / "registration.json"),
        "device_registration_sha256": ensemble.sha256(device_path),
        "reference_output_sha256": ensemble.sha256(ensemble.FIXTURE / "output.txt"),
        "run_key": device["run_key"],
        "base_counter": device["base_counter"],
        "capture": metadata,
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
    parser.add_argument("--capture-log", type=Path, required=True)
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--adapter", choices=["mx150", "lavapipe"], required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = evaluate(args.raw, args.capture_log, args.executable, args.revision, args.adapter)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, indent=2, allow_nan=False)
        output.write("\n")
    print(json.dumps({"statistics": result["statistics"], "endpoints": result["endpoints"],
                      "passed": result["passed"]}))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
