"""Offline check of the #326 closing consolidation of the FLEXPART 11.2 regression ledger.

The ten package files stay the recorded evidence. This record adds the results of repeated
checks, the class and the open owner of every remaining row. It never edits a package verdict.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

import check_regression_ledger as ledger
from oracle_reference import resolve_reference

require = ledger.require
RECORD = "docs/regression-326/consolidation.json"
REPORT = "docs/regression-326/consolidation.md"
SCHEMA = {"id": "flexpart-gpu.regression-consolidation", "version": 1}
CLASSES = ("MIGRATION_REGRESSION", "KNOWN_EXISTING_PROBLEM", "UNQUALIFIED_SCOPE")
DISPOSITIONS = {"OPEN_OWNER", "COVERED_BY", "FINAL_DECISION"}
# #326 names these technical failures explicitly; they must not disappear from the record.
NAMED_TECHNICAL_FAILURES = {305, 306, 307}
BEGIN = "<!-- BEGIN GENERATED: scripts/check_regression_consolidation.py --write -->"
END = "<!-- END GENERATED -->"


def row_key(row):
    return row["package"], row["family"], row["consumer"], row["check"]


def recorded_rows(root, packages):
    """Load the locked package results, keyed by package and obligation."""
    directory = root / "docs/regression-326"
    require({p["issue"] for p in packages}
            == {int(p.stem.removeprefix("result-")) for p in directory.glob("result-*.json")},
            "consolidation does not name every package")
    rows = {}
    for package in packages:
        issue = package["issue"]
        for kind in ("plan", "result"):
            require(ledger.digest(directory / f"{kind}-{issue}.json") == package[f"{kind}_sha256"],
                    f"{kind} of package {issue} changed after consolidation")
        for row in ledger.read(directory / f"result-{issue}.json")["rows"]:
            rows[(issue, *ledger.obligation_key(row))] = row
    return rows


def unique(entries, name):
    keyed = {row_key(entry): entry for entry in entries}
    require(len(keyed) == len(entries), f"duplicate {name} row")
    return keyed


def check_runs(run_ids, runs, must_pass):
    require(run_ids and all(run_id in runs for run_id in run_ids), "missing run")
    require(not must_pass or all(runs[run_id]["exit_code"] == 0 for run_id in run_ids),
            "passing row refers to a failed run")


def check_rechecks(rechecks, rows, runs, fixes):
    """A FAIL may become PASS only through passing runs and the fix of its recorded owner."""
    for key, entry in rechecks.items():
        require(key in rows, f"recheck of an unknown row {key}")
        recorded, current = rows[key]["verdict"], entry["current_verdict"]
        require(entry["recorded_verdict"] == recorded, f"recorded verdict altered {key}")
        check_runs(entry["run_ids"], runs, must_pass=current == "PASS")
        if current == recorded:
            require(entry["touched_by"] and set(entry["touched_by"]) <= fixes, "unknown fix")
            continue
        require((recorded, current) == ("FAIL", "PASS"), f"unsupported verdict change {key}")
        require(rows[key]["triage"]["owner_issue"] in entry["fixed_by"]
                and set(entry["fixed_by"]) <= fixes, f"no merged fix for {key}")
        require(entry["metrics"]["recorded"] == rows[key]["metrics"] and entry["metrics"]["current"],
                f"recheck without metrics {key}")


def check_remaining(record, rows, resolved):
    """Every recorded nonpassing row is resolved, classified or explicitly out of scope, once."""
    triage = unique(record["triage"], "triage")
    scope = unique(record["out_of_scope"], "out-of-scope")
    open_rows = {key: row for key, row in rows.items()
                 if row["verdict"] != "PASS" and key not in resolved}
    require(set(triage) | set(scope) == set(open_rows) and not set(triage) & set(scope),
            "remaining rows are not classified exactly once")
    owners = record["owners"]
    used = set()
    for key, entry in {**triage, **scope}.items():
        row = rows[key]
        require(entry["verdict"] == row["verdict"], f"recorded verdict altered {key}")
        require(entry["recorded_owner"] == row["triage"]["owner_issue"], f"recorded owner altered {key}")
        require(entry["basis"], f"missing basis {key}")
        if key in triage:
            require(row["verdict"] in {"FAIL", "BLOCKED"} and entry["class"] in CLASSES,
                    f"invalid class {key}")
            needs_owner = True
        else:
            require(row["verdict"] == "OUT_OF_SCOPE" and entry["disposition"] in DISPOSITIONS,
                    f"invalid disposition {key}")
            covering = entry.get("covered_by", [])
            require(all(row_key(c) in rows and rows[row_key(c)]["verdict"] != "OUT_OF_SCOPE"
                        for c in covering), f"unknown covering row {key}")
            require(entry["disposition"] != "COVERED_BY" or covering, f"no covering row {key}")
            needs_owner = entry["disposition"] == "OPEN_OWNER"
        if needs_owner:
            owner = owners.get(str(entry["owner_issue"]))
            require(owner and owner["state"] == "OPEN" and owner["title"] and owner["next_step"],
                    f"no open owner {key}")
            used.add(str(entry["owner_issue"]))
        else:
            require(entry["owner_issue"] is None, f"settled row still names an owner {key}")
    require(used == set(owners), "owner list differs from the assigned owners")


def check_later_changes(changes, rows, runs):
    for change in changes:
        require(change["commits"] and change["rows"], "incomplete consumer change")
        for row in change["rows"]:
            require(row_key({**row, "consumer": change["consumer"]}) in rows, "unknown changed row")
        if change["disposition"] == "RECHECKED":
            check_runs(change["run_ids"], runs, must_pass=True)
        else:
            require(change["disposition"] == "RETAINED" and change["reason"], "unexplained change")


def derive(root, record, rows):
    """Compute the counts and the per-family coverage from the inventory and the ledger."""
    current = {key: row["verdict"] for key, row in rows.items()}
    current.update({row_key(r): r["current_verdict"] for r in record["rechecks"]})
    families = ledger.read(root / "docs/reference-inventory-v1.json")["families"]
    pairs = defaultdict(set)
    for family, consumer in ledger.inventory_obligations({f["id"]: f for f in families}):
        pairs[family].add(consumer)
    covered = defaultdict(set)
    for _, family, consumer, _ in rows:
        covered[family].add(consumer)
    require(covered == pairs, "coverage differs from the inventory")
    successors = defaultdict(list)
    for family in families:
        if "successor_of" in family:
            successors[family["successor_of"]].append(family["id"])
    coverage = []
    for family in families:
        fid = family["id"]
        entry = {"family": fid, "classification": family["classification"]}
        if fid in pairs:
            keys = [key for key in rows if key[1] == fid]
            entry.update(status="COVERED", package=keys[0][0], consumers=len(pairs[fid] - {None}),
                         rows=len(keys), recorded=dict(sorted(Counter(rows[k]["verdict"] for k in keys).items())),
                         current=dict(sorted(Counter(current[k] for k in keys).items())))
        elif fid in successors:
            entry.update(status="SUPERSEDED", successors=sorted(successors[fid]))
        else:
            require(family["classification"] == "HISTORICAL_ONLY", f"uncovered family {fid}")
            entry["status"] = "HISTORICAL_ONLY"
        coverage.append(entry)
    classes = Counter(entry["class"] for entry in record["triage"])
    summary = {
        "families": dict(sorted(Counter(entry["status"] for entry in coverage).items())),
        "consumer_pairs": sum(len(consumers) for consumers in pairs.values()),
        "rows": len(rows),
        "recorded_verdicts": dict(sorted(Counter(row["verdict"] for row in rows.values()).items())),
        "current_verdicts": dict(sorted(Counter(current.values()).items())),
        "remaining_by_class": {name: classes[name] for name in CLASSES},
        "remaining_without_open_owner": 0,  # check_remaining rejects any such row.
        "coverage": "PASS",
        "scientific_status": "PASS" if set(current.values()) == {"PASS"} else "NONPASSING",
    }
    return summary, coverage


def render(record, rows):
    """Render the tables of the report from the record."""
    verdicts = ("PASS", "FAIL", "BLOCKED", "OUT_OF_SCOPE")
    cells = lambda counts: " | ".join(str(counts.get(v, 0)) for v in verdicts)  # noqa: E731
    current = {row_key(r): r["current_verdict"] for r in record["rechecks"]}
    lines = ["### Verdicts by package", "",
             "| Package | Rows | PASS | FAIL | BLOCKED | OUT_OF_SCOPE | FAIL recorded |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for package in [p["issue"] for p in record["packages"]]:
        keys = [key for key in rows if key[0] == package]
        now = Counter(current.get(key, rows[key]["verdict"]) for key in keys)
        failed = sum(rows[key]["verdict"] == "FAIL" for key in keys)
        lines.append(f"| #{package} | {len(keys)} | {cells(now)} | {failed} |")
    summary = record["summary"]
    lines.append(f"| **Total** | {summary['rows']} | {cells(summary['current_verdicts'])} "
                 f"| {summary['recorded_verdicts'].get('FAIL', 0)} |")
    lines += ["", "### Open owners", "",
              "| Owner | FAIL | BLOCKED | OUT_OF_SCOPE | Class of FAIL/BLOCKED | Next step |",
              "| --- | ---: | ---: | ---: | --- | --- |"]
    assigned = defaultdict(list)
    for entry in record["triage"] + record["out_of_scope"]:
        if entry["owner_issue"]:
            assigned[entry["owner_issue"]].append(entry)
    for owner, entries in sorted(assigned.items()):
        count = Counter(entry["verdict"] for entry in entries)
        classes = ", ".join(sorted({entry["class"] for entry in entries if "class" in entry})) or "-"
        lines.append(f"| #{owner} | {count['FAIL']} | {count['BLOCKED']} | {count['OUT_OF_SCOPE']} "
                     f"| {classes} | {record['owners'][str(owner)]['next_step']} |")
    lines += ["", "### Coverage of the reference inventory", "",
              "| Family | Status | Package | Consumers | Rows | PASS | FAIL | BLOCKED | OUT_OF_SCOPE |",
              "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for entry in record["coverage"]:
        if entry["status"] == "COVERED":
            lines.append(f"| {entry['family']} | COVERED | #{entry['package']} | {entry['consumers']} "
                         f"| {entry['rows']} | {cells(entry['current'])} |")
        else:
            by = f" by {', '.join(entry['successors'])}" if "successors" in entry else ""
            lines.append(f"| {entry['family']} | {entry['status']}{by} | - | - | - | - | - | - | - |")
    return "\n".join(lines)


def report_block(text):
    require(text.count(BEGIN) == 1 and text.count(END) == 1, "report has no generated block")
    head, rest = text.split(BEGIN)
    block, tail = rest.split(END)
    return head, block.strip(), tail


def check(root=ledger.ROOT, write=False):
    """Fail closed on altered evidence, unclassified rows, missing owners or stale tables."""
    root = Path(root)
    record = ledger.read(root / RECORD)
    require(record["schema"] == SCHEMA and record["campaign"] == 326, "wrong consolidation schema")
    pin = resolve_reference("target", root=root)
    reference = record["reference"]
    require((reference["version"], reference["revision"]) == ("11.2", pin.pinned_commit),
            "wrong reference identity")
    ledger.artifact(root, reference["manifest"])
    require(not any(record["scientific_statement"].values()), "consolidation claims scientific acceptance")
    require(ledger.check(root)["coverage"] == "PASS", "ledger coverage incomplete")
    rows = recorded_rows(root, record["packages"])
    ledger.artifact(root, record["run_summary"])
    evidence = ledger.read(root / record["run_summary"]["path"])
    require(evidence["campaign"] == 326 and evidence["issue"] == 326, "wrong run summary")
    runs = evidence["runs"]
    require(all(type(run["exit_code"]) is int and run["command"]
                and run["candidate_revision"] == record["candidate_revision"] for run in runs.values()),
            "incomplete or mixed run evidence")
    rechecks = unique(record["rechecks"], "recheck")
    check_rechecks(rechecks, rows, runs, {fix["issue"] for fix in record["fixes"]})
    resolved = {key for key, entry in rechecks.items()
                if entry["recorded_verdict"] != entry["current_verdict"]}
    check_remaining(record, rows, resolved)
    check_later_changes(record["later_consumer_changes"], rows, runs)
    failures = record["technical_failures"]
    require({f["issue"] for f in failures} == NAMED_TECHNICAL_FAILURES
            and all(f["status"] and (f["ledger_check"] is None or row_key(f["ledger_check"]) in rows)
                    for f in failures), "named technical failures are not recorded")
    summary, coverage = derive(root, record, rows)
    report = root / REPORT
    head, block, tail = report_block(report.read_text(encoding="utf-8"))
    if write:
        record.update(summary=summary, coverage=coverage)
        block = render(record, rows)
        (root / RECORD).write_bytes((json.dumps(record, indent=1, ensure_ascii=False) + "\n").encode())
        report.write_bytes(f"{head}{BEGIN}\n\n{block}\n\n{END}{tail}".encode())
    require(record.get("summary") == summary and record.get("coverage") == coverage,
            "stale summary or coverage; run with --write")
    require(block == render(record, rows), "stale report tables; run with --write")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="refresh the derived counts and report tables")
    args = parser.parse_args()
    try:
        print(json.dumps(check(write=args.write)))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({"coverage": "FAIL", "reason": f"{type(exc).__name__}: {exc}"}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
