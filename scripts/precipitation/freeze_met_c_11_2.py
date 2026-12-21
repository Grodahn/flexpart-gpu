#!/usr/bin/env python3
"""Freeze a #334 (321-C) FLEXPART 11.2 run into new versioned fixtures.

Input is a run directory written by ``regenerate_met_c_11_2.sh``. Outputs are
new files only; the 11.1 evidence of #202, #211 and #119 is never touched.
Before anything is written the run must prove that it consumed the original
controlled inputs: every regenerated #202/#211/#119 input is byte-identical
to the hash the v1 evidence recorded, and both flex_extract traces reproduce
the v1 ``trace_sha256`` once the only difference, the container mount path
embedded in the flex_extract logs, is mapped back.

Per probe executable one frozen family directory with ``recipe.json``,
``view.json`` and an oracle-only #53 ``run_manifest.json``:

- ``fixtures/accumulation/precipitation-member-mapping-v2/`` plus the decoded
  ``precipitation-member-mapping-evidence-v2.json`` and the 11.2
  confirmation receipt ``precipitation-member-mapping-11.2-confirmation.json``
  (MET-PRECIP-MAP-202-V2; the v1 decision stays in force when confirmed);
- ``fixtures/interpolation/precipitation-temporal-v2/`` plus
  ``precipitation-temporal-v2.json`` (MET-PRECIP-TIME-119-V2);
- ``fixtures/accumulation/grib2-cp-units-v2/`` plus the decoded
  ``grib2-cp-units-evidence-v2.json`` and the versioned 11.2 units decision
  ``grib2-cp-units-v2.json`` (MET-CP-211-V2).

Every 11.2 source line cited by a decision is checked against the pinned view
before it is written; verdicts are derived from the executed evidence, never
typed. Original-routine evidence only: no GPU execution and no parity claim.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_routine_probe as probe  # noqa: E402

ACC = ROOT / "fixtures/accumulation"
INTERP = ROOT / "fixtures/interpolation"
PRODUCER = "scripts/precipitation/regenerate_met_c_11_2.sh"
CONTAINER_INPUTS = "/workspace/target/probe/inputs"
VARIANT_LABEL = "prepared-grib2-eccodes-2.50.0"
FOLLOW_UP_ISSUE = 346

V1 = {
    "member_decision": "fixtures/accumulation/precipitation-member-mapping-v1.json",
    "member_evidence": "fixtures/accumulation/precipitation-member-mapping-evidence-v1.json",
    "temporal": "fixtures/interpolation/precipitation-temporal-v1.json",
    "cp_decision": "fixtures/accumulation/grib2-cp-units-v1.json",
    "cp_evidence": "fixtures/accumulation/grib2-cp-units-evidence-v1.json",
    "darain": "fixtures/accumulation/precipitation-darain-oracle-v1.json",
}
V2 = {
    "member_dir": "fixtures/accumulation/precipitation-member-mapping-v2",
    "member_evidence": "fixtures/accumulation/precipitation-member-mapping-evidence-v2.json",
    "member_confirmation": "fixtures/accumulation/precipitation-member-mapping-11.2-confirmation.json",
    "temporal_dir": "fixtures/interpolation/precipitation-temporal-v2",
    "temporal": "fixtures/interpolation/precipitation-temporal-v2.json",
    "cp_dir": "fixtures/accumulation/grib2-cp-units-v2",
    "cp_evidence": "fixtures/accumulation/grib2-cp-units-evidence-v2.json",
    "cp_decision": "fixtures/accumulation/grib2-cp-units-v2.json",
}
# Mount points of the v1 #202/#211 producer runs (their reproduction recipes).
V1_TRACE_DIRS = {
    "issue-202": "/workspace/flexpart-gpu/target/issue-202/flex-extract",
    "issue-211": "/workspace/flexpart-gpu/target/issue-211/flex-extract",
}
TRACE_FILES = {"issue-202": "flex-extract-trace.json", "issue-211": "grib2-cp-units-trace.json"}
NOT_CLAIMED = [
    "GPU execution or candidate parity",
    "FLEXPART model-executable behaviour beyond the linked routines",
    "11.2 behaviour on inputs outside the unchanged #202/#211/#119 controlled inputs",
]
SOURCE_PATHS = ("src/interpol_mod.f90", "src/windfields_mod.f90", "src/getfields_mod.f90",
                "src/wetdepo_mod.f90", "src/par_mod.f90", "src/com_mod.f90")
require = probe.require


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def write_new(path: Path, document: dict) -> None:
    require(not path.exists(), f"refusing to overwrite {path}")
    probe.write_json(path, document, sort_keys=False)


# --------------------------------------------------------------------------
# Input identity against the v1 controlled inputs.
# --------------------------------------------------------------------------

def relocated_trace_sha256(trace_dir: Path, name: str) -> str:
    """SHA-256 of a regenerated trace with the v1 mount path restored in its logs.

    flex_extract writes absolute input paths into its deaccumulation logs and
    the trace records each log's SHA-256. Every other byte is path-free, so a
    trace that hashes to the v1 value after this substitution reproduces the
    v1 producer run.
    """
    old = f"{CONTAINER_INPUTS}/{name}".encode()
    new = V1_TRACE_DIRS[name].encode()
    relocated = {}
    for log in sorted(trace_dir.rglob("*.log")):
        data = log.read_bytes()
        relocated[hashlib.sha256(data).hexdigest()] = hashlib.sha256(data.replace(old, new)).hexdigest()

    def substitute(node):
        if isinstance(node, dict):
            return {key: substitute(value) for key, value in node.items()}
        if isinstance(node, list):
            return [substitute(value) for value in node]
        return relocated.get(node, node) if isinstance(node, str) else node

    trace = substitute(load(trace_dir / TRACE_FILES[name]))
    # The producers write the trace with json.dump(indent=1, sort_keys=True), no final newline.
    return hashlib.sha256(json.dumps(trace, indent=1, sort_keys=True).encode()).hexdigest()


def input_identity(run: Path) -> dict:
    """Fail closed unless every regenerated input equals its v1 recorded hash."""
    inputs = run / "probe/inputs"
    cp_v1 = load(ROOT / V1["cp_evidence"])
    member_v1 = load(ROOT / V1["member_evidence"])
    temporal_v1 = load(ROOT / V1["temporal"])
    lock = load(ROOT / "docker/oracle-ci-images.json")["images"]["flex_extract"]["reference"]
    producer_image = (inputs / "producer-image.txt").read_text().strip()
    require(lock.endswith("@" + producer_image), "producer image is not the locked flex_extract image")
    require((inputs / "producer-eccodes.txt").read_text().split() == ["libeccodes0", "2.24.2-1"],
            "producer ecCodes is not the #211 release 2.24.2")

    prepared = {}
    for line in cp_v1["reader_hashes"]:
        digest, name = line.split()
        if "/flex-extract/" not in name:
            continue
        relative = name.split("/flex-extract/", 1)[1]
        actual = sha256(inputs / "issue-211" / relative)
        require(actual == digest, f"#211 prepared input {relative} differs from v1")
        prepared[relative] = digest
    require(len(prepared) == 6, "expected six #211 prepared files")
    variant = inputs / "issue-211" / VARIANT_LABEL / "eccodes-variant.json"
    require(sha256(variant) == cp_v1["eccodes_variants"][VARIANT_LABEL]["sha256"],
            "#211 ecCodes 2.50.0 variant record differs from v1")

    traces = {}
    for name, v1_digest in (("issue-202", member_v1["trace_sha256"]), ("issue-211", cp_v1["trace_sha256"])):
        relocated = relocated_trace_sha256(inputs / name, name)
        require(relocated == v1_digest, f"{name} producer trace differs from v1 beyond the mount path")
        traces[name] = {"v1_trace_sha256": v1_digest,
                        "regenerated_trace_sha256": sha256(inputs / name / TRACE_FILES[name]),
                        "relocated_trace_sha256": relocated,
                        "relocation": {"from": f"{CONTAINER_INPUTS}/{name}", "to": V1_TRACE_DIRS[name],
                                       "scope": "absolute paths in the flex_extract *.log files only"}}

    rain = {}
    for case, digest in sorted(member_v1["rain_input_sha256"].items()):
        require(sha256(inputs / f"issue-202/rain-inputs/rain-{case}.txt") == digest,
                f"#202 rain input {case} differs from v1")
        rain[case] = digest
    temporal = {}
    for case in temporal_v1["cases"]:
        path = inputs / f"temporal/rain-inputs/rain-{case['id']}.txt"
        require(sha256(path) == case["input_sha256"], f"#119 input {case['id']} differs from v1")
        temporal[case["id"]] = case["input_sha256"]
    require(load(inputs / "temporal/inputs.json") == [
        {k: v for k, v in case.items() if k not in ("raw_input", "raw_output", "output_sha256", "rows")}
        for case in temporal_v1["cases"]], "#119 input manifest differs from v1")
    return {
        "producer_image": producer_image,
        "producer_eccodes": "2.24.2",
        "variant_image": (inputs / "variant-image.txt").read_text().strip(),
        "variant_packages": sorted(line for line in (inputs / "variant-pip-freeze.txt").read_text().split()
                                   if line.startswith(("eccodes", "eckitlib", "numpy"))),
        "issue_211_prepared_sha256": prepared,
        "issue_211_variant_record_sha256": sha256(variant),
        "traces": traces,
        "issue_202_rain_input_sha256": rain,
        "issue_119_rain_input_sha256": temporal,
        "darain_oracle_sha256": sha256(ROOT / V1["darain"]),
    }


# --------------------------------------------------------------------------
# 11.2 source anchors, verified against the pinned view.
# --------------------------------------------------------------------------

class Source:
    """Read the pinned 11.2 sources of a view and verify cited line ranges."""

    def __init__(self, view: Path):
        self.checkout = view / "flexpart"
        self.pin = load(view / "view.json")["reference"]["pinned_commit"]
        self.lines = {}

    def blobs(self) -> dict:
        result = {}
        for path in SOURCE_PATHS:
            line = probe._git(self.checkout, "ls-tree", self.pin, "--", path).split()
            require(len(line) == 4 and line[1] == "blob", f"{path} missing at the pin")
            result[path] = line[2]
        return result

    def anchor(self, path: str, first: int, last: int, *needles: str) -> str:
        if path not in self.lines:
            text = probe._git(self.checkout, "show", f"{self.pin}:{path}")
            self.lines[path] = text.splitlines()
        excerpt = "\n".join(self.lines[path][first - 1:last])
        for needle in needles:
            require(needle in excerpt, f"{path}:{first}-{last} does not contain {needle!r}")
        return f"{Path(path).name}:{first}-{last}" if first != last else f"{Path(path).name}:{first}"


def interpol_rain_anchors(source: Source) -> dict:
    src = "src/interpol_mod.f90"
    return {
        "routine": source.anchor(src, 1214, 1587, "subroutine interpol_rain", "end subroutine interpol_rain"),
        "time_differences": source.anchor(src, 1307, 1314, "dt1 = real(itime  - memtime(1))",
                                          "dt = 1.", "dtt = dt/3."),
        "numpf_1_member_selection": source.anchor(src, 1315, 1322, "if (numpf .eq. 1) then",
                                                  "mp(2) = 2", "ip(2) = 1", "dtp2 = dt2"),
        "numpf_3_member_selection": source.anchor(src, 1323, 1345, "rt = abs(dt1/dt)",
                                                  "dtp2 = dt2 - 2.*dtt", "ip(1) = 3"),
        "bilinear_members": source.anchor(src, 1350, 1359, "y1(m)= p1*lsprec(ix ,jy ,1,ip(m),mm)",
                                          "+ p4*convprec(ixp,jyp,1,ip(m),mm)"),
        "temporal_blend": source.anchor(src, 1554, 1555, "yint1=(y1(1)*dtp2+y1(2)*dtp1)/dtt",
                                        "yint2=(y2(1)*dtp2+y2(2)*dtp1)/dtt"),
        "horizontal_indices": source.anchor(src, 143, 149, "ix=max(min(int(xt),nxmin1),0)",
                                            "ixp=min(ix+1,nxmin1)"),
        "horizontal_distances": source.anchor(src, 172, 173, "ddx=max(0.0,min(1.0,xt-real(ix)))"),
        "caller_pair_selection": source.anchor("src/getfields_mod.f90", 159, 160,
                                               "ldirect*memtime(1).le.ldirect*itime",
                                               "ldirect*memtime(2).gt.ldirect*itime"),
        "caller_last_field": source.anchor("src/getfields_mod.f90", 167, 203,
                                           "ldirect*memtime(2).le.ldirect*itime",
                                           "memtime(2)=wftime(indj+1)"),
        "caller_out_of_range_stop": source.anchor("src/getfields_mod.f90", 150, 156,
                                                  "ldirect*wftime(1).gt.ldirect*itime"),
    }


def reader_anchors(source: Source) -> dict:
    src = "src/windfields_mod.f90"
    return {
        "declared_units": source.anchor(src, 157, 158, "lsprec", "[mm/h]", "convprec"),
        "readwind_step_range": source.anchor(src, 1947, 1950, "'stepRange',istep", "ipf=istep+1"),
        "readwind_grib2_keys": source.anchor(src, 1962, 1986, "'discipline',discipl", "'paramId',parId",
                                             "call grib2_to_grib1_param(discipl,parCat,parNum,typSfc,parId,is6)"),
        "readwind_values": source.anchor(src, 1997, 1997, "grib_get_real4_array(igrib(ii),'values',zsec4"),
        "lsp_store": source.anchor(src, 2152, 2162, "case(142)", "mark_precip_field",
                                   "lsprec(i,j,1,ipf,n)=zsec4(nxfield*(ny-j-1)+i+1)",
                                   "if (lsprec(i,j,1,ipf,n).lt.0.) lsprec(i,j,1,ipf,n)=0."),
        "cp_store": source.anchor(src, 2163, 2173, "case(143)", "mark_precip_field",
                                  "convprec(i,j,1,ipf,n)=zsec4(nxfield*(ny-j-1)+i+1)",
                                  "if (convprec(i,j,1,ipf,n).lt.0.) convprec(i,j,1,ipf,n)=0."),
        "readwind_field_check": source.anchor(src, 2282, 2283, "call check_precip_fields(pfound,wfname(indj))"),
        "gridcheck_dispatch": source.anchor(src, 421, 475, "'stepRange',istep", "grib2_to_grib1_param",
                                            "call mark_precip_field(pfound,is6,istep,wfname(ifn))"),
        "gridcheck_field_check": source.anchor(src, 673, 678, "call check_precip_fields(pfound,wfname(ifn))",
                                               "lprecint=(numpf.gt.1)"),
        "mark_precip_field": source.anchor(src, 4213, 4252, "subroutine mark_precip_field",
                                           "if (ipf.lt.1 .or. ipf.gt.3) then",
                                           "error stop 'additional precipitation fields: set numpf=3 in par_mod.f90'"),
        "check_precip_fields": source.anchor(src, 4254, 4300, "subroutine check_precip_fields",
                                             "error stop 'precipitation fields missing in wind field file'"),
        "grib2_to_grib1_param": source.anchor(src, 4302, 4401, "subroutine grib2_to_grib1_param",
                                              "Precipitation (LSP, CP) is never converted"),
        "grib2_lsp_cp_sd_match": source.anchor(src, 4336, 4343, "if (parId.eq.142 .or. &", "is6=142",
                                               "elseif (parId.eq.143 .or. &", "is6=143",
                                               "elseif (parId.eq.141) then"),
        "numpf_parameter": source.anchor("src/par_mod.f90", 192, 192, "integer,parameter :: numpf=1"),
        "wetdepo_units": source.anchor("src/wetdepo_mod.f90", 246, 246, "lsp [mm/h]"),
        "wetdepo_threshold": source.anchor("src/wetdepo_mod.f90", 278, 278, "precsub = 0.01"),
        "wetdepo_rate_conversion": source.anchor("src/wetdepo_mod.f90", 611, 611, "prec/3.6E6 ! mm/h -> m/s"),
        "wetdepo_caller": source.anchor("src/wetdepo_mod.f90", 327, 327,
                                        "call interpol_rain(itime,kz,lsp,convp,cc,t_particle,cl,icbot,ictop,icmv)"),
    }


# --------------------------------------------------------------------------
# Decisions derived from the executed evidence.
# --------------------------------------------------------------------------

def member_confirmation(evidence_v2: dict, identity: dict, source: Source) -> dict:
    """The v1 #202 decision holds under 11.2 iff every original output is identical."""
    decision_v1 = load(ROOT / V1["member_decision"])
    evidence_v1 = load(ROOT / V1["member_evidence"])
    outputs = {}
    for case, record in sorted(evidence_v1["interpol_rain_cases"].items()):
        new = evidence_v2["interpol_rain_cases"][case]
        outputs[case] = {"v1_sha256": record["raw_output_sha256"], "v2_sha256": new["raw_output_sha256"],
                         "identical": record["raw_output_sha256"] == new["raw_output_sha256"]
                         and record["rows"] == new["rows"]}
    require(set(outputs) == set(evidence_v2["interpol_rain_cases"]), "case sets differ")
    changed = sorted(key for key in set(evidence_v1) | set(evidence_v2)
                     if evidence_v1.get(key) != evidence_v2.get(key))
    confirmed = all(o["identical"] for o in outputs.values()) and \
        changed == ["oracle_hashes_sha256", "trace_sha256"]
    return {
        "schema": "flexpart-gpu/precipitation-member-mapping-confirmation/v1",
        "issue": 334,
        "family": "MET-PRECIP-MAP-202-V2",
        "predecessor_family": "MET-PRECIP-MAP-202",
        "status": "CONFIRMED_UNCHANGED" if confirmed else "SEMANTICS_CHANGED",
        "statement": (
            "Unmodified FLEXPART 11.2 interpol_rain (numpf=1), linked from the #318 objects and run "
            "through the unchanged #71 rain-mode driver on the byte-identical #202 inputs, returns "
            "byte-identical outputs for all six cases. The #202 numpf=1 member mapping, the dt/3 "
            "arithmetic and the first/interior/exact-boundary/last policies are unchanged, so the v1 "
            "decision (verdict INCOMPATIBLE) stays in force for 11.2 and no v2 decision is issued."
            if confirmed else "11.2 outputs differ from 11.1; a v2 decision is required."),
        "decision": {"path": V1["member_decision"], "sha256": sha256(ROOT / V1["member_decision"]),
                     "verdict": decision_v1["verdict"], "remains_in_force": confirmed},
        "validation_level": [
            "original-routine execution: unmodified FLEXPART 11.2 interpol_rain linked from the #318 "
            "objects with the unchanged #71 driver",
            "re-execution of unmodified pinned flex_extract 7.1.2 producing the #202 inputs",
        ],
        "not_claimed": NOT_CLAIMED,
        "references": {
            "target": {"manifest": "reference/flexpart-11.2.json", "pinned_commit": source.pin,
                       "blobs": source.blobs()},
            "historical": {"manifest": "reference/flexpart-11.1.json",
                           "pinned_commit": decision_v1["normative_references"]["flexpart"]["pinned_commit"]},
            "flex_extract": {"manifest": "reference/flex-extract.json",
                             "pinned_commit": decision_v1["normative_references"]["flex_extract"]["pinned_commit"]},
        },
        "evidence": {"decoded": V2["member_evidence"], "decoded_sha256": sha256(ROOT / V2["member_evidence"]),
                     "run_manifest": V2["member_dir"] + "/run_manifest.json"},
        "input_identity": {"traces": {"issue-202": identity["traces"]["issue-202"]},
                           "rain_input_sha256": identity["issue_202_rain_input_sha256"],
                           "producer_image": identity["producer_image"]},
        "raw_output_identity": outputs,
        "decoded_differences_from_v1": {
            "fields": changed,
            "trace_sha256": "regenerated trace; equal to v1 after the recorded mount-path relocation",
            "oracle_hashes_sha256": "hashes.txt lists the 11.2 executable and linked sources",
        },
        "semantics_11_2": interpol_rain_anchors(source),
        "deltas_11_1_to_11_2": [
            {"anchor": "interpol_mod.f90:143-149, 172-173",
             "change": "horizontal indices clamped to [0, nx-1]/[0, ny-1], ixp/jyp clamped, ddx/ddy clamped to [0, 1]",
             "exercised": "queries on the last node column/row reach the ixp/jyp clamp with zero weight; "
                          "no query lies outside the domain; outputs byte-identical"},
            {"anchor": "interpol_mod.f90:191-201 (find_time_vars)",
             "change": "equal memory times give dt1=0, dt2=1, dtt=1",
             "exercised": "not by interpol_rain, which computes its own time differences; the final "
                          "duplicate-time case keeps the unchanged interpol_rain guard (1310-1313)"},
            {"anchor": "interpol_mod.f90:1214-1587",
             "change": "only 'stop' -> 'error stop' for a negative cloud top; member selection, "
                       "dt/3 arithmetic and blending are textually unchanged (lines shifted by +5)",
             "exercised": "yes; outputs byte-identical"},
        ],
    }


