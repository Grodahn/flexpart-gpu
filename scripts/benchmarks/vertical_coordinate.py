#!/usr/bin/env python3
"""Audit the archived #405 record against its pinned shaders and retained inputs."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
REVISION = "02200486b686d1e9fb4626da06a57b7687b0c32b"
SHADERS = "src/bin/vertical-coordinate-probe"
RECORD = ROOT / "docs/research/vertical-coordinate-precision-405/record.json"
SCHEMA = "flexpart-gpu.vertical-coordinate-405.record.v1"
SOURCES = {
    "A_absolute_f32": "a_absolute_f32", "B_metre_split": "b_metre_split",
    "B_metre_split_branched": "b_metre_split_branched", "C_binary_band_split": "c_binary_band_split",
    "C_centimetre_split": "c_centimetre_split", "D_compensated": "d_compensated",
    "D_compensated_guarded": "d_compensated_guarded", "F_fixed_point": "f_fixed_point",
    "accumulate": "accumulate", "benchmark": "benchmark",
}
CANDIDATES = [name for name in SOURCES if name[1] == "_"]
# These formats must store the same bits on every device as in the host emulation.
REPRODUCIBLE = [name for name in CANDIDATES if name not in ("C_centimetre_split", "D_compensated")]


def require(condition, message):
    """Reject inconsistent or incomplete evidence."""
    if not condition:
        raise ValueError(message)


def digest(contents):
    """SHA-256 with LF line ends, equal on every checkout."""
    return hashlib.sha256(contents.replace(b"\r\n", b"\n")).hexdigest()


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def historical_shader(path):
    """Read the exact local Git blob without replacements, filters, or fetching."""
    source = f"{REVISION}:{path}"
    try:
        return subprocess.run(
            ["git", "--no-replace-objects", "--no-lazy-fetch", "cat-file", "blob", source],
            cwd=ROOT, check=True, capture_output=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as error:
        raise ValueError(f"cannot read historical shader {source}") from error


def audit(path=RECORD):
    """Check the committed record: shaders, inputs and the findings that the note states."""
    document = load(path)
    require(document["schema"] == SCHEMA, "unexpected schema")
    require(document.get("revision") == REVISION, "unexpected historical revision")
    hashes = document["shader_sha256"]
    require(set(hashes) == set(SOURCES), "unexpected historical shader set")
    for name, stem in SOURCES.items():
        shader = f"{SHADERS}/{stem}.wgsl"
        require(digest(historical_shader(shader)) == hashes[name],
                f"historical shader hash mismatch: {REVISION}:{shader}")
    numerics = document["numerics"]
    for name, expected in numerics["inputs_sha256"].items():
        require(digest((ROOT / name).read_bytes()) == expected, f"{name} changed after the measurement")
    for device in numerics["devices"].values():
        different = device["device_words_different_from_host_emulation"]
        require(all(different[name] == 0 for name in REPRODUCIBLE), "a device result is not reproducible")
        require(different["D_compensated"] > 0, "the note says that the compiler removes the compensation")
    cases = numerics["cases"]
    require(sum(case["original_heights_reproduced"] for case in cases) == 16 * 8 + 8 * 2,
            "the original heights are incomplete")
    for case in cases:
        require(set(case["candidates"]) == set(CANDIDATES), f"{case['id']}: missing candidate")
        plain, absolute = (case["candidates"][name]["horizons"] for name in ("D_compensated", "A_absolute_f32"))
        require(plain == absolute, f"{case['id']}: unguarded compensation differs from A")
    timing = document["performance"]
    require(timing["particles"] == 1_000_000 and timing["record_bytes"] == 96, "unexpected workload")
    require(timing["adapter"]["adapter_class"] == "hardware_gpu", "no hardware timing")
    measured = {row["candidate"] for row in timing["runs"] if row["work"] == "update"}
    require(measured == set(CANDIDATES), "a candidate has no timing")
    require(any(row["input"] == "ordinary_adjacent_words" for row in timing["runs"]),
            "the placement of the second word has no timing")
    return document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("audit")
    parser.parse_args()
    try:
        audit()
    except (ValueError, KeyError, OSError) as error:
        parser.exit(1, f"vertical coordinate record: {error}\n")
    print("vertical coordinate record: consistent")


if __name__ == "__main__":
    sys.exit(main())
