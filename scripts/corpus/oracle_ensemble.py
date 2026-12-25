#!/usr/bin/env python3
"""Run and verify attributable FLEXPART 11.2 oracle ensembles from a case manifest (#57).

The #51 case manifest declares the oracle kind, the seed strategy, the identity and the
repetitions. Every realization is one ``run-corpus.sh oracle`` run with its own directory and
#53 run manifest. This module only resolves the members, starts them, verifies their receipts
and writes one index that refers to them. It holds no statistic and no scientific verdict.

    python scripts/corpus/oracle_ensemble.py run --case WIND-UNI-002-FP112
    python scripts/corpus/oracle_ensemble.py run --case WIND-UNI-002-FP112 --members prescribed
    python scripts/corpus/oracle_ensemble.py run --case ADV-ANA-001-FP112 --members pristine-repeats
    python scripts/corpus/oracle_ensemble.py verify INDEX
    python scripts/corpus/oracle_ensemble.py characterize INDEX
"""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_validation import corpus_runner  # noqa: E402
import audit_oracle_stochastic_11_2 as qualification  # noqa: E402
from check_corpus_reference_11_2 import audit_shared_inputs  # noqa: E402
from corpus.audit_corpus_inputs import audit_reference_successor  # noqa: E402
from corpus.validation_case_schema import validate_case_document  # noqa: E402
import oracle_release_build as release  # noqa: E402
from oracle_reference import release_pin, resolve_reference  # noqa: E402
import oracle_seedable_release as seedable  # noqa: E402
from write_oracle_run_manifest import (  # noqa: E402
    ENVIRONMENT_ADMISSION, ETEX_CASE, digest, provenance, require_instrument_environment)

SCHEMA = {"id": "flexpart-gpu.oracle-ensemble-index", "version": 1}
SCHEMA_PATH = "schemas/oracle-ensemble-index-v1.schema.json"
INDEX_NAME = "ensemble-index.json"
CHARACTERIZATION_NAME = "characterization.json"
SCIENTIFIC_VERDICT = "NO_STATISTICAL_INDEPENDENCE_OR_PARITY_VERDICT"
PRISTINE, SEEDABLE = provenance.ORACLE_PRISTINE, provenance.ORACLE_SEEDABLE
# run-corpus.sh executes instrument version 1; the ETEX runner owns version 2.
RUNNER_INSTRUMENT = 1
# An oracle-only receipt must state exactly these gaps of the absent candidate.
CANDIDATE_GAPS = {"executions.candidate", "candidate.revision", "candidate.build",
                  "candidate.executable_sha256"}
# Receipt inputs that define the realization. Tool sources in the same map may change later.
DURABLE_INPUTS = ("fixtures/corpus/cases/", "fixtures/corpus/fortran/", "reference/")
RECEIPT_ERRORS = (ValueError, KeyError, TypeError, AttributeError, OSError)


class EnsembleError(ValueError):
    """The request, a member or the index does not describe a complete, attributable ensemble."""


def require(condition, message):
    """Stop instead of accepting an incomplete or contradictory ensemble."""
    if not condition:
        raise EnsembleError(message)


# --- Request -----------------------------------------------------------------------------


def member_record(kind, identity, repetition):
    """Name one requested realization; the id is unique within its ensemble."""
    label = "pristine" if kind == PRISTINE else "default" if identity is None else f"identity-{identity}"
    return {"member_id": f"{label}.repetition-{repetition}", "requested_identity": identity,
            "repetition": repetition}


def oracle_declaration(document):
    """Return the #51 oracle declaration.

    A deterministic case declares no oracle RNG. Its only realization is one pristine run.
    """
    declared = document["stochastic"]["oracle_seed"]
    if declared is None:
        require(not document["physics_switches"]["turbulence"], "a turbulent case needs an oracle declaration")
        return {"kind": PRISTINE, "strategy": None, "mode": "default", "seed": None, "repetitions": 1}
    return declared