def temporal_changes(v1: dict, v2: dict) -> dict:
    """Per-quantity differences between the v1 and v2 #119 replays (none expected)."""
    require([c["id"] for c in v1["cases"]] == [c["id"] for c in v2["cases"]], "#119 case ids differ")
    changed = []
    for old, new in zip(v1["cases"], v2["cases"]):
        for key in ("slots", "memtime_s", "planes", "queries", "input_sha256", "raw_input"):
            require(old[key] == new[key], f"#119 {old['id']}: {key} changed")
        if old["rows"] != new["rows"] or old["output_sha256"] != new["output_sha256"]:
            changed.append(old["id"])
    return {"cases": len(v2["cases"]), "rows": sum(len(c["rows"]) for c in v2["cases"]),
            "changed_cases": changed}


def cp_class_verdicts(evidence: dict) -> dict:
    """Derive the executed 11.2 class verdicts from the decoded reader evidence."""
    grib2 = evidence["conversions"]["GRIB2"]
    variant = evidence["conversions"][VARIANT_LABEL]
    require(grib2["reader_outcome"] == "STORED" and grib2["producer_eccodes"] == "2.24.2",
            "accepted-class reader run did not store values")
    cp, lsp = grib2["summary"]["cp"], grib2["summary"]["lsp"]
    require(cp["grib1_reader_matches_declared"] and lsp["grib1_reader_matches_declared"],
            "GRIB1 control no longer matches the prepared rates")
    grib1 = "CORRECT_AS_PREPARED"
    if cp["grib2_reader_matches_declared"] and cp["reader_grib2_powers_of_1000"] == [0]:
        grib2_verdict = "CORRECT_AS_PREPARED"
    elif not cp["grib2_reader_matches_declared"] and cp["reader_grib2_powers_of_1000"] == [1]:
        grib2_verdict = "INCORRECT_AS_PREPARED"
    else:
        grib2_verdict = "UNRESOLVED"
    require(lsp["grib2_reader_matches_declared"] and lsp["reader_grib2_powers_of_1000"] == [0],
            "GRIB2 LSP control changed")
    variant_verdict = "UNRESOLVED" if variant["reader_outcome"] == "STOP" and not variant["rows"] else "CHANGED"
    return {"fe712-grib1": grib1, "fe712-grib2-eccodes-2.24.2": grib2_verdict,
            "fe712-grib2-eccodes-2.50.0-reader-eccodes-2.24.2": variant_verdict}


