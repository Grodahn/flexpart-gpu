#!/usr/bin/env python3
"""Samples at the heights that only the particles of one run determine (#151).

The vertical check of #52 needs both programs at the higher one of their two highest particles, and midway between it
and the next lower knot (stored height, release height or ground). These heights are known after a run. So one
realization runs three times, and the last run also samples the heights that the second one showed:

    trajectory_heights.py run --program target/release/corpus-run --output RUNS [--case ID] [--seed-index N]
    trajectory_heights.py original RUNS... --output FOLDER         only if the original lacks a sample
    trajectory_heights.py check RUNS... [--original FOLDER --original-run RAW] [--output REPORT.json]
    trajectory_heights.py record RUNS... [--original FOLDER --original-run RAW]

``record`` checks the same and then writes ``RUNS/<case>.record.json``, the input evidence of a scored run with the same
program, adapter and seed index (#520). ``candidate_ensemble.py run --evidence`` takes these folders.

``RUNS`` belongs to one adapter and one seed index. It gets ``plain``, ``discovery`` and ``observation`` with one folder
for each case, and ``requests``. The observation run also writes its release ensembles to ``release/<case>``, which the
initial velocities of a scored pair need (#744). ``original`` writes a registration for ``original_resolved_heights.py``,
which runs the pinned observer and is not changed.

The heights come from ``field_evidence.comparison_heights`` and from nowhere else. No sample is ever calculated here: a
required height without a sample ends the check. The rules of the gate decide about values. Contract and limits:
``fixtures/corpus/trajectory-heights-151-v1/registration.json``. The exit code says whether the evidence is sound (0) or
not (2), and never that a field is equivalent.
"""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import candidate_export as export  # noqa: E402
import original_resolved_heights as further  # noqa: E402

gate, load, need, original, ROOT = export.gate, export.load, export.need, further.original, export.ROOT
REGISTRATION = ROOT / "fixtures/corpus/trajectory-heights-151-v1/registration.json"
REQUEST_SCHEMA = ROOT / "schemas/height-request-v1.schema.json"
KINDS = ("plain", "discovery", "observation")
RELEASE = "release"
REFUSALS = (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.CalledProcessError)
SCOPE = ("Sample coverage and gate results of these runs only. No other realization, adapter or revision, and no verdict about a case. "
         "The highest particle of the candidate is that at step starts and at the end of the run, not inside a step.")


