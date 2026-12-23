#!/usr/bin/env python3
"""Record the ``logf`` words of the pinned FLEXPART 11.2 environment for #424.

``run``     evaluates every list with the C library of the locked Fortran image.
``verify``  rebuilds the argument lists and checks the committed words offline.

The M1 list holds the 9,864 ratios and logarithms that the original height
integration used in #313. The interval list covers the 16 table intervals of the
algorithm at both edges and in the middle for several exponents, 1.0 with its
neighbors, and both ends of the normal range.
"""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from oracle_ci_images import load_lock, locked_image  # noqa: E402

FIXTURE = ROOT / "fixtures/vertical/pinned-logf-424-v1"
OBSERVATIONS = ROOT / "docs/w-slope-attribution-313/observations.zip"
PROBE = ROOT / "scripts/vertical/pinned_logf.c"
ENVIRONMENT = "resolute-eccodes-2.34.1"
SCHEMA = "flexpart-gpu.pinned-logf.v1"
MEMBERS = ("1994102321", "1994102400", "1994102403")
# Layout of the #313 probe stream: metric, target, then per cell 4 surface words and 7 lanes.
LEVELS, CELLS, SURFACE, LANES = 138, 12, 4, 7
STATE_START = 8 + LEVELS
PRESSURE, TV, LOG_PRESSURE, LOG_TV = 2, 3, 5, 6
FIRST_INTERVAL, INTERVAL_WORDS, INTERVALS = 0x3F330000, 1 << 19, 16
EXPONENTS = range(-3, 4)
ONE, FIRST_NORMAL, END_NORMAL = 0x3F800000, 0x00800000, 0x7F800000
# Without these features glibc selects the logf variant without fused multiply-add.
VARIANTS = {"default": "", "without_fma": "glibc.cpu.hwcaps=-FMA,-FMA4,-AVX2"}


def require(condition, message):
    """Reject incomplete or changed evidence."""
    if not condition:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def pack(words):
    return struct.pack(f"<{len(words)}I", *words)


def unpack(data):
    require(len(data) % 4 == 0, "incomplete word list")
    return struct.unpack(f"<{len(data) // 4}I", data)


def ratio_word(numerator, denominator):
    """Binary32 quotient; binary64 has enough digits to round only once in effect."""
    return struct.unpack("<I", struct.pack("<f", numerator / denominator))[0]


def m1_pairs(path=OBSERVATIONS):
    """Return the original (ratio, logarithm) words of #313: pressure, then temperature."""
    pairs = []
    with zipfile.ZipFile(path) as archive:
        for member in MEMBERS:
            data = archive.read(f"{member}.probe.f32")
            values, words = struct.unpack(f"<{len(data) // 4}f", data), unpack(data)
            for cell in range(CELLS):
                start = STATE_START + cell * (SURFACE + LANES * LEVELS) + SURFACE
                pressure, tv, log_pressure, log_tv = (
                    start + lane * LEVELS for lane in (PRESSURE, TV, LOG_PRESSURE, LOG_TV))
                for level in range(1, LEVELS):
                    pairs.append((ratio_word(values[pressure + level - 1], values[pressure + level]),
                                  words[log_pressure + level]))
                    pairs.append((ratio_word(values[tv + level], values[tv + level - 1]), words[log_tv + level]))
    return pairs