def cp_decision(evidence: dict, identity: dict, source: Source) -> dict:
    verdicts = cp_class_verdicts(evidence)
    v1 = load(ROOT / V1["cp_decision"])
    grib2 = evidence["conversions"]["GRIB2"]
    example = [r for r in grib2["rows"] if r["case"] == "GRIB2:2023110112" and r["field"] == "cp"
               and r["node"] == "0,0"][0]
    require(verdicts["fe712-grib2-eccodes-2.24.2"] == "INCORRECT_AS_PREPARED",
            "the decision text below describes the executed 11.2 outcome INCORRECT_AS_PREPARED only")
    require(verdicts["fe712-grib2-eccodes-2.50.0-reader-eccodes-2.24.2"] == "UNRESOLVED",
            "the decision text below describes a stopped ecCodes 2.50.0 variant only")
    v1_classes = {c["id"]: c for c in v1["input_classes"]}
    variant_log = next(iter(evidence["conversions"][VARIANT_LABEL]["cases"].values()))
    require("ERROR STOP precipitation fields missing in wind field file"
            in variant_log["reader_grib2_log_diagnostics"], "variant stop location changed")
    classes = [
        {"id": "fe712-grib1", "verdict_11_1": v1_classes["fe712-grib1"]["verdict"],
         "verdict": verdicts["fe712-grib1"],
         "admission_11_2": "ACCEPT",
         "execution": "executed (control): stored LSP/CP bit-identical to 11.1 and equal to the prepared mm/h",
         "evidence_rows": "all GRIB1 reader rows of the GRIB2 conversion"},
        {"id": "fe712-grib2-eccodes-2.24.2", "verdict_11_1": v1_classes["fe712-grib2-eccodes-2.24.2"]["verdict"],
         "verdict": verdicts["fe712-grib2-eccodes-2.24.2"],
         "admission_11_2": "BLOCKED",
         "blocked_by": f"#{FOLLOW_UP_ISSUE}",
         "fields": {"cp": "0/1/10 decoded as paramId 3063 (acpcp, kg m**-2) carrying 1000 x mm/h; "
                          "11.2 matches it to is6 143 and stores it unscaled: 1000 x mm/h",
                    "lsp": "192/128/142 decoded as paramId 142 carrying mm/h; stored unscaled: mm/h"},
         "execution": f"executed: 2 files, {grib2['summary']['cp']['rows']} CP rows "
                      f"({grib2['summary']['cp']['zero_rows']} zero, {grib2['summary']['cp']['ratio_rows']} "
                      "nonzero with stored/prepared power-of-1000 exponent 1) and "
                      f"{grib2['summary']['lsp']['rows']} LSP rows (exponent 0)",
         "evidence_conversion": "GRIB2"},
        {"id": "fe712-grib2-eccodes-2.50.0-reader-eccodes-2.24.2",
         "verdict_11_1": v1_classes["fe712-grib2-eccodes-2.50.0-reader-eccodes-2.24.2"]["verdict"],
         "verdict": verdicts["fe712-grib2-eccodes-2.50.0-reader-eccodes-2.24.2"],
         "admission_11_2": "REJECT",
         "reason": "No precipitation value is stored. The reader's ecCodes 2.24.2 decodes 0/1/195 and 0/1/196 "
                   "with paramId 0, so neither the 11.2 paramId nor the WMO branch matches, and "
                   "check_precip_fields stops gridcheck_ecmwf ('precipitation fields missing in wind field "
                   "file'). The 11.2 reader fails closed for this class.",
         "execution": "executed: reader exit status 1 on both files", "evidence_conversion": VARIANT_LABEL},
        {"id": "fe712-grib2-eccodes-ge-2.31-reader-eccodes-ge-2.31", "verdict_11_1": "UNRESOLVED",
         "verdict": "UNRESOLVED", "admission_11_2": "REJECT",
         "reason": "Source level only. Unlike 11.1, which silently dropped 0/1/195 CP, 11.2 would match "
                   "both local encodings through paramId 142/143 and store them unscaled; without a "
                   "unitsFactor that would equal the prepared mm/h. Not executed: the qualified #318 build "
                   "links ecCodes 2.24.2.", "execution": "not executed"},
        {"id": "fe712-grib2-eccodes-2.25-to-2.30", "verdict_11_1": "UNRESOLVED", "verdict": "UNRESOLVED",
         "admission_11_2": "REJECT",
         "reason": "Not executed; the CP concept still carries unitsFactor 1000 at 2.30.0, so 11.2 would store "
                   "1000 x mm/h as for 2.24.2, while LSP moved to 0/1/196.", "execution": "not executed"},
        {"id": "non-flex-extract-grib2", "verdict_11_1": "UNRESOLVED", "verdict": "UNRESOLVED",
         "admission_11_2": "REJECT",
         "reason": "No original producer identified. 11.2 stores any 0/1/10, paramId 143 or 3063 message "
                   "unscaled as mm/h regardless of its accumulation period or units.",
         "execution": "not executed"},
        {"id": "fe712-grib2-rrint1-numpf3", "verdict_11_1": "UNRESOLVED", "verdict": "UNRESOLVED",
         "admission_11_2": "REJECT", "reason": "#212 (numpf=3 stays BLOCKED).", "execution": "not executed"},
    ]
    anchors = reader_anchors(source)
    return {
        "schema": "flexpart-gpu/grib2-cp-units-decision/v2",
        "version": 2,
        "issue": 334,
        "predecessor_issue": 211,
        "family": "MET-CP-211-V2",
        "consumer_issue": 32,
        "follow_up_issue": FOLLOW_UP_ISSUE,
        "related_issues": [32, 202, 207, 211, 212, 306, 326],
        "historical_decision": {"path": V1["cp_decision"], "sha256": sha256(ROOT / V1["cp_decision"]),
                                "scope": "immutable 11.1 decision; unchanged"},
        "evidence": V2["cp_evidence"],
        "evidence_sha256": sha256(ROOT / V2["cp_evidence"]),
        "run_manifest": V2["cp_dir"] + "/run_manifest.json",
        "research_note": "docs/research/grib2-cp-units-11.2-334.md",
        "verdict_statement": (
            "FLEXPART 11.2 removed the GRIB2 CP divisor: readwind_ecmwf stores every precipitation message "
            "unscaled (windfields_mod.f90:2163-2173) and grib2_to_grib1_param assumes that the preprocessor "
            "delivers mm/h. For flex_extract 7.1.2 FORMAT=GRIB2 output converted by ecCodes 2.24.2, whose "
            "paramId 143 concept multiplies CP by 1000, the unmodified 11.2 reader stores CP = 1000 x the "
            "prepared mm/h and passes it unscaled to interpol_rain and wetdepo, which interpret mm/h "
            f"(node 0,0 at 2023-11-01 12 UTC: {example['reader_grib2_mm_per_h']} instead of "
            f"{example['declared_mm_per_h']} mm/h). The 11.1 verdict CORRECT_AS_PREPARED therefore becomes "
            "INCORRECT_AS_PREPARED under 11.2; its 11.2 admission is BLOCKED on "
            f"#{FOLLOW_UP_ISSUE}. GRIB1 and GRIB2 LSP are unchanged. The ecCodes 2.50.0 conversion still "
            "stops the reader. The #211 inverse-unitsFactor conversion still reproduces the prepared physical "
            "rate, but it is no longer the behaviour of the normative reference."),
        "validation_level": [
            "original-source analysis of pinned FLEXPART 11.2 (every cited line verified against the pin)",
            "re-execution of unmodified pinned flex_extract 7.1.2 deacc_fluxes and process_output "
            "(byte-identical #211 inputs)",
            "execution of unmodified FLEXPART 11.2 gridcheck_ecmwf and readwind_ecmwf linked from the #318 "
            "objects (scripts/precipitation/grib2_cp_reader_oracle.f90, unchanged)",
        ],
        "not_claimed": [
            "GPU execution", "production-path or FLEXPART 11.2 parity",
            "behaviour of FLEXPART 11.2 linked against any ecCodes release other than 2.24.2",
            "an upstream defect report or correction",
            "RRINT=1 / numpf=3, PUREFC=1, BASETIME, ERA5 class EA, ensemble or nested-domain inputs",
            "physical correctness of the candidate-created support fields",
        ],
        "normative_references": {
            "flexpart": {"manifest": "reference/flexpart-11.2.json", "pinned_commit": source.pin,
                         "configuration": {"eta": "no", "numpf": 1, "numwfmem": 2},
                         "blobs": source.blobs(),
                         "build_receipt": "fixtures/corpus/proofs/flexpart-11.2-execution-v1/build.json"},
            "flex_extract": copy.deepcopy(v1["normative_references"]["flex_extract"]),
            "eccodes": {"producer_and_reader": "2.24.2 (libeccodes0 2.24.2-1 in the locked flex_extract and "
                                               "Fortran oracle images)",
                        "variant_producer": "2.50.0 (" + ", ".join(identity["variant_packages"]) + ")"},
            "execution_environment": {"flex_extract_image": identity["producer_image"],
                                      "fortran_image": load(ROOT / (V2["cp_dir"] + "/view.json"))["build"]["docker_image_id"],
                                      "variant_image": identity["variant_image"],
                                      "compiler": evidence["reader_compiler"]},
        },
        "reader_crosswalk_11_2": {
            "chain": "GRIB message -> grib_get_real4_array('values') -> grib2_to_grib1_param (paramId or WMO) "
                     "-> case(142/143) unscaled store -> negative clip -> lsprec/convprec [declared mm/h] -> "
                     "interpol_rain -> wetdepo",
            "anchors": anchors,
        },
        "delta_from_11_1": [
            {"11_1": "windfields_mod.f90:2140-2147, 2290, 2347 (conversion_factor 1000 for GRIB2 CP and SD)",
             "11_2": anchors["cp_store"], "change": "divisor removed; CP and SD stored unscaled"},
            {"11_1": "windfields_mod.f90:2143-2147 (CP matched by WMO 0/1/10 only; LSP also by paramId 142)",
             "11_2": anchors["grib2_lsp_cp_sd_match"],
             "change": "shared dispatch; CP also matched by paramId 143; SD by paramId 141"},
            {"11_1": "windfields_mod.f90:538-560, 757-760 (count, stop 'Conditions for precipitation "
                     "interpolation not fulfilled')",
             "11_2": f"{anchors['mark_precip_field']}, {anchors['check_precip_fields']}",
             "change": "per-substep bookkeeping; both LSP and CP at stepRange 0 are required"},
        ],
        "units_by_stage_executed": {
            "prepared_written": {"lsp": "mm/h", "cp": "mm/h"},
            "grib2_eccodes_2.24.2_decoded": {"lsp": "mm/h", "cp": "1000 x mm/h (label kg m**-2)"},
            "reader_stored_11_1": {"lsp": "mm/h", "cp": "mm/h"},
            "reader_stored_11_2": {"lsp": "mm/h", "cp": "1000 x mm/h"},
            "power_of_1000_stored_over_prepared_11_2":
                {"lsp": grib2["summary"]["lsp"]["reader_grib2_powers_of_1000"],
                 "cp": grib2["summary"]["cp"]["reader_grib2_powers_of_1000"]},
            "zero_cp_rows_stay_zero": all(r["reader_grib2_mm_per_h"] == 0.0 for r in grib2["rows"]
                                          if r["field"] == "cp" and r["zero"]),
        },
        "downstream_consumers": {
            "interpol_rain": f"{interpol_rain_anchors(source)['bilinear_members']} bilinear and "
                             f"{interpol_rain_anchors(source)['temporal_blend']} temporal blend, unscaled; "
                             "textually unchanged from 11.1",
            "wetdepo": f"{anchors['wetdepo_units']}, {anchors['wetdepo_threshold']}, "
                       f"{anchors['wetdepo_rate_conversion']}: mm/h; wetdepo_mod.f90 is byte-identical to 11.1",
        },
        "input_classes": classes,
        "handoff_32_11_2": {
            "canonical_representation": v1["handoff_32"]["canonical_representation"],
            "accepted_provider_identities": [v1["handoff_32"]["accepted_provider_identities"][0]],
            "blocked_provider_identities": {"fe712-grib2-eccodes-2.24.2": f"#{FOLLOW_UP_ISSUE}"},
            "rule": "An 11.2-bound run or comparison rejects every GRIB2 CP class fail-closed until "
                    f"#{FOLLOW_UP_ISSUE} decides REJECT or ADMIT_WITH_DOCUMENTED_DEVIATION for "
                    "fe712-grib2-eccodes-2.24.2. No conversion may be guessed from labels, tables or the "
                    "FLEXPART source.",
            "fail_closed_rejections": v1["handoff_32"]["fail_closed_rejections"]
            + ["grib2_cp_class_blocked_for_flexpart_11_2"],
            "historical_11_1_handoff": "handoff_32 of the v1 decision stays valid for 11.1-bound evidence only",
        },
        "consequence_for_implementation": (
            "No production code decodes GRIB2 CP today; no code change is made here. The #32 contract "
            "changes: the v1 acceptance of fe712-grib2-eccodes-2.24.2 with /1000 is not valid for the 11.2 "
            f"reference. #{FOLLOW_UP_ISSUE} owns the admission decision."),
        "out_of_scope_observations": [
            "11.2 now reads snow depth through paramId 141 (ecCodes 2.24.2 0/1/254) and stores it unscaled; "
            "11.1 left sd unread for this input. The support field value is 0 and is not audited.",
            "The GRIB2 point rates carry productDefinitionTemplateNumber 8 with typeOfStatisticalProcessing 0 "
            "and stepRange 0; apart from stepRange the 11.2 reader ignores these keys, as 11.1 did.",
        ],
    }


