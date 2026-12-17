#!/usr/bin/env python3
"""Regenerate the #180/#213 top-boundary observations on FLEXPART 11.2 (#322, package 322-A).

Successor of fixtures/transport/top-boundary-v1 (#180) and top-boundary-v2
(#213), which stay immutable and replayable on 11.1. The unchanged drivers,
observers and link recipes run through ``top_boundary_oracle_11_2.sh`` against
the qualified #318 11.2 objects, then once more against an independent fresh
build of the same pinned release. Decoding and call-linkage checks reuse the
existing #180/#213 verifiers, so the 11.2 rows meet the same structural
contract. Observer transparency is re-proved by the unwrapped control link.

Written artifacts (fixtures/transport/top-boundary-v3/):

- input.txt: the #118 profile input both experiments consume;
- direct-180/{output.txt,report.json}: #180 PUSH/ADVANCE observations;
- flagged-213/{output.txt,output-unwrapped.txt,report.json}: #213 cases;
- reproducibility.json: cache build versus independent fresh build;
- comparison-11.1.json: diagnostic raw/decoded comparison with v1/v2;
- run_manifest.json: #53 oracle-only receipt; manifest.json: file hashes.

Usage:
    python scripts/transport/regenerate_top_boundary_11_2.py          # generate
    python scripts/transport/regenerate_top_boundary_11_2.py --audit  # offline audit
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import oracle_release_probe as probe  # noqa: E402
import verify_flagged_top_boundary_oracle as flagged  # noqa: E402
import verify_top_boundary_oracle as direct  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402

ROOT = HERE.parents[1]
FIXTURE = ROOT / "fixtures/transport/top-boundary-v3"
FAMILY = "PHYS-TOP-180-213"
INPUT = ROOT / "fixtures/interpolation/shared-height-v1/input.txt"
RECIPE = 'bash "$REPOSITORY/scripts/transport/top_boundary_oracle_11_2.sh"'
TOOLS = [
    "scripts/transport/top_boundary_oracle_11_2.sh",
    "scripts/transport/regenerate_top_boundary_11_2.py",
    "scripts/transport/top_boundary_oracle.f90",
    "scripts/transport/flagged_top_boundary_oracle.f90",
    "scripts/transport/flagged_top_observer.f90",
    "scripts/transport/flagged_top_link.sh",
    "scripts/transport/verify_top_boundary_oracle.py",
    "scripts/transport/verify_flagged_top_boundary_oracle.py",
    "scripts/interpolation/w_production_oracle.sh",
    "scripts/oracle_release_probe.py",
]
BUILD_ARTIFACTS = [
    "w-production-oracle", "w-production-oracle-driver.o", "w-production-oracle.nm",
    "w-production-oracle.call-sites", "w-production-oracle.link-map", "linked-objects.txt",
    "compiler-identity.txt", "advance_mod.original.o", "advance-original.text",
    "advance-exported.text", "advance-original.disassembly", "advance-exported.disassembly",
    "executable.disassembly", "advance-original.elf", "advance-exported.elf",
]
EXPERIMENTS = {
    "direct-180": {"issue": 180, "outputs": ["output.txt"], "extra": []},
    "flagged-213": {"issue": 213, "outputs": ["output.txt", "output-unwrapped.txt"],
                    "extra": ["flagged-top-observer.o", "unwrapped-control", "unwrapped-control.link-map"]},
}
FIXTURE_FILES = [
    "input.txt", "direct-180/output.txt", "direct-180/report.json",
    "flagged-213/output.txt", "flagged-213/output-unwrapped.txt", "flagged-213/report.json",
    "reproducibility.json", "comparison-11.1.json", "run_manifest.json",
]
SCHEMA = {"id": "flexpart-gpu.top-boundary-fixture", "version": 3}
REPORT_SCHEMA = {"id": "flexpart-gpu.top-boundary-research", "version": 3}
require = probe.require
text_digest = probe.text_sha256


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def non_observation_lines(path: Path) -> list[str]:
    return [line for line in path.read_text().splitlines() if not line.startswith("OBS ")]


def decode(experiment: str, output: Path) -> dict:
    """Same structural decoders and coverage contracts as the 11.1 evidence."""
    return direct.decode(output) if experiment == "direct-180" else flagged.decode(output)


def linkage(experiment: str, build: Path) -> list:
    return direct.verify_linkage(build) if experiment == "direct-180" else flagged.verify_linkage(build)


def audit_execution(experiment: str, run: Path, qualified: probe.QualifiedBuild) -> dict:
    """Reconstruct linkage, object identity and observer transparency of one run."""
    build = run / experiment / "build"
    exported = build / "advance-reexported.o"
    upstream = build / "upstream"
    require(digest(build / "advance_mod.original.o") == qualified.artifacts_sha256["advance_mod.o"],
            "advance_mod.o is not the qualified original object")
    require((build / "advance-original.text").read_bytes() == (build / "advance-exported.text").read_bytes(),
            "reference instruction bytes modified")
    edges = linkage(experiment, build)
    linked = (build / "linked-objects.txt").read_text().splitlines()
    require(linked == sorted(set(linked)) and "advance_mod.o" in linked and "FLEXPART.o" not in linked,
            "incorrect linked-object inventory")
    for name in linked:
        if name != "advance_mod.o":
            require(digest(upstream / name) == qualified.artifacts_sha256[name],
                    f"linked object differs from the qualified build: {name}")
    if experiment == "flagged-213":
        require(non_observation_lines(run / experiment / "output.txt")
                == non_observation_lines(run / experiment / "output-unwrapped.txt"),
                "observer changed genuine routine outputs")
    science = decode(experiment, run / experiment / "output.txt")
    files = [f"{experiment}/{name}" for name in EXPERIMENTS[experiment]["outputs"]]
    files += [f"{experiment}/build/{name}" for name in BUILD_ARTIFACTS + EXPERIMENTS[experiment]["extra"]]
    files += [f"{experiment}/driver-build-run.log", "input.txt"]
    provenance = qualified.provenance()
    provenance.pop("artifacts_sha256")
    provenance.update({
        "compiler": (build / "compiler-identity.txt").read_text().strip(),
        "driver_flags": ["-O0", "-fopenmp", "-mcmodel=large"],
        "tools_sha256": {tool: text_digest(ROOT / tool) for tool in TOOLS},
        "linked_objects_sha256": {name: digest(upstream / name) for name in linked},
        "artifacts_sha256": {name: digest(run / name) for name in files},
        "verified_call_edges": edges,
        "symbol_export": "pushpartdown visibility only on a scratch copy; .text bytes identical",
        "unwrapped_control_exact": experiment == "flagged-213",
    })
    exported.unlink(missing_ok=True)
    return {
        "schema": REPORT_SCHEMA, "issue": EXPERIMENTS[experiment]["issue"], "regeneration_issue": 322,
        "validation_level": "direct_pinned_routines_synthetic_research_only",
        "comparison_policy": "Exact raw output and decoded observations; no GPU tolerance established.",
        "science": science, "provenance": provenance, "state": "PASS",
    }


def execute(qualified: probe.QualifiedBuild, run: Path) -> dict:
    probe.run_probe(qualified, run, RECIPE)
    require(text_digest(run / "input.txt") == text_digest(INPUT), "input is not the #118 profile fixture")
    return {experiment: audit_execution(experiment, run, qualified) for experiment in EXPERIMENTS}


def compare_with_legacy(reports: dict, outputs: dict[str, Path]) -> dict:
    """Diagnostic comparison with the 11.1 evidence; never a parity verdict."""
    legacy = {"direct-180": ROOT / "fixtures/transport/top-boundary-v1",
              "flagged-213": ROOT / "fixtures/transport/top-boundary-v2"}
    result = {}
    for experiment, directory in legacy.items():
        old = json.loads((directory / "report.json").read_text())
        names = EXPERIMENTS[experiment]["outputs"]
        result[experiment] = {
            "legacy_fixture": directory.relative_to(ROOT).as_posix(),
            "legacy_revision": old["provenance"]["pinned_commit"],
            "raw_bytes_identical": {name: digest(outputs[experiment].parent / name) == digest(directory / name)
                                    for name in names},
            "decoded_science_identical": reports[experiment]["science"] == old["science"],
        }
    return {"schema": {"id": "flexpart-gpu.top-boundary-legacy-comparison", "version": 1},
            "purpose": "Explains whether the 11.2 regeneration changed the 11.1 expectations.",
            "experiments": result}


def write_json(path: Path, document: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(document, indent=2) + "\n").encode())


def generate() -> int:
    require(not FIXTURE.exists(), f"{FIXTURE} exists; v3 is immutable, use --audit")
    qualified = probe.qualified_build(ROOT)
    scratch = ROOT / "target/oracle-11.2/top-boundary" / uuid.uuid4().hex[:12]
    first = execute(qualified, scratch / "cache-run")
    fresh = probe.fresh_build(qualified, scratch / "fresh-build")
    second = execute(fresh, scratch / "fresh-run")
    for experiment in EXPERIMENTS:
        require(first[experiment]["science"] == second[experiment]["science"],
                f"{experiment}: independent build changed decoded observations")
        for name in EXPERIMENTS[experiment]["outputs"]:
            require(digest(scratch / "cache-run" / experiment / name) == digest(scratch / "fresh-run" / experiment / name),
                    f"{experiment}: independent build changed raw {name}")
    (FIXTURE / "direct-180").mkdir(parents=True)
    (FIXTURE / "flagged-213").mkdir()
    (FIXTURE / "input.txt").write_bytes((scratch / "cache-run/input.txt").read_bytes())
    for experiment in EXPERIMENTS:
        for name in EXPERIMENTS[experiment]["outputs"]:
            (FIXTURE / experiment / name).write_bytes((scratch / "cache-run" / experiment / name).read_bytes())
        write_json(FIXTURE / experiment / "report.json", first[experiment])
    write_json(FIXTURE / "reproducibility.json", {
        "schema": {"id": "flexpart-gpu.top-boundary-reproducibility", "version": 3}, "state": "PASS",
        "comparison": "exact raw bytes and decoded observations; qualified cache build versus independent fresh build",
        "experiments": {experiment: {
            "raw_sha256": {name: digest(FIXTURE / experiment / name) for name in EXPERIMENTS[experiment]["outputs"]},
            "runs": [{"build_origin": origin, "provenance": runs[experiment]["provenance"]}
                     for origin, runs in (("cache", first), ("fresh", second))],
        } for experiment in EXPERIMENTS},
    })
    write_json(FIXTURE / "comparison-11.1.json",
               compare_with_legacy(first, {e: FIXTURE / e / "output.txt" for e in EXPERIMENTS}))
    probe.write_receipt(
        qualified, family=FAMILY, case_document=FIXTURE / "input.txt",
        inputs={tool: ROOT / tool for tool in TOOLS},
        outputs={name: FIXTURE / name for name in FIXTURE_FILES if name not in ("run_manifest.json", "input.txt")},
        probe_executable=scratch / "cache-run/flagged-213/build/w-production-oracle",
        destination=FIXTURE / "run_manifest.json",
        notes=["Successor of fixtures/transport/top-boundary-v1 (#180) and -v2 (#213) on 11.1."])
    write_json(FIXTURE / "manifest.json", {
        "schema": SCHEMA, "reference_version": qualified.selection.version,
        "pinned_commit": qualified.selection.pinned_commit,
        "families": ["PHYS-TOP-180", "PHYS-TOP-213"],
        "files_sha256": {name: digest(FIXTURE / name) for name in FIXTURE_FILES},
        "decoded_science_sha256": {e: hashlib.sha256(json.dumps(first[e]["science"], sort_keys=True,
                                   separators=(",", ":")).encode()).hexdigest() for e in EXPERIMENTS},
    })
    print(json.dumps(audit()))
    print(json.dumps({"state": "GENERATED", "scratch": str(scratch)}))
    return 0


def audit(fixture: Path = FIXTURE) -> dict:
    """Offline fail-closed audit of the committed v3 fixture."""
    target = resolve_reference("target", root=ROOT)
    manifest = json.loads((fixture / "manifest.json").read_text())
    require(manifest["schema"] == SCHEMA and manifest["pinned_commit"] == target.pinned_commit,
            "v3 fixture is not bound to the target reference")
    require(set(manifest["files_sha256"]) == set(FIXTURE_FILES), "incomplete v3 file inventory")
    for name, expected in manifest["files_sha256"].items():
        require(digest(fixture / name) == expected, f"changed v3 artifact: {name}")
    require(text_digest(fixture / "input.txt") == text_digest(INPUT), "changed #118 profile input")
    flagged.audit_v1()
    repro = json.loads((fixture / "reproducibility.json").read_text())
    require(repro["state"] == "PASS", "missing reproducibility record")
    for experiment, spec in EXPERIMENTS.items():
        report = json.loads((fixture / experiment / "report.json").read_text())
        require(report["schema"] == REPORT_SCHEMA and report["issue"] == spec["issue"]
                and report["state"] == "PASS", f"{experiment}: wrong report identity")
        require(report["science"] == decode(experiment, fixture / experiment / "output.txt"),
                f"{experiment}: decoded report and raw output disagree")
        provenance = report["provenance"]
        require(provenance["pinned_commit"] == target.pinned_commit, f"{experiment}: wrong revision")
        require(provenance["tools_sha256"] == {tool: text_digest(ROOT / tool) for tool in TOOLS},
                f"{experiment}: stale driver/recipe/verifier identity")
        for name in spec["outputs"]:
            require(provenance["artifacts_sha256"][f"{experiment}/{name}"] == digest(fixture / experiment / name),
                    f"{experiment}: report does not bind {name}")
        if experiment == "flagged-213":
            require(provenance["unwrapped_control_exact"] is True
                    and non_observation_lines(fixture / experiment / "output.txt")
                    == non_observation_lines(fixture / experiment / "output-unwrapped.txt"),
                    "observer transparency not proved")
        runs = repro["experiments"][experiment]["runs"]
        require([run["build_origin"] for run in runs] == ["cache", "fresh"], f"{experiment}: two builds required")
        require(runs[0]["provenance"] == provenance, f"{experiment}: baseline is not the cache execution")
        require(runs[0]["provenance"]["artifacts_sha256"][f"{experiment}/output.txt"]
                == runs[1]["provenance"]["artifacts_sha256"][f"{experiment}/output.txt"],
                f"{experiment}: fresh build output differs")
    files = {name: fixture / name for name in FIXTURE_FILES if name not in ("run_manifest.json", "input.txt")}
    probe.verify_receipt(fixture / "run_manifest.json", family=FAMILY,
                         files={"case.json": fixture / "input.txt", **files})
    comparison = json.loads((fixture / "comparison-11.1.json").read_text())
    return {"state": "PASS", "fixture": fixture.relative_to(ROOT).as_posix(),
            "push_cases": 24, "direct_advance_cases": 72, "flagged_advance_cases": 64,
            "original_builds": 2, "legacy_comparison": comparison["experiments"],
            "scientific_verdict": "GENUINE_ORIGINAL_ROUTINE_ONLY_NO_GPU_PARITY"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", action="store_true")
    args = parser.parse_args()
    try:
        if args.audit:
            print(json.dumps(audit()))
            return 0
        return generate()
    except (probe.ProbeError, ValueError, KeyError, OSError) as error:
        print(json.dumps({"state": "FAIL", "error": str(error)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
