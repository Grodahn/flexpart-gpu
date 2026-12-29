#!/usr/bin/env python3
"""Compact agent-facing entry point for the existing corpus validation path.

Successful runs print one JSON object. Complete subprocess output and all
scientific artifacts remain on disk. Use ``--verbose`` to mirror full stage
logs to the terminal, or ``--clean`` to force the pinned Docker/oracle build.

``--check comparison`` compares the registered deterministic successor of
``--case`` (``ADV-ANA-001-FP112`` for ``ADV-ANA-001``) with its retained,
hash-verified original (#379); it never builds or runs FLEXPART. ``--check
oracle`` executes the original in the active environment.
"""

from __future__ import annotations

import argparse

from corpus.corpus_selection import load_index, synthetic_cases
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from oracle_reference import resolve_reference

REPO = Path(__file__).resolve().parents[1]
ORACLE_EVIDENCE_MARKER = "Oracle execution evidence: "
DEFAULT_CASE = "ADV-ANA-001"
MAX_DIAGNOSTIC_LINES = 30
MAX_DIAGNOSTIC_LINE_CHARS = 500
BLOCKED_MARKERS = (
    "docker is required",
    "docker daemon",
    "docker api",
    "permission denied while trying to connect",
    "not a git checkout",
    "fortran checkout not found",
    "could not find the pinned oracle",
)