# --------------------------------------------------------------------------
# Freezing.
# --------------------------------------------------------------------------

def rain_recipe(family: str, probe_id: str, inputs: list[str], extra: dict) -> dict:
    return {
        "probe_id": probe_id, "family": family, "producer": PRODUCER,
        "evidence_level": "original-routine execution",
        "invocation": "direct_oracle.sh <build> rain-<case>.txt rain-<case>-output.txt per case "
                      "(unchanged #71 driver, rain mode, numpf=1)",
        "routines": ["interpol_mod::find_grid_indices", "interpol_mod::find_grid_distances",
                     "interpol_mod::find_time_vars", "interpol_mod::interpol_rain"],
        "sources": [PRODUCER, "scripts/interpolation/direct_oracle.sh",
                    "scripts/interpolation/direct_interpolation_oracle.f90", *extra.pop("sources")],
        "inputs": inputs,
        "not_claimed": NOT_CLAIMED,
        **extra,
    }


def freeze_member(run: Path, identity: dict, source: Source) -> None:
    probe_dir = run / "probe"
    cases = sorted(load(ROOT / V1["member_evidence"])["rain_input_sha256"])
    copies = {f"member-mapping/runs/rain-{c}-output.txt": f"runs/rain-{c}-output.txt" for c in cases}
    copies.update({f"inputs/issue-202/rain-inputs/rain-{c}.txt": f"rain-inputs/rain-{c}.txt" for c in cases})
    copies.update({f"member-mapping/{n}": n for n in ("checkout-before.txt", "checkout-after.txt",
                                                      "compiler-version.txt", "hashes.txt")})
    copies["member-mapping/build/interpolation-oracle.linked-objects.txt"] = "build/linked-objects.txt"
    write_evidence = ROOT / V2["member_evidence"]
    require(not write_evidence.exists(), f"refusing to overwrite {write_evidence}")
    shutil.copyfile(probe_dir / "decoded/precipitation-member-mapping-evidence-v2.json", write_evidence)
    confirmation = member_confirmation(load(write_evidence), identity, source)
    require(confirmation["status"] == "CONFIRMED_UNCHANGED",
            "11.2 member semantics changed: author a v2 decision instead of a confirmation")
    write_new(ROOT / V2["member_confirmation"], confirmation)
    probe.freeze_family(
        run / "view", probe_dir, ROOT / V2["member_dir"],
        rain_recipe("MET-PRECIP-MAP-202-V2", "MET-PRECIP-MAP-202-V2", ["reference/flex-extract.json"], {
            "sources": ["scripts/precipitation/flex_extract_member_trace.py",
                        "scripts/precipitation/decode_member_mapping_evidence.py"],
            "inputs_origin": "rain-inputs/ are written by the unmodified flex_extract 7.1.2 run of "
                             "flex_extract_member_trace.py in the locked flex_extract image and equal the "
                             "#202 v1 inputs byte for byte",
            "input_identity": {"traces": {"issue-202": identity["traces"]["issue-202"]},
                               "rain_input_sha256": identity["issue_202_rain_input_sha256"],
                               "producer_image": identity["producer_image"]},
        }),
        {k: v for k, v in copies.items()}, "member-mapping/build/interpolation-oracle",
        [write_evidence, ROOT / V2["member_confirmation"]])


