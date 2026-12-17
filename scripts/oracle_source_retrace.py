#!/usr/bin/env python3
"""Re-trace 11.1 source anchors of source-crosswalk references in FLEXPART 11.2 (#322).

Three inventoried #322 families anchor their semantics to cited lines of
the pinned 11.1 source instead of executable output: the #38 mass-ledger
crosswalk, the #203 settling/sticky-stop matrix and the #114 deposition
meteorology inventory. This diagnostic maps each cited 11.1 line range to
the pinned 11.2 release with a line-level diff of the two pristine pinned
files and classifies it:

* ``UNCHANGED``: identical lines at the same numbers;
* ``MOVED``: identical contiguous lines at a constant line offset;
* ``CHANGED``: the cited range contains edited, inserted or removed lines.

A ``CHANGED`` anchor is never re-pointed automatically. Its 11.2 semantics
must be decided and recorded by the owning reference. The upstream diff is a
diagnostic tool only, not an 11.1/11.2 comparison campaign.

The committed successors (ledger ``reference-v2.json``, ``settling-stop-203-
matrix-v2.json`` and ``meteorology-consumer-inventory-v2.json``) must cite
exactly the re-traced 11.2 positions, and each ``CHANGED`` anchor must carry
an explicit 11.2 decision.

Usage:
    python scripts/oracle_source_retrace.py report   # write the v1 report
    python scripts/oracle_source_retrace.py check    # recompute, compare, audit successors
    python scripts/oracle_source_retrace.py audit    # successors versus the committed report
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import oracle_release_build as release  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402

ROOT = SCRIPTS.parent
REPORT = ROOT / "fixtures/oracle-11.2/physics-source-retrace-v1.json"
SCHEMA = {"id": "flexpart-gpu.source-retrace", "version": 1}
LEDGER = ROOT / "fixtures/mass-ledger/reference-v1.json"
STOP_MATRIX = ROOT / "docs/research/settling-stop-203-matrix.json"
DEPOSITION = ROOT / "fixtures/deposition/meteorology-consumer-inventory-v1.json"
LEDGER_V2 = ROOT / "fixtures/mass-ledger/reference-v2.json"
STOP_MATRIX_V2 = ROOT / "docs/research/settling-stop-203-matrix-v2.json"
DEPOSITION_V2 = ROOT / "fixtures/deposition/meteorology-consumer-inventory-v2.json"
SOURCE_REFERENCE = re.compile(r"\b([a-z_]+_mod\.f90):(\d+)(?:-(\d+))?")


class RetraceError(ValueError):
    """Unverifiable checkout or source identity."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RetraceError(message)


def _git(checkout: Path, *arguments: str) -> str:
    return subprocess.check_output(
        ["git", "-c", f"safe.directory={checkout.resolve().as_posix()}", "-C", str(checkout), *arguments],
        text=True, encoding="utf-8", errors="replace")


class PinnedSource:
    """Read-only access to one pristine pinned release via git objects."""

    def __init__(self, checkout: Path, commit: str, version: str):
        require(_git(checkout, "rev-parse", "HEAD").strip() == commit, f"{version} checkout is not at its pin")
        require(not _git(checkout, "status", "--porcelain", "--untracked-files=no").strip(),
                f"{version} checkout has tracked modifications")
        self.checkout, self.commit, self.version = checkout, commit, version
        self._cache: dict[str, list[str]] = {}

    def blob(self, name: str) -> str:
        return _git(self.checkout, "rev-parse", f"{self.commit}:src/{name}").strip()

    def lines(self, name: str) -> list[str]:
        if name not in self._cache:
            self._cache[name] = _git(self.checkout, "show", f"{self.commit}:src/{name}").splitlines()
        return self._cache[name]


def checkouts(legacy_checkout: Path | None = None, target_checkout: Path | None = None) -> tuple[PinnedSource, PinnedSource]:
    """Both pinned releases, resolved only through the explicit #317 selector."""
    legacy = resolve_reference("historical", version="11.1", root=ROOT)
    target = resolve_reference("target", root=ROOT)
    legacy_path = legacy_checkout or Path(os.environ.get("FLEXPART_DIR", ROOT.parent / "flexpart"))
    target_path = release.selected_checkout(ROOT, target, target_checkout)
    release.verify_release(target, target_path)
    return (PinnedSource(legacy_path, legacy.pinned_commit, legacy.version),
            PinnedSource(target_path, target.pinned_commit, target.version))


