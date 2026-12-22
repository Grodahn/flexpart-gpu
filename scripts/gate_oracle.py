#!/usr/bin/env python3
"""Fresh originals of the active reference for the technical gate (#327).

One verified build of the unmodified FLEXPART 11.2 serves the whole gate:

``originals`` compares that build with its committed #358 receipt, runs the
direct-routine recipes of #332, #333, #334, #344 and #322 against its objects and
requires the committed 11.2 fixtures byte for byte. Candidate tests may then
use those fixtures instead of repeating an original per consumer.
``vertical`` compares the candidate #30 columns with these fresh outputs.
``corpus`` runs ADV-ANA-001 through the public runner without a version or an
environment and requires the qualified native output.

Nothing here selects a release: the reference is whatever the project resolves
by default. A missing, stale or different output fails; there is no tolerance
and no candidate parity claim.
"""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import modern_oracle_ci
from oracle_environment import ROOT, differences, sha256, write_json
from oracle_reference import resolve_execution
import oracle_routine_probe as probe
import probe_environment_impact as impact

SCHEMA = "flexpart-gpu.gate-originals.v1"
GROUPS = ("met-a", "met-b", "met-c", "settling", "top-boundary")
W_REPORT = "w-production-oracle/w-production-oracle-v2.json"
# Scratch binaries and link maps; their receipts stay in the retained files.
SCRATCH = ("build", "oracle-build", "repository", "grib2-param-dispatch-oracle")
EVIDENCE_MARKER = "Oracle execution evidence: "


def require(condition, message):
    if not condition:
        raise ValueError(message)


def active_selection():
    selection = resolve_execution(root=ROOT)
    require(selection.environment == impact.ENVIRONMENT,
            f"the probe recipes are not qualified for the active environment {selection.environment!r}")
    return selection


def compare_receipt(selection, receipt):
    """Every compiled product and linked library must equal the committed build receipt."""
    committed = json.loads(probe.qualified_receipt(selection.environment).read_bytes())
    fields = ("oracle_executable_sha256", "artifacts_sha256", "linked_libraries", "source_before", "source_after")
    changed = differences({key: committed[key] for key in fields}, {key: receipt[key] for key in fields})
    require(not changed, f"the build differs from its committed receipt: {changed[:5]}")
    return {"compared_products": len(committed["artifacts_sha256"]),
            "oracle_executable_sha256": receipt["oracle_executable_sha256"]}


def compare_w_report(output):
    """The #80 verdict and values must match; only toolchain provenance may differ."""
    committed = json.loads((ROOT / "fixtures/interpolation/w-production-oracle-v2.json").read_bytes())
    fresh = json.loads((output / "met-a" / W_REPORT).read_bytes())
    edges = fresh["provenance"]["linked_flexpart"]["verified_call_edges"]
    require(edges and all(edge["verified_in_linked_executable"] for edge in edges),
            "the #80 driver does not call the original routines")
    committed.pop("provenance"), fresh.pop("provenance")
    changed = differences(committed, fresh)
    require(not changed, f"the #80 W report changed: {changed[:5]}")


def own_outputs(output, image):
    """Probe containers run as root; hand their files back so the next run can replace them."""
    if hasattr(os, "getuid"):
        subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "chown",
                        "--mount", f"type=bind,source={output.resolve().as_posix()},target=/out",
                        image, "-R", f"{os.getuid()}:{os.getgid()}", "/out"], check=True)


def originals(work, flex_extract, retained):
    selection = active_selection()
    status_path = ROOT / f"target/oracle-{selection.version}/build-status-{selection.environment}.json"
    _, _, receipt = probe.load_build(status_path, selection)
    build = compare_receipt(selection, receipt)
    os.environ["FLEX_EXTRACT_GIT"] = str(flex_extract.resolve())
    # The probe module resolves its relative tools from the repository root.
    work = work.resolve()
    try:
        impact.run(work, list(GROUPS))
    finally:
        if work.exists():
            own_outputs(work, receipt["docker_image_id"])
        # Logs are evidence for a failed run too.
        if (work / "logs").is_dir():
            shutil.copytree(work / "logs", retained / "logs", dirs_exist_ok=True)
    reproduced = {group: impact.compare_committed(work, group) for group in GROUPS}
    require(all(reproduced.values()), "a probe group compared no committed fixture")
    compare_w_report(work)
    for group in GROUPS:
        shutil.copytree(work / group, retained / group, symlinks=True,
                        ignore=shutil.ignore_patterns(*SCRATCH))
    shutil.copyfile(work / "view/view.json", retained / "view.json")
    write_json(retained / "summary.json", {
        "schema": SCHEMA, "status": "REPRODUCED",
        "reference": {"version": selection.version, "environment": selection.environment,
                      "pinned_commit": selection.pinned_commit, "manifest_sha256": selection.manifest_sha256},
        "build": {"cache_key": receipt["identity"]["cache_key"],
                  "docker_image_id": receipt["docker_image_id"], **build},
        "committed_outputs_sha256": reproduced,
        "claim": "fresh original outputs equal the committed 11.2 fixtures; no candidate parity",
    })
    counts = ", ".join(f"{group} {len(files)}" for group, files in reproduced.items())
    print(f"gate originals {selection.version}/{selection.environment}: REPRODUCED ({counts} files)")