def freeze_temporal(run: Path, identity: dict) -> None:
    probe_dir = run / "probe"
    v1 = load(ROOT / V1["temporal"])
    destination = ROOT / V2["temporal"]
    require(not destination.exists(), f"refusing to overwrite {destination}")
    shutil.copyfile(probe_dir / "decoded/precipitation-temporal-v2.json", destination)
    changes = temporal_changes(v1, load(destination))
    require(not changes["changed_cases"], f"#119 arithmetic changed in {changes['changed_cases']}; record it")
    ids = [c["id"] for c in v1["cases"]]
    copies = {f"temporal/runs/rain-{c}-output.txt": f"runs/rain-{c}-output.txt" for c in ids}
    copies.update({f"inputs/temporal/rain-inputs/rain-{c}.txt": f"rain-inputs/rain-{c}.txt" for c in ids})
    copies["inputs/temporal/inputs.json"] = "inputs.json"
    copies.update({f"temporal/{n}": n for n in ("checkout-before.txt", "checkout-after.txt",
                                                "compiler-version.txt")})
    copies["temporal/build/interpolation-oracle.linked-objects.txt"] = "build/linked-objects.txt"
    probe.freeze_family(
        run / "view", probe_dir, ROOT / V2["temporal_dir"],
        rain_recipe("MET-PRECIP-TIME-119-V2", "MET-PRECIP-TIME-119-V2", [V1["darain"]], {
            "sources": ["scripts/precipitation/temporal_oracle.py"],
            "inputs_origin": "temporal_oracle.py prepare on the pinned #207 darain oracle; inputs equal the "
                             "#119 v1 inputs byte for byte",
            "input_identity": {"darain_oracle_sha256": identity["darain_oracle_sha256"],
                               "rain_input_sha256": identity["issue_119_rain_input_sha256"]},
            "comparison_to_v1": changes,
        }),
        copies, "temporal/build/interpolation-oracle", [destination])