def interval_arguments():
    """Return the fixed argument list outside the M1 ratios."""
    words = {ONE - 1, ONE, ONE + 1, FIRST_NORMAL, END_NORMAL - 1}
    for exponent in EXPONENTS:
        for interval in range(INTERVALS):
            first = FIRST_INTERVAL + (exponent << 23) + interval * INTERVAL_WORDS
            last = first + INTERVAL_WORDS - 1
            words |= {first, first + 1, first + INTERVAL_WORDS // 2, last - 1, last}
    return sorted(words)


def interleave(arguments, results):
    require(len(arguments) == len(results), "incomplete library output")
    return pack([word for pair in zip(arguments, results, strict=True) for word in pair])


def container(image, tunables, script, stdin=b"", mount=None):
    """Run one shell command in the locked image without network."""
    command = ["docker", "run", "--rm", "-i", "--network", "none"]
    if tunables:
        command += ["-e", f"GLIBC_TUNABLES={tunables}"]
    command += ["-v", f"{mount}:/probe:ro", image, "bash", "-ec",
                "gcc -O2 -fno-builtin /probe/pinned_logf.c -o /tmp/probe -lm; " + script]
    return subprocess.run(command, input=stdin, stdout=subprocess.PIPE, check=True).stdout


def run(_):
    """Evaluate all lists with both library variants and publish the fixture."""
    lock = locked_image(ROOT, "fortran", pull=False, environment=ENVIRONMENT)
    pairs, intervals = m1_pairs(), interval_arguments()
    arguments = [argument for argument, _ in pairs] + intervals
    outputs, exhaustive = {}, {}
    for name, tunables in VARIANTS.items():
        def probe(script, stdin=b"", tunables=tunables):
            return container(lock["reference"], tunables, script, stdin, PROBE.parent)
        outputs[name] = unpack(probe("/tmp/probe", pack(arguments)))
        exhaustive[name] = probe(f"/tmp/probe {FIRST_NORMAL} {END_NORMAL} | sha256sum").decode().split()[0]
    require(len(set(outputs.values())) == 1 and len(set(exhaustive.values())) == 1, "the library variants differ")
    results = outputs["default"]
    require(results[:len(pairs)] == tuple(word for _, word in pairs), "the library differs from an original logarithm")
    identity = container(lock["reference"], "", "/tmp/probe version; sha256sum $(ldd /tmp/probe | awk '/libm/{print $3}');"
                         " gcc --version | head -1", mount=PROBE.parent).decode().splitlines()
    FIXTURE.mkdir(parents=True, exist_ok=True)
    lists = {"m1-ratios.bin": interleave([argument for argument, _ in pairs], results[:len(pairs)]),
             "table-intervals.bin": interleave(intervals, results[len(pairs):])}
    for name, data in lists.items():
        (FIXTURE / name).write_bytes(data)
    report = {
        "schema": SCHEMA, "issue": 424, "environment": ENVIRONMENT,
        "image": {"reference": lock["reference"], "config_id": lock["config_id"], "image_id": lock["image_id"]},
        "library": {"glibc": identity[0], "libm_sha256": identity[1].split()[0], "compiler": identity[2],
                    "variants": VARIANTS},
        "probe_sha256": digest(PROBE.read_bytes().replace(b"\r\n", b"\n")),
        "observations_sha256": digest(OBSERVATIONS.read_bytes()),
        "lists": {name: {"pairs": len(data) // 8, "sha256": digest(data),
                         "output_sha256": digest(pack(unpack(data)[1::2]))} for name, data in lists.items()},
        "every_positive_normal_word": {"first": FIRST_NORMAL, "end": END_NORMAL, "words": END_NORMAL - FIRST_NORMAL,
                                       "output_sha256": exhaustive["default"]},
    }
    (FIXTURE / "report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    verify(argparse.Namespace(fixture=FIXTURE))


def verify(args):
    """Check the committed words against #313, the fixed list and the image lock."""
    fixture = Path(args.fixture)
    report = json.loads((fixture / "report.json").read_bytes())
    require(report["schema"] == SCHEMA, "unknown report schema")
    lock = load_lock(ROOT, ENVIRONMENT)["images"]["fortran"]
    require({key: report["image"][key] for key in ("reference", "config_id")}
            == {key: lock[key] for key in ("reference", "config_id")}, "words of another image")
    require(report["probe_sha256"] == digest(PROBE.read_bytes().replace(b"\r\n", b"\n")), "changed probe")
    require(report["observations_sha256"] == digest(OBSERVATIONS.read_bytes()), "changed #313 observations")
    data = {name: (fixture / name).read_bytes() for name in report["lists"]}
    require(set(data) == {"m1-ratios.bin", "table-intervals.bin"}, "unexpected lists")
    for name, content in data.items():
        record = report["lists"][name]
        require(record["sha256"] == digest(content) and record["pairs"] * 8 == len(content), f"changed list {name}")
        require(record["output_sha256"] == digest(pack(unpack(content)[1::2])), f"changed output of {name}")
    require(data["m1-ratios.bin"] == pack([word for pair in m1_pairs() for word in pair]),
            "the M1 list differs from the #313 observations")
    require(list(unpack(data["table-intervals.bin"])[::2]) == interval_arguments(), "changed interval arguments")
    print(json.dumps({"state": "PASS", "pairs": {name: row["pairs"] for name, row in report["lists"].items()}}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run").set_defaults(action=run)
    check = commands.add_parser("verify")
    check.add_argument("--fixture", type=Path, default=FIXTURE)
    check.set_defaults(action=verify)
    args = parser.parse_args()
    args.action(args)


if __name__ == "__main__":
    main()
