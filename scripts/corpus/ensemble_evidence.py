#!/usr/bin/env python3
"""Input evidence (#673) among the inputs of the members of both ensembles (#151, #60).

#52 accepts a scored pair only if the record of the candidate member and every file behind it are inputs of both
executions. The candidate ensemble holds the records: ``NAME/evidence/seed_XXX/CASE.record.json``. Members of the original
read the same files and keep no copy. This module owns the layout and the names of these files in the #53 manifests. It
judges no evidence.
"""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from corpus import field_evidence, input_equivalence  # noqa: E402
from corpus.ensemble_contract import INDEX_NAME, corpus_root, require  # noqa: E402
from write_oracle_run_manifest import digest  # noqa: E402

FOLDER = "evidence"


def record_path(folder, case_id, member_id):
    """Input evidence of one candidate member below ``folder``."""
    return Path(folder) / member_id / f"{case_id}.record.json"


def artifact_key(path, *roots):
    """Name of a file in a #53 manifest: its path below the first root that holds it."""
    path = Path(path).resolve()
    for root in roots:
        if path.is_relative_to(Path(root).resolve()):
            return path.relative_to(Path(root).resolve()).as_posix()
    raise ValueError(f"{path} lies outside of the ensemble and the repository")


def candidate_evidence(project, ensemble, record):
    """The files of one record as inputs of its candidate member, by path below the ensemble or the repository."""
    return {artifact_key(path, ensemble, project): digest(path) for path in field_evidence.bound_paths(record).values()}


def is_member_evidence(name):
    """Whether an input belongs to one member alone: ``evidence/...`` of a candidate, ``NAME/evidence/...`` of an original."""
    return FOLDER in name.split("/")[:2]


# --- Original ----------------------------------------------------------------------------


def original_paths(project, case_id, record):
    """Every file that #52 reads for the original in a pair with this record, by label."""
    case = project / f"fixtures/corpus/cases/{case_id}.json"
    return input_equivalence.equivalence_input_paths(
        case, input_equivalence.load_case(case), original_folder(project, case_id), field_evidence=record)["oracle"]


def original_folder(project, case_id):
    """The Fortran input of the case. The runner copies it, and the #53 writer compares the copy with it."""
    return project / "fixtures/corpus/fortran" / case_id


def original_key(project, record, path):
    """Name of such a file among the inputs of the original. The name of the ensemble keeps two candidates apart."""
    return artifact_key(path, Path(record).resolve().parents[3], project)


def original_inputs(project, case_id, records):
    """What a run of the original adds to its inputs for the records of the candidates that it is compared with."""
    inputs = {}
    for record in records:
        require(Path(record).resolve().parents[1].name == FOLDER, f"{record} is not in the evidence of a candidate ensemble")
        inputs |= {original_key(project, record, path): digest(path)
                   for path in original_paths(project, case_id, record).values()}
    return inputs


def candidate_ensembles(project, case_id):
    return corpus_root(project) / "candidate-ensembles" / case_id


def describe_candidates(project, case, names, count):
    """The evidence of complete candidate ensembles, as a request of the original names it.

    Each of them has as many members as the original. The order of the members only says which record a member of the
    original has among its inputs. It pairs no random numbers.
    """
    require(names and len(set(names)) == len(names), "the candidate ensembles are missing or repeated")
    found = []
    for name in names:
        index = json.loads((candidate_ensembles(project, case["case_id"]) / name / INDEX_NAME).read_bytes())
        request = index["request"]
        require(index["state"] == "COMPLETE" and request["case"] == case, f"{name} is no complete ensemble of this case")
        require(index["ensemble_name"] == name, f"{name} is a copy of the ensemble {index['ensemble_name']}")
        require(request.get("evidence") is not None, f"{name} has no input evidence")
        require(len(request["evidence"]) == count, f"{name} has {len(request['evidence'])} members, the original {count}")
        found.append({"ensemble": name, "records": request["evidence"]})
    return found


def member_records(project, request, member):
    """The records that this member of the original has among its inputs, one for each candidate ensemble."""
    case_id, records = request["case"]["case_id"], []
    for entry in request.get("input_evidence", []):
        item = entry["records"][request["members"].index(member)]
        path = record_path(candidate_ensembles(project, case_id) / entry["ensemble"] / FOLDER, case_id, item["member_id"])
        require(digest(path) == item["record_sha256"], f"{path} is another record than requested")
        records.append(path)
    return records
