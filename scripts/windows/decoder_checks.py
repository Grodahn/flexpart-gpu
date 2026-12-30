#!/usr/bin/env python3
"""Build and test the native ecCodes decoder on Windows x64 and prove what ran (#602).

Run it from a shell with the environment of ``provision_eccodes.ps1``. Cargo also returns
success when a filter matches no test. Each step therefore needs exactly the tests that the
source declares: a filtered, missing or ignored test is a failure.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = Path(__file__).with_name("eccodes-win-64.json")
TARGET = "x86_64-pc-windows-msvc"
CARGO = ["--locked", "--target", TARGET, "--features", "eccodes"]
GENUINE = "test_prepared_flex_extract_genuine_analysis_matches_independent_decode"
GENUINE_FILE = "fixtures/meteorology/prepared-flex-extract-v1/1994102321.grib"
GENUINE_SHA256 = "e77663b63b6e0a6a421ae0d47f05db1c6d0dd82d4f4e02a81a921506dedb4bfd"
DECLARATION = re.compile(r"#\[test\]\s*((?:#\[[^\n]*\]\s*)*)fn (\w+)")
RESULT = re.compile(r"^test (\S+) \.\.\. (\w+)", re.M)


def require(condition, message):
    """Reject missing evidence instead of reporting success."""
    if not condition:
        raise ValueError(message)


def declared_tests(source):
    """Return the names of the active and of the ignored tests in a Rust source."""
    tests = DECLARATION.findall(source)
    require(len(tests) == source.count("#[test]"), "a test declaration was not understood")
    ignored = {name for attributes, name in tests if "#[ignore" in attributes}
    return {name for _, name in tests} - ignored, ignored


def check_log(log, passed, ignored=frozenset()):
    """Require one ``ok`` for each expected test and no other result."""
    results = RESULT.findall(log)
    names = [name for name, _ in results]
    require(len(names) == len(set(names)), "a test ran twice")
    actual = {result: {name for name, found in results if found == result} for _, result in results}
    require(passed, "no test is expected")
    require(actual.pop("ok", set()) == set(passed), f"expected {sorted(passed)}, got {results}")
    require(actual.pop("ignored", set()) == set(ignored), f"unexpected ignored tests: {results}")
    require(not actual, f"unexpected results: {actual}")


def output(*command):
    """Return the output of a successful command."""
    return subprocess.run(command, cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def run(command, log, environment):
    """Run Cargo, keep its complete log and return it."""
    print("$", " ".join(command), flush=True)
    with log.open("wb") as stream:
        code = subprocess.run(command, cwd=ROOT, env=environment, stdout=stream, stderr=subprocess.STDOUT).returncode
    text = log.read_text(encoding="utf-8", errors="replace")
    print("\n".join(text.splitlines()[-40:] if code else text.splitlines()[-4:]), flush=True)
    require(code == 0, f"exit code {code}: {log}")
    return text


def steps():
    """Yield name, Cargo test arguments, required and ignored tests."""
    active, ignored = {}, {}
    for target in ("eccodes_binding", "prepared_flex_extract", "prepared_weather_dataset", "dataset_admission"):
        source = (ROOT / f"tests/{target}.rs").read_text(encoding="utf-8")
        active[target], ignored[target] = declared_tests(source)
    decoder = active["prepared_flex_extract"]
    require(GENUINE in decoder, "the genuine-analysis test does not exist")
    serial = "--test-threads=1"
    yield "binding", ["eccodes_binding", "--", serial], active["eccodes_binding"], ignored["eccodes_binding"]
    yield "genuine", ["prepared_flex_extract", "--", "--exact", GENUINE, serial], {GENUINE}, set()
    yield ("decoder", ["prepared_flex_extract", "--", "--skip", GENUINE, serial], decoder - {GENUINE},
           ignored["prepared_flex_extract"])
    yield ("dataset", ["prepared_weather_dataset", "--", serial], active["prepared_weather_dataset"],
           ignored["prepared_weather_dataset"])
    yield "admission", ["dataset_admission", "--", serial], active["dataset_admission"], ignored["dataset_admission"]


def main():
    """Run all steps and write the provenance only after the last one passed."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "target/windows-eccodes",
                        help="new directory for the logs and provenance.json")
    folder = parser.parse_args().output.resolve()
    folder.mkdir(parents=True)
    require(not output("git", "status", "--porcelain"), "the checkout is not clean")
    genuine = hashlib.sha256((ROOT / GENUINE_FILE).read_bytes()).hexdigest()
    require(genuine == GENUINE_SHA256, f"{GENUINE_FILE} has SHA-256 {genuine}")
    identity = folder / "loaded-eccodes.json"
    environment = {**os.environ, "FLEXPART_ECCODES_IDENTITY_OUTPUT": str(identity)}

    run(["cargo", "build", *CARGO, "--bin", "m1-scale-run"], folder / "build.log", environment)
    passed = {}
    for name, arguments, active, ignored in steps():
        log = run(["cargo", "test", *CARGO, "--test", *arguments], folder / f"{name}.log", environment)
        check_log(log, active, ignored)
        passed[name] = sorted(active)
    require(not output("git", "status", "--porcelain"), "the build changed the checkout")

    provenance = {
        "schema": "flexpart-gpu.windows-eccodes-check.v1", "state": "PASS",
        "source_revision": output("git", "rev-parse", "HEAD"),
        "pull_request_head": os.environ.get("PULL_REQUEST_HEAD") or None,
        "runner_image": os.environ.get("ImageVersion"),
        "target": TARGET, "rustc": output("rustc", "-vV").splitlines(),
        "cargo_lock_sha256": hashlib.sha256((ROOT / "Cargo.lock").read_bytes()).hexdigest(),
        "package": json.loads(PACKAGE.read_text(encoding="utf-8")),
        "loaded": json.loads(identity.read_text(encoding="utf-8")),
        "genuine_grib_sha256": genuine, "passed_tests": passed,
    }
    (folder / "provenance.json").write_text(json.dumps(provenance, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(provenance, indent=1))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"FAIL: {error}")
