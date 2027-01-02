#!/usr/bin/env python3
"""The #53 and #52 documents of scored pairs, and the list of bindings that #58 reads (#151, #60).

A pair is one member of a candidate ensemble and the member of the original ensemble that has its input evidence among its
inputs (``ensemble_evidence.py``). The pair names the inputs that are compared. It pairs no random numbers, and #58 compares
the ensembles unpaired. Each pair gets a run manifest with both execution records, unchanged, the key selection and the
#52 report. ``input_equivalence.py`` and ``field_evidence.py`` decide; this module only collects.

    python scripts/corpus/paired_inputs.py --candidate INDEX [--candidate INDEX ...] --original INDEX --output FOLDER

``consumed/`` in the new folder holds the files that the original read and that lie in the repository or a cache. They are
copied by hash, so run this in the checkout that ran the original.

One call gives one list of bindings. #58 compares one candidate ensemble and refuses a list with reports of another one, so
call it once for each candidate. A list over several candidates is for a comparison of time steps (#630), whose arms have
one original.

``oracle_input_dir`` and ``search_roots`` in the list are absolute paths: the Fortran input in this checkout, the ensembles
and the run of the original. Write the pairs of a result in a checkout that stays where it is. Every reader checks the
files by hash, so a moved or changed one is refused and never replaced.

Exit codes: 1 if the ensembles are refused and no list exists, otherwise that of ``input_equivalence.py`` for the worst
pair: 0 equivalent, 2 not demonstrated, 3 mismatch, 4 integrity error.
"""
import argparse
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from corpus import candidate_ensemble, ensemble_evidence, input_equivalence, oracle_ensemble  # noqa: E402
from corpus.ensemble_contract import RECEIPT_ERRORS, EnsembleError, require, write_json  # noqa: E402
import oracle_release_build as release  # noqa: E402
import oracle_seedable_release as seedable  # noqa: E402
from write_oracle_run_manifest import ENVIRONMENT_ADMISSION, digest, provenance  # noqa: E402

BINDINGS_NAME = "bindings.json"
EXIT_CODES = {input_equivalence.VERDICT_EQUIVALENT: 0, input_equivalence.VERDICT_NOT_DEMONSTRATED: 2,
              input_equivalence.VERDICT_MISMATCH: 3, input_equivalence.VERDICT_INTEGRITY_ERROR: 4}
ADMISSION = oracle_ensemble.revised_oracle_admission.ADMISSION


def consumed_sources(project, receipt, reference):
    """Where each input of the original lies that is neither in its run directory nor named by a repository path."""
    execution, record = receipt["executions"][0], receipt["execution_receipt"]
    cache, case = release.shared_cache(project), execution["case_id"] + "/"
    inputs = {name.removeprefix(case): sha for name, sha in execution["inputs_sha256"].items() if name.startswith(case)}
    instruments = {digest(path): path for path in (cache / seedable.INSTRUMENTS[oracle_ensemble.RUNNER_INSTRUMENT].cache).glob("*/build.json")}
    weather = {digest(path): path.parent for path in (cache / f"meteo-{reference['environment']}").glob("*/meteo.json")}
    contract = project / seedable.CONTRACT
    fixed = {"build.json": cache / f"flexpart-{reference['version']}" / record["build_cache_key"] / "build.json",
             "instrument/build.json": instruments.get(inputs.get("instrument/build.json")),
             "instrument/contract.json": contract,
             "instrument/patch": project / json.loads(contract.read_bytes())["validation_patch"]["file"],
             "instrument/environment_admission.json": project / ENVIRONMENT_ADMISSION,
             "instrument/admission.json": project / ADMISSION,
             "instrument/case_qualification.json": (project / ADMISSION).with_name("qualification.json")}
    found = {}
    for name in inputs:
        group, _, rest = name.partition("/")
        if group == "options" or name == "pathnames":
            continue
        source = {"repository": project / rest, "meteo": weather[inputs["meteo/meteo.json"]] / rest}.get(group, fixed.get(name))
        require(source is not None and source.is_file() and digest(source) == inputs[name],
                f"{case}{name} is missing or changed since the run of the original")
        found[case + name] = source
    return found


def collect_consumed(project, receipt, reference, folder):
    """Copy these files below ``folder`` under their names in the manifest."""
    for name, source in consumed_sources(project, receipt, reference).items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def pair_manifest(case, candidate, original):
    """One #53 manifest with the execution records of both runs, unchanged."""
    return provenance.create_run_manifest(
        cases=[case], candidate=candidate["candidate"], oracle=original["oracle"],
        runtime={**candidate["runtime"], **original["runtime"]},
        executions=[*candidate["executions"], *original["executions"]],
        notes=["Both execution records are carried unchanged from the manifests of two ensemble members. "
               "The pair names the inputs that are compared and no common random numbers."])


