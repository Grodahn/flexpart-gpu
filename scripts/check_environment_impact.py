#!/usr/bin/env python3
"""Offline check of the #360 impact matrix of the modern reference environment.

The matrix routes every inventory family once. A family counts as unchanged only
with a hashed receipt from the modern environment, or when all families it is
derived from are unchanged. Nothing here executes FLEXPART or admits a reference.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = "docs/environment-impact-360"
MATRIX = f"{DIRECTORY}/matrix.json"
REPORT = f"{DIRECTORY}/README.md"
PROBE_TOOL = "scripts/probe_environment_impact.py"
SCHEMA = {"id": "flexpart-gpu.environment-impact-matrix", "version": 1}
ENVIRONMENT = "resolute-eccodes-2.34.1"
DECISIONS = {"VERIFIED_UNCHANGED", "REGENERATE", "REQUIRES_CONTRACT", "BLOCKED", "INDEPENDENT_UNCHANGED"}
INDEPENDENT = {"INDEPENDENT_REFERENCE_UNCHANGED", "ANALYTICAL_UNCHANGED"}
STOCHASTIC_CASES = {"WIND-UNI-002", "WIND-SHEAR-003", "PBL-STABLE-004", "PBL-NEUTRAL-005",
                    "PBL-UNSTABLE-006", "DRY-007", "WET-008"}
# Recorded facts of the probe run, not a tolerance: anything else needs a new decision.
KNOWN_NETCDF_VALUES = {"lat_av", "lon_av"}
KNOWN_NETCDF_ATTRIBUTES = ["history"]
BEGIN = "<!-- BEGIN GENERATED: scripts/check_environment_impact.py --write -->"
END = "<!-- END GENERATED -->"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def set_digest(mapping):
    return hashlib.sha256(json.dumps(mapping, sort_keys=True).encode()).hexdigest()


def native(hashes):
    return {name: sha for name, sha in hashes.items() if not name.endswith(".nc")}


def check_receipts(root, matrix):
    receipts = {}
    for name, record in matrix["receipts"].items():
        path = root / record["path"]
        require(path.is_file() and digest(path) == record["sha256"], f"receipt {name} is missing or changed")
        receipts[name] = read(path)
    return receipts


def check_identities(root, receipts):
    """The probes ran the qualified modern build of the same source commit."""
    probes, build = receipts["probes"], receipts["build-358"]
    require(probes["environment"] == ENVIRONMENT == receipts["environment"]["environment"]["id"],
            "probe receipt belongs to another environment")
    tool = (root / PROBE_TOOL).read_bytes().replace(b"\r\n", b"\n")
    require(probes["tool_sha256"] == hashlib.sha256(tool).hexdigest(), "probe receipt belongs to another tool version")
    require(probes["reference_manifest_sha256"] == digest(root / "reference/flexpart-11.2.json"),
            "probe receipt belongs to another reference")
    require(build["identity"]["source"] == receipts["build-318"]["identity"]["source"],
            "the two builds use different sources")
    require(probes["build"]["cache_key"] == build["identity"]["cache_key"]
            and probes["build"]["oracle_executable_sha256"] == build["oracle_executable_sha256"],
            "probe receipt belongs to another build")
    instrument = probes["corpus"]["instrument"]
    require(instrument["pristine_executable_sha256"] == build["oracle_executable_sha256"]
            and instrument["patch_sha256"] == digest(root / "reference/flexpart-11.2-seedable.patch")
            and instrument["contract_sha256"] == digest(root / "reference/oracle-stochastic-identity-11.2-v1.json")
            and instrument["changed_products"] == ["FLEXPART.o", "random_mod.mod", "random_mod.o"],
            "the probed seed instrument differs from the #323 contract")


def check_netcdf(label, summary):
    require(summary["files"] and set(summary["changed_values"]) <= KNOWN_NETCDF_VALUES
            and all(value["max_float32_steps"] <= 1 for value in summary["changed_values"].values())
            and summary["changed_attributes"] == KNOWN_NETCDF_ATTRIBUTES, f"undecided NetCDF change in {label}")


def check_probes(root, receipts):
    """Every recorded hash still names the committed original that was reproduced."""
    probes = receipts["probes"]
    for group, files in probes["routines"].items():
        require(files, f"empty probe group {group}")
        for path, sha in files.items():
            require((root / path).is_file() and digest(root / path) == sha, f"stale probe evidence: {path}")
    for path, sha in {probes["packing"]["committed"]: probes["packing"]["sha256"],
                      **probes["era5_native"]["digests"]}.items():
        require(digest(root / path) == sha, f"stale probe evidence: {path}")
    m1 = probes["m1"]
    for path, sha in receipts["m1-handoff-320"]["data_root_artifacts"].items():
        require(m1["files"].get(path.removeprefix(m1["retained"] + "/")) == sha, f"M1 handoff not reproduced: {path}")
    check_netcdf("m1", m1["netcdf"])
    corpus, reference = probes["corpus"], receipts["stochastic-335"]["cases"]
    require(set(corpus["stochastic"]) == set(reference) == STOCHASTIC_CASES, "stochastic case set differs")
    for case, entry in corpus["stochastic"].items():
        expected = {name: native(run["raw_sha256"]) for name, run in reference[case]["runs"].items()}
        require(entry["realizations"] == sorted(expected) and entry["native_set_sha256"] == set_digest(expected),
                f"stochastic evidence differs from the qualified report: {case}")
        check_netcdf(case, entry["netcdf"])
    committed = {"pristine": "corpus-11.2-v1/ADV-ANA-001-FP112/raw", "mass-corrected": "forward-mass-v2/corrected/output",
                 "mass-legacy": "forward-mass-v2/legacy/output"}
    for name, entry in corpus["deterministic"].items():
        if name in committed:
            folder = root / "fixtures/corpus/proofs" / committed[name]
            expected = native({path.name: digest(path) for path in folder.iterdir()})
        else:
            count = name.removeprefix("benchmark-")
            manifest = read(root / f"fixtures/benchmarks/early-11.2-oracle-v1-receipts/n{count}-rep1/run_manifest.json")
            outputs = manifest["executions"][0]["outputs_sha256"]
            expected = native({key.removeprefix("output/"): sha for key, sha in outputs.items()
                               if key.startswith("output/")})
        require(entry["native_sha256"] == expected, f"deterministic evidence differs: {name}")
        check_netcdf(name, entry["netcdf"])
    ea = probes["ea_reader"]
    require(ea["param_id_mapping"] == {"228004": 167} and len(ea["analyses"]) == 8, "EA reader evidence is incomplete")


def check_corpus_admission(root, receipts):
    """The #413 receipt covers the finite official-runner experiment, not #335 again."""
    report = receipts["admission-413"]
    path = root / "docs/corpus-stochastic-environment-admission-11.2-v1.json"
    admission = read(path)
    instrument = receipts["probes"]["corpus"]["instrument"]
    require(report["schema"] == "flexpart-gpu.corpus-environment-413.v1"
            and report["environment"] == admission["environment"] == ENVIRONMENT
            and report["admission_sha256"] == digest(path)
            and report["reference_report_sha256"] == digest(root / "fixtures/corpus/proofs/corpus-stochastic-11.2-v1/report.json")
            and admission["patch_sha256"] == instrument["patch_sha256"]
            and admission["contract_sha256"] == instrument["contract_sha256"]
            and admission["instrument_executable_sha256"] == instrument["oracle_executable_sha256"]
            and admission["pristine_executable_sha256"] == instrument["pristine_executable_sha256"]
            and admission["pristine_build_sha256"] == digest(root / "fixtures/corpus/proofs/flexpart-11.2-resolute-eccodes-2.34.1-v1/build.json")
            and admission["environment_manifest_sha256"] == digest(root / f"reference/environments/{ENVIRONMENT}.json"),
            "stale or foreign #413 admission")
    wind = "WIND-UNI-002-FP112"
    expected = {(f"{case}-FP112", "default", None, "default") for case in STOCHASTIC_CASES}
    expected |= {(wind, "identity", str(seed), str(seed)) for seed in range(1, 11)}
    expected |= {(wind, "identity", "3", f"3-rep{repeat}") for repeat in range(2, 6)}
    expected |= {(f"{case}-FP112", "identity", "1", "1") for case in STOCHASTIC_CASES if case != "WIND-UNI-002"}
    expected.add(("ADV-ANA-001-FP112", None, None, "pristine"))
    runs, rejections = report["runs"], report["rejections"]
    require(len(runs) == 28 and {(r["case"], r["mode"], r["seed"], r["label"]) for r in runs} == expected,
            "incomplete #413 successful executions")
    require(len(rejections) == 5 and {r["seed"] for r in rejections} == {"", "0x1", "-1", "1.5", "81"}
            and all(r["case"] == wind and r["mode"] == "reject" and r["exit_code"] == 1 for r in rejections),
            "incomplete #413 rejection controls")
    require(len({r["directory"] for r in runs + rejections}) == 33
            and len({r["run_id"] for r in runs}) == 28
            and len({r["receipt_sha256"] for r in runs + rejections}) == 33,
            "reused #413 execution evidence")
    instrument_builds = {r["instrument_build_sha256"] for r in runs + rejections if r["mode"]}
    require(len(instrument_builds) == 1 and None not in instrument_builds, "mixed #413 instrument builds")
    for run in runs:
        case = run["case"].removesuffix("-FP112")
        if run["mode"]:
            label = run["seed"] or "default"
            hashes = receipts["stochastic-335"]["cases"][case]["runs"][label]["raw_sha256"]
        else:
            folder = root / "fixtures/corpus/proofs/corpus-11.2-v1/ADV-ANA-001-FP112/raw"
            hashes = {path.name: digest(path) for path in folder.iterdir()}
            require(run["instrument_build_sha256"] is None, "#413 pristine run used an instrument")
        require(run["native_set_sha256"] == set_digest(native(hashes)), f"#413 native output differs: {case}")
        names = {name for name in hashes if name.endswith(".nc")}
        require(names == set(run["netcdf"]) == set(run["netcdf_sha256"]), f"#413 NetCDF inventory differs: {case}")
        for name, result in run["netcdf"].items():
            allowed = KNOWN_NETCDF_VALUES if name.startswith("partoutput_") else set()
            require(result["variables"] > 0 and set(result["changed_values"]) <= allowed
                    and all(v["max_float32_steps"] <= 1 for v in result["changed_values"].values())
                    and set(result["changed_attributes"]) <= set(KNOWN_NETCDF_ATTRIBUTES),
                    f"undecided #413 NetCDF change: {name}")