def requested_members(declared, selection, contract, predecessor):
    """List every requested realization; manifest and #323 contract are the only sources.

    ``declared`` takes seed and repetitions of the manifest. ``prescribed`` takes each identity
    that the contract prescribes once. ``pristine-repeats`` takes the repetitions that the
    contract requires for its pristine repeatability cases.
    """
    kind, seed, repetitions = declared["kind"], declared["seed"], declared["repetitions"]
    require(type(repetitions) is int and repetitions > 0, "the manifest declares no repetition")
    if kind == PRISTINE:
        require(declared["strategy"] is None and declared["mode"] == "default" and seed is None,
                "a pristine oracle cannot carry a seed strategy or identity")
    else:
        require(kind == SEEDABLE, f"unsupported oracle kind: {kind}")
        require((declared["mode"], seed is None) in (("default", True), ("requested_identity", False)),
                "oracle mode and seed contradict each other")
    if selection == "declared":
        pairs = [(seed, repetition) for repetition in range(1, repetitions + 1)]
    elif selection == "prescribed":
        require(kind == SEEDABLE and seed is not None,
                "prescribed identities need a manifest that requests a seedable identity")
        pairs = [(identity, 1) for identity in contract["prescribed_identities"]]
    else:
        require(selection == "pristine-repeats", f"unknown member selection: {selection}")
        repeats = contract["pristine_repeatability"]
        require(kind == PRISTINE and predecessor in repeats["cases"],
                "the contract prescribes no pristine repetitions for this case")
        pairs = [(None, repetition) for repetition in range(1, repeats["minimum_repetitions"] + 1)]
    for identity, _ in pairs:
        # The #323 mapping is the only authority on the identities that exist.
        seedable.requested_state(identity)
    members = [member_record(kind, *pair) for pair in pairs]
    require(members and len({member["member_id"] for member in members}) == len(members),
            "duplicate requested realization")
    return members


def resolve_request(project, case_id, selection="declared"):
    """Derive the complete ensemble request from the registered case manifest."""
    require(re.fullmatch(r"[A-Z0-9][A-Z0-9-]*", case_id) is not None, f"invalid case id: {case_id!r}")
    reference = resolve_reference(root=project)
    path = f"fixtures/corpus/cases/{case_id}.json"
    case = {**provenance.case_manifest_identity(project / path), "manifest_path": path}
    document = json.loads((project / path).read_bytes())
    pin = release_pin(root=project)
    profile = json.loads(pin.manifest_path.read_bytes())["execution_profile"]
    require(case["case_id"] == case_id and document["execution_profile"] == {
        "id": profile["id"], "version": profile["version"],
        "manifest_path": pin.manifest_path.relative_to(project).as_posix()},
        f"{case_id} is not bound to the FLEXPART {reference.version} execution profile")
    predecessor = audit_reference_successor(project, case_id)["predecessor"]
    require(predecessor != ETEX_CASE, f"{case_id} has its own runner: scripts/etex/original_reference.py")
    declared = oracle_declaration(document)
    strategy = None
    contract, _ = seedable.contract(project, reference)
    if declared["kind"] == SEEDABLE:
        strategy = dict(declared["strategy"])
        require(strategy["version"] == RUNNER_INSTRUMENT
                and strategy["contract_path"] == seedable.INSTRUMENTS[RUNNER_INSTRUMENT].contract,
                "the corpus runner does not execute this seed strategy version")
        require_instrument_environment(project, reference)
        require(strategy["strategy"] == contract["strategy"], "the manifest names another seed strategy")
        strategy["contract_sha256"] = digest(project / strategy["contract_path"])
    return {"case": case, "selection": selection, "oracle_kind": declared["kind"], "mode": declared["mode"],
            "strategy": strategy,
            "reference": {"version": reference.version, "pinned_commit": reference.pinned_commit,
                          "environment": reference.environment, "manifest_sha256": reference.manifest_sha256},
            "members": requested_members(declared, selection, contract, predecessor)}


# --- Member receipts ---------------------------------------------------------------------


def corpus_root(project):
    """The directory that run-corpus.sh uses for its evidence."""
    return (release.shared_cache(project).parent / "corpus").resolve()


def run_label(request):
    """The evidence directory of run-corpus.sh; pristine and seedable runs never share one."""
    reference, seeded = request["reference"], request["oracle_kind"] == SEEDABLE
    return f"{reference['version']}{'-seedable' if seeded else ''}-{reference['environment']}"