def git_value(*arguments: str) -> str:
    """Read candidate identity while tolerating sandbox ownership boundaries."""
    resolved = REPO.resolve().as_posix()
    result = subprocess.run(
        ["git", "-c", f"safe.directory={resolved}", "-C", resolved, *arguments],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def focused_oracle_cases() -> set[str]:
    """Return current cases supported by the synthetic original runner."""
    corpus = REPO / "fixtures/corpus"
    cases = set(synthetic_cases(load_index(REPO), oracle=True))
    for case in sorted(cases):
        if not (corpus / "cases" / f"{case}.json").is_file() or not (corpus / "fortran" / case).is_dir():
            raise ValueError(f"{case}: active corpus manifest or oracle fixture is missing")
    return cases


def paired_successor(case_id: str) -> str | None:
    """Return the registered deterministic 11.2 successor of ``case_id``, if any.

    Stochastic successors stay with the #327 statistical comparison: one
    retained ensemble is not a per-realization paired reference.
    """
    index = load_index(REPO)
    successors = []
    for entry in index["reference_successors"]:
        if entry["predecessor"] != case_id or entry["reference"] != "11.2":
            continue
        case = json.loads((REPO / entry["manifest"]).read_text(encoding="utf-8"))
        if all(identity is None for identity in case["stochastic"].values()):
            successors.append(entry["id"])
    return successors[0] if len(successors) == 1 else None


def default_output_dir(case_id: str) -> Path:
    """Create a collision-resistant run directory while retaining prior logs."""
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    return REPO / "target" / "agent-validation" / case_id / f"{timestamp}-{os.getpid()}"


def create_output_dir(path: Path) -> Path:
    """Create an empty absolute output directory without overwriting prior logs."""
    resolved = path.resolve()
    if resolved.exists() and (not resolved.is_dir() or any(resolved.iterdir())):
        raise ValueError(f"output directory already exists and is not empty: {resolved}")
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def corpus_runner() -> list[str]:
    """Return the shell command of the corpus runner on this host."""
    default_bash = "bash"
    windows_git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    if os.name == "nt" and windows_git_bash.is_file():
        default_bash = str(windows_git_bash)
    return [os.environ.get("BASH", default_bash), str(REPO / "scripts" / "run-corpus.sh")]


def oracle_commands_for(case_id: str) -> list[tuple[str, list[str]]]:
    """Execute the active original; the runner itself resolves the reference."""
    return [("oracle", [*corpus_runner(), "oracle", case_id])]


def oracle_run_root(output: str) -> Path:
    """Return the evidence directory that the qualified runner reported."""
    roots = [line.split(ORACLE_EVIDENCE_MARKER, 1)[1].strip()
             for line in output.splitlines() if ORACLE_EVIDENCE_MARKER in line]
    if len(roots) != 1:
        raise ValueError("the runner reported no unambiguous oracle evidence directory")
    return Path(roots[0])


def comparison_commands_for(successor: str, report: Path) -> list[tuple[str, list[str]]]:
    """Build the paired stages; every output stays inside the run directory."""
    run = report.parent
    corpus = REPO / "scripts" / "corpus"
    candidate = run / "candidate"
    oracle = run / "oracle"
    archive = run / "retained-producer"
    options = archive / successor / "options"
    equivalence = run / "input-equivalence.json"
    diagnostic = run / "input-equivalence-diagnostic.json"
    selection = run / "input-selection.json"
    manifest = run / "run-manifest.json"
    case = REPO / "fixtures" / "corpus" / "cases" / f"{successor}.json"
    # Cargo honours CARGO_TARGET_DIR; the provenance must hash the binary it ran.
    target_dir = REPO / os.environ.get("CARGO_TARGET_DIR", "target")
    executable = target_dir / "release" / ("corpus-run.exe" if os.name == "nt" else "corpus-run")
    selected = ["--case", successor]
    retained = [sys.executable, str(corpus / "retained_original.py")]
    return [
        ("retained-original", [*retained, "stage", *selected, "--oracle-dir", str(oracle)]),
        ("retained-producer", [*retained, "materialize", *selected, "--artifact-root", str(archive)]),
        ("candidate", [
            "cargo", "run", "--release", "--bin", "corpus-run", "--", *selected,
            "--seeds", "1", "--out-dir", str(candidate)]),
        ("input-audit", [
            sys.executable, str(corpus / "audit_corpus_inputs.py"),
            "--candidate-dir", str(candidate), "--oracle-dir", str(oracle),
            "--require-oracle", *selected]),
        ("manifest", [
            *retained, "manifest", *selected, "--oracle-dir", str(oracle),
            "--candidate-dir", str(candidate), "--candidate-exe", str(executable),
            "--artifact-root", str(archive), "--selection-output", str(selection),
            "--output", str(manifest)]),
        ("input-equivalence", [
            sys.executable, str(corpus / "input_equivalence.py"), "--case-file", str(case),
            "--oracle-dir", str(options), "--run-manifest", str(manifest),
            "--selection", str(selection), "--search-root", str(archive),
            "--search-root", str(candidate), "--output", str(equivalence)]),
        ("evaluation", [
            sys.executable, str(REPO / "scripts" / "evaluate" / "evaluate_case.py"),
            "--case", "corpus-seeds",
            "--candidate-seeds", str(candidate / successor / "seed_000.json"),
            "--case-def", str(case), "--fortran-output", str(archive / successor / "raw"),
            "--run-manifest", str(manifest),
            "--input-equivalence-selection", str(selection),
            "--input-equivalence-oracle-dir", str(options),
            "--provenance-search-root", str(archive), "--provenance-search-root", str(candidate),
            "--require-input-equivalence", str(equivalence),
            "--oracle-manifest", str(REPO / "reference" / "flexpart-11.2.json"),
            "--candidate-executable", str(executable),
            "--output", str(run / "evaluation.json")]),
        ("input-equivalence-diagnostic", [
            sys.executable, str(corpus / "input_equivalence.py"),
            "--reference-successor", successor, "--output", str(diagnostic)]),
        ("comparison", [
            sys.executable, str(corpus / "compare_corpus.py"),
            "--candidate-dir", str(candidate), "--oracle-dir", str(oracle),
            "--output", str(report), *selected,
            "--require-input-equivalence", str(diagnostic)]),
    ]


def paired_evaluation(run: Path, successor: str) -> dict:
    """Summarize the evaluator report; an unbound or unscored pair is an error."""
    report = json.loads((run / "evaluation.json").read_text(encoding="utf-8"))
    gate = report["deterministic_invariants"]
    if report["case_id"] != successor or gate["paired_scoring"]["status"] != "ELIGIBLE":
        raise ValueError(f"paired scoring is not eligible: {gate['paired_scoring']}")
    return {
        "overall_status": report["overall_status"],
        "invariant_verdict": gate["verdict"],
        "invariant_counts": gate["counts"],
        "paired_scoring": gate["paired_scoring"]["status"],
        "oracle_attribution": report["oracle"]["attribution"],
    }


def retained_identity(run: Path, successor: str) -> dict:
    """Return the retained original's identity from its staged, verified receipt."""
    receipt = run / "oracle" / successor / "run_manifest.json"
    oracle = json.loads(receipt.read_text(encoding="utf-8"))["oracle"]
    return {
        "executable_sha256": oracle["executable_sha256"],
        "receipt": str(receipt.resolve()),
        "receipt_sha256": hashlib.sha256(receipt.read_bytes()).hexdigest(),
    }


def bounded_tail(
    output: str,
    lines: int = MAX_DIAGNOSTIC_LINES,
    line_chars: int = MAX_DIAGNOSTIC_LINE_CHARS,
) -> list[str]:
    """Keep failure diagnostics bounded by both line count and line length."""
    tail = []
    for line in output.splitlines()[-lines:]:
        if len(line) > line_chars:
            line = f"...{line[-(line_chars - 3):]}"
        tail.append(line)
    return tail


def classify_failure(output: str) -> str:
    """Distinguish absent prerequisites from an executed validation failure."""
    lowered = output.lower()
    if any(marker in lowered for marker in BLOCKED_MARKERS):
        return "BLOCKED"
    return "FAIL"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", choices=("oracle", "comparison"), default="comparison")
    parser.add_argument("--case", dest="case_id", default=DEFAULT_CASE)
    parser.add_argument("--list", action="store_true", help="List current synthetic oracle cases.")
    parser.add_argument("--clean", action="store_true", help="Force a no-cache image/oracle rebuild.")
    parser.add_argument("--verbose", action="store_true", help="Mirror complete stage logs to stderr.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Summary/log directory (default: a new run directory under target/agent-validation/<case>).",
    )
    args = parser.parse_args()

    supported_cases = focused_oracle_cases()
    if args.list:
        print(" ".join(synthetic_cases(load_index(REPO), oracle=True)))
        return
    if args.case_id in load_index(REPO)["superseded_cases"]:
        parser.error(f"{args.case_id}: superseded PBL case")
    if args.case_id not in supported_cases:
        parser.error(
            f"case {args.case_id!r} is not supported by the paired synthetic corpus runner; "
            f"choose one of: {', '.join(sorted(supported_cases))}"
        )

    case_id = args.case_id
    paired = args.check == "comparison"
    if paired:
        if args.clean:
            parser.error("the comparison uses the retained original; --clean needs --check oracle")
        case_id = paired_successor(args.case_id)
        if case_id is None:
            case = next(row for row in load_index(REPO)["cases"] if row["id"] == args.case_id)
            detail = case.get("input_equivalence", "no registered deterministic successor")
            parser.error(f"case {args.case_id!r}: {detail}")

    try:
        output_dir = create_output_dir(
            args.output_dir or default_output_dir(case_id)
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    report = output_dir / "comparison-report.json"
    summary_path = output_dir / "summary.json"
    environment = os.environ.copy()
    if args.clean:
        environment["ORACLE_REBUILD"] = "1"
    if args.verbose:
        environment["ORACLE_VERBOSE"] = "1"

    started = time.monotonic()
    stage_results = []
    cache_status = None
    state = "PASS"
    diagnostic_tail: list[str] = []
    mirrored_terminal_bytes = 0
    oracle_dir = output_dir / "oracle"
    commands = comparison_commands_for(case_id, report) if paired else oracle_commands_for(case_id)
    expected_run_id = None
    for stage_name, command in commands:
        stage_started = time.monotonic()
        if stage_name == "evaluation":
            command = [*command, "--expected-run-id", expected_run_id]
        try:
            completed = subprocess.run(
                command,
                cwd=REPO,
                env=environment,
                capture_output=True,
                text=True,
                errors="replace",
            )
            exit_code = completed.returncode
            combined = completed.stdout + completed.stderr
        except OSError as error:
            exit_code = 127
            combined = f"could not start {stage_name}: {error}\n"
        log_path = output_dir / f"{stage_name}.log"
        log_path.write_text(combined, encoding="utf-8")
        if args.verbose and combined:
            mirrored = combined if combined.endswith("\n") else f"{combined}\n"
            print(mirrored, file=sys.stderr, end="")
            mirrored_terminal_bytes += len(mirrored.encode("utf-8"))
        stage_result = {
            "stage": stage_name,
            "exit_code": exit_code,
            "elapsed_seconds": round(time.monotonic() - stage_started, 3),
            "log_bytes": len(combined.encode("utf-8")),
            "log": str(log_path.resolve()),
        }
        cache_status_error = None
        if exit_code == 0 and stage_name == "manifest":
            try:
                expected_run_id = json.loads(completed.stdout)["run_id"]
                if not isinstance(expected_run_id, str) or re.fullmatch(r"[0-9a-f]{64}", expected_run_id) is None:
                    raise ValueError("invalid producer run ID")
            except (KeyError, TypeError, ValueError) as error:
                cache_status_error = f"invalid producer manifest summary: {error}"
        if exit_code == 0 and stage_name == "oracle":
            try:
                run_root = oracle_run_root(combined)
                oracle_dir = run_root / "oracle"
                status = json.loads((run_root / "build-status.json").read_text(encoding="utf-8"))
                if (
                    not isinstance(status, dict)
                    or status.get("schema") != "flexpart-gpu.oracle-build-status.v1"
                    or status.get("status") not in ("REUSED", "REBUILT")
                ):
                    raise ValueError("unexpected schema or status")
                cache_metadata_source = Path(status["metadata"])
                cache_log_source = Path(status["log"])
                if not cache_metadata_source.is_absolute() or not cache_log_source.is_absolute():
                    raise ValueError("cache artifact paths must be absolute")
                retained_metadata = output_dir / f"{stage_name}-build.json"
                retained_build_log = output_dir / f"{stage_name}-build.log"
                shutil.copy2(cache_metadata_source, retained_metadata)
                shutil.copy2(cache_log_source, retained_build_log)
                cache_status = {**status, "metadata": str(retained_metadata.resolve()),
                                "log": str(retained_build_log.resolve())}
                stage_result["build_cache"] = cache_status
            except (KeyError, OSError, ValueError) as error:
                cache_status_error = f"invalid oracle build status: {error}"
        stage_results.append(stage_result)
        if exit_code != 0:
            state = "ERROR" if exit_code == 127 else classify_failure(combined)
            diagnostic_tail = bounded_tail(combined)
            break
        if cache_status_error:
            state = "ERROR"
            diagnostic_tail = [cache_status_error]
            break

    reference = resolve_reference(root=REPO)
    candidate_revision = "unknown"
    candidate_dirty = None
    try:
        candidate_revision = git_value("rev-parse", "HEAD")
        candidate_dirty = bool(git_value("status", "--porcelain"))
    except (OSError, subprocess.SubprocessError) as error:
        if state == "PASS":
            state = "ERROR"
            diagnostic_tail = [f"candidate revision unavailable: {error}"]

    successful_stages = {
        stage["stage"] for stage in stage_results if stage["exit_code"] == 0
    }
    evidence = []
    if "oracle" in successful_stages:
        evidence.append(str((oracle_dir / case_id).resolve()))
    scientific_verdict = "NOT_EVALUATED"
    if "retained-original" in successful_stages:
        evidence.append(str((oracle_dir / case_id).resolve()))
    if "retained-producer" in successful_stages:
        evidence.append(str((output_dir / "retained-producer").resolve()))
    if paired:
        if "candidate" in successful_stages:
            evidence.append(str((output_dir / "candidate" / case_id).resolve()))
        if "comparison" in successful_stages:
            evidence.append(str(report.resolve()))
            try:
                report_data = json.loads(report.read_text(encoding="utf-8"))
                if not isinstance(report_data, dict):
                    raise ValueError("comparison report must contain a JSON object")
                scientific_verdict = report_data.get("status", "NOT_EVALUATED")
            except (OSError, ValueError) as error:
                state = "ERROR"
                diagnostic_tail = [f"comparison report unavailable: {error}"]
        if "manifest" in successful_stages:
            evidence.append(str(report.with_name("run-manifest.json").resolve()))
            evidence.append(str(report.with_name("input-selection.json").resolve()))
        if "input-equivalence" in successful_stages:
            evidence.append(str(report.with_name("input-equivalence.json").resolve()))

    oracle_summary = {
        "kind": f"FLEXPART-{reference.version}-pristine",
        "pinned_commit": reference.pinned_commit,
        "build_cache": cache_status,
    }
    if cache_status:
        oracle_summary["environment"] = reference.environment
    pair_summary = {"predecessor_case_id": args.case_id} if paired else {}
    try:
        if "retained-original" in successful_stages:
            oracle_summary.update(retained_identity(output_dir, case_id))
        if "evaluation" in successful_stages:
            evidence.append(str((output_dir / "evaluation.json").resolve()))
            pair_summary["evaluation"] = paired_evaluation(output_dir, case_id)
    except (KeyError, OSError, TypeError, ValueError) as error:
        state = "ERROR"
        diagnostic_tail = [f"paired evaluation unavailable: {error}"]

    summary = {
        "schema": "flexpart-gpu.agent-validation-summary.v1",
        "state": state,
        "check": args.check,
        "case_id": case_id,
        "candidate": {"revision": candidate_revision, "worktree_dirty": candidate_dirty},
        "oracle": oracle_summary,
        **pair_summary,
        "scientific_verdict": scientific_verdict,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "manual_commands": 1,
        "terminal_output": {
            "mode": "verbose-plus-json" if args.verbose else "compact-json",
            "bytes": mirrored_terminal_bytes,
        },
        "stages": stage_results,
        "evidence": evidence,
        "summary": str(summary_path.resolve()),
    }
    if diagnostic_tail:
        summary["diagnostic_tail"] = diagnostic_tail
    while True:
        compact = json.dumps(summary, separators=(",", ":")) + "\n"
        terminal_bytes = mirrored_terminal_bytes + len(compact.encode("utf-8"))
        if summary["terminal_output"]["bytes"] == terminal_bytes:
            break
        summary["terminal_output"]["bytes"] = terminal_bytes
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(compact, end="")
    raise SystemExit(0 if state == "PASS" else 1)


if __name__ == "__main__":
    main()
