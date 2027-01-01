#!/usr/bin/env python3
"""What a scored run of a revised PBL case has to be: route, build, case, dataset and realization (#520).

``fixtures/corpus/canonical-route-520-v1/registration.json`` owns every name and rule. This module reads it, checks the
receipt of ``corpus-run`` against it and compares the receipt of the input evidence with the #53 record of a scored run.
It states nothing about equal inputs, which ``field_evidence.py`` decides. Standard library only.
"""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTRATION = ROOT / "fixtures/corpus/canonical-route-520-v1/registration.json"
# Everything that version 2 of the receipt holds. Another set is another version.
RECEIPT_FIELDS = frozenset((
    "schema", "case_id", "case_sha256", "seed_index", "execution_path", "execution", "build", "adapter",
    "route_registration_sha256", "registration_sha256", "dataset", "physics_profile", "integration", "plan",
    "particle_words_sha256", "ledger_sha256", "philox_counters", "files", "observation"))
EXECUTION_FIELDS = frozenset(("program", "revision", "executable_sha256", "runtime_adapter", "physics_profile_sha256"))
BUILD_FIELDS = frozenset(("sources_sha256", "profile", "opt_level", "target", "features", "rustflags", "rustc"))
# A debug build gives other numbers on a software adapter.
EVIDENCE_PROFILE = "release"
# Part of the #53 record of a scored run. The record itself names case, realization, executable, revision and adapter.
ROUTE_FIELDS = ("execution_path", "route_registration_sha256", "dataset", "build", "integration")


class RouteError(ValueError):
    """The run is not the registered one, or a record does not belong to it."""


def need(condition, message):
    if not condition:
        raise RouteError(message)


def text_sha256(path):
    """Hash of the LF text, independent of the line ends of the checkout."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def registration(root=ROOT):
    return json.loads((Path(root) / REGISTRATION.relative_to(ROOT)).read_text(encoding="utf-8"))


def is_registered(case_id, root=ROOT):
    """Whether this case is scored on the canonical route only."""
    return case_id in registration(root)["cases"]


def dataset_path(case_id, root=ROOT):
    return Path(root) / registration(root)["cases"][case_id]["dataset"]["path"]


def require_route(case_id, execution_paths, root=ROOT):
    """Refuse a comparison of a revised PBL case with runs of another or an unknown route."""
    document = registration(root)
    if case_id not in document["cases"]:
        return
    expected = document["route"]["execution_path"]
    others = sorted({str(path) for path in execution_paths} - {expected})
    need(not others, f"{case_id} is compared only on the route {expected}, not on {', '.join(others)}")


def integration(case_id, root=ROOT):
    """Step length [s], number of steps and vertical substeps of the case."""
    case = json.loads((Path(root) / f"fixtures/corpus/cases/{case_id}.json").read_text(encoding="utf-8"))
    profile = json.loads((Path(root) / case["candidate_physics_profile"]["manifest_path"]).read_text(encoding="utf-8"))
    return {"timestep_s": case["integration"]["dt_s"], "steps": case["integration"]["steps"],
            "vertical_substeps": profile["langevin"]["vertical_substeps_per_timestep"]}


def expected_route(case_id, build, root=ROOT):
    """Entry ``candidate_route`` of every run of this case with this build."""
    document = registration(root)
    dataset = document["cases"][case_id]["dataset"]
    return {"execution_path": document["route"]["execution_path"],
            "route_registration_sha256": text_sha256(Path(root) / REGISTRATION.relative_to(ROOT)),
            "dataset": {name: dataset[name] for name in ("id", "dataset_sha256")}, "build": build, "integration": integration(case_id, root)}


def check_receipt(run, root=ROOT):
    """The receipt of one realization, if it is one of the registered route, case and dataset."""
    document = registration(root)
    need(isinstance(run, dict) and run.get("schema") == document["route"]["receipt_schema"],
         f"the receipt is no {document['route']['receipt_schema']}; an older one names neither build nor integration")
    need(set(run) == RECEIPT_FIELDS, f"the receipt has other fields: {sorted(set(run) ^ RECEIPT_FIELDS)}")
    need(run["case_id"] in document["cases"], f"{run['case_id']} has no registered canonical run")
    entry = document["cases"][run["case_id"]]
    need(run["execution_path"] == document["route"]["execution_path"], "the run took another route")
    need(run["route_registration_sha256"] == text_sha256(Path(root) / REGISTRATION.relative_to(ROOT)),
         "the run belongs to another registration of the route")
    need(run["case_sha256"] == entry["case_sha256"], "the run used another version of the case")
    need(run["dataset"] == {name: entry["dataset"][name] for name in ("id", "dataset_sha256")}, "the run used another dataset")
    need(type(run["seed_index"]) is int, "the receipt names no realization")
    execution, build = run["execution"], run["build"]
    need(isinstance(execution, dict) and set(execution) == EXECUTION_FIELDS and all(execution.values())
         and execution["program"] == "corpus-run", "the execution is not identified")
    need(isinstance(build, dict) and set(build) == BUILD_FIELDS and build["sources_sha256"] and build["rustc"],
         "the build is not identified")
    need(build["profile"] == EVIDENCE_PROFILE, f"evidence needs a {EVIDENCE_PROFILE} build, not {build['profile']}")
    need(run["integration"] == integration(run["case_id"], root), f"the run has another integration than the case: {run['integration']}")
    return run


def seed_file(run):
    return f"seed_{run['seed_index']:03}.json"


def route_record(run):
    """Entry ``candidate_route`` of the #53 record of this run."""
    return {name: run[name] for name in ROUTE_FIELDS}


def require_same_run(run, scored):
    """The evidence in the receipt ``run`` is that of the scored run. ``scored`` is the #53 record of the latter.

    Every entry is compared. A missing one is a refusal, as another value is.
    """
    route, realization = scored.get("candidate_route"), scored.get("realization")
    need(isinstance(route, dict), "the scored run names no route, so no input evidence can belong to it")
    need(isinstance(realization, dict), "the scored run names no realization")
    outputs = scored.get("outputs_sha256") or {}
    results = [digest for name, digest in outputs.items() if name.rpartition("/")[2] == seed_file(run)]
    execution = run["execution"]
    pairs = {"case": (run["case_id"], scored.get("case_id")),
             "realization": (run["seed_index"], realization.get("seed_index")),
             "revision": (execution["revision"], scored.get("candidate_revision")),
             "executable": (execution["executable_sha256"], scored.get("candidate_executable_sha256")),
             "adapter": (execution["runtime_adapter"], scored.get("runtime_adapter")),
             **{name.replace("_", " "): (run[name], route.get(name)) for name in ROUTE_FIELDS},
             "result": ([run["files"].get(seed_file(run))], results)}
    for name, (evidence, found) in pairs.items():
        need(found is not None and found != [], f"the scored run names no {name}")
        need(evidence == found, f"the evidence belongs to another {name} than the scored run: {evidence}, scored {found}")
