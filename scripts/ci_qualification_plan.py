#!/usr/bin/env python3
"""Report proposed PR qualification in shadow mode. This cannot satisfy a gate."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCHEMA = "flexpart-gpu.ci-qualification-shadow.v1"
CHECKS = (
    "navigation",
    "host-static",
    "software-preflight",
    "reference-provenance",
    "host-rust",
    "offline-validation",
    "technical-oracles",
    "native-decoder-linux",
    "native-decoder-windows",
    "software-meteorology",
    "software-transport-physics",
)
BASELINE = frozenset({"navigation", "host-static", "software-preflight", "reference-provenance"})

# Exact paths audited for executable consumers. Extending these sets requires
# checking workflow, build, source, fixture and evidence dependencies.
DOCUMENTATION = frozenset({
    "docs/agent/repo-map.md",
    "docs/agent/test-map.md",
    "docs/research/ci-performance-724.md",
    "docs/research/legacy-audit-687.md",
})
STOCHASTIC_RESEARCH = frozenset({
    "docs/research/stochastic-integrators-826.md",
    "docs/research/stochastic-integrators-826/diagnose.py",
    "docs/research/stochastic-integrators-826/registration.md",
    "docs/research/stochastic-integrators-826/results.json.txt",
})
NON_APPLICABLE = {"documentation", "isolated-research"}

# These are diagnostic categories. Their dependencies are not sufficiently
# isolated for the shadow planner to omit any of the baseline obligations.
FULL_IMPACT = {
    "offline-validation": ("scripts/corpus/", "scripts/evaluate/"),
    "fixtures-and-registrations": ("fixtures/", "reference/", "schemas/"),
    "native-decoder": ("src/io/", "tests/prepared_flex_extract.rs", "scripts/windows/"),
    "gpu-meteorology": ("src/gpu/meteorology/", "src/gpu/meteorology.rs", "src/meteorology/",
                        "src/gpu/tropopause", "src/shaders/tropopause"),
    "deterministic-transport": ("src/gpu/advection", "src/simulation/timeloop/", "tests/cohort_run"),
    "turbulence": ("src/gpu/turbulence", "src/shaders/hanna", "src/shaders/langevin", "tests/turbulence"),
    "gpu-infrastructure": ("src/gpu/", "src/shaders/", "src/simulation/", "tests/cohort_plan_gpu.rs"),
    "ci-and-evidence": (".github/", ".agents/", "AGENTS.md", "docs/ci-", "docs/GPU_CONTRACT.md",
                        "docs/reference-inventory.json", "scripts/ci_", "scripts/check_ci_",
                        "scripts/software_wgpu_", "scripts/provenance/"),
    "build-and-toolchain": (".cargo/", "Cargo.toml", "Cargo.lock", "rust-toolchain", "build.rs", "vendor/"),
}
SHA = re.compile(r"[0-9a-f]{40}")
RAW_DIFF_HEADER = re.compile(rb":([0-7]{6}) ([0-7]{6}) [0-9a-f]+ [0-9a-f]+ ([ADMT])")
PLAIN_FILE = b"100644"


def git(root, *args):
    """Read Git objects without invoking worktree diff drivers or text converters."""
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(root), *args],
        capture_output=True, check=True,
    ).stdout


def object_id(root, revision):
    """Require the caller to identify an immutable commit in the actual PR context."""
    if not SHA.fullmatch(revision):
        raise ValueError("base, head and optional merge must be full commit IDs")
    if git(root, "cat-file", "-t", revision).strip() != b"commit":
        raise ValueError(f"{revision} is not a commit")
    return revision


def changes(root, before, after):
    """Report changed endpoints. Disabled rename detection yields deletion plus addition."""
    raw = git(root, "diff", "--raw", "-z", "--no-color", "--no-renames",
              "--no-ext-diff", "--no-textconv", "--ignore-submodules=none", before, after, "--")
    if not raw:
        return []
    records = raw.split(b"\0")
    if len(records) % 2 != 1 or records[-1]:
        raise ValueError("malformed Git name and mode records")
    changed = []
    for header, path in zip(records[:-1:2], records[1:-1:2], strict=True):
        match = RAW_DIFF_HEADER.fullmatch(header)
        if not match or not path:
            raise ValueError("unrecognized Git change record")
        old_mode, new_mode, status = match.groups()
        regular = {
            b"A": (b"000000", PLAIN_FILE),
            b"M": (PLAIN_FILE, PLAIN_FILE),
            b"D": (PLAIN_FILE, b"000000"),
        }.get(status) == (old_mode, new_mode)
        name = path.decode("utf-8", errors="surrogateescape")
        changed.append((name, status.decode("ascii"), regular))
    return changed


def impact(path, status, regular):
    """Recognize only audited paths with ordinary file modes for omissions."""
    if not regular:
        return ["unknown-file-mode"]
    if path in DOCUMENTATION:
        return ["documentation"]
    if path in STOCHASTIC_RESEARCH and status != "D":
        return ["isolated-research"]
    return [category for category, prefixes in FULL_IMPACT.items() if path.startswith(prefixes)] or ["unknown"]


def plan(root, base, head, merge=None):
    """Read the whole PR delta and, when provided, the tested integration delta."""
    result = {"schema": SCHEMA, "mode": "shadow", "base": base, "head": head, "merge": merge}
    changed = []
    reason = "The change includes dependencies outside the audited isolation lists."
    try:
        object_id(root, base)
        object_id(root, head)
        ancestors = git(root, "merge-base", "--all", base, head).decode("ascii").split()
        if len(ancestors) != 1:
            raise ValueError("expected one merge base")
        ancestor = ancestors[0]
        result["merge_base"] = ancestor
        pr_changes = changes(root, ancestor, head)
        if merge is not None:
            object_id(root, merge)
            parents = git(root, "show", "-s", "--format=%P", merge).decode("ascii").split()
            if parents != [base, head]:
                raise ValueError("tested merge parents differ from the event base and head")
            integration_changes = changes(root, base, merge)
        else:
            if ancestor != base:
                raise ValueError("need the tested merge when the target has diverged")
            integration_changes = pr_changes
        changed = [
            {"path": path, "status": status, "classes": impact(path, status, regular)}
            for path, status, regular in sorted(set(pr_changes + integration_changes))
        ]
        if not changed:
            reason = "The diff is empty. This offers no basis for a reduced PR plan."
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        result["input_error"] = str(error)
        reason = "The PR diff could not be established from the supplied Git objects."

    classes = {category for row in changed for category in row["classes"]}
    isolated = bool(classes) and classes <= NON_APPLICABLE and "input_error" not in result
    result["changes"] = changed
    result["classes"] = sorted(classes)
    if isolated:
        reason = "Every changed endpoint is an audited documentation or isolated diagnostic file."
    result["plan_scope"] = "isolated" if isolated else "full"
    result["proposed_checks"] = {
        check: {
            "disposition": "proposed_not_applicable" if isolated and check not in BASELINE else "run",
            "reason": "Baseline check for every PR." if check in BASELINE else reason,
        }
        for check in CHECKS
    }
    if "isolated-research" in classes:
        result["proposed_checks"]["stochastic-integrator-diagnostic-826"] = {
            "disposition": "run",
            "reason": "Reproduce the isolated diagnostic and verify its registered results.",
        }
    return result


def main():
    """Print a plan only. Invalid context emits a full plan and a nonzero exit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="actual target commit from the PR event")
    parser.add_argument("--head", required=True, help="PR head commit from the same event")
    parser.add_argument("--merge", help="tested integration commit with base and head parents")
    parser.add_argument("--verify-shadow-plan", type=Path, help="compare a saved plan with the fresh plan")
    args = parser.parse_args()
    result = plan(ROOT, args.base, args.head, args.merge)
    if args.verify_shadow_plan:
        try:
            verify_plan(result, args.verify_shadow_plan)
        except (OSError, ValueError) as error:
            print(str(error), file=sys.stderr)
            return 1
    print(json.dumps(result, indent=2))
    return 1 if "input_error" in result else 0


def verify_plan(expected, path):
    """Reject evidence with missing duties or a different candidate, base or merge."""
    if "input_error" in expected:
        raise ValueError("the current PR diff could not be established")
    receipt = json.loads(path.read_text(encoding="utf-8-sig"))
    if type(receipt) is not dict or receipt != expected:
        raise ValueError("saved shadow plan differs from the plan for the current PR context")


if __name__ == "__main__":
    sys.exit(main())
