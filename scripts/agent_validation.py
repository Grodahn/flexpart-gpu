#!/usr/bin/env python3
"""Compact agent-facing entry point for the existing corpus validation path.

Successful runs print one JSON object. Complete subprocess output and all
scientific artifacts remain on disk. Use ``--verbose`` to mirror full stage
logs to the terminal, or ``--clean`` to force the pinned Docker/oracle build.

The default reference is FLEXPART 11.2 (#327). ``--check comparison`` compares
the registered deterministic successor of ``--case`` (``ADV-ANA-001-FP112`` for
``ADV-ANA-001``) with its retained, hash-verified original (#379); it never
builds or runs FLEXPART. ``--check oracle`` executes the original in the active
environment. ``--reference historical`` replays FLEXPART 11.1.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
HISTORICAL_SELECTION = ["--reference", "historical", "--version", "11.1"]
ORACLE_EVIDENCE_MARKER = "Oracle execution evidence: "
DEFAULT_CASE = "ADV-ANA-001"
MAX_DIAGNOSTIC_LINES = 30
MAX_DIAGNOSTIC_LINE_CHARS = 500
ORACLE_CALIBRATION_CASES = {
    "DRY-007": "ADV-ANA-001",
    "WET-008": "ADV-ANA-001",
}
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
    """Return cases supported by the existing synthetic paired runner."""
    index = json.loads(
        (REPO / "fixtures" / "corpus" / "corpus.json").read_text(encoding="utf-8")
    )
    cases_dir = REPO / "fixtures" / "corpus" / "cases"
    fortran_dir = REPO / "fixtures" / "corpus" / "fortran"
    return {
        entry["id"]
        for entry in index["cases"]
        if entry["status"] == "implemented"
        and (cases_dir / f"{entry['id']}.json").is_file()
        and (fortran_dir / entry["id"]).is_dir()
    }


def target_successor(case_id: str) -> str | None:
    """Return the registered deterministic 11.2 successor of ``case_id``, if any.

    Stochastic successors stay with the #327 statistical comparison: one
    retained ensemble is not a per-realization paired reference.
    """
    corpus = REPO / "fixtures" / "corpus"
    index = json.loads((corpus / "corpus.json").read_text(encoding="utf-8"))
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


def commands_for(check: str, case_id: str, report: Path) -> list[tuple[str, list[str]]]:
    """Build the 11.1 replay stages without duplicating validation semantics."""
    runner = corpus_runner()
    oracle = [*runner, "oracle", case_id, *HISTORICAL_SELECTION]
    if check == "oracle":
        return [("oracle", oracle)]
    calibration_case = ORACLE_CALIBRATION_CASES.get(case_id)
    manifest = report.with_name("run-manifest.json")
    commands = [
        (
            "candidate",
            [*runner, "candidate", case_id, "10"],
        ),
    ]
    if calibration_case:
        commands.extend(
            [
                (
                    "oracle-calibration",
                    [*runner, "oracle", calibration_case, *HISTORICAL_SELECTION],
                ),
                (
                    "input-audit-calibration",
                    [
                        sys.executable,
                        str(REPO / "scripts" / "corpus" / "audit_corpus_inputs.py"),
                        "--oracle-dir",
                        str(REPO / "target" / "corpus" / "oracle"),
                        "--require-oracle",
                        "--case",
                        calibration_case,
                    ],
                ),
            ]
        )
    commands.extend(
        [
            ("oracle", oracle),
            (
                "input-audit",
                [
                    sys.executable,
                    str(REPO / "scripts" / "corpus" / "audit_corpus_inputs.py"),
                    "--candidate-dir",
                    str(REPO / "target" / "corpus" / "candidate"),
                    "--oracle-dir",
                    str(REPO / "target" / "corpus" / "oracle"),
                    "--require-oracle",
                    "--case",
                    case_id,
                ],
            ),
        ]
    )
    comparison = [
        sys.executable,
        str(REPO / "scripts" / "corpus" / "compare_corpus.py"),
        "--candidate-dir",
        str(REPO / "target" / "corpus" / "candidate"),
        "--oracle-dir",
        str(REPO / "target" / "corpus" / "oracle"),
        "--output",
        str(report),
        "--case",
        case_id,
    ]
    manifest_command = [
        sys.executable,
        str(REPO / "scripts" / "corpus" / "write_corpus_manifest.py"),
        "--output",
        str(manifest),
        "--corpus-index",
        str(REPO / "fixtures" / "corpus" / "corpus.json"),
        "--oracle-manifest",
        str(REPO / "reference" / "flexpart-11.1.json"),
        "--oracle-checkout",
        os.environ.get("FLEXPART_DIR", str(REPO.parent / "flexpart")),
        "--candidate-checkout",
        str(REPO),
        "--candidate-dir",
        str(REPO / "target" / "corpus" / "candidate"),
        "--oracle-dir",
        str(REPO / "target" / "corpus" / "oracle"),
        "--report",
        str(report),
        "--cases-dir",
        str(REPO / "fixtures" / "corpus" / "cases"),
        "--fortran-fixtures",
        str(REPO / "fixtures" / "corpus" / "fortran"),
        "--thresholds",
        str(REPO / "fixtures" / "corpus" / "thresholds.json"),
        "--meteo-dir",
        str(REPO / "target" / "corpus" / "meteo"),
        "--candidate-exe",
        str(
            REPO
            / "target"
            / "release"
            / ("corpus-run.exe" if os.name == "nt" else "corpus-run")
        ),
        "--oracle-exe",
        str(
            Path(os.environ.get("FLEXPART_DIR", str(REPO.parent / "flexpart")))
            / "src"
            / "FLEXPART"
        ),
        "--case",
        case_id,
    ]
    if calibration_case:
        comparison.extend(["--oracle-calibration-case", calibration_case])
        manifest_command.extend(["--oracle-dependency-case", calibration_case])
    commands.extend([("comparison", comparison), ("manifest", manifest_command)])
    return commands


def target_commands_for(successor: str, report: Path) -> list[tuple[str, list[str]]]:
    """Build the paired 11.2 stages; every output stays inside the run directory."""
    run = report.parent
    corpus = REPO / "scripts" / "corpus"
    candidate = run / "candidate"
    oracle = run / "oracle"
    equivalence = run / "input-equivalence.json"
    manifest = run / "run-manifest.json"
    # Cargo honours CARGO_TARGET_DIR; the provenance must hash the binary it ran.
    target_dir = REPO / os.environ.get("CARGO_TARGET_DIR", "target")
    executable = target_dir / "release" / ("corpus-run.exe" if os.name == "nt" else "corpus-run")
    selected = ["--case", successor]
    retained = [sys.executable, str(corpus / "retained_original.py")]
    return [
        ("retained-original", [*retained, "stage", *selected, "--oracle-dir", str(oracle)]),
        ("input-equivalence", [
            sys.executable, str(corpus / "input_equivalence.py"),
            "--reference-successor", successor, "--output", str(equivalence)]),
        ("candidate", [
            "cargo", "run", "--release", "--bin", "corpus-run", "--", *selected,
            "--seeds", "1", "--out-dir", str(candidate)]),
        ("input-audit", [
            sys.executable, str(corpus / "audit_corpus_inputs.py"),
            "--candidate-dir", str(candidate), "--oracle-dir", str(oracle),
            "--require-oracle", *selected]),
        ("comparison", [
            sys.executable, str(corpus / "compare_corpus.py"),
            "--candidate-dir", str(candidate), "--oracle-dir", str(oracle),
            "--output", str(report), *selected,
            "--require-input-equivalence", str(equivalence)]),
        ("manifest", [
            *retained, "manifest", *selected, "--oracle-dir", str(oracle),
            "--candidate-dir", str(candidate), "--candidate-exe", str(executable),
            "--consumed", str(equivalence), "--consumed", str(report),
            "--output", str(manifest)]),
        ("evaluation", [
            sys.executable, str(REPO / "scripts" / "evaluate" / "evaluate_case.py"),
            "--case", "corpus-seeds",
            "--candidate-seeds", str(candidate / successor / "seed_000.json"),
            "--case-def", str(REPO / "fixtures" / "corpus" / "cases" / f"{successor}.json"),
            "--fortran-output", str(oracle / successor / "raw"),
            "--run-manifest", str(manifest),
            "--require-input-equivalence", str(equivalence),
            "--oracle-manifest", str(REPO / "reference" / "flexpart-11.2.json"),
            "--candidate-executable", str(executable),
            "--output", str(run / "evaluation.json")]),
    ]


def target_evaluation(run: Path, successor: str) -> dict:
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


def target_identity(run: Path, successor: str) -> dict:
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
    parser.add_argument(
        "--reference",
        choices=("historical", "target"),
        default="target",
        help="target: FLEXPART 11.2, the active reference (default); historical: 11.1 replay.",
    )
    parser.add_argument("--clean", action="store_true", help="Force a no-cache image/oracle rebuild.")
    parser.add_argument("--verbose", action="store_true", help="Mirror complete stage logs to stderr.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Summary/log directory (default: a new run directory under target/agent-validation/<case>).",
    )
    args = parser.parse_args()

    supported_cases = focused_oracle_cases()
    if args.case_id not in supported_cases:
        parser.error(
            f"case {args.case_id!r} is not supported by the paired synthetic corpus runner; "
            f"choose one of: {', '.join(sorted(supported_cases))}"
        )

    target = args.reference == "target"
    case_id = args.case_id
    paired_target = target and args.check == "comparison"
    if paired_target:
        if args.clean:
            parser.error("the 11.2 comparison uses the retained original; --clean needs --check oracle")
        case_id = target_successor(args.case_id)
        if case_id is None:
            parser.error(f"case {args.case_id!r} has no registered deterministic 11.2 successor; "
                         "--reference historical replays the 11.1 pair")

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
    oracle_cache_statuses = []
    cache_status_path = REPO / "target" / "corpus" / "oracle-build-status.json"
    state = "PASS"
    diagnostic_tail: list[str] = []
    mirrored_terminal_bytes = 0
    oracle_dir = output_dir / "oracle" if target else REPO / "target" / "corpus" / "oracle"
    if paired_target:
        commands = target_commands_for(case_id, report)
    elif target:
        commands = oracle_commands_for(case_id)
    else:
        commands = commands_for(args.check, args.case_id, report)
    for stage_name, command in commands:
        stage_started = time.monotonic()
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
        if exit_code == 0 and stage_name in ("oracle", "oracle-calibration"):
            try:
                if target:
                    run_root = oracle_run_root(combined)
                    cache_status_path = run_root / "build-status.json"
                    oracle_dir = run_root / "oracle"
                cache_status = json.loads(cache_status_path.read_text(encoding="utf-8"))
                if (
                    not isinstance(cache_status, dict)
                    or cache_status.get("schema")
                    != "flexpart-gpu.oracle-build-status.v1"
                    or cache_status.get("status") not in ("REUSED", "REBUILT")
                ):
                    raise ValueError("unexpected schema or status")
                cache_metadata_source = Path(cache_status["metadata"])
                cache_log_source = Path(cache_status["log"])
                if not cache_metadata_source.is_absolute() or not cache_log_source.is_absolute():
                    raise ValueError("cache artifact paths must be absolute")
                retained_metadata = output_dir / f"{stage_name}-build.json"
                retained_build_log = output_dir / f"{stage_name}-build.log"
                shutil.copy2(cache_metadata_source, retained_metadata)
                shutil.copy2(cache_log_source, retained_build_log)
                cache_status = dict(cache_status)
                cache_status["metadata"] = str(retained_metadata.resolve())
                cache_status["log"] = str(retained_build_log.resolve())
                stage_result["build_cache"] = cache_status
                oracle_cache_statuses.append(cache_status)
            except (KeyError, OSError, ValueError) as error:
                cache_status_error = f"invalid cache status {cache_status_path}: {error}"
        stage_results.append(stage_result)
        if exit_code != 0:
            state = "ERROR" if exit_code == 127 else classify_failure(combined)
            diagnostic_tail = bounded_tail(combined)
            break
        if cache_status_error:
            state = "ERROR"
            diagnostic_tail = [cache_status_error]
            break
        if args.clean and stage_name == "oracle-calibration":
            environment["ORACLE_REBUILD"] = "0"

    version = "11.2" if target else "11.1"
    reference = json.loads(
        (REPO / "reference" / f"flexpart-{version}.json").read_text(encoding="utf-8"))
    cache_status = next(
        (
            status
            for status in oracle_cache_statuses
            if status.get("status") == "REBUILT"
        ),
        oracle_cache_statuses[-1] if oracle_cache_statuses else None,
    )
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
    candidate_dir = (output_dir / "candidate" if target
                     else REPO / "target" / "corpus" / "candidate")
    if "retained-original" in successful_stages:
        evidence.append(str((oracle_dir / case_id).resolve()))
    if args.check == "comparison":
        calibration_case = None if target else ORACLE_CALIBRATION_CASES.get(args.case_id)
        if calibration_case and "oracle-calibration" in successful_stages:
            evidence.append(
                str((REPO / "target" / "corpus" / "oracle" / calibration_case).resolve())
            )
        if "candidate" in successful_stages:
            evidence.append(
                str((candidate_dir / case_id).resolve()),
            )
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

    oracle_summary = {
        "kind": f"FLEXPART-{version}-pristine",
        "pinned_commit": reference["pinned_commit"],
        "build_cache": cache_status,
    }
    target_summary = {}
    if target:
        target_summary = {"reference": "target"}
        if paired_target:
            target_summary["predecessor_case_id"] = args.case_id
        elif cache_status:
            oracle_summary["environment"] = json.loads(
                (REPO / "reference/flexpart-selection.json").read_text(encoding="utf-8"))["active_environment"]
        try:
            if "retained-original" in successful_stages:
                oracle_summary.update(target_identity(output_dir, case_id))
            if "evaluation" in successful_stages:
                evidence.append(str((output_dir / "evaluation.json").resolve()))
                target_summary["evaluation"] = target_evaluation(output_dir, case_id)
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
        **target_summary,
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
