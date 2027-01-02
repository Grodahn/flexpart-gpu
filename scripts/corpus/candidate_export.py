#!/usr/bin/env python3
"""Check the exported inputs of canonical `corpus-run` realizations and apply the evidence gate to them (#520, #151).

    candidate_export.py FOLDER... [--without-observer ROOT] [--output REPORT.json]

Each FOLDER is the case folder of one run on the canonical route with ``--observe-resolved-inputs``.
:func:`check` refuses a folder that is not one complete run bound to the registration. :func:`report` then makes one
record for every step, with all registered rules, and lets ``field_evidence.py`` decide each field. This module has no
rule and no bound. A field counts as ``equivalent`` only if every step gives this result.

A run with the heights of a height request (#151) holds more than the registered heights. Only ``trajectory_heights.py``
reads such a folder, because it has the request. Here it is refused.

Receipts of version 1 stay readable, with the verdict that they always had. They name neither build nor integration, so
only a receipt of version 2 can be the input evidence of a scored run (:func:`write_record`, #520).

With ``--without-observer`` each run is also compared with ``ROOT/<case>``, the same run without observation.

The exit code says whether the export is sound (0) or not (2). It never says that a field is equivalent.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/corpus"))

import canonical_route as route  # noqa: E402
import field_evidence as gate  # noqa: E402

REGISTRATION = ROOT / "fixtures/corpus/candidate-export-520-v1/registration.json"
FIRST_RECEIPT_SCHEMA = "flexpart-gpu.corpus-canonical-run.v1"
REPORT_SCHEMA = "flexpart-gpu.candidate-export-report.v1"
f32 = gate.inputs.pbl.f32


class ExportError(ValueError):
    """The folder is not one complete export of the registered kind."""


def need(condition, message):
    if not condition:
        raise ExportError(message)


def load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ExportError(f"{path}: {error}") from None


def registration():
    """The registration, after the check that the rules and the original are still those that it names."""
    document = load(REGISTRATION)
    for path, expected in document["bound_rules"].items():
        need(gate.text_sha256(ROOT / path) == expected, f"{path} is another rule than the registered one")
    return document


def numbers(value):
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from numbers(item)
    elif isinstance(value, float):
        yield value


def added_heights(observation, request):
    """Heights that the run sampled beside the registered ones: those of exactly the file ``request``."""
    found = observation.get("height_request")
    if request is None:
        need(found is None, "the run sampled the heights of a request, which are not registered")
        return []
    heights = load(request)["additional_heights_m"]
    need(found == {"sha256": gate.text_sha256(request), "additional_heights_m": heights}, "the run sampled the heights of another request")
    return heights


def step_count(run):
    """Transport steps that the receipt names."""
    return run["transport_steps"] if run["schema"] == FIRST_RECEIPT_SCHEMA else run["integration"]["steps"]


def check_receipt(run, registered, folder):
    """The receipt names the registered route, case and dataset, and identifies its program."""
    case_id = run.get("case_id")
    if run.get("schema") != FIRST_RECEIPT_SCHEMA:
        try:
            route.check_receipt(run)
        except route.RouteError as error:
            raise ExportError(f"{folder}: {error}") from None
        return
    need(case_id in registered["cases"], f"{folder} is no canonical run of a registered case")
    entry, execution = registered["cases"][case_id], run["execution"]
    need(run["case_sha256"] == entry["case_sha256"], "the run used another version of the case")
    need(run["dataset"] == {"id": entry["dataset_id"], "dataset_sha256": entry["dataset_sha256"]}, "the run used another dataset")
    need(run["execution_path"] == registered["route"]["name"], "the run took another route")
    need(set(execution) == route.EXECUTION_FIELDS and all(execution.values()) and execution["program"] == "corpus-run",
         "the execution is not identified")


def check(folder, request=None):
    """Receipt and documents of one run, in the order of the steps. ``request`` is the height request that it has to name."""
    folder, registered = Path(folder), registration()
    run = load(folder / "run.json")
    check_receipt(run, registered, folder)
    case_id = run["case_id"]
    case, entry = load(ROOT / f"fixtures/corpus/cases/{case_id}.json"), registered["cases"][case_id]
    need(run["registration_sha256"] == gate.text_sha256(REGISTRATION), "the run belongs to another registration")

    # The receipt is written last, with the hash of every other file.
    steps = case["integration"]["steps"]
    names = [f"resolved_inputs/step_{step:03}.json" for step in range(steps)]
    seed_name = f"seed_{run['seed_index']:03}.json"
    need(set(run["files"]) == {seed_name, *names}, "the run has other files than one seed file and one document for each step")
    found = {path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file()}
    need(found == {"run.json", *run["files"]}, "the folder holds other files than the receipt names")
    for name, expected in run["files"].items():
        need(hashlib.sha256((folder / name).read_bytes()).hexdigest() == expected, f"{name} has another hash than in the receipt")

    seed, execution = load(folder / seed_name), run["execution"]
    need((seed["case_id"], seed["seed_index"], seed["execution_path"], seed["candidate_revision"], seed["adapter"])
         == (case_id, run["seed_index"], run["execution_path"], execution["revision"], execution["runtime_adapter"]),
         "the seed file belongs to another run")
    need(seed["active_particles"] == case["release"]["particle_count"] and seed["budget_status"] == "closed", "the run lost particles")

    observation = run["observation"] or {}
    need(step_count(run) == steps == len(run["philox_counters"]) - 1, "the run has another number of steps than the case")
    expected = [{"step": step, "time_s": step * case["integration"]["dt_s"], "particles": case["release"]["particle_count"]}
                for step in range(steps)]
    need(observation.get("steps") == expected, "not every step was observed with all particles")
    heights = sorted({*entry["sample_heights_m"], *added_heights(observation, request)})
    documents = [load(folder / name) for name in names]
    for name, document in zip(names, documents):
        gate.validate(document, gate.RESOLVED_SCHEMA, name)
        need(document["side"] == "candidate" and document["execution"] == execution, f"{name} belongs to another execution")
        need((document["case_id"], document["case_sha256"]) == (case_id, run["case_sha256"]), f"{name} belongs to another case")
        need([sample["height_m"] for sample in document["samples"]] == heights, f"{name} has other sample heights")
        need(all(math.isfinite(value) and f32(value) == value for value in numbers(document)), f"{name} holds a number that is not binary32")
        need({**document, "samples": None} == {**documents[0], "samples": None}, f"{name} differs in more than the samples")
    return run, documents


def require_equal_runs(a, b):
    """Two receipts describe the same run, apart from what an observer adds: its documents, its plan rows and its entry."""
    seeds = [{name: value for name, value in run["files"].items() if not name.startswith("resolved_inputs/")} for run in (a, b)]
    need(seeds[0] == seeds[1], "the seed files differ")
    rows = [[row for row in run["plan"]["resources"] if not row["name"].startswith("observer_")] for run in (a, b)]
    need(rows[0] == rows[1], "the plans differ in more than the rows of the observer")
    for name in sorted((set(a) | set(b)) - {"observation", "files", "plan"}):
        need(a.get(name) == b.get(name), f"the runs differ in {name}")


def require_passive(observed, plain):
    """The run with the observer and the one without it are the same run. ``plain`` needs only its receipt."""
    a, b = (load(Path(folder) / "run.json") for folder in (observed, plain))
    need(a["observation"] and b["observation"] is None, "one run with and one without observation are required")
    need(not any(name.startswith("resolved_inputs/") for name in b["files"]), "the run without observation has documents")
    need(not any(row["name"].startswith("observer_") for row in b["plan"]["resources"]), "the run without observation plans an observer")
    require_equal_runs(a, b)


def rule_paths(case_id):
    """Path of every artifact that does not depend on the run: the original of #151 and all registered rules."""
    record = load(ROOT / f"fixtures/corpus/field-evidence-673-v1/{case_id}/record.json")
    paths = {name: item["path"] for name, item in record["artifacts"].items()}
    return paths | {name: path.relative_to(ROOT).as_posix() for name, path in gate.ROUNDING_RULES.items()}