def resolve(receipts, reference):
    """Look up ``receipt:/json/pointer``, or a flex_extract route by its id."""
    name, _, target = reference.partition(":")
    require(name in receipts and target, f"unknown evidence {reference}")
    if not target.startswith("/"):
        routes = [route for route in receipts[name]["routes"] if route["id"] == target]
        require(len(routes) == 1 and routes[0]["status"] == "QUALIFIED", f"route is not qualified: {reference}")
        return routes[0]
    value = receipts[name]
    for key in target[1:].split("/"):
        require(isinstance(value, dict) and key in value, f"evidence does not exist: {reference}")
        value = value[key]
    require(value, f"evidence is empty: {reference}")
    return value


def artifact_paths(family):
    return [a if isinstance(a, str) else a["path"] for a in family["artifacts"]]


def check_family(entry, family, decisions, receipts, matrix):
    name, decision = entry["family"], entry["decision"]
    require(decision in DECISIONS, f"unknown decision for {name}")
    require(entry["inventory_classification"] == family["classification"], f"inventory classification changed: {name}")
    require(entry["dependencies"] in matrix["dependency_profiles"] and entry["recipe"] in matrix["recipes"]
            and entry["basis"] and isinstance(entry["owner_issue"], int), f"incomplete entry {name}")
    values = {reference: resolve(receipts, reference) for reference in entry["evidence"]}
    if decision == "INDEPENDENT_UNCHANGED":
        require(family["classification"] in INDEPENDENT and entry["dependencies"] in ("provider", "analytical"),
                f"{name} is not independent of the reference environment")
    if family["classification"] == "BLOCKED":
        require(decision == "BLOCKED", f"blocked family {name} was promoted")
    if decision == "VERIFIED_UNCHANGED":
        require(family["classification"] not in ("BLOCKED", "REQUIRES_CONTRACT"), f"{name} has no original to verify")
        require(values or entry["via"], f"{name} has no evidence from the modern environment")
        require(all(decisions.get(source) == "VERIFIED_UNCHANGED" for source in entry["via"]),
                f"{name} depends on a family that is not verified")
        for reference, value in values.items():
            if reference.startswith("probes:/routines/"):
                require(any(path.startswith(artifact) for path in value for artifact in artifact_paths(family)),
                        f"{reference} reproduces no file of {name}")
    elif decision in ("REGENERATE", "REQUIRES_CONTRACT", "BLOCKED"):
        require(entry["owner_issue"] != matrix["handoff_issue"], f"open work of {name} has no own issue")
    has_original = decision not in ("BLOCKED", "REQUIRES_CONTRACT") or family["classification"] == "REGENERATED"
    require(entry["successor_paths"] == (artifact_paths(family) if has_original else []),
            f"successor paths of {name} differ from the inventory")