def seed_spelling(member):
    """The exact FLEXPART_VALIDATION_SEED value of a member, or None without a request."""
    return None if member["requested_identity"] is None else str(member["requested_identity"])


def expected_realization(request, member):
    """The realization that the #53 writer records for this member."""
    if request["oracle_kind"] == PRISTINE:
        return {}
    identity = member["requested_identity"]
    return {"requested_identity": identity, "mode": "default" if identity is None else "identity"}


def check_receipt(project, request, member, receipt):
    """Check one #53 run manifest against the request, without reading other run files."""
    provenance.verify_manifest_integrity(receipt)
    execution, = receipt["executions"]
    record, case, kind = receipt["execution_receipt"], request["case"], request["oracle_kind"]
    derived = provenance.create_run_manifest(
        cases=receipt["cases"], candidate=receipt["candidate"], oracle=receipt["oracle"],
        runtime=receipt["runtime"], executions=receipt["executions"])["attribution"]
    require(receipt["attribution"]["missing"] == derived["missing"]
            and {gap["name"] for gap in derived["missing"]} == CANDIDATE_GAPS,
            "incomplete oracle attribution in the run manifest")
    require(execution["role"] == "oracle" and execution["case_id"] == case["case_id"]
            and execution["case_manifest_sha256"] == case["case_manifest_sha256"],
            "the run manifest belongs to another case")
    require(execution["oracle_kind"] == kind, f"expected {kind}, found {execution['oracle_kind']}")
    require(execution["realization"] == expected_realization(request, member),
            "the run manifest records another realization")
    require(execution["oracle_revision"] == request["reference"]["pinned_commit"]
            and record["environment"] == request["reference"]["environment"]
            and record["reference_manifest_sha256"] == request["reference"]["manifest_sha256"],
            "the run manifest belongs to another reference")
    require(record["exit_code"] == 0, "the original process failed")
    admission = json.loads((project / ENVIRONMENT_ADMISSION).read_bytes())
    executable = "instrument_executable_sha256" if kind == SEEDABLE else "pristine_executable_sha256"
    require(execution["oracle_executable_sha256"] == admission[executable],
            f"the executable is not the qualified {kind}")
    inputs, prefix = execution["inputs_sha256"], case["case_id"] + "/"
    require(record["build_receipt_sha256"] == inputs[prefix + "build.json"]
            and record["instrument_build_sha256"] == inputs.get(prefix + "instrument/build.json")
            and (record["instrument_build_sha256"] is not None) == (kind == SEEDABLE),
            "the run manifest mixes oracle builds")
    return execution


def check_consumed_inputs(project, request, receipt, run_directory):
    """Rehash the consumed options, weather, build receipts and versioned definitions."""
    case_id, version = request["case"]["case_id"], request["reference"]["version"]
    inputs, record = receipt["executions"][0]["inputs_sha256"], receipt["execution_receipt"]
    cache = release.shared_cache(project)
    audit_shared_inputs(receipt, run_directory / "fortran_run" / case_id / "options",
                        cache / f"meteo-{request['reference']['environment']}", case_id + "/")
    prefix = f"{case_id}/repository/"
    for key, sha in inputs.items():
        name = key.removeprefix(prefix)
        if key.startswith(prefix) and name.startswith(DURABLE_INPUTS):
            require(digest(project / name) == sha, f"changed input after execution: {name}")
    build = cache / f"flexpart-{version}" / record["build_cache_key"] / "build.json"
    require(digest(build) == record["build_receipt_sha256"], "the pristine build receipt changed")
    if request["oracle_kind"] == SEEDABLE:
        instruments = cache / seedable.INSTRUMENTS[RUNNER_INSTRUMENT].cache
        require(record["instrument_build_sha256"] in map(digest, instruments.glob("*/build.json")),
                "the instrument build receipt is missing or changed")
        require(inputs[f"{case_id}/instrument/environment_admission.json"]
                == digest(project / ENVIRONMENT_ADMISSION), "the instrument admission changed")