def original_document(case_id, folder=None):
    return Path(folder or ROOT / "fixtures/corpus/original-resolved-151-v2").resolve() / f"{case_id}.json"


def release_record(case_id, folder, run, original):
    """Write ``distribution.json`` beside the release ensembles of ``run`` (#744). Returns the path of every artifact for them."""
    distribution, scored = gate.distribution, gate.scored_release
    paths = distribution.FIXED_PATHS | scored.FIXED_PATHS | {
        distribution.CANDIDATE: folder / "registered.txt", scored.SCORED: folder / "scored.txt",
        scored.DRAWS: folder / "draws.txt",
        scored.RECEIPT: folder / "receipt.json", distribution.RECORD: folder / "distribution.json"}
    need(not paths[distribution.RECORD].exists(), f"{paths[distribution.RECORD]} exists")
    program, execution = load(ROOT / rule_paths(case_id)["original_run"])["oracle"], run["execution"]
    document = distribution.describe(
        case_id, run["case_sha256"],
        {"program": "FLEXPART", "revision": program["pinned_commit"], "executable_sha256": program["executable_sha256"],
         "environment": gate.oracle_reference.resolve_reference(root=ROOT).environment,
         "release_state": load(original)["release_state"], "stream": distribution.ORIGINAL_STREAM},
        {**{name: execution[name] for name in ("program", "revision", "executable_sha256", "runtime_adapter")},
         "release_state": load(paths[scored.RECEIPT])["release_state"],
         "stream": distribution.candidate_stream(load(paths[distribution.RULE]))}, paths)
    paths[distribution.RECORD].write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8", newline="\n")
    return paths