def check_coverage(matrix, inventory):
    listed = [entry["family"] for entry in matrix["families"] + matrix["not_active"]]
    repeated = sorted(name for name, count in Counter(listed).items() if count > 1)
    require(not repeated, f"duplicate families: {repeated}")
    require(set(listed) == set(inventory),
            f"matrix differs from the inventory: missing {sorted(set(inventory) - set(listed))}, "
            f"unknown {sorted(set(listed) - set(inventory))}")


def ledger_rows(root):
    rows = defaultdict(lambda: (set(), set()))
    for path in sorted((root / "docs/regression-326").glob("result-*.json")):
        for row in read(path)["rows"]:
            packages, consumers = rows[row["family"]]
            packages.add(int(path.stem.removeprefix("result-")))
            consumers.add(row["consumer"])
    return rows


def check_not_active(root, matrix, inventory):
    """Only families that the closed #326 record already retired may stay without a decision."""
    coverage = {row["family"]: row for row in read(root / "docs/regression-326/consolidation.json")["coverage"]}
    decided = {entry["family"] for entry in matrix["families"]}
    for entry in matrix["not_active"]:
        name, record = entry["family"], coverage[entry["family"]]
        require(record["status"] in ("SUPERSEDED", "HISTORICAL_ONLY") and entry["status"] == record["status"]
                and entry["inventory_classification"] == inventory[name]["classification"],
                f"active family {name} has no decision")
    for entry in matrix["not_active"]:
        name, record = entry["family"], coverage[entry["family"]]
        if entry["status"] == "SUPERSEDED":
            require(entry["successors"] == record["successors"] and set(entry["successors"]) <= decided,
                    f"superseded family {name} has no decided successor")