def freeze_cp(run: Path, identity: dict, source: Source) -> None:
    probe_dir = run / "probe"
    destination = ROOT / V2["cp_evidence"]
    require(not destination.exists(), f"refusing to overwrite {destination}")
    shutil.copyfile(probe_dir / "decoded/grib2-cp-units-evidence-v2.json", destination)
    cp_class_verdicts(load(destination))
    copies = {f"cp-reader/runs/{p.name}": f"runs/{p.name}"
              for p in sorted((probe_dir / "cp-reader/runs").iterdir())}
    for relative in identity["issue_211_prepared_sha256"]:
        edition, name = relative.split("/")
        copies[f"inputs/issue-211/{relative}"] = f"prepared/{edition}/{name}.grib"
    copies.update({f"cp-reader/{n}": n for n in ("checkout-before.txt", "checkout-after.txt",
                                                 "compiler-version.txt", "eccodes-version.txt", "hashes.txt")})
    copies["cp-reader/build/linked-objects.txt"] = "build/linked-objects.txt"
    for name in ("producer-image.txt", "producer-eccodes.txt", "variant-image.txt", "variant-pip-freeze.txt"):
        copies[f"inputs/{name}"] = f"producer/{name}"
    probe.freeze_family(
        run / "view", probe_dir, ROOT / V2["cp_dir"],
        {"probe_id": "MET-CP-211-V2", "family": "MET-CP-211-V2", "producer": PRODUCER,
         "evidence_level": "original-reader execution",
         "invocation": "grib2-cp-reader-oracle <prepared-dir/> <EN file> <output> per prepared file "
                       "(unchanged #211 harness)",
         "routines": ["windfields_mod::gridcheck_ecmwf", "windfields_mod::readwind_ecmwf",
                      "windfields_mod::grib2_to_grib1_param", "windfields_mod::mark_precip_field",
                      "windfields_mod::check_precip_fields"],
         "sources": [PRODUCER, "scripts/precipitation/grib2_cp_reader_oracle.f90",
                     "scripts/precipitation/grib2_cp_units_trace.py",
                     "scripts/precipitation/flex_extract_member_trace.py",
                     "scripts/precipitation/grib2_cp_eccodes_variant.py",
                     "scripts/precipitation/decode_grib2_cp_units_evidence.py"],
         "inputs": ["reference/flex-extract.json"],
         "inputs_origin": "prepared/ are written by the unmodified flex_extract 7.1.2 run of "
                          "grib2_cp_units_trace.py (ecCodes 2.24.2) and its ecCodes 2.50.0 variant; they "
                          "equal the #211 v1 inputs byte for byte and are stored with a .grib suffix",
         "input_identity": {"traces": {"issue-211": identity["traces"]["issue-211"]},
                            "prepared_sha256": identity["issue_211_prepared_sha256"],
                            "variant_record_sha256": identity["issue_211_variant_record_sha256"],
                            "producer_image": identity["producer_image"],
                            "variant_image": identity["variant_image"],
                            "variant_packages": identity["variant_packages"]},
         "not_claimed": NOT_CLAIMED},
        copies, "cp-reader/build/grib2-cp-reader-oracle", [destination])
    write_new(ROOT / V2["cp_decision"], cp_decision(load(destination), identity, source))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, help="run directory of regenerate_met_c_11_2.sh")
    args = parser.parse_args()
    try:
        for path in V2.values():
            require(not (ROOT / path).exists(), f"refusing to overwrite {path}")
        probe.load_view(args.run / "view")
        source = Source(args.run / "view")
        identity = input_identity(args.run)
        freeze_member(args.run, identity, source)
        freeze_temporal(args.run, identity)
        freeze_cp(args.run, identity, source)
    except (probe.ProbeError, ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        print(f"321-C 11.2 freeze failed: {exc}", file=sys.stderr)
        return 1
    print("321-C 11.2 references frozen: " + ", ".join(V2.values()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