def write_record(folder, target, original_folder=None, release_folder=None):
    """Write the record ``target`` for the input evidence of a scored run: the run in ``folder`` with its receipt.

    The caller has checked the run. The record states no result. ``folder`` and an original outside of the repository
    have to lie below the folder of the record, so that the evidence can move as a whole. The same holds for
    ``release_folder``, which ``corpus-run --release-ensembles`` wrote in the process of this run. Without it the initial
    velocities stay open.
    """
    folder, target = Path(folder).resolve(), Path(target).resolve()
    run = load(folder / "run.json")
    need(run["schema"] != FIRST_RECEIPT_SCHEMA, "a receipt of version 1 is no input evidence of a scored run")
    need(not target.exists(), f"{target} exists")
    case_id = run["case_id"]
    resolutions = {name: path.relative_to(ROOT).as_posix() for name, path in gate.limitation_resolutions.FIXED_PATHS.items()}
    record = gate.make_record(case_id, gate.FIELDS, rule_paths(case_id) | resolutions)
    original = original_document(case_id, original_folder)
    paths = {"candidate_resolved": folder / "resolved_inputs/step_000.json", gate.RECEIPT: folder / "run.json", "original_resolved": original}
    if release_folder is not None:
        paths |= release_record(case_id, Path(release_folder).resolve(), run, original)
    for name, path in paths.items():
        base = target.parent if path.is_relative_to(target.parent) else ROOT
        need(path.is_relative_to(base), f"{path} is neither below the record nor in the repository")
        record["artifacts"][name] = {"path": path.relative_to(base).as_posix(), "sha256": gate.text_sha256(path)}
    target.write_text(json.dumps(record, indent=1) + "\n", encoding="utf-8", newline="\n")
    return record


def evaluate(case_id, folder, name, original_folder=None):
    """Result of the gate for one document, with every registered rule."""
    paths = rule_paths(case_id)
    original = original_document(case_id, original_folder)
    copies = {"candidate_resolved": Path(folder) / name}
    if original.is_relative_to(ROOT):
        paths["original_resolved"] = original.relative_to(ROOT).as_posix()
    else:
        copies["original_resolved"] = original
        paths.pop("original_resolved", None)
    record = gate.make_record(case_id, gate.FIELDS, paths)
    with tempfile.TemporaryDirectory() as temporary:
        for key, source in copies.items():
            document = Path(temporary) / f"{key}.json"
            shutil.copyfile(source, document)
            record["artifacts"][key] = {"path": document.name, "sha256": gate.text_sha256(document)}
        path = Path(temporary) / "record.json"
        path.write_text(json.dumps(record), encoding="utf-8")
        found = gate.evaluate(path, ROOT / f"fixtures/corpus/cases/{case_id}.json", ROOT / f"fixtures/corpus/fortran/{case_id}")
    # The hash of the record contains nothing but the hashes of its artifacts.
    return {field: {"status": status, "detail": detail.partition(": ")[2] if detail.startswith("Evidence record ") else detail}
            for field, (status, detail) in found.items()}


def report(folder, original_folder=None, request=None):
    """What the gate says about each field, over all steps of one run."""
    run, documents = check(folder, request)
    case_id, top = run["case_id"], registration()["cases"][run["case_id"]]["original_top_m"]
    # Equal documents give an equal result.
    results, by_step = {}, []
    for step in range(len(documents)):
        name = f"resolved_inputs/step_{step:03}.json"
        digest = run["files"][name]
        if digest not in results:
            results[digest] = evaluate(case_id, folder, name, original_folder)
        by_step.append(results[digest])
    fields = {}
    for field in gate.FIELDS:
        found = [result[field] for result in by_step]
        worst = next((result for result in found if result["status"] != "equivalent"), found[0])
        fields[field] = {**worst, "steps_equivalent": sum(result["status"] == "equivalent" for result in found)}
    return {"case_id": case_id, "execution": run["execution"], "execution_path": run["execution_path"],
            "receipt_sha256": hashlib.sha256((Path(folder) / "run.json").read_bytes()).hexdigest(),
            "steps": len(documents), "different_documents": len(results),
            "highest_particle_m": documents[0]["particles"]["height_m"][1], "original_top_m": top,
            "fields": fields, "is_input_equivalent": all(item["status"] == "equivalent" for item in fields.values())}


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folders", nargs="+", type=Path)
    parser.add_argument("--without-observer", type=Path)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args(arguments)
    try:
        runs = [report(folder) for folder in options.folders]
        for folder, run in zip(options.folders, runs):
            if options.without_observer:
                require_passive(folder, options.without_observer / run["case_id"])
                print(f"{run['case_id']}: equal seed file, ledger, particles, counters and plan without the observer")
    except (ExportError, gate.BindingError, KeyError, TypeError, AttributeError) as error:
        print(f"export refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    for run in runs:
        print(f"{run['case_id']} on {run['execution']['runtime_adapter']}: {run['different_documents']} different documents "
              f"in {run['steps']} steps, highest particle {run['highest_particle_m']} m, original up to {run['original_top_m']} m")
        for field, item in run["fields"].items():
            print(f"  [{item['status']}] {field} ({item['steps_equivalent']} of {run['steps']} steps): {item['detail']}")
    if options.output:
        text = json.dumps({"schema": REPORT_SCHEMA, "registration_sha256": gate.text_sha256(REGISTRATION), "runs": runs}, indent=1)
        options.output.write_text(text + "\n", encoding="utf-8", newline="\n")
    broken = any(item["status"] == "integrity_error" for run in runs for item in run["fields"].values())
    return 2 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
