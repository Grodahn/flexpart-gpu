#!/usr/bin/env python3
"""Offline check of the #327 default-reference cutover.

``docs/reference-cutover-327/cutover.json`` states which reference is the
default, what became of the 26 ledger rows assigned to #327 and which code may
still name FLEXPART 11.1 or the Jammy toolchain. This check resolves every
default entry point without a selection and scans the repository, so an
unlisted legacy mention or a route that leaves the active reference fails. It
builds and executes no FLEXPART; the gate does that.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_reference  # noqa: E402

RECORD = "docs/reference-cutover-327/cutover.json"
SCHEMA = {"id": "flexpart-gpu.reference-cutover", "version": 1}
VERSION, ENVIRONMENT = "11.2", "resolute-eccodes-2.34.1"
OWNER = 327
SCANNED = (".github/", "docker/", "scripts/", "src/", "tests/", "examples/", "benches/")
# Tests name the legacy side as a negative control; JSON files are receipts.
IGNORED_SUFFIXES = (".json", ".txt", ".npz")
LEGACY = re.compile(r"flexpart-11\.1\.json|c70586c2b7f5|(?:flexpart-fortran|flex-extract):latest|jammy"
                    r"|oracle-ci-images\.json|\.\./flexpart(?![\w-])", re.IGNORECASE)
SELF = {"scripts/check_reference_cutover_327.py"}
HISTORICAL_STEP = re.compile(r"_REFERENCE[=:]\s*['\"]?11\.1|--reference[= ]historical|ORACLE_REFERENCE[=:]\s*historical"
                             r"|--version 11\.1|jammy-eccodes")
DISPOSITIONS = {"RESOLVED", "RESOLVED_NOT_EXECUTED", "RETAINED_HISTORICAL", "REASSIGNED"}
STATEMENT = {"parity_claimed", "m1_accepted", "physics_changed", "tolerances_changed", "fixtures_regenerated",
             "historical_evidence_changed", "legacy_removed"}
SELECTION_VARIABLES = re.compile(r"FLEXPART_(GPU_\w+|270)_REFERENCE|ORACLE_(REFERENCE|ENVIRONMENT)|FLEX\w*_IMAGE_ID")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def tracked(root):
    output = subprocess.run(["git", "ls-files", "-z", "--", *SCANNED], cwd=root, check=True,
                            stdout=subprocess.PIPE).stdout
    return [name for name in output.decode().split("\0") if name]


def scan(root, names=None):
    """Return every code, recipe or workflow file that names the legacy reference."""
    found = set()
    for name in tracked(root) if names is None else names:
        path = root / name
        if (name in SELF or name.endswith(IGNORED_SUFFIXES) or path.name.startswith("test_")
                or not path.is_file()):
            continue
        if LEGACY.search(path.read_text(encoding="utf-8", errors="replace")):
            found.add(name)
    return found


def check_receipts(root, record):
    qualification = json.loads((root / record["basis"]).read_bytes())
    require(qualification["decision"] == "QUALIFIED_WITH_RESTRICTIONS", "the environment is not qualified")
    environment = qualification["environment"]
    default = record["default_reference"]
    require(default == {"version": VERSION, "commit": environment["flexpart"]["commit"],
                        "environment": environment["id"], "registry": oracle_reference.REGISTRY}
            and environment["id"] == ENVIRONMENT, "the default is not the qualified reference")
    require(record["basis"] in record["unchanged_receipts"], "the qualification is not bound")
    for name, digest in record["unchanged_receipts"].items():
        require(hashlib.sha256((root / name).read_bytes()).hexdigest() == digest, f"receipt changed: {name}")
    still_open = [{key: row[key] for key in ("family", "owner_issue", "decision")}
                  for row in qualification["successor_coverage"]["not_admitted"]]
    require(record["open_families"] == still_open, "an open obligation is hidden or invented")


def check_ledger(root, record):
    """All 26 rows of the frozen consolidation need exactly one disposition."""
    ledger = json.loads((root / "docs/regression-326/consolidation.json").read_bytes())
    fields = ("package", "family", "consumer", "check")
    expected = sorted([*(row[key] for key in fields), row["verdict"]] for section in ("triage", "out_of_scope")
                      for row in ledger[section] if row.get("owner_issue") == OWNER)
    actual = sorted([*(row[key] for key in fields), row["recorded_verdict"]] for row in record["ledger"])
    require(sorted(map(str, actual)) == sorted(map(str, expected)) and len(actual) == 26,
            "the ledger rows of #327 are not covered exactly once")
    for row in record["ledger"]:
        label = f"{row['family']}/{row['consumer']}"
        require(row["disposition"] in DISPOSITIONS and row["now"] and row["evidence"], f"undecided row: {label}")
        require((row["disposition"] == "REASSIGNED") == ("owner_issue" in row)
                and row.get("owner_issue") != OWNER, f"open row without a new owner: {label}")
        for evidence in row["evidence"]:
            require((root / evidence.split(" ")[0]).is_file(), f"missing evidence of {label}: {evidence}")


def check_legacy_mentions(root, record, found=None):
    listed = [name for group in record["legacy_references"].values() for name in group["files"]]
    require(len(listed) == len(set(listed)), "a legacy mention has two reasons")
    found = scan(root) if found is None else found
    require(not found - set(listed), f"unlisted FLEXPART 11.1 or Jammy mention: {sorted(found - set(listed))}")
    require(not set(listed) - found, f"stale legacy listing: {sorted(set(listed) - found)}")


def check_workflows(root, record):
    """No workflow may select the legacy reference outside the recorded steps."""
    allowed = {(row["workflow"], row["step"]) for row in record["historical_ci_steps"]}
    seen = set()
    for path in sorted((root / ".github/workflows").glob("*.yml")):
        step = None
        for line in path.read_text(encoding="utf-8").splitlines():
            name = re.match(r"\s*- name: (.+)", line)
            step = name.group(1).strip() if name else step
            if HISTORICAL_STEP.search(line.split("#", 1)[0]):
                seen.add((path.relative_to(root).as_posix(), step))
    require(seen == allowed, f"workflow steps with a legacy selection differ: {sorted(map(str, seen ^ allowed))}")


def clean_environment():
    return {key: value for key, value in os.environ.items() if not SELECTION_VARIABLES.fullmatch(key)}


def check_defaults(root):
    """Resolve each entry point as a user would, without any selection."""
    active = oracle_reference.resolve_execution(root=root)
    require((active.version, active.environment, active.mode) == (VERSION, ENVIRONMENT, "active"),
            "the default execution reference is not active")
    environment = clean_environment()

    def run(*command):
        return subprocess.run(command, cwd=root, env=environment, check=True, text=True,
                              stdout=subprocess.PIPE).stdout.strip()

    require(json.loads(run(sys.executable, "scripts/oracle_reference.py")) == active.as_dict(), "selector default")
    manifest = run("bash", "-c", 'source scripts/active_oracle.sh && select_active_oracle "$PWD" "$1"'
                   ' && printf "%s" "$ORACLE_MANIFEST"', "_", sys.executable)
    require(Path(manifest).resolve() == active.manifest_path, "compare-fortran/ETEX default")
    images = json.loads((root / f"docker/oracle-ci-images.{ENVIRONMENT}.json").read_bytes())["images"]
    compose = (root / "docker/docker-compose.fortran.yml").read_text(encoding="utf-8")
    defaults = re.findall(r'^\s+image: "?\$\{\w+:-([^}]+)\}', compose, re.MULTILINE)
    require(sorted(defaults) == sorted(image["reference"] for image in images.values()), "compose image default")
    probe = ("import sys; sys.path[:0]=['scripts','scripts/interpolation','scripts/precipitation','scripts/corpus'];"
             "import met_b_reference as b, met_c_reference as c, m1_selection as m;"
             "print(b.selected(), c.selected(), m.selected())")
    require(run(sys.executable, "-c", probe).split() == [VERSION] * 3, "Python fixture default")
    # A case without an 11.2 pair is refused by default; only a replay would accept it.
    refused = subprocess.run([sys.executable, "scripts/agent_validation.py", "--check", "comparison", "--case",
                              "DRY-007"], cwd=root, env=environment, text=True, capture_output=True)
    require(refused.returncode == 2 and "no registered deterministic 11.2 successor" in refused.stderr,
            "agent validation default")


def check(root=ROOT):
    record = json.loads((root / RECORD).read_bytes())
    require(record["schema"] == SCHEMA and record["issue"] == OWNER, "unknown cutover record")
    require(set(record["statement"]) == STATEMENT and not any(record["statement"].values()),
            "the cutover claims more than a default change")
    check_receipts(root, record)
    check_ledger(root, record)
    check_legacy_mentions(root, record)
    check_workflows(root, record)
    check_defaults(root)
    return record


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        record = check()
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"reference cutover check failed: {error}")
    counts = {name: sum(row["disposition"] == name for row in record["ledger"]) for name in sorted(DISPOSITIONS)}
    print(f"reference cutover: PASS, default {VERSION}/{ENVIRONMENT}, "
          f"{len(record['legacy_references'])} legacy classes, ledger {counts}")


if __name__ == "__main__":
    main()