def verify_member(project, request, member, run_directory):
    """Verify one finished realization with the #323/#53 checks and return its run."""
    releases = corpus_root(project) / "oracle-releases"
    run_directory = run_directory.resolve()
    require(run_directory.parent == (releases / run_label(request)).resolve(),
            "the run is outside the evidence directory of its oracle kind")
    case_id = request["case"]["case_id"]
    receipt = json.loads((run_directory / "oracle" / case_id / "run_manifest.json").read_bytes())
    check_receipt(project, request, member, receipt)
    run = qualification.run_receipt(project, resolve_reference(root=project), releases, case_id, run_directory,
                                    request["oracle_kind"], seed_spelling(member))
    require(run["receipt"] == receipt, "the run manifest changed during verification")
    check_consumed_inputs(project, request, receipt, run_directory)
    return run


def shared_identity(receipt):
    """Everything that must be equal in all members: only the requested state may differ."""
    execution, record = receipt["executions"][0], receipt["execution_receipt"]
    strategy = {key: value for key, value in (execution["oracle_strategy"] or {}).items()
                if key not in ("applied_state", "requested_env_value")}
    return {"oracle kind": execution["oracle_kind"], "oracle revision": execution["oracle_revision"],
            "oracle executable": execution["oracle_executable_sha256"],
            "execution profile": execution["oracle_profile"], "container image": execution["cpu_runtime"],
            "seed strategy": strategy, "consumed inputs": execution["inputs_sha256"],
            "pristine build": (record["build_receipt_sha256"], record["build_cache_key"]),
            "instrument build": record["instrument_build_sha256"], "source": record["source_before"],
            "runtime settings": record["runtime"],
            "reference": (record["environment"], record["reference_manifest_sha256"])}


def ensemble_problems(receipts):
    """Compare the completed members, given as {member_id: (receipt, run_directory)}."""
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


# --- Index -------------------------------------------------------------------------------


def build_summary(receipts):
    """Name the one build and input set of the ensemble; the receipts hold the details."""
    if not receipts:
        return None
    receipt = next(iter(receipts.values()))[0]
    execution, record = receipt["executions"][0], receipt["execution_receipt"]
    return {"oracle_kind": execution["oracle_kind"],
            "oracle_executable_sha256": execution["oracle_executable_sha256"],
            "build_receipt_sha256": record["build_receipt_sha256"],
            "instrument_build_sha256": record["instrument_build_sha256"],
            "execution_profile": execution["oracle_profile"], "cpu_runtime": execution["cpu_runtime"],
            "inputs_identity_sha256": provenance.hash_bytes(provenance.canonical_json(execution["inputs_sha256"]))}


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


def build_index(request, members, receipts):
    """Assemble the versioned index from the member entries and verified receipts."""
    problems = ensemble_problems(receipts)
    index = {"schema": dict(SCHEMA), "ensemble_id": "", "created_utc": provenance.utc_now_iso(),
             "state": index_state(members, problems), "request": request, "build": build_summary(receipts),
             "members": members, "counts": count_members(members), "problems": problems,
             "scientific_verdict": SCIENTIFIC_VERDICT}
    index["ensemble_id"] = derive_ensemble_id(index)
    return index


def check_index(project, index):
    """Check an index as a document: schema, identity, exact request and completeness."""
    validate_case_document(index, source=INDEX_NAME, schema_path=project / SCHEMA_PATH)
    require(index["ensemble_id"] == derive_ensemble_id(index), "the index content does not match its ensemble id")
    request = index["request"]
    require(request == resolve_request(project, request["case"]["case_id"], request["selection"]),
            "the index request differs from the case manifest")
    names = [member["member_id"] for member in index["members"]]
    require(names == [member["member_id"] for member in request["members"]],
            "missing, extra, duplicate or reordered ensemble members")
    require(index["counts"] == count_members(index["members"])
            and index["state"] == index_state(index["members"], index["problems"]),
            "the index state contradicts its members")
    require(index["state"] == "COMPLETE",
            f"the ensemble is incomplete: {index['counts']}, problems: {index['problems']}")