def write(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8", newline="\n")


def file_sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def baseline():
    """Folder of the original samples that exist, after the check of all files that the registration names."""
    registered = load(REGISTRATION)["baseline"]
    heights, entry = registered["registered_heights"], registered["original"]
    need(export.REGISTRATION == ROOT / heights["path"] and gate.text_sha256(export.REGISTRATION) == heights["sha256"],
         "the registered heights are not those of the baseline")
    folder = ROOT / entry["folder"]
    for name, digest in entry["files_sha256"].items():
        need(gate.text_sha256(folder / name) == digest, f"{name} of the baseline original has changed")
    return folder


def release_height(case_id):
    return original.inputs.case_document(case_id)["release"]["geometry"]["z_m"]


def above_layer(original_document, heights):
    """Those of ``heights`` at which the original moves a particle without reading the density pair (``adv_above_pbl``)."""
    return [height for height in heights if height > original_document["surface"]["mixing_height_m"]["max"][0]]


def samples(document):
    return gate.Evidence.samples(document)


# ---------------------------------------------------------------- height request


def request_for(discovery):
    """The height request that follows from one discovery run. It has no other input than the baseline."""
    run, documents = export.check(discovery)
    case_id = run["case_id"]
    path = baseline() / f"{case_id}.json"
    # The documents of a run differ in their samples only.
    first, before = load(path), documents[0]
    _, required = gate.comparison_heights(first, before, release_height(case_id))
    return {"schema": "flexpart-gpu.height-request.v1", "procedure_registration_sha256": gate.text_sha256(REGISTRATION),
            "export_registration_sha256": run["registration_sha256"],
            **{name: run[name] for name in ("case_id", "case_sha256", "seed_index", "dataset", "execution", "adapter")},
            "selector": {"path": gate.CHECKER, "version": gate.VERSION},
            "discovery": {"receipt_sha256": file_sha256(Path(discovery) / "run.json"),
                          "particle_words_sha256": run["particle_words_sha256"],
                          "highest_particle_m": before["particles"]["height_m"][1]},
            "original": {"document_sha256": gate.text_sha256(path), "highest_particle_m": first["particles"]["height_m"][1]},
            "required_heights_m": sorted(required), "additional_heights_m": sorted(required - samples(before).keys())}


def checked_request(path, discovery):
    """The request in ``path``, if it is the one of this discovery run."""
    found, expected = gate.validate(load(path), REQUEST_SCHEMA, "height request"), request_for(discovery)
    for name, value in expected.items():
        need(found[name] == value, f"the height request has another {name} than its discovery run gives")
    return found


# ---------------------------------------------------------------- equal runs


def require_same_run(discovery, observation):
    """Two observed runs moved the same particles through the same weather. Each argument holds receipt and documents."""
    (a, before), (b, after) = discovery, observation
    need(a["execution"] == b["execution"] and a["adapter"] == b["adapter"], "the two runs have another program, revision or adapter")
    export.require_equal_runs(a, b)
    digests = [run["observation"].get("step_positions_sha256") for run in (a, b)]
    need(digests[0] and len(digests[0]) == export.step_count(a), "the discovery run has no positions of each step")
    need(digests[1] and len(digests[1]) == export.step_count(a), "the observation run has no positions of each step")
    for step, (left, right) in enumerate(zip(*digests)):
        need(left == right, f"the particles have other positions at step {step}")
    for step, (left, right) in enumerate(zip(before, after, strict=True)):
        for name in sorted(set(left) - {"samples"}):
            need(left[name] == right[name], f"step {step}: the two runs differ in {name}")
        found = samples(right)
        for height, sample in samples(left).items():
            need(found.get(height) == sample, f"step {step}: the registered sample at {height} m differs between the two runs")


# ---------------------------------------------------------------- original


def missing_originals(request):
    return sorted(set(request["required_heights_m"]) - samples(load(baseline() / f"{request['case_id']}.json")).keys())


def original_registration(requests):
    """Registration of an original run that adds what the requests need to the baseline, or None."""
    folder = baseline()
    before = load(folder / "registration.json")
    used = [request for request in requests if missing_originals(request)]
    if not used:
        return None
    cases = {}
    for case_id, entry in before["cases"].items():
        # The selector took the higher particle of both programs, so it is the last required height.
        tops = sorted({request["required_heights_m"][-1] for request in used if request["case_id"] == case_id})
        tops = entry["highest_particles_m"] + [top for top in tops if top not in entry["highest_particles_m"]]
        document = load(folder / f"{case_id}.json")
        required, added = further.derive(original.inputs.case_document(case_id), document["model_heights_m"], tops)
        for request in used:
            need(request["case_id"] != case_id or set(request["required_heights_m"]) <= set(required),
                 f"{case_id}: the heights of the original do not give the required ones")
        cases[case_id] = {name: entry[name] for name in ("archive", "run_manifest_sha256", "case_sha256", "particles")} | {
            "highest_particles_m": tops, "required_heights_m": required, "added_heights_m": added,
            "added_since_baseline_m": sorted(set(added) - set(entry["added_heights_m"])),
            "above_original_mixing_height_m": above_layer(document, added)}
    files = load(REGISTRATION)["baseline"]["original"]["files_sha256"]
    extends = before["extends"] | {(folder / name).relative_to(ROOT).as_posix(): digest for name, digest in files.items()}
    return {"schema": before["schema"], "issue": 151, "status": "Derived from height requests before the run of the original.",
            "statement": "The heights that the requests need and the baseline lacks. Method, criteria and limits are those of the baseline. "
                         "Above its mixing height the original moves a particle with interpol_wind and does not read this density pair.",
            "procedure_registration_sha256": gate.text_sha256(REGISTRATION), "reference": before["reference"], "extends": extends,
            "cases": cases,
            "requests": [{name: request[name] for name in ("case_id", "seed_index", "execution", "discovery")} for request in used]}


def require_extension(folder, raw, case_ids):
    """An acquired original adds samples to the baseline and nothing else. The raw traces give its files again."""
    first = baseline()
    registration, observation = load(folder / "registration.json"), load(folder / "observation.json")
    files = load(REGISTRATION)["baseline"]["original"]["files_sha256"]
    for name, digest in files.items():
        need(registration["extends"].get((first / name).relative_to(ROOT).as_posix()) == digest,
             "the original run does not extend the baseline")
    documents = further.check(folder)
    need(load(raw / "receipt.json") == observation["receipt"], "the raw run is not that of the original exports")
    traces = load(first / "observation.json")["receipt"]["cases"]
    for case_id in case_ids:
        path, run = raw / case_id / "observer/trace.txt", observation["receipt"]["cases"][case_id]
        need(file_sha256(path) == run["trace_sha256"], f"{case_id}: another trace of the original")
        before = load(first / f"{case_id}.json")
        since = {sample["height_m"] for sample in documents[case_id]["samples"]} - samples(before).keys()
        need(further.trace_without(path, since) == traces[case_id]["trace_sha256"], f"{case_id}: the trace of the baseline is not reproduced")
        with further.registered(folder), path.open("rb") as stream:
            document, _ = original.resolve(case_id, original.reduce_trace(stream), observation["receipt"])
        need(document == documents[case_id], f"{case_id}: the export of the original does not follow from its trace")
        found = samples(document)
        need(all(found.get(height) == sample for height, sample in samples(before).items()), f"{case_id}: a sample of the baseline has changed")


def original_side(folder, raw, case_ids):
    """Folder of the original exports and its identity for the report."""
    first = baseline()
    folder = Path(folder or first).resolve()
    if folder == first.resolve():
        further.check(folder)
    else:
        need(raw is not None, "an acquired original needs its raw run")
        require_extension(folder, Path(raw), case_ids)
    return folder, {"source": "baseline" if folder == first.resolve() else "extension",
                    "registration_sha256": gate.text_sha256(folder / "registration.json"),
                    "observation_sha256": gate.text_sha256(folder / "observation.json")}


# ---------------------------------------------------------------- check


def judge(runs, case_id, folder, identity):
    """Everything that the registration asks about one realization, then the result of the gate."""
    plain, discovery, observation = (Path(runs) / kind / case_id for kind in KINDS)
    path = Path(runs) / "requests" / f"{case_id}.json"
    before = export.check(discovery)
    request = checked_request(path, discovery)
    export.require_passive(discovery, plain)
    after = export.check(observation, path)
    require_same_run(before, after)

    run, documents = after
    source = load(folder / f"{case_id}.json")
    top, required = gate.comparison_heights(source, documents[0], release_height(case_id))
    need(sorted(required) == request["required_heights_m"], "the observation run needs other heights than the discovery run")
    for step, document in enumerate(documents):
        missing = sorted(required - samples(document).keys())
        need(not missing, f"step {step}: the candidate has no sample at {missing} m")
    missing = sorted(required - samples(source).keys())
    need(not missing, f"the original has no sample at {missing} m; `original` writes the registration of a further run")

    reports = {kind: export.report(place, folder, asked) for kind, place, asked in
               (("discovery", discovery, None), ("observation", observation, path))}
    for kind, report in reports.items():
        broken = [f"{name}: {item['detail']}" for name, item in report["fields"].items() if item["status"] == "integrity_error"]
        need(not broken, f"the gate refuses the evidence of the {kind} run: {broken}")
    return {**{name: run[name] for name in ("case_id", "case_sha256", "seed_index", "dataset", "execution", "adapter",
                                            "physics_profile", "registration_sha256", "particle_words_sha256", "ledger_sha256")},
            "receipts_sha256": {kind: file_sha256(Path(runs) / kind / case_id / "run.json") for kind in KINDS},
            "height_request_sha256": gate.text_sha256(path),
            "original": identity | {"document_sha256": gate.text_sha256(folder / f"{case_id}.json")},
            "highest_particle_m": {"original": source["particles"]["height_m"][1], "candidate": documents[0]["particles"]["height_m"][1],
                                   "compared": top, "is_above_original_mixing_height": bool(above_layer(source, [top]))},
            "required_heights": len(required), "additional_heights_m": request["additional_heights_m"],
            "original_heights_beyond_baseline_m": missing_originals(request),
            "gate": {kind: report["fields"] for kind, report in reports.items()},
            "is_input_equivalent": reports["observation"]["is_input_equivalent"]}


def case_ids(runs):
    """Cases of one folder of runs. Every kind of run has to cover the same ones."""
    found = {kind: sorted(path.name for path in (Path(runs) / kind).glob("*")) for kind in KINDS}
    found["requests"] = sorted(path.stem for path in (Path(runs) / "requests").glob("*.json"))
    need(found["requests"] and all(names == found["requests"] for names in found.values()), f"{runs}: the runs are not complete: {found}")
    return found["requests"]


def check(folders, original_folder=None, raw=None):
    selected = [(runs, case_id) for runs in folders for case_id in case_ids(runs)]
    folder, identity = original_side(original_folder, raw, sorted({case_id for _, case_id in selected}))
    return {"schema": "flexpart-gpu.trajectory-heights-report.v1", "scope": SCOPE,
            "procedure_registration_sha256": gate.text_sha256(REGISTRATION),
            "runs": [judge(runs, case_id, folder, identity) for runs, case_id in selected]}


# ---------------------------------------------------------------- runs


def run(program, cases, seed_index, output):
    """Three runs of each case. The environment selects the adapter."""
    need(not output.exists(), f"{output} exists; the runs need a new folder")
    for case_id in cases:
        command = [str(Path(program).resolve()), "--case", case_id, "--seed-index", str(seed_index)]
        start = lambda kind, *options: subprocess.run(  # noqa: E731
            [*command, *options, "--out-dir", str(output.resolve() / kind)], cwd=ROOT, check=True)
        start("plain")
        start("discovery", "--observe-resolved-inputs")
        request = request_for(output / "discovery" / case_id)
        path = output.resolve() / "requests" / f"{case_id}.json"
        write(path, gate.validate(request, REQUEST_SCHEMA, "height request"))
        print(f"{case_id}: {len(request['required_heights_m'])} required heights, added for the candidate: "
              f"{request['additional_heights_m']}, missing in the original: {missing_originals(request)}", flush=True)
        start("observation", "--observe-resolved-inputs", "--height-request", str(path),
              "--release-ensembles", str(output.resolve() / RELEASE / case_id))


def record(folders, original_folder=None, raw=None):
    """Write the input evidence of every checked realization. Yields its path and what the gate says about each field."""
    check(folders, original_folder, raw)
    source = Path(original_folder or baseline()).resolve()
    for runs in map(Path, folders):
        for case_id in case_ids(runs):
            folder = source
            if not source.is_relative_to(ROOT):
                folder = runs / "original"
                folder.mkdir(exist_ok=True)
                shutil.copyfile(source / f"{case_id}.json", folder / f"{case_id}.json")
            path = runs / f"{case_id}.record.json"
            release = runs / RELEASE / case_id
            export.write_record(runs / "observation" / case_id, path, folder, release if release.is_dir() else None)
            fixtures = ROOT / "fixtures/corpus"
            yield path, gate.evaluate(path, fixtures / f"cases/{case_id}.json", fixtures / f"fortran/{case_id}")


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    runner = commands.add_parser("run", help="run the candidate three times for each case")
    runner.add_argument("--program", type=Path, required=True)
    runner.add_argument("--case", action="append", choices=further.CASES, dest="cases")
    runner.add_argument("--seed-index", type=int, default=0)
    runner.add_argument("--output", type=Path, required=True, help="new folder")
    needs = commands.add_parser("original", help="write the registration of a further run of the original")
    needs.add_argument("runs", nargs="+", type=Path)
    needs.add_argument("--output", type=Path, required=True, help="new folder")
    judged = commands.add_parser("check", help="check the runs and apply the gate")
    judged.add_argument("runs", nargs="+", type=Path)
    judged.add_argument("--original", type=Path, help="acquired exports of the original (default: the baseline)")
    judged.add_argument("--original-run", type=Path, help="raw run of these exports")
    judged.add_argument("--output", type=Path)
    bound = commands.add_parser("record", help="check the runs and write their input evidence for scored runs")
    bound.add_argument("runs", nargs="+", type=Path)
    bound.add_argument("--original", type=Path)
    bound.add_argument("--original-run", type=Path)
    options = parser.parse_args(arguments)
    try:
        if options.command == "run":
            run(options.program, options.cases or further.CASES, options.seed_index, options.output)
        elif options.command == "record":
            for path, fields in record(options.runs, options.original, options.original_run):
                broken = [detail for status, detail in fields.values() if status == "integrity_error"]
                need(not broken, f"{path}: {broken}")
                print(f"{path}: {json.dumps({field: status for field, (status, _) in fields.items()})}")
        elif options.command == "original":
            requests = [checked_request(Path(runs) / "requests" / f"{case_id}.json", Path(runs) / "discovery" / case_id)
                        for runs in options.runs for case_id in case_ids(runs)]
            registration = original_registration(requests)
            if registration is None:
                print("the baseline original has every required sample; no further run is needed")
            else:
                need(not options.output.exists(), f"{options.output} exists")
                write(options.output / "registration.json", registration)
                print(f"wrote {options.output / 'registration.json'}")
        else:
            report = check(options.runs, options.original, options.original_run)
            for item in report["runs"]:
                print(f"{item['case_id']}, seed index {item['seed_index']}, {item['execution']['runtime_adapter']}: samples of both programs "
                      f"at {item['required_heights']} required heights up to {item['highest_particle_m']['compared']} m")
                for name, field in item["gate"]["observation"].items():
                    print(f"  [{item['gate']['discovery'][name]['status']} -> {field['status']}] {name}: {field['detail']}")
            if options.output:
                write(options.output, report)
    except REFUSALS as error:
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