def map_range(old: list[str], new: list[str], first: int, last: int) -> dict:
    """Classify a 1-based inclusive 11.1 line range against the 11.2 file."""
    require(1 <= first <= last <= len(old), f"cited range {first}-{last} outside the 11.1 file")
    opcodes = difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes()
    mapped: list[int | None] = []
    for index in range(first - 1, last):
        tag, i1, _, j1, _ = next(op for op in opcodes if op[1] <= index < op[2])
        mapped.append(j1 + index - i1 + 1 if tag == "equal" else None)
    contiguous = (None not in mapped and mapped == list(range(mapped[0], mapped[0] + len(mapped))))
    if contiguous:
        status = "UNCHANGED" if mapped[0] == first else "MOVED"
        return {"status": status, "lines_11_1": [first, last], "lines_11_2": [mapped[0], mapped[-1]]}
    known = [line for line in mapped if line is not None]
    start = _neighbour(opcodes, first - 1, before=True)
    end = _neighbour(opcodes, last - 1, before=False)
    new_first = known[0] if mapped[0] is not None else start
    new_last = known[-1] if mapped[-1] is not None else end
    diff = list(difflib.unified_diff(old[first - 1:last], new[new_first - 1:new_last], lineterm="", n=0))
    return {"status": "CHANGED", "lines_11_1": [first, last], "lines_11_2": [new_first, new_last],
            "diff": diff[2:]}


def _neighbour(opcodes: list, index: int, *, before: bool) -> int:
    """11.2 line bounding a non-equal old line, for an inclusive changed range."""
    tag, i1, i2, j1, j2 = next(op for op in opcodes if op[1] <= index < op[2])
    return j1 + 1 if before else max(j2, j1 + 1)


def retrace(legacy: PinnedSource, target: PinnedSource, name: str, first: int, last: int) -> dict:
    result = map_range(legacy.lines(name), target.lines(name), first, last)
    result.update(file=name, blob_11_1=legacy.blob(name), blob_11_2=target.blob(name))
    return result


def ledger_anchors(legacy: PinnedSource, target: PinnedSource) -> list[dict]:
    reference = json.loads(LEDGER.read_text(encoding="utf-8"))
    require(reference["revision"] == legacy.commit, "ledger v1 is not bound to the 11.1 pin")
    rows = []
    for name, blob, line, snippet in reference["reference_anchors"]:
        require(blob == legacy.blob(name), f"ledger v1 blob differs for {name}")
        row = retrace(legacy, target, name, line, line)
        row.update(anchor=[name, line], snippet=snippet,
                   snippet_found_11_2=snippet in target.lines(name)[row["lines_11_2"][0] - 1])
        rows.append(row)
    return rows


def stop_anchors(legacy: PinnedSource, target: PinnedSource) -> list[dict]:
    matrix = json.loads(STOP_MATRIX.read_text(encoding="utf-8"))
    require(matrix["authority"]["pinned_commit"] == legacy.commit, "#203 v1 matrix is not bound to 11.1")
    rows = []
    for anchor in matrix["source_anchors"]:
        name = Path(anchor["file"]).name
        row = retrace(legacy, target, name, *anchor["lines"])
        window = "\n".join(target.lines(name)[row["lines_11_2"][0] - 1:row["lines_11_2"][1]])
        row.update(anchor=anchor["id"], tokens_found_11_2={token: token in window for token in anchor["tokens"]})
        rows.append(row)
    return rows


def deposition_references(legacy: PinnedSource, target: PinnedSource) -> list[dict]:
    inventory = json.loads(DEPOSITION.read_text(encoding="utf-8"))
    require(inventory["flexpart_revision"] == legacy.commit, "#114 v1 inventory is not bound to 11.1")
    seen: dict[str, dict] = {}
    for section in ("production_kernels", "rows"):
        for record in inventory[section]:
            for match in SOURCE_REFERENCE.finditer(json.dumps(record)):
                citation = match.group(0)
                if citation not in seen:
                    first = int(match.group(2))
                    last = int(match.group(3) or first)
                    seen[citation] = {"citation": citation, **retrace(legacy, target, match.group(1), first, last)}
    return [seen[key] for key in sorted(seen)]


