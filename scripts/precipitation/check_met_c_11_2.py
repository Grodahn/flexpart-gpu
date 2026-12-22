#!/usr/bin/env python3
"""Fail-closed integrity check of the #334 (321-C) FLEXPART 11.2 precipitation references.

Checks, without Docker or a FLEXPART checkout:

- every frozen probe directory is complete, bound to the 11.2 pin and the
  qualified #318 objects, unchanged since its #53 manifest, and was produced
  by the committed producer/decoder bytes;
- the inputs are the original #202/#211/#119 controlled inputs (their v1
  recorded hashes) and the member identities, slots and memory times of the
  #119 replay are those of the pinned #207 darain oracle;
- decoded evidence equals the raw routine outputs it was decoded from;
- the #202 confirmation holds only while every 11.2 output equals 11.1;
- the GRIB2 CP v2 verdicts are exactly those derived from the executed
  reader evidence, and no class that the 11.2 reader stores incorrectly is
  admitted for 11.2;
- the historical 11.1 artifacts are byte-identical to the #319 scan base.

Checked artifacts: fixtures/accumulation/precipitation-member-mapping-11.2-confirmation.json,
fixtures/interpolation/precipitation-temporal-v2.json and
fixtures/accumulation/grib2-cp-units-v2.json, with their decoded evidence and
probe directories.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "precipitation"))

import freeze_met_c_11_2 as freeze  # noqa: E402
from modern_recipe_receipt import replaced_blob  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402
from temporal_oracle import parse_output as parse_rain_output  # noqa: E402

V1 = {key: ROOT / path for key, path in freeze.V1.items()}
V2 = {key: ROOT / path for key, path in freeze.V2.items()}
FAMILY_DIRS = (V2["member_dir"], V2["temporal_dir"], V2["cp_dir"])
# Git blob ids of the 11.1 evidence at the #319 scan base (f918bad). They are
# pinned here so that the check needs no history (CI checks out one commit).
HISTORICAL = {
    "fixtures/accumulation/precipitation-member-mapping-v1.json": "1a32338337a2849eb394d6a4666264d4eb3d45f4",
    "fixtures/accumulation/precipitation-member-mapping-evidence-v1.json":
        "200bfd4f26c5f2e464029f8054c0970a8f008e08",
    "fixtures/interpolation/precipitation-temporal-v1.json": "bcec3a727253c3bf32e630d9f83b2dd5205ac63a",
    "fixtures/accumulation/grib2-cp-units-v1.json": "4b6cb5462f1e64fcb041d35d017e398cb99d342a",
    "fixtures/accumulation/grib2-cp-units-evidence-v1.json": "b89db38f9e270f17f6147ead0ff2e7b2d9a4b8f6",
    "fixtures/accumulation/precipitation-darain-oracle-v1.json": "8f4e7da1fde8966798790c9276a2f427e2b91e36",
    "docs/research/grib2-cp-units-211.md": "153515e9729f8f3c7a01fe3395e4159e377bef55",
    "docs/research/precipitation-interval-mapping-202.md": "0c035c15288b90ffcc56153a8ea9664dfe44d205",
}
require = probe.require


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pins() -> tuple[str, str]:
    target = load(ROOT / "reference/flexpart-11.2.json")["pinned_commit"]
    legacy = load(ROOT / "reference/flexpart-11.1.json")["pinned_commit"]
    return target, legacy


def check_bound_sources(recipe: dict) -> None:
    """A frozen family must be produced, or proven reproduced (#415), by the committed script bytes."""
    for section in ("sources", "inputs"):
        for path, blob in recipe[section].items():
            current = subprocess.run(["git", "-C", str(ROOT), "hash-object", path], check=True,
                                     capture_output=True, text=True).stdout.strip()
            require(current == blob or replaced_blob(path) == blob,
                    f"{path} differs from the bytes that produced {recipe['family']}")


def check_member(confirmation: dict, evidence: dict, directory: Path, recipe: dict) -> None:
    target, _ = pins()
    decision_v1, evidence_v1 = load(V1["member_decision"]), load(V1["member_evidence"])
    require(confirmation["status"] == "CONFIRMED_UNCHANGED", "member mapping is not confirmed")
    require(confirmation["decision"] == {"path": freeze.V1["member_decision"],
                                         "sha256": sha256(V1["member_decision"]),
                                         "verdict": decision_v1["verdict"], "remains_in_force": True},
            "confirmation names another #202 decision")
    require(confirmation["references"]["target"]["pinned_commit"] == target, "confirmation names another pin")
    require(confirmation["evidence"]["decoded_sha256"] == sha256(V2["member_evidence"]),
            "confirmation is bound to other decoded evidence")
    require(evidence["rain_input_sha256"] == evidence_v1["rain_input_sha256"]
            == confirmation["input_identity"]["rain_input_sha256"]
            == recipe["input_identity"]["rain_input_sha256"], "#202 rain inputs are not the v1 inputs")
    trace = recipe["input_identity"]["traces"]["issue-202"]
    require(trace["relocated_trace_sha256"] == trace["v1_trace_sha256"] == evidence_v1["trace_sha256"],
            "#202 producer trace does not reproduce v1")
    require(evidence["trace_sha256"] == trace["regenerated_trace_sha256"], "decoded from another trace")
    require(set(evidence["interpol_rain_cases"]) == set(evidence_v1["interpol_rain_cases"]), "case set changed")
    for case, record in evidence["interpol_rain_cases"].items():
        raw = directory / "runs" / record["raw_output"]
        require(sha256(raw) == record["raw_output_sha256"], f"{case}: raw output differs from evidence")
        require(sha256(directory / f"rain-inputs/rain-{case}.txt") == evidence["rain_input_sha256"][case],
                f"{case}: frozen rain input differs")
        old = evidence_v1["interpol_rain_cases"][case]
        identical = record["raw_output_sha256"] == old["raw_output_sha256"] and record["rows"] == old["rows"]
        require(confirmation["raw_output_identity"][case] == {
            "v1_sha256": old["raw_output_sha256"], "v2_sha256": record["raw_output_sha256"],
            "identical": identical}, f"{case}: confirmation misreports the 11.1/11.2 comparison")
        require(identical, f"{case}: 11.2 output differs from 11.1; the confirmation is invalid")
        rows = parse_member_rows(raw.read_text(encoding="utf-8"))
        require(rows == [[r["xt"], r["yt"], r["itime"], r["lsp"], r["cp"]] for r in record["rows"]],
                f"{case}: decoded rows differ from the raw output")
    changed = sorted(k for k in set(evidence) | set(evidence_v1) if evidence.get(k) != evidence_v1.get(k))
    require(changed == ["oracle_hashes_sha256", "trace_sha256"] == confirmation["decoded_differences_from_v1"]["fields"],
            f"decoded #202 evidence differs from v1 beyond provenance hashes: {changed}")


def parse_member_rows(text: str) -> list:
    rows = []
    for line in text.splitlines():
        fields = line.split()
        if fields and fields[0] == "XY_ITIME_KZ":
            rows.append([float(fields[1]), float(fields[2]), int(fields[3])])
        elif fields and fields[0] in ("LSP", "CP"):
            rows[-1].append(float(fields[1]))
    return rows


def check_temporal(v2: dict, directory: Path, recipe: dict, manifest: dict) -> None:
    target, legacy = pins()
    v1 = load(V1["temporal"])
    require(v1["flexpart_revision"] == legacy, "historical #119 replay was relabelled")
    require(v2["flexpart_revision"] == target, "#119 v2 replay names another FLEXPART revision")
    require(v2["schema"] == v1["schema"] and v2["units"] == v1["units"] == "millimeter_per_hour",
            "#119 v2 schema or units differ from v1")
    require(v2["darain_oracle_sha256"] == v1["darain_oracle_sha256"] == sha256(V1["darain"])
            == recipe["input_identity"]["darain_oracle_sha256"], "#119 replay uses other darain members")
    require(v2["flex_extract_revision"] == v1["flex_extract_revision"], "#119 flex_extract pin changed")
    require(v2["executable_sha256"] == manifest["oracle"]["executable_sha256"],
            "#119 replay was decoded from another executable")
    require([c["id"] for c in v2["cases"]] == [c["id"] for c in v1["cases"]], "#119 case set changed")
    darain = load(V1["darain"])["genuine"]["darain_members"]
    times = [m["member_time_s"] for m in darain["lsp"]]
    changed = []
    for old, new in zip(v1["cases"], v2["cases"]):
        for key in ("slots", "memtime_s", "planes", "queries", "input_sha256", "raw_input", "nx", "ny"):
            require(old[key] == new[key], f"#119 {new['id']}: {key} differs from v1")
        if new["slots"]:
            require(new["memtime_s"] == [times[s] for s in new["slots"]],
                    f"#119 {new['id']}: member slots do not match the darain member times")
            for plane in ("lsp", "cp"):
                expected = [[freeze_f32(v) for v in darain_plane(darain, plane, s)] for s in new["slots"]]
                require(new["planes"][plane] == expected, f"#119 {new['id']}: {plane} member identity changed")
        require(recipe["input_identity"]["rain_input_sha256"][new["id"]] == new["input_sha256"]
                == sha256(directory / f"rain-inputs/rain-{new['id']}.txt"), f"#119 {new['id']}: input differs")
        raw = directory / f"runs/rain-{new['id']}-output.txt"
        require(raw.read_text(encoding="utf-8") == new["raw_output"] and sha256(raw) == new["output_sha256"],
                f"#119 {new['id']}: raw output differs from the decoded replay")
        require(parse_rain_output(new["raw_output"]) == new["rows"], f"#119 {new['id']}: rows differ")
        if old["rows"] != new["rows"] or old["output_sha256"] != new["output_sha256"]:
            changed.append(new["id"])
    require(recipe["comparison_to_v1"]["changed_cases"] == changed,
            "#119 recorded 11.1/11.2 arithmetic changes are not the observed ones")


def freeze_f32(value: float) -> float:
    """Round to the FLEXPART reader's real4, as temporal_oracle.py does."""
    return struct.unpack("<f", struct.pack("<f", value))[0]


def darain_plane(darain: dict, plane: str, slot: int) -> list:
    return darain[plane][slot]["result_mm_per_h"]


def parse_cp_output(text: str) -> dict:
    lines = text.splitlines()
    require(lines and lines[0] == "FLEXPART_GRIB2_CP_READER_ORACLE_V1", "unexpected CP reader header")
    nodes = {}
    for line in lines[1:]:
        fields = line.split()
        if fields[0] == "NODE":
            require(fields[1] == "1", "numpf=1 expected")
            nodes[f"{fields[2]},{fields[3]}"] = {"lsp": float(fields[4]), "cp": float(fields[5])}
    return nodes


def check_cp(decision: dict, evidence: dict, directory: Path, recipe: dict) -> None:
    target, _ = pins()
    v1_decision, v1_evidence = load(V1["cp_decision"]), load(V1["cp_evidence"])
    require(decision["schema"] == "flexpart-gpu/grib2-cp-units-decision/v2" and decision["version"] == 2,
            "unknown CP decision schema")
    require(decision["evidence"] == freeze.V2["cp_evidence"] and decision["evidence_sha256"] == sha256(V2["cp_evidence"]),
            "CP decision is bound to stale or other evidence")
    require(decision["historical_decision"]["sha256"] == sha256(V1["cp_decision"]), "v1 CP decision changed")
    require(decision["normative_references"]["flexpart"]["pinned_commit"] == target
            and decision["normative_references"]["flexpart"]["manifest"] == "reference/flexpart-11.2.json",
            "CP decision names another FLEXPART reference")
    require(evidence["reader_checkout"] == [[target], [target]], "CP reader ran on another checkout")
    require(evidence["reader_eccodes"] == v1_evidence["reader_eccodes"], "CP reader ecCodes changed")
    require(evidence["trace_sha256"] == recipe["input_identity"]["traces"]["issue-211"]["regenerated_trace_sha256"],
            "CP evidence decoded from another trace")
    trace = recipe["input_identity"]["traces"]["issue-211"]
    require(trace["relocated_trace_sha256"] == trace["v1_trace_sha256"] == v1_evidence["trace_sha256"],
            "#211 producer trace does not reproduce v1")
    require(evidence["eccodes_variants"] == v1_evidence["eccodes_variants"], "ecCodes variant differs from v1")

    derived = freeze.cp_class_verdicts(evidence)
    classes = {c["id"]: c for c in decision["input_classes"]}
    require([c["id"] for c in decision["input_classes"]] == [c["id"] for c in v1_decision["input_classes"]],
            "CP decision does not decide exactly the v1 classes")
    for cid, verdict in derived.items():
        require(classes[cid]["verdict"] == verdict, f"{cid}: decision verdict differs from the executed evidence")
    for cid, record in classes.items():
        v1_record = [c for c in v1_decision["input_classes"] if c["id"] == cid][0]
        require(record["verdict_11_1"] == v1_record["verdict"], f"{cid}: 11.1 verdict misquoted")
        if record["verdict"] != "CORRECT_AS_PREPARED":
            require(record["admission_11_2"] in ("REJECT", "BLOCKED"),
                    f"{cid}: a class the 11.2 reader does not store correctly is admitted")
    handoff = decision["handoff_32_11_2"]
    accepted = [c for c, r in classes.items() if r["admission_11_2"] == "ACCEPT"]
    require(accepted == ["fe712-grib1"] and len(handoff["accepted_provider_identities"]) == 1
            and handoff["accepted_provider_identities"][0].startswith("fe712-grib1 "),
            "the 11.2 #32 handoff accepts a GRIB2 CP class")
    blocked = {c: r["blocked_by"] for c, r in classes.items() if r["admission_11_2"] == "BLOCKED"}
    require(blocked == handoff["blocked_provider_identities"]
            and all(b == f"#{decision['follow_up_issue']}" for b in blocked.values()),
            "blocked classes lack their owning prerequisite")

    runs = directory / "runs"
    for label, conversion in evidence["conversions"].items():
        prefix = "grib2" if label == "GRIB2" else label.replace("prepared-", "", 1)
        edition_dir = "prepared-grib2" if label == "GRIB2" else label
        for case in conversion["cases"].values():
            name = case["file"]
            require(sha256(directory / f"prepared/prepared-grib1/{name}.grib") == case["grib1_sha256"]
                    == recipe["input_identity"]["prepared_sha256"][f"prepared-grib1/{name}"],
                    f"{name}: GRIB1 input differs")
            require(sha256(directory / f"prepared/{edition_dir}/{name}.grib") == case["grib2_sha256"]
                    == recipe["input_identity"]["prepared_sha256"][f"{edition_dir}/{name}"],
                    f"{label} {name}: GRIB2 input differs")
            exit_status = int((runs / f"{prefix}-{name}-exit.txt").read_text().strip())
            require(exit_status == case["reader_grib2_exit_status"], f"{label} {name}: exit status differs")
            require((exit_status == 0) == (case["reader_grib2_outcome"] == "STORED"), f"{label} {name}: outcome")
            if exit_status:
                require(not (runs / f"{prefix}-{name}-output.txt").exists(), f"{name}: stopped run has output")
                continue
            require(sha256(runs / f"{prefix}-{name}-output.txt") == case["reader_grib2_output_sha256"],
                    f"{label} {name}: reader output differs from evidence")
        for row in conversion["rows"]:
            name = conversion["cases"][row["case"]]["file"]
            stored1 = parse_cp_output((runs / f"grib1-{name}-output.txt").read_text())[row["node"]]
            stored2 = parse_cp_output((runs / f"{prefix}-{name}-output.txt").read_text())[row["node"]]
            require(stored1[row["field"]] == row["reader_grib1_mm_per_h"]
                    and stored2[row["field"]] == row["reader_grib2_mm_per_h"],
                    f"{row['case']} {row['field']} {row['node']}: stored value differs from the raw reader output")


def check_historical(expected: dict = HISTORICAL) -> None:
    """The 11.1 evidence of #202/#207/#211/#119 stays byte-identical."""
    require(set(expected) >= set(freeze.V1.values()), "a historical artifact is not pinned")
    for path, blob in expected.items():
        current = subprocess.run(["git", "-C", str(ROOT), "hash-object", path],
                                 check=True, capture_output=True, text=True).stdout.strip()
        require(current == blob, f"historical artifact changed: {path}")


def check_all() -> None:
    recipes = {}
    for directory in FAMILY_DIRS:
        recipes[directory] = probe.verify_family(directory)
        check_bound_sources(load(directory / "recipe.json"))
    check_member(load(V2["member_confirmation"]), load(V2["member_evidence"]), V2["member_dir"],
                 recipes[V2["member_dir"]])
    check_temporal(load(V2["temporal"]), V2["temporal_dir"], recipes[V2["temporal_dir"]],
                   load(V2["temporal_dir"] / "run_manifest.json"))
    check_cp(load(V2["cp_decision"]), load(V2["cp_evidence"]), V2["cp_dir"], recipes[V2["cp_dir"]])
    check_historical()


def main() -> int:
    try:
        check_all()
    except (probe.ProbeError, ValueError, KeyError, IndexError, OSError,
            subprocess.CalledProcessError) as exc:
        print(f"321-C 11.2 reference check failed: {exc}", file=sys.stderr)
        return 1
    print("321-C 11.2 references: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