def pair_selection(project, case_id, manifest, candidate_ensemble_folder, record):
    """Which input of each execution every file of #52 is. The reader derives the files again and checks each one."""
    executions = {execution["role"]: execution["execution_id"] for execution in manifest["executions"]}
    case = project / f"fixtures/corpus/cases/{case_id}.json"
    paths = input_equivalence.equivalence_input_paths(
        case, input_equivalence.load_case(case), ensemble_evidence.original_folder(project, case_id), field_evidence=record)
    return {"run_id": manifest["run_id"], "field_evidence": str(record),
            "candidate_execution_id": executions["candidate"], "oracle_execution_id": executions["oracle"],
            "candidate_keys": {label: ensemble_evidence.artifact_key(path, candidate_ensemble_folder, project)
                               for label, path in paths["candidate"].items()},
            "oracle_keys": {label: ensemble_evidence.original_key(project, record, path)
                            for label, path in paths["oracle"].items()}}


def write_pair(project, case, folder, candidate, ensemble, original, consumed):
    """Write the three documents of one pair and return its entry for #58."""
    case_id, run = case["case_id"], original["run_manifest"].parents[2]
    record = ensemble_evidence.record_path(ensemble / ensemble_evidence.FOLDER, case_id, candidate["member_id"]).resolve()
    manifest = pair_manifest(case, candidate["receipt"], original["run"]["receipt"])
    selection = pair_selection(project, case_id, manifest, ensemble, record)
    roots = [ensemble, ensemble.parent, candidate["search_root"], run / "fortran_run", run / "oracle", consumed]
    folder.mkdir(parents=True)
    write_json(folder / "run_manifest.json", manifest)
    fixture = ensemble_evidence.original_folder(project, case_id)
    report = input_equivalence.evaluate_verified_case_file(
        project / case["manifest_path"], fixture, folder / "run_manifest.json", selection, search_roots=roots)
    write_json(folder / "report.json", report)
    base = folder.parents[1]
    return report, {"report": (folder / "report.json").relative_to(base).as_posix(),
                    "run_manifest": (folder / "run_manifest.json").relative_to(base).as_posix(),
                    "expected_run_id": manifest["run_id"], "selection": selection,
                    "oracle_input_dir": str(fixture), "search_roots": [str(root) for root in roots]}


def write_bindings(candidate_indexes, original_index, folder, project=ROOT, *, allow_leading_subset=False):
    """Write the documents of every pair of these ensembles below the new ``folder``; returns the reports by pair."""
    folder = Path(folder).resolve()
    original, originals = oracle_ensemble.load_complete_ensemble(original_index, project, allow_leading_subset=allow_leading_subset)
    request, reports, bindings = original["request"], {}, []
    named = [entry["ensemble"] for entry in request.get("input_evidence", [])]
    ensembles = {Path(index).resolve().parent.name: Path(index).resolve() for index in candidate_indexes}
    require(len(ensembles) == len(candidate_indexes) and set(ensembles) <= set(named),
            f"the original has the input evidence of {named}, not of {sorted(ensembles)}")
    loaded = {}
    for name, index in ensembles.items():
        document, loaded[name] = candidate_ensemble.load_complete_ensemble(index, project, allow_leading_subset=allow_leading_subset)
        entry, = (entry for entry in request["input_evidence"] if entry["ensemble"] == name)
        require(document["request"]["case"] == request["case"] and document["request"]["evidence"] == entry["records"],
                f"{name} is not the ensemble whose evidence the original has")
    folder.mkdir(parents=True)
    collect_consumed(project, originals[0]["run"]["receipt"], request["reference"], folder / "consumed")
    for name, members in loaded.items():
        for candidate, member in zip(members, originals, strict=True):
            report, binding = write_pair(project, request["case"], folder / name / candidate["member_id"], candidate,
                                         ensembles[name].parent, member, folder / "consumed")
            reports[f"{name}/{candidate['member_id']} with {member['member_id']}"] = report
            bindings.append(binding)
    write_json(folder / BINDINGS_NAME, bindings)
    return reports


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--candidate", type=Path, action="append", required=True)
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--allow-leading-subset", action="store_true", help="the ensembles are not complete as declared; #58 refuses them")
    options = parser.parse_args(arguments)
    try:
        reports = write_bindings(options.candidate, options.original, options.output,
                                 allow_leading_subset=options.allow_leading_subset)
    except (EnsembleError, *RECEIPT_ERRORS) as error:
        print(f"PAIRED_INPUTS_REJECTED: {error}", file=sys.stderr)
        return 1
    for name, report in reports.items():
        print(f"{name}: {report['verdict']}")
        for field in report["fields"]:
            if field["status"] != "equivalent":
                print(f"  [{field['status']}] {field['field_id']}: {field['detail']}")
    return max(EXIT_CODES[report["verdict"]] for report in reports.values())


if __name__ == "__main__":
    raise SystemExit(main())