def check_follow_ups(matrix):
    issues = {item["issue"]: item for item in matrix["follow_ups"]}
    require(len(issues) == len(matrix["follow_ups"]), "duplicate follow-up")
    require(all(item["status"] == "OPEN" or (item["status"] == "COMPLETED" and item["pull_request"])
                for item in issues.values()), "follow-up is neither open nor completed by a pull request")
    linked = defaultdict(list)
    for entry in matrix["families"]:
        if "follow_up" in entry:
            linked[entry["follow_up"]].append(entry["family"])
    require(set(linked) <= set(issues) and all(sorted(item["families"]) == sorted(linked[issue])
                                               for issue, item in issues.items()), "follow-up families differ")
    paths = [path for item in matrix["follow_ups"] for path in item["paths"]]
    require(all(item["paths"] for item in issues.values()) and len(paths) == len(set(paths)),
            "parallel follow-ups share a path")


def summarize(matrix):
    return {"families": len(matrix["families"]) + len(matrix["not_active"]), "active": len(matrix["families"]),
            "not_active": len(matrix["not_active"]),
            "decisions": dict(sorted(Counter(entry["decision"] for entry in matrix["families"]).items()))}


def check_matrix(root, matrix):
    require(matrix["schema"] == SCHEMA and matrix["environments"]["to"] == ENVIRONMENT
            and set(matrix["decision_definitions"]) == DECISIONS, "unknown matrix schema")
    statement = matrix["scientific_statement"]
    require(not (statement["parity_claimed"] or statement["tolerances_changed"]
                 or statement["default_reference_changed"]), "the matrix exceeds its claim")
    inventory = {family["id"]: family for family in read(root / "docs/reference-inventory-v1.json")["families"]}
    check_coverage(matrix, inventory)
    receipts = check_receipts(root, matrix)
    check_identities(root, receipts)
    check_probes(root, receipts)
    check_corpus_admission(root, receipts)
    decisions = {entry["family"]: entry["decision"] for entry in matrix["families"]}
    rows = ledger_rows(root)
    for entry in matrix["families"]:
        check_family(entry, inventory[entry["family"]], decisions, receipts, matrix)
        packages, consumers = rows[entry["family"]]
        require(packages == {entry["ledger_package"]} and sorted(consumers) == entry["consumers"],
                f"ledger consumers of {entry['family']} differ")
    check_not_active(root, matrix, inventory)
    check_follow_ups(matrix)
    require(matrix["summary"] == summarize(matrix), "stale summary")
    return matrix["summary"]


def render(matrix):
    lines = [BEGIN, "", "| Family | Decision | Evidence | Owner | Consumers |", "| --- | --- | --- | --- | --- |"]
    for entry in matrix["families"]:
        evidence = [f"`{reference}`" for reference in entry["evidence"]] + [f"via {name}" for name in entry["via"]]
        owner = f"#{entry['owner_issue']}"
        if entry.get("follow_up", entry["owner_issue"]) != entry["owner_issue"]:
            owner += f", admission #{entry['follow_up']}"
        lines.append(f"| `{entry['family']}` | {entry['decision']} | {'<br>'.join(evidence) or 'dependency only'} "
                     f"| {owner} | {len(entry['consumers'])} |")
    return "\n".join([*lines, "", END])


def report_with_table(root, matrix):
    text = (root / REPORT).read_text(encoding="utf-8")
    require(text.count(BEGIN) == text.count(END) == 1, "report markers are missing")
    head, rest = text.split(BEGIN)
    return head + render(matrix) + rest.split(END)[1]


def check(root=ROOT):
    matrix = read(root / MATRIX)
    summary = check_matrix(root, matrix)
    require((root / REPORT).read_text(encoding="utf-8") == report_with_table(root, matrix),
            "report table is stale; run --write")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="refresh the generated report table")
    if parser.parse_args().write:
        text = report_with_table(ROOT, read(ROOT / MATRIX))
        (ROOT / REPORT).write_text(text, encoding="utf-8", newline="\n")
    print(json.dumps(check(), indent=2))


if __name__ == "__main__":
    main()
