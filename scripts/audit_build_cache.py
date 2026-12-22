#!/usr/bin/env python3
"""Measure full cold/warm/clean technical gates without reusing scientific results."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import time

from oracle_build_cache import atomic_json
from oracle_reference import resolve_execution


def audit(root: Path, output: Path) -> None:
    """Retain each complete gate invocation and compare its authoritative fixtures."""
    output.mkdir(parents=True, exist_ok=False)
    gate = root / "target/ci-gate"
    selection = resolve_execution(root=root)
    # Only the build receipts are invalidated to measure a compilation-cache miss.
    # Docker layers and unrelated Cargo caches remain available.
    for receipt in (root / f"target/oracle-cache/flexpart-{selection.version}").glob("*/build.json"):
        if json.loads(receipt.read_bytes())["identity"]["reference_manifest_sha256"] == selection.manifest_sha256:
            receipt.unlink()
    rows = []
    fixtures = {}
    for name, extra in (("cold", []), ("warm", []), ("clean", ["--clean"])):
        log = output / f"{name}.log"
        started = time.monotonic()
        with log.open("wb") as stream:
            result = subprocess.run(["bash", "scripts/ci-gate.sh", "--particles", "1000",
                                     "--require-flex-extract-oracle", *extra], cwd=root,
                                    stdout=stream, stderr=subprocess.STDOUT)
        row = {"mode": name, "elapsed_seconds": time.monotonic() - started,
               "exit_code": result.returncode, "terminal_bytes": log.stat().st_size}
        rows.append(row)
        atomic_json(output / "measurements.json", {"runs": rows})
        # Preserve oracle-run symlinks, including intentionally dangling build links.
        shutil.copytree(gate, output / name, symlinks=True)
        if result.returncode:
            raise RuntimeError(f"{name} technical gate failed; see {log}")
        status = json.loads((gate / "oracle-build-status.json").read_text())
        expected = "REUSED" if name == "warm" else "REBUILT"
        if status["status"] != expected:
            raise ValueError(f"{name}: expected {expected}, got {status['status']}")
        row["oracle_build_status"] = status["status"]
        build = json.loads((gate / "oracle-build.json").read_text())
        row["executable_sha256"] = build["oracle_executable_sha256"]
        row["cache_key"] = status["cache_key"]
        # The gate itself checks all comparisons, provenance, symbols, pristine
        # checkout, GPU adapter and test markers freshly. These exact normative
        # payloads add cross-run equivalence rather than replace those checks.
        current = {}
        for relative in ("met-a/interpolation/contract-v2.json",
                         "met-a/w-production-oracle/w-production-oracle-v2.json",
                         "met-a/vertical-column/routine-oracle-output.txt",
                         "met-a/vertical-column/real-routine-oracle-output.txt",
                         "met-a/vertical-column/conformance-output.txt",
                         "met-a/vertical-column/real-conformance-output.txt"):
            payload = (gate / "originals" / relative).read_bytes()
            if not payload:
                raise ValueError(f"missing scientific payload: {relative}")
            current[relative] = hashlib.sha256(payload).hexdigest()
        if fixtures and current != fixtures:
            raise ValueError(f"{name}: scientific payload drift")
        fixtures = current
        row["scientific_payload_sha256"] = current
        build_log = (gate / "oracle-build.log").read_text(errors="replace")
        row["full_fortran_compiler_commands"] = 0 if name == "warm" else sum(
            line.startswith("gfortran ") for line in build_log.splitlines())
        row["retained_build_log_bytes"] = (gate / "oracle-build.log").stat().st_size
        atomic_json(output / "measurements.json", {"runs": rows})
        print(json.dumps(row, separators=(",", ":")), flush=True)
    if rows[0]["cache_key"] != rows[1]["cache_key"]:
        raise ValueError("unchanged warm run did not reuse the exact cold identity")
    if len({row["executable_sha256"] for row in rows}) != 1:
        raise ValueError("cold/warm/clean executable drift")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("target/build-cache-audit"))
    args = parser.parse_args()
    audit(Path(__file__).resolve().parents[1], args.output.resolve())