def build_report(legacy: PinnedSource, target: PinnedSource) -> dict:
    sections = {
        "PHYS-LEDGER-038": {"source": LEDGER, "anchors": ledger_anchors(legacy, target)},
        "PHYS-STOP-203": {"source": STOP_MATRIX, "anchors": stop_anchors(legacy, target)},
        "PHYS-DEPO-INV-114": {"source": DEPOSITION, "anchors": deposition_references(legacy, target)},
    }
    families = {}
    for family, section in sections.items():
        counts = {status: sum(row["status"] == status for row in section["anchors"])
                  for status in ("UNCHANGED", "MOVED", "CHANGED")}
        families[family] = {"source": section["source"].relative_to(ROOT).as_posix(),
                            "counts": counts, "anchors": section["anchors"]}
    return {
        "schema": SCHEMA, "issue": 322,
        "purpose": "Diagnostic source re-trace of 11.1 crosswalk anchors in the pinned 11.2 release.",
        "legacy": {"version": legacy.version, "commit": legacy.commit},
        "target": {"version": target.version, "commit": target.commit},
        "method": "difflib line alignment of the two pinned src blobs; CHANGED anchors need an explicit decision",
        "families": families,
    }


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def audit_successors(report: dict) -> dict:
    """Fail closed unless every successor cites exactly the re-traced 11.2 positions."""
    target = resolve_reference("target", root=ROOT).pinned_commit
    require(report["schema"] == SCHEMA and report["target"]["commit"] == target, "report is not bound to the target")
    families = report["families"]

    ledger, ledger_v1 = _load(LEDGER_V2), _load(LEDGER)
    rows = families["PHYS-LEDGER-038"]["anchors"]
    require(ledger["revision"] == target and len(rows) == len(ledger_v1["reference_anchors"]),
            "ledger v2 is not the complete target re-trace")
    for (name, _, _, snippet), row, anchor in zip(ledger_v1["reference_anchors"], rows, ledger["reference_anchors"]):
        require(row["status"] != "CHANGED" and row["snippet_found_11_2"], f"ledger anchor {name} needs a decision")
        require(anchor == [name, row["blob_11_2"], row["lines_11_2"][0], snippet], f"ledger v2 anchor {name} is stale")

    matrix, matrix_v1 = _load(STOP_MATRIX_V2), _load(STOP_MATRIX)
    rows = {row["anchor"]: row for row in families["PHYS-STOP-203"]["anchors"]}
    require(matrix["authority"]["pinned_commit"] == target, "#203 matrix v2 is not bound to the target")
    require(len(matrix["source_anchors"]) == len(matrix_v1["source_anchors"]) == len(rows),
            "#203 matrix v2 is not the complete target re-trace")
    for old, new in zip(matrix_v1["source_anchors"], matrix["source_anchors"]):
        row = rows[old["id"]]
        require(new["id"] == old["id"] and new["lines"] == row["lines_11_2"], f"#203 anchor {old['id']} is stale")
        if row["status"] == "CHANGED":
            require(new["tokens"] != old["tokens"] and new["meaning"] != old["meaning"],
                    f"#203 anchor {old['id']} changed in 11.2 without a re-decided meaning")
        else:
            require(new["tokens"] == old["tokens"] and all(row["tokens_found_11_2"].values()),
                    f"#203 anchor {old['id']} lost its cited statements")

    deposition = _load(DEPOSITION_V2)
    rows = {row["citation"]: row for row in families["PHYS-DEPO-INV-114"]["anchors"]}
    require(deposition["flexpart_revision"] == target, "#114 inventory v2 is not bound to the target")

    def repoint(match: re.Match) -> str:
        first, last = rows[match.group(0)]["lines_11_2"]
        return f"{match.group(1)}:{first}" if match.group(3) is None else f"{match.group(1)}:{first}-{last}"

    old = _load(DEPOSITION)
    for section in ("production_kernels", "rows"):
        expected = json.loads(SOURCE_REFERENCE.sub(repoint, json.dumps(old[section])))
        require(deposition[section] == expected, f"#114 inventory v2 {section} differ from the re-trace")
    changed = sorted(c for c, row in rows.items() if row["status"] == "CHANGED")
    decisions = deposition["retrace_decisions"]
    require(sorted(d["citation_11_1"] for d in decisions) == changed
            and all(d["decision"].strip() and d["diff"] == rows[d["citation_11_1"]]["diff"] for d in decisions),
            "#114 inventory v2 lacks a decision for a changed citation")
    return {family: section["counts"] for family, section in families.items()}


def encode(report: dict) -> bytes:
    return (json.dumps(report, indent=2) + "\n").encode()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("report", "check", "audit"))
    parser.add_argument("--legacy-checkout", type=Path)
    parser.add_argument("--target-checkout", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "audit":
            report = json.loads(REPORT.read_bytes())
            audit_successors(report)
        else:
            report = build_report(*checkouts(args.legacy_checkout, args.target_checkout))
            if args.command == "report":
                REPORT.parent.mkdir(parents=True, exist_ok=True)
                REPORT.write_bytes(encode(report))
            else:
                require(REPORT.read_bytes().replace(b"\r\n", b"\n") == encode(report),
                        "committed re-trace report differs from the pinned sources")
                audit_successors(report)
    except (RetraceError, ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        print(json.dumps({"state": "FAIL", "error": str(error)}))
        return 1
    print(json.dumps({"state": "PASS", "report": REPORT.relative_to(ROOT).as_posix(),
                      "counts": {family: section["counts"] for family, section in report["families"].items()}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
