#!/usr/bin/env python3
"""Reproduce the v3 original sampling comparison from the retained #841 device exports."""

import argparse
import json
from pathlib import Path
import tempfile
import zipfile

import candidate_export as candidate
from decode_oracle_output import sha256
import original_resolved_heights as original


FIXTURE = original.FIXTURE.with_name("original-resolved-151-v3")
EVIDENCE = candidate.REGISTRATION.parent
REPORT = FIXTURE / "comparison.json"
gate, load, require = original.gate, original.load, original.require


def original_preservation(registration, documents, raw_run):
    """Confirm that v3 adds precisely the registered heights and reproduces every v2 observation."""
    earlier = load(original.FIXTURE / "observation.json")["receipt"]["cases"]
    traces = {}
    for case, document in documents.items():
        added = set(registration["cases"][case]["added_since_v2_m"])
        previous = load(original.FIXTURE / f"{case}.json")["samples"]
        samples = document["samples"]
        require([sample for sample in samples if sample["height_m"] not in added] == previous,
                f"{case}: changed v2 observations")
        require({sample["height_m"] for sample in samples if sample["height_m"] in added} == added,
                f"{case}: missing v3 observations")
        digest = (original.trace_without(raw_run / case / "observer/trace.txt", added)
                  if raw_run else load(REPORT)["trace_without_v3_samples_sha256"][case])
        require(digest == earlier[case]["trace_sha256"], f"{case}: changed v2 trace")
        traces[case] = digest
    return traces


def coverage(case, observed, before, after):
    """Count exact binary32 samples missing on each side under the gate's derivation."""
    release = original.original.inputs.case_document(case)["release"]["geometry"]["z_m"]
    top = max(document["particles"]["height_m"][1] for document in (observed, before))
    levels = set(observed["model_heights_m"]) | set(before["model_heights_m"])
    required = gate.required_heights(levels, release, top)
    return {
        "required_height_count": len(required),
        "original_missing_before_m": sorted(required - gate.Evidence.samples(before).keys()),
        "original_missing_after_m": sorted(required - gate.Evidence.samples(after).keys()),
        "candidate_missing_m": sorted(required - gate.Evidence.samples(observed).keys()),
    }


def compare(raw_run):
    """Check all bound evidence and evaluate both versions across all retained steps."""
    registration = load(FIXTURE / "registration.json")
    binding = registration["comparison"]
    archive_path = EVIDENCE / "evidence.zip"
    require(sha256(archive_path) == binding["candidate_archive_sha256"], "changed #841 archive")
    require(gate.text_sha256(candidate.REGISTRATION) == binding["candidate_registration_sha256"],
            "changed #841 registration")
    for path, digest in binding["rules_sha256"].items():
        require(gate.text_sha256(original.ROOT / path) == digest, f"changed rule: {path}")
    documents = original.check(FIXTURE)
    traces = original_preservation(registration, documents, raw_run)
    results = {}
    with tempfile.TemporaryDirectory() as temporary, zipfile.ZipFile(archive_path) as archive:
        archive.extractall(temporary)
        for adapter in ("mx150", "warp"):
            baseline_path = EVIDENCE / f"report-{adapter}.json"
            require(gate.text_sha256(baseline_path) == binding["candidate_reports_sha256"][baseline_path.name],
                    f"changed {adapter} baseline")
            baseline = load(baseline_path)["runs"]
            require([run["case_id"] for run in baseline] == list(original.CASES), f"{adapter}: missing cases")
            results[adapter] = {}
            for run in baseline:
                case = run["case_id"]
                folder = Path(temporary) / adapter
                observed = folder / "observed" / case
                candidate.require_passive(observed, folder / "plain" / case)
                before = candidate.report(observed)
                require(before == run, f"{adapter}/{case}: #841 report did not reproduce")
                after = candidate.report(observed, FIXTURE)
                require(all(field["status"] != "integrity_error" for field in after["fields"].values()),
                        f"{adapter}/{case}: v3 binding failed")
                previous = load(original.FIXTURE / f"{case}.json")
                sample_gaps = coverage(case, load(observed / "resolved_inputs/step_000.json"), previous, documents[case])
                require(not sample_gaps["original_missing_after_m"], f"{adapter}/{case}: v3 original still lacks samples")
                results[adapter][case] = sample_gaps | {
                    "candidate_receipt_sha256": after["receipt_sha256"],
                    "original_resolved_sha256": gate.text_sha256(FIXTURE / f"{case}.json"),
                    "fields_before": before["fields"],
                    "fields_after": after["fields"],
                    "input_equivalent_before": before["is_input_equivalent"],
                    "input_equivalent_after": after["is_input_equivalent"],
                }
    return {"registration_sha256": gate.text_sha256(FIXTURE / "registration.json"),
            "trace_without_v3_samples_sha256": traces, "adapters": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record-observation", type=Path, metavar="RAW_RUN",
                        help="verify the v2 traces against the raw run and write comparison.json")
    args = parser.parse_args()
    report = compare(args.record_observation)
    if args.record_observation:
        REPORT.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n")
    else:
        require(report == load(REPORT), "stored comparison did not reproduce")
    for adapter, cases in report["adapters"].items():
        for case, result in cases.items():
            before, after = (result[f"fields_{phase}"][gate.VERTICAL]["status"] for phase in ("before", "after"))
            print(f"{adapter}/{case}: vertical {before} -> {after}; "
                  f"candidate samples missing: {result['candidate_missing_m']}")


if __name__ == "__main__":
    main()