def load_complete_ensemble(index_path, project=ROOT):
    """Return the verified members of a complete ensemble; the entry point of #58 and #60.

    Every run manifest, output and consumed input is checked again. Each entry carries the
    request (``member_id``, ``requested_identity``, ``repetition``) and the paths and the
    ``run`` that #54/#55 need. Any gap or change raises ``EnsembleError``.
    """
    index_path = Path(index_path).resolve()
    try:
        index = json.loads(index_path.read_bytes())
        check_index(project, index)
        request, root = index["request"], corpus_root(project)
        require(index_path.parents[1] == (root / "oracle-ensembles" / request["oracle_kind"]
                                          / request["case"]["case_id"]).resolve(),
                "the index is outside the directory of its oracle kind and case")
        members, receipts = [], {}
        for requested, entry in zip(request["members"], index["members"]):
            directory = root / entry["run_directory"]
            run = verify_member(project, request, requested, directory)
            receipt = run["receipt"]
            require((run["manifest_sha256"], receipt["run_id"], receipt["executions"][0]["execution_id"])
                    == (entry["run_manifest_sha256"], entry["run_id"], entry["execution_id"]),
                    f"{entry['member_id']}: the run manifest differs from the index")
            require(digest(index_path.parent / "logs" / f"{entry['member_id']}.log") == entry["log_sha256"],
                    f"{entry['member_id']}: the runner log changed")
            evidence = directory / "oracle" / request["case"]["case_id"]
            receipts[entry["member_id"]] = (receipt, entry["run_directory"])
            members.append({**requested, "execution_id": entry["execution_id"], "run_id": entry["run_id"],
                            "run_manifest": evidence / "run_manifest.json", "raw": evidence / "raw",
                            "search_root": evidence.parent, "run": run})
        require(not ensemble_problems(receipts), f"inconsistent members: {ensemble_problems(receipts)}")
        require(index["build"] == build_summary(receipts), "the index names another build")
    except EnsembleError:
        raise
    except RECEIPT_ERRORS as error:
        raise EnsembleError(f"{index_path}: {type(error).__name__}: {error}") from error
    return index, members


# --- Execution ---------------------------------------------------------------------------


def create_ensemble_directory(project, request, name=None):
    """Create a new directory for one ensemble; an existing one is never reused."""
    parent = corpus_root(project) / "oracle-ensembles" / request["oracle_kind"] / request["case"]["case_id"]
    parent.mkdir(parents=True, exist_ok=True)
    if name is None:
        return Path(tempfile.mkdtemp(prefix="ensemble.", dir=parent))
    require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name) is not None, f"invalid ensemble name: {name!r}")
    try:
        (parent / name).mkdir()
    except FileExistsError:
        raise EnsembleError(f"refusing to reuse the ensemble directory {parent / name}") from None
    return parent / name


def member_command(request, member):
    """The run-corpus.sh call of one member; only the approved seed options are used."""
    command = [*corpus_runner(), "oracle", request["case"]["case_id"]]
    if request["oracle_kind"] == PRISTINE:
        return command
    seed = seed_spelling(member)
    return command + ["--seedable-mode", *(["default"] if seed is None else ["identity", seed])]


def execute_member(project, request, member, log):
    """Run one realization in the existing corpus runner; its output is the member log."""
    environment = {**os.environ, "CORPUS_PYTHON": sys.executable}
    with log.open("xb") as stream:
        return subprocess.run(member_command(request, member), cwd=project, env=environment, stdout=stream,
                              stderr=subprocess.STDOUT).returncode


def finish_member(project, request, member, log, exit_code):
    """Turn one execution into its index entry; a failed member stays visible."""
    entry = {"member_id": member["member_id"], "state": "FAILED", "run_directory": None,
             "run_manifest_sha256": None, "run_id": None, "execution_id": None,
             "log_sha256": digest(log), "failure": None}
    try:
        root = corpus_root(project)
        directory = qualification.run_from_log(log, root / "oracle-releases")
        entry["run_directory"] = directory.relative_to(root).as_posix()
        require(exit_code == 0, f"run-corpus.sh exited with {exit_code}")
        run = verify_member(project, request, member, directory)
    except RECEIPT_ERRORS as error:
        entry["failure"] = f"{type(error).__name__}: {error}"
        return entry, None
    receipt = run["receipt"]
    entry.update(state="COMPLETED", run_manifest_sha256=run["manifest_sha256"], run_id=receipt["run_id"],
                 execution_id=receipt["executions"][0]["execution_id"])
    return entry, receipt


