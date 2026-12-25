#!/usr/bin/env python3
"""Index and completeness rules that oracle (#57) and candidate (#56) ensembles share.

Both ensembles run every requested member once into a new directory and refer to its #53 run
manifest from one index. What a member is and how its receipt is checked stays with
``oracle_ensemble.py`` and ``candidate_ensemble.py``: their RNG identities are separate number
spaces, so this module knows no seed and pairs nothing.
"""
from collections import Counter
import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from corpus.validation_case_schema import validate_case_document  # noqa: E402
import oracle_release_build as release  # noqa: E402
from write_oracle_run_manifest import provenance  # noqa: E402

INDEX_NAME = "ensemble-index.json"
SCIENTIFIC_VERDICT = "NO_STATISTICAL_INDEPENDENCE_OR_PARITY_VERDICT"
RECEIPT_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError)


class EnsembleError(ValueError):
    """The request, a member or the index does not describe a complete, attributable ensemble."""


class IncompleteEnsembleError(EnsembleError):
    """The index is valid, but a requested member failed, is missing or contradicts the others."""


def require(condition, message):
    """Stop instead of accepting an incomplete or contradictory ensemble."""
    if not condition:
        raise EnsembleError(message)


def corpus_root(project):
    """The directory that holds the corpus evidence of this project or its shared data root."""
    return (release.shared_cache(project).parent / "corpus").resolve()


def new_directory(parent, name=None):
    """Create a new directory for one ensemble; an existing one is never reused."""
    parent.mkdir(parents=True, exist_ok=True)
    if name is None:
        return Path(tempfile.mkdtemp(prefix="ensemble.", dir=parent))
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) is not None, f"invalid ensemble name: {name!r}")
    try:
        (parent / name).mkdir()
    except FileExistsError:
        raise EnsembleError(f"refusing to reuse the ensemble directory {parent / name}") from None
    return parent / name


def write_json(path, document):
    provenance.ensure_non_overwriting_write(path, (json.dumps(document, indent=2) + "\n").encode())


def derive_ensemble_id(index):
    """Content identity of an index; the creation time is informational."""
    return provenance.hash_bytes(provenance.canonical_json(
        {key: value for key, value in index.items() if key not in ("ensemble_id", "created_utc")}))


def index_state(members, problems):
    """An ensemble is complete only with every requested member and without a contradiction."""
    complete = all(member["state"] == "COMPLETED" for member in members) and not problems
    return "COMPLETE" if complete else "INCOMPLETE"


def count_members(members):
    states = Counter(member["state"] for member in members)
    return {"requested": len(members), "completed": states["COMPLETED"], "failed": states["FAILED"],
            "missing": states["MISSING"]}


def missing_member(member):
    return {"member_id": member["member_id"], "state": "MISSING", "run_directory": None,
            "run_manifest_sha256": None, "run_id": None, "execution_id": None, "log_sha256": None,
            "failure": "not executed"}


def member_problems(receipts, shared_identity):
    """Compare the completed members, given as {member_id: (receipt, run_directory)}.

    ``shared_identity`` maps a receipt to everything that must be equal in all members.
    """
    problems = []
    if receipts:
        first, *others = receipts
        expected = shared_identity(receipts[first][0])
        for member_id in others:
            observed = shared_identity(receipts[member_id][0])
            problems += [f"{member_id} differs from {first}: {name}" for name in expected
                         if observed[name] != expected[name]]
    for name, values in (
            ("execution identity", [receipt["executions"][0]["execution_id"] for receipt, _ in receipts.values()]),
            ("run directory", [directory for _, directory in receipts.values()])):
        problems += [f"{name} used by {count} members: {value}"
                     for value, count in sorted(Counter(values).items()) if count > 1]
    return problems


def finish_index(index):
    """Add the derived state, counts, verdict and identity to the content of an index."""
    index = {"schema": index["schema"], "ensemble_id": "", "created_utc": provenance.utc_now_iso(),
             "state": index_state(index["members"], index["problems"]), **index,
             "counts": count_members(index["members"]), "scientific_verdict": SCIENTIFIC_VERDICT}
    index["ensemble_id"] = derive_ensemble_id(index)
    return index


def check_index_document(project, index, schema_path, resolve):
    """Check an index as a document: schema, identity, exact request and completeness.

    ``resolve`` derives the request again from its authoritative sources.
    """
    validate_case_document(index, source=INDEX_NAME, schema_path=project / schema_path)
    require(index["ensemble_id"] == derive_ensemble_id(index), "the index content does not match its ensemble id")
    request = index["request"]
    require(request == resolve(request), "the index request differs from the case manifest")
    names = [member["member_id"] for member in index["members"]]
    require(names == [member["member_id"] for member in request["members"]],
            "missing, extra, duplicate or reordered ensemble members")
    require(index["counts"] == count_members(index["members"])
            and index["state"] == index_state(index["members"], index["problems"]),
            "the index state contradicts its members")
    if index["state"] != "COMPLETE":
        raise IncompleteEnsembleError(
            f"the ensemble is incomplete: {index['counts']}, problems: {index['problems']}")


def execute_members(directory, request, execute, finish):
    """Execute every requested member once; return the index entries and verified receipts.

    ``execute(member, log)`` returns the exit code and ``finish(member, log, exit_code)`` the
    index entry with the verified receipt or None. A failed member is neither repeated nor
    replaced. An interruption leaves the remaining members missing.
    """
    write_json(directory / "request.json", request)
    logs = directory / "logs"
    logs.mkdir()
    entries = {member["member_id"]: missing_member(member) for member in request["members"]}
    receipts = {}
    try:
        for member in request["members"]:
            member_id = member["member_id"]
            log = logs / f"{member_id}.log"
            exit_code = execute(member, log)
            entries[member_id], receipt = finish(member, log, exit_code)
            if receipt is not None:
                receipts[member_id] = (receipt, entries[member_id]["run_directory"])
            print(f"{member_id}: {entries[member_id]['state']}", file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        print("interrupted; the remaining members stay missing", file=sys.stderr)
    return list(entries.values()), receipts