def relabel(report_path, version):
    """The comparison tool is hash-bound by 11.1 evidence and names that release in its prose."""
    text = report_path.read_text(encoding="utf-8")
    for form in ("FLEXPART-", "FLEXPART "):
        text = text.replace(form + "11.1", form + version)
    report_path.write_text(text, encoding="utf-8")


def vertical(retained, checkout, output):
    selection = active_selection()
    column = retained / "met-a/vertical-column"
    fixtures = ROOT / "fixtures/vertical"
    motion = fixtures / "synthetic-omega-interface-v1.json"
    output.mkdir(parents=True, exist_ok=True)
    for prefix, snapshot, motions in (("", fixtures / "synthetic-column-v1.json", [motion]),
                                      ("real-", column / "real-column-snapshot.json", [])):
        candidate = output / f"{prefix}candidate.json"
        subprocess.run(["cargo", "run", "--quiet", "--bin", "vertical-column-report", "--",
                        str(snapshot), str(candidate), *map(str, motions)], cwd=ROOT, check=True)
        for mode, original, report in (
                ("pinned_routine", "routine-oracle-output.txt", "comparison-report.json"),
                ("conformance_harness", "conformance-output.txt", "conformance-comparison-report.json")):
            command = [sys.executable, str(ROOT / "scripts/vertical/compare_oracle_column.py"),
                       "--candidate", str(candidate), "--oracle", str(column / (prefix + original)),
                       "--oracle-checkout", str(checkout), "--reference-manifest", str(selection.manifest_path),
                       "--source-snapshot", str(snapshot), "--expect-execution-mode", mode,
                       "--output", str(output / (prefix + report))]
            if motions:
                command += ["--source-motion", str(motion)]
            if mode == "pinned_routine":
                command += ["--oracle-provenance", str(column / "routine-oracle-provenance.json")]
            subprocess.run(command, cwd=ROOT, check=True)
            relabel(output / (prefix + report), selection.version)
    print("vertical columns: candidate matches the fresh originals (synthetic, real)")


def corpus(retained):
    """The runner gets a case only; version and environment come from the default."""
    selection = active_selection()
    command = ["bash", "scripts/run-corpus.sh", "oracle", modern_oracle_ci.CASE]
    result = subprocess.run(command, cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    retained.mkdir(parents=True, exist_ok=True)
    (retained / "run.log").write_text(result.stdout, encoding="utf-8")
    require(result.returncode == 0, f"the default corpus run failed: {retained / 'run.log'}")
    roots = [line.split(EVIDENCE_MARKER, 1)[1].strip()
             for line in result.stdout.splitlines() if EVIDENCE_MARKER in line]
    require(len(roots) == 1, "the runner reported no unambiguous evidence directory")
    evidence = Path(roots[0]) / "oracle"
    receipt = json.loads((evidence / modern_oracle_ci.CASE / "run_manifest.json").read_bytes())["execution_receipt"]
    require(receipt["environment"] == selection.environment
            and receipt["reference_manifest_sha256"] == selection.manifest_sha256,
            "the default run used another reference")
    comparison = modern_oracle_ci.compare_execution(selection, evidence)
    shutil.copytree(evidence / modern_oracle_ci.CASE, retained / modern_oracle_ci.CASE)
    write_json(retained / "summary.json", {
        "schema": SCHEMA, "status": "DIFFERENT" if comparison["differences"] else "EQUAL",
        "command": command, "selected_by": "project default",
        "reference": {"version": selection.version, "environment": selection.environment,
                      "pinned_commit": selection.pinned_commit}, "comparison": comparison})
    require(not comparison["differences"], f"the default run differs: {comparison['differences']}")
    print(f"default corpus run: {selection.version}/{selection.environment}, qualified native output reproduced")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    action = sub.add_parser("originals")
    action.add_argument("--work", type=Path, required=True, help="new scratch directory; keeps the linkable view")
    action.add_argument("--flex-extract-checkout", type=Path, required=True)
    action.add_argument("--retained", type=Path, required=True, help="new evidence directory")
    action = sub.add_parser("vertical")
    action.add_argument("--retained", type=Path, required=True)
    action.add_argument("--oracle-checkout", type=Path, required=True)
    action.add_argument("--output", type=Path, required=True)
    action = sub.add_parser("corpus")
    action.add_argument("--retained", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "originals":
            require(not args.retained.exists(), f"evidence directory already exists: {args.retained}")
            args.retained.mkdir(parents=True)
            originals(args.work, args.flex_extract_checkout, args.retained)
        elif args.action == "vertical":
            vertical(args.retained, args.oracle_checkout, args.output)
        else:
            require(not args.retained.exists(), f"evidence directory already exists: {args.retained}")
            corpus(args.retained)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"gate oracle failed: {error}")


if __name__ == "__main__":
    main()