def missing_member(member):
    return {"member_id": member["member_id"], "state": "MISSING", "run_directory": None,
            "run_manifest_sha256": None, "run_id": None, "execution_id": None, "log_sha256": None,
            "failure": "not executed"}


def write_json(path, document):
    provenance.ensure_non_overwriting_write(path, (json.dumps(document, indent=2) + "\n").encode())


def run_ensemble(project, request, name=None, execute=execute_member):
    """Execute every requested member once and publish the index.

    A failed member is neither repeated nor replaced. An interruption leaves the remaining
    members missing. Both cases publish an incomplete index.
    """
    directory = create_ensemble_directory(project, request, name)
    write_json(directory / "request.json", request)
    logs = directory / "logs"
    logs.mkdir()
    entries = {member["member_id"]: missing_member(member) for member in request["members"]}
    receipts = {}
    try:
        for member in request["members"]:
            member_id = member["member_id"]
            log = logs / f"{member_id}.log"
            exit_code = execute(project, request, member, log)
            entries[member_id], receipt = finish_member(project, request, member, log, exit_code)
            if receipt is not None:
                receipts[member_id] = (receipt, entries[member_id]["run_directory"])
            print(f"{member_id}: {entries[member_id]['state']}", file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        print("interrupted; the remaining members stay missing", file=sys.stderr)
    index = build_index(request, list(entries.values()), receipts)
    write_json(directory / INDEX_NAME, index)
    return directory / INDEX_NAME, index


# --- Characterization --------------------------------------------------------------------


def concentration_hashes(run):
    """The native concentration grids of one run."""
    return tuple(sorted((name, sha) for name, sha in run["raw"].items() if name.startswith("grid_conc_")))


def compare_members(members):
    """Apply the #323 criteria: equal identities repeat, different identities differ.

    Both use the logical native values, so only the NetCDF ``history`` attribute is excluded.
    """
    groups = {}
    for member in members:
        groups.setdefault(member["requested_identity"], []).append(member)
    repeated = [{"requested_identity": identity, "members": [member["member_id"] for member in group],
                 "logical_values_identical": all(
                     qualification.differences(group[0]["run"], member["run"])["logical_values_identical"]
                     for member in group[1:])}
                for identity, group in groups.items() if len(group) > 1]
    firsts = [group[0] for group in groups.values()]
    pairs = [(left, right) for index, left in enumerate(firsts) for right in firsts[index + 1:]]
    equal = [[left["member_id"], right["member_id"]] for left, right in pairs
             if qualification.differences(left["run"], right["run"])["logical_values_identical"]]
    return {"repeated_identities": repeated,
            "distinct_identities": {
                "identities": [member["requested_identity"] for member in firsts], "pairs_compared": len(pairs),
                "indistinguishable_pairs": equal,
                "distinct_concentration_sets": len({concentration_hashes(member["run"]) for member in firsts})}}


def evaluate_member(project, request, member):
    """Pass one member alone through the existing #54 gate and #55 extraction."""
    sys.path.insert(0, str(project / "scripts/evaluate"))
    import distributional
    import evaluate_case
    import invariants

    case = json.loads((project / request["case"]["manifest_path"]).read_bytes())
    case_sha256 = request["case"]["case_manifest_sha256"]
    evidence, labeled = evaluate_case.oracle_output_evidence(member["raw"])
    evidence["realization_id"] = f"oracle:{member['member_id']}"
    verified = provenance.verify_artifact_set(member["run_manifest"], labeled, search_roots=[member["search_root"]])
    context = invariants.provenance_context(member["run"]["receipt"], verified, labeled,
                                            case_manifest_sha256=case_sha256)
    evidence["case_id"] = evaluate_case._bound_case_id(context, labeled)
    gate = invariants.build_gate(invariants.load_contract(), case, [evidence], provenance=context,
                                 case_manifest_sha256=case_sha256)
    realization, = gate["realizations"]
    grid = case["output_grid"]
    extraction = distributional.ExtractionContext(
        distributional.load_contract(), gate, case_id=case["case_id"], case_manifest_sha256=case_sha256,
        layer_heights_m=grid["heights_m"], layer_reference=grid["heights_ref"])
    records, _ = evaluate_case.oracle_metric_records(
        extraction, evidence, case["release"]["species"]["id"], evaluate_case.declared_quantities(case))
    block = distributional.build_block(extraction, records, extraction_scope="one oracle ensemble member")
    identity = realization["execution_identity"] or {}
    return {"member_id": member["member_id"], "bound_execution_id": identity.get("execution_id"),
            "invariants": {record["invariant_id"]: record["verdict"] for record in realization["invariants"]},
            "metric_records": dict(Counter(record["status"] for record in block["records"]))}


def member_is_consumable(member, evaluation):
    """#54 binds the output to this execution, finds no violation, and #55 extracts metrics."""
    verdicts = evaluation["invariants"]
    return (evaluation["bound_execution_id"] == member["execution_id"]
            and verdicts["INV-PROVENANCE-BINDING"] == "PASS"
            and not {"FAIL", "INTEGRITY_ERROR"} & set(verdicts.values())
            and evaluation["metric_records"].get("COMPUTED", 0) > 0)


def characterize(index_path, project=ROOT):
    """Show repeatability, distinct output and single-member consumption of a complete ensemble."""
    index, members = load_complete_ensemble(index_path, project)
    qualification.native_files(project, corpus_root(project) / "oracle-releases",
                               [member["run"] for member in members], index["build"]["cpu_runtime"])
    comparison = compare_members(members)
    evaluations = [evaluate_member(project, index["request"], member) for member in members]
    passed = (all(group["logical_values_identical"] for group in comparison["repeated_identities"])
              and not comparison["distinct_identities"]["indistinguishable_pairs"]
              and all(map(member_is_consumable, members, evaluations)))
    report = {"schema": "flexpart-gpu.oracle-ensemble-characterization.v1", "ensemble_id": index["ensemble_id"],
              "index_sha256": digest(index_path), "case_id": index["request"]["case"]["case_id"],
              "oracle_kind": index["request"]["oracle_kind"],
              "state": "CHARACTERIZED" if passed else "FAILED", **comparison,
              "member_evaluation": evaluations, "scientific_verdict": SCIENTIFIC_VERDICT}
    write_json(Path(index_path).parent / CHARACTERIZATION_NAME, report)
    return report


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="execute every requested realization and write the index")
    run.add_argument("--case", required=True, help="registered FLEXPART 11.2 case, for example WIND-UNI-002-FP112")
    run.add_argument("--members", choices=("declared", "prescribed", "pristine-repeats"), default="declared",
                     help="seed and repetitions of the manifest, or the identities or pristine repetitions "
                          "that the seed contract prescribes")
    run.add_argument("--name", help="name of the new ensemble directory (default: a unique name)")
    for name, text in (("verify", "check a complete ensemble again"),
                       ("characterize", "compare the native output of a complete ensemble (needs Docker)")):
        commands.add_parser(name, help=text).add_argument("index", type=Path)
    options = parser.parse_args(arguments)
    try:
        if options.command == "run":
            path, index = run_ensemble(ROOT, resolve_request(ROOT, options.case, options.members), options.name)
            print(json.dumps({"state": index["state"], "ensemble_id": index["ensemble_id"],
                              "counts": index["counts"], "problems": index["problems"], "index": path.as_posix()}))
            return 0 if index["state"] == "COMPLETE" else 1
        if options.command == "verify":
            index, _ = load_complete_ensemble(options.index)
            print(json.dumps({"state": index["state"], "ensemble_id": index["ensemble_id"],
                              "counts": index["counts"]}))
            return 0
        report = characterize(options.index)
        print(json.dumps({key: report[key] for key in ("state", "ensemble_id", "repeated_identities",
                                                       "distinct_identities")}))
        return 0 if report["state"] == "CHARACTERIZED" else 1
    except RECEIPT_ERRORS as error:
        print(f"ORACLE_ENSEMBLE_REJECTED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
