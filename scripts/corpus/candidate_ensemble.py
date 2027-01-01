#!/usr/bin/env python3
"""Run and verify attributable candidate ensembles from a case manifest (#56).

The #51 case manifest declares the Philox identities and their number. Every member is one
``corpus-run --seed-index`` process with its own new directory and #53 run manifest. This module
resolves the members, starts them, verifies their receipts and writes one index. It derives no
random number, holds no statistic and gives no scientific verdict.

The revised PBL cases run on the canonical production route only, and their index has version 2
(#520, ``canonical_route.py``). The other cases still use the legacy diagnostic timestep, and the
index says so. ``--evidence`` takes the input evidence of every member, which exists before the run:
``FOLDER/seed_XXX/CASE.record.json`` (``trajectory_heights.py record``). A scored comparison needs it.

    python scripts/corpus/candidate_ensemble.py run --case WIND-UNI-002-FP112 --adapter hardware
    python scripts/corpus/candidate_ensemble.py run --case WIND-UNI-002-FP112 --adapter software --leading 2
    python scripts/corpus/candidate_ensemble.py run --case PBL-STABLE-004-R2 --adapter hardware --evidence FOLDER
    python scripts/corpus/candidate_ensemble.py verify INDEX
    python scripts/corpus/candidate_ensemble.py characterize INDEX
    python scripts/corpus/candidate_ensemble.py compare INDEX REPEATED_INDEX
"""
import argparse
from collections import Counter
from itertools import combinations
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
for entry in (ROOT / "scripts", ROOT / "scripts/evaluate"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from corpus import field_evidence, pbl_history  # noqa: E402
from corpus.audit_corpus_inputs import audit_reference_successor  # noqa: E402
from corpus.ensemble_contract import (  # noqa: E402
    INDEX_NAME, RECEIPT_ERRORS, SCIENTIFIC_VERDICT, EnsembleError, check_index_document, corpus_root,
    execute_members, finish_index, member_problems, new_directory, require, write_json)
from corpus.retained_original import candidate_revision  # noqa: E402
import evaluate_case  # noqa: E402
import invariants  # noqa: E402
import io_corpus  # noqa: E402
from oracle_reference import release_pin, resolve_reference  # noqa: E402
from write_oracle_run_manifest import digest, provenance  # noqa: E402

canonical_route = field_evidence.canonical_route
SCHEMA_ID = "flexpart-gpu.candidate-ensemble-index"
CHARACTERIZATION_NAME = "characterization.json"
EXECUTABLE = "corpus-run.exe" if os.name == "nt" else "corpus-run"
# What a candidate-only receipt must state as missing: the original was not run.
ORACLE_GAPS = {"executions.oracle", "oracle.executable_sha256"}
# corpus-run names the route that it used. These are not the canonical production step, whose name and
# qualification the registration of the route holds.
DIAGNOSTIC_PATHS = {
    "legacy-diagnostic-timestep": "DIAGNOSTIC_NOT_PRODUCTION_FULL_PHYSICS",
    "isolated-advection-kernel": "ISOLATED_KERNEL_NOT_PRODUCTION_FULL_PHYSICS",
}
SOFTWARE, HARDWARE = "software", "hardware"
EVIDENCE = {SOFTWARE: "SOFTWARE_WGSL_NOT_HARDWARE_EVIDENCE", HARDWARE: "HARDWARE_WGSL"}
# src/gpu/adapter.rs reads these; a member sees only the values of the declared policy.
SOFTWARE_VARIABLE, SOFTWARE_ALIAS, BACKEND_VARIABLE = (
    "FLEXPART_GPU_SOFTWARE", "WGPU_FORCE_FALLBACK_ADAPTER", "WGPU_BACKEND")
EVIDENCE_FOLDER = "evidence"
# corpus-run writes these placeholders for a case without a random identity.
NO_IDENTITY = {"philox_key": [0, 0], "philox_counter": [0, 0, 0, 0]}


# --- Request -----------------------------------------------------------------------------


def requested_members(document, leading=None):
    """List every requested realization; the #51 candidate declaration is the only source.

    ``leading`` selects the first members only, like ``corpus-run --seeds``. The Philox
    derivation is the one that the evaluator already checks against the runner output.
    """
    case_id = document["case_id"]
    block = evaluate_case._candidate_philox_block(document, case_id)
    declared = 1 if block is None else block["count"]
    count = declared if leading is None else leading
    require(type(count) is int and 1 <= count <= declared,
            f"{leading} leading members requested, but the manifest declares {declared}")
    members = []
    for seed_index in range(count):
        identity = evaluate_case._expected_philox_identity(document, case_id, seed_index)
        key, counter = (None, None) if identity is None else identity
        members.append({"member_id": f"seed_{seed_index:03}", "seed_index": seed_index,
                        "philox_key": key, "philox_counter": counter})
    selection = {"kind": "declared" if count == declared else "leading-subset",
                 "count": count, "declared_count": declared}
    return selection, members


def index_version(request):
    """A request with a route needs version 2 of the index."""
    return 2 if "route" in request else 1


def execution_paths(project, request):
    """Routes that a member of this request may report, with what they qualify."""
    if "route" in request:
        route = canonical_route.registration(project)["route"]
        return {route["execution_path"]: route["qualification"]}
    return DIAGNOSTIC_PATHS


def resolve_request(project, case_id, *, adapter_policy, build, leading=None, identity=None, evidence=None):
    """Derive the complete ensemble request from the registered case manifest.

    ``adapter_policy`` and ``build`` are declared by the caller before the first run and hold
    for every member. ``identity`` is what the program says about its build, and ``evidence`` names
    the record of every member by hash. Both are for the canonical route only.
    """
    require(re.fullmatch(r"[A-Z0-9][A-Z0-9-]*", case_id) is not None, f"invalid case id: {case_id!r}")
    path = f"fixtures/corpus/cases/{case_id}.json"
    case = {**provenance.case_manifest_identity(project / path), "manifest_path": path}
    document = json.loads((project / path).read_bytes())
    reference, pin = resolve_reference(root=project), release_pin(root=project)
    profile = json.loads(pin.manifest_path.read_bytes())["execution_profile"]
    profile = {"id": profile["id"], "version": profile["version"]}
    require(case["case_id"] == case_id and document["execution_profile"] == {
        **profile, "manifest_path": pin.manifest_path.relative_to(project).as_posix()},
        f"{case_id} is not bound to the FLEXPART {reference.version} execution profile")
    is_canonical = canonical_route.is_registered(case_id, project)
    if not is_canonical:
        require(evidence is None, f"{case_id}: input evidence belongs to the canonical route")
        audit_reference_successor(project, case_id)
    require(adapter_policy["class"] in EVIDENCE, f"unknown adapter class: {adapter_policy['class']!r}")
    selection, members = requested_members(document, leading)
    block, original = document["stochastic"]["candidate_philox"], document["stochastic"]["oracle_seed"]
    request = {"case": case, "selection": selection,
            "philox_derivation": None if block is None else block["derivation"],
            "adapter_policy": dict(adapter_policy), "build": dict(build),
            "case_reference": {"version": reference.version, "pinned_commit": reference.pinned_commit,
                               "execution_profile": profile,
                               "oracle_kind": provenance.ORACLE_PRISTINE if original is None else original["kind"]},
            "members": members}
    if is_canonical:
        require(evidence is None or [item["member_id"] for item in evidence] == [item["member_id"] for item in members],
                "the input evidence does not cover exactly the requested members")
        request |= {"route": canonical_route.expected_route(case_id, identity, project), "evidence": evidence}
    return request


def candidate_build(project, is_canonical=False):
    """Compile the runner from the clean checkout and name the result.

    The program itself compares its sources with the checkout, so a build that Cargo took from another
    state is refused. Returns the executable, its name and what it says about its build.
    """
    revision, dirty = candidate_revision(project)
    require(not dirty, "the candidate checkout has local changes, so no revision describes the build")
    # Only a build with ecCodes reads the weather of the canonical route.
    features = ["--features", "eccodes"] if is_canonical else []
    subprocess.run(["cargo", "build", "--release", "--locked", *features, "--bin", "corpus-run"], cwd=project, check=True,
                   stdout=sys.stderr)
    executable = project / os.environ.get("CARGO_TARGET_DIR", "target") / "release" / EXECUTABLE
    require(candidate_revision(project) == (revision, False), "the candidate checkout changed during the build")
    build = {"revision": revision, "executable_sha256": digest(executable)}
    return executable, build, build_identity(project, executable, build)


def build_identity(project, executable, build):
    """What the program says about its build, if it was built from the sources of this revision."""
    stated = subprocess.run([str(executable), "--build-identity"], cwd=project, capture_output=True, text=True)
    require(stated.returncode == 0, f"the program is no build of this checkout: {stated.stderr.strip()}")
    stated = json.loads(stated.stdout)
    require({name: stated[name] for name in build} == build, "the program names another revision or executable")
    return stated["build"]


# --- Member receipts ---------------------------------------------------------------------


def consumed_inputs(project, request):
    """The versioned files that corpus-run reads for this case, by repository path. They are equal for all members.

    The paths cover the candidate inputs of the #52 equivalence check, so that #108 can select
    them with the repository as search root.
    """
    case = json.loads((project / request["case"]["manifest_path"]).read_bytes())
    species = case["release"]["species"]["physics_contract"]["path"]
    names = [request["case"]["manifest_path"], case["candidate_physics_profile"]["manifest_path"], species,
             json.loads((project / species).read_bytes())["checked_in_fixture"]["path"], "fixtures/corpus/corpus.json"]
    if "route" in request:
        weather = canonical_route.dataset_path(case["case_id"], project)
        names += [path.relative_to(project).as_posix() for path in
                  (project / canonical_route.REGISTRATION.relative_to(canonical_route.ROOT), *sorted(weather.parent.rglob("*")))
                  if path.is_file()]
    else:
        names.append(f"fixtures/corpus/cases/{audit_reference_successor(project, case['case_id'])['predecessor']}.json")
    return {name: digest(project / name) for name in names}


def record_path(folder, request, member):
    """Input evidence of one member below ``folder``."""
    return Path(folder) / member["member_id"] / f"{request['case']['case_id']}.record.json"


def evidence_inputs(project, request, member, ensemble):
    """The input evidence that the ensemble holds for this member, by path below the ensemble or the repository.

    #52 needs all of it as inputs of the scored execution.
    """
    if request.get("evidence") is None:
        return {}
    record = record_path(ensemble / EVIDENCE_FOLDER, request, member)
    expected, = (item["record_sha256"] for item in request["evidence"] if item["member_id"] == member["member_id"])
    require(digest(record) == expected, "the input evidence is another one than requested")
    return {path.relative_to(ensemble if path.is_relative_to(ensemble) else project).as_posix(): digest(path)
            for path in field_evidence.bound_paths(record).values()}


def describe_evidence(folder, request):
    """The records of all members as the request names them, after the check that they can belong to this build.

    The result of a member is compared after its run. Everything else is known before.
    """
    found = []
    for member in request["members"]:
        path = record_path(folder, request, member)
        receipt = field_evidence.read_receipt(field_evidence.bound_paths(path)["field_evidence.candidate_receipt"])
        require((receipt["case_id"], receipt["seed_index"]) == (request["case"]["case_id"], member["seed_index"]),
                f"{path} belongs to another case or realization")
        require({name: receipt["execution"][name] for name in request["build"]} == request["build"]
                and canonical_route.route_record(receipt) == request["route"], f"{path} belongs to another build or route")
        found.append({"member_id": member["member_id"], "record_sha256": digest(path)})
    return found


def copy_evidence(folder, request, ensemble):
    """Take the records and the files below their folders into the ensemble, which then needs nothing else to be checked."""
    for member in request["members"]:
        source = record_path(folder, request, member).resolve().parent
        for path in field_evidence.bound_paths(record_path(folder, request, member)).values():
            if path.is_relative_to(source):
                target = ensemble / EVIDENCE_FOLDER / member["member_id"] / path.relative_to(source)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, target)


def is_evidence(name):
    return name.startswith(EVIDENCE_FOLDER + "/")


def adapter_environment(policy):
    """The adapter variables of the declared policy; no other value reaches a member."""
    values = {SOFTWARE_VARIABLE: "1" if policy["class"] == SOFTWARE else "0"}
    if policy["backend"] is not None:
        values[BACKEND_VARIABLE] = policy["backend"]
    return values


def raw_output(request, member, directory):
    return directory / request["case"]["case_id"] / f"{member['member_id']}.json"


def member_outputs(request, member, directory):
    """Everything that corpus-run writes for one member. The canonical route adds its receipt."""
    output = raw_output(request, member, directory)
    return [output, output.with_name("run.json")] if "route" in request else [output]


def check_canonical_receipt(request, member, directory, data):
    """The receipt of the canonical run names the requested route, build and realization, and this output."""
    output, path = member_outputs(request, member, directory)
    receipt = canonical_route.check_receipt(json.loads(path.read_bytes()))
    require(canonical_route.route_record(receipt) == request["route"], "the run has another route, dataset, build or integration")
    require((receipt["case_id"], receipt["seed_index"]) == (data["case_id"], data["seed_index"])
            and receipt["execution"]["runtime_adapter"] == data["adapter"]
            and {name: receipt["execution"][name] for name in request["build"]} == request["build"],
            "the receipt of the run belongs to another execution")
    require(receipt["files"] == {output.name: digest(output)}, "the receipt of the run names another output")


def check_output(project, request, member, path):
    """Check one raw corpus-run file against the request and return it."""
    data = io_corpus.read_seed_file(path)
    policy, identity = request["adapter_policy"], {key: member[key] for key in NO_IDENTITY}
    require(data["case_id"] == request["case"]["case_id"], "the output belongs to another case")
    require(data["seed_index"] == member["seed_index"]
            and {key: data[key] for key in NO_IDENTITY}
            == (NO_IDENTITY if member["philox_key"] is None else identity),
            "the output has another random identity than the manifest declares")
    require(data["candidate_revision"] == request["build"]["revision"], "the output names another candidate revision")
    require(data["is_software_adapter"] is (policy["class"] == SOFTWARE)
            and (policy["backend"] is None
                 or f"backend={policy['backend']} ".lower() in data["adapter"].lower()),
            f"the adapter {data['adapter']!r} violates the declared policy {policy}")
    require(data["execution_path"] in execution_paths(project, request),
            f"unknown execution path: {data['execution_path']!r} for {data['case_id']}")
    return data


def member_receipt(project, request, member, directory):
    """Write the #53 run manifest of one finished process."""
    case, build, reference = request["case"], request["build"], request["case_reference"]
    path = raw_output(request, member, directory)
    data = check_output(project, request, member, path)
    if "route" in request:
        check_canonical_receipt(request, member, directory, data)
    identity = provenance.candidate_build_identity(build["revision"], build["executable_sha256"])
    execution = provenance.build_execution_record(
        role="candidate", case=case, realization=expected_realization(member),
        candidate_revision=build["revision"], candidate_build=identity,
        candidate_executable_sha256=build["executable_sha256"], runtime_adapter=data["adapter"],
        inputs_sha256=consumed_inputs(project, request) | evidence_inputs(project, request, member, directory.parents[1]),
        outputs_sha256={path.relative_to(directory).as_posix(): digest(path)
                        for path in member_outputs(request, member, directory)},
        candidate_route=request.get("route"))
    receipt = provenance.create_run_manifest(
        cases=[case], candidate={"revision": build["revision"], "worktree_dirty": False,
                                 "executable_sha256": build["executable_sha256"], "build": identity},
        oracle={"kind": reference["oracle_kind"], "pinned_commit": reference["pinned_commit"],
                "executable_sha256": None, "execution_profile": reference["execution_profile"]},
        runtime={"adapter": data["adapter"]}, executions=[execution],
        notes=["Candidate-only run. The oracle entry names the release that the case manifest is bound to; "
               "no original was executed or compared."])
    receipt["execution_receipt"] = {
        "exit_code": 0, "arguments": member_arguments(request, member),
        "adapter_environment": adapter_environment(request["adapter_policy"]),
        **execution_facts(project, request, data)}
    write_json(directory / "run_manifest.json", receipt)


def expected_realization(member):
    """The realization that identifies this member; the repetition of an ensemble is no part of it."""
    return {**{key: member[key] for key in ("seed_index", "philox_key", "philox_counter")},
            "seed_file": f"{member['member_id']}.json"}


def execution_facts(project, request, data):
    """What the runner reports about its route; the raw output is the source."""
    return {"execution_path": data["execution_path"],
            "qualification": execution_paths(project, request)[data["execution_path"]],
            "is_software_adapter": data["is_software_adapter"],
            "logical_particle_rng_addressing": data.get("logical_particle_rng_addressing")}


def check_receipt(request, member, receipt):
    """Check one #53 run manifest against the request, without reading other files."""
    provenance.verify_manifest_integrity(receipt)
    execution, = receipt["executions"]
    record, case, build = receipt["execution_receipt"], request["case"], request["build"]
    derived = provenance.create_run_manifest(
        cases=receipt["cases"], candidate=receipt["candidate"], oracle=receipt["oracle"],
        runtime=receipt["runtime"], executions=receipt["executions"])["attribution"]
    require(receipt["attribution"]["missing"] == derived["missing"]
            and {gap["name"] for gap in derived["missing"]} == ORACLE_GAPS,
            "incomplete candidate attribution in the run manifest")
    require(execution["role"] == "candidate" and receipt["cases"] == [case]
            and execution["case_manifest_sha256"] == case["case_manifest_sha256"],
            "the run manifest belongs to another case")
    require(execution["realization"] == expected_realization(member), "the run manifest records another realization")
    require(execution["candidate_build"] == provenance.candidate_build_identity(
        build["revision"], build["executable_sha256"])
        and execution["candidate_revision"] == build["revision"]
        and execution["candidate_executable_sha256"] == build["executable_sha256"],
        "the run manifest names another candidate build")
    require(set(execution["outputs_sha256"]) == {path.as_posix() for path in member_outputs(request, member, Path())},
            "the run manifest names another output")
    require(execution.get("candidate_route") == request.get("route"), "the run manifest names another route")
    require(record["exit_code"] == 0 and record["arguments"] == member_arguments(request, member)
            and record["adapter_environment"] == adapter_environment(request["adapter_policy"]),
            "the run manifest records another process")
    return execution


def verify_member(project, request, member, directory):
    """Verify one finished realization from its files and return its receipt."""
    path = directory / "run_manifest.json"
    receipt = json.loads(path.read_bytes())
    execution = check_receipt(request, member, receipt)
    output, ensemble = raw_output(request, member, directory), directory.parents[1]
    require({entry for entry in directory.rglob("*") if not entry.is_dir()} == {path, *member_outputs(request, member, directory)},
            "the member directory holds other files than its receipt and output")
    expected = consumed_inputs(project, request) | evidence_inputs(project, request, member, ensemble)
    inputs = execution["inputs_sha256"]
    index = pbl_history.INDEX
    if inputs.get(index) == expected[index]:
        require(inputs == expected, "changed input after execution")
        provenance.verify_run_manifest(path, search_roots=[directory, project, ensemble], expected_document=receipt)
    else:
        committed_index = pbl_history.historical_index(project, inputs.get(index))
        expected[index] = provenance.hash_bytes(committed_index)
        require(inputs == expected, "changed input after execution")
        provenance.verify_manifest_integrity(receipt)
        # Input paths were rehashed above, so only the outputs are left.
        require(execution["outputs_sha256"] == {
            path.relative_to(directory).as_posix(): digest(path) for path in member_outputs(request, member, directory)
        }, "historical member output hash mismatch")
    data = check_output(project, request, member, output)
    if "route" in request:
        check_canonical_receipt(request, member, directory, data)
        if request["evidence"] is not None:
            paths = field_evidence.bound_paths(record_path(ensemble / EVIDENCE_FOLDER, request, member))
            evidence = field_evidence.read_receipt(paths["field_evidence.candidate_receipt"])
            canonical_route.require_same_run(evidence, execution)
    require(execution["runtime_adapter"] == receipt["runtime"]["adapter"] == data["adapter"]
            and execution_facts(project, request, data).items() <= receipt["execution_receipt"].items(),
            "the run manifest contradicts the output")
    return receipt


def shared_inputs(execution):
    """Inputs without the evidence, which each member has for itself."""
    return {name: value for name, value in execution["inputs_sha256"].items() if not is_evidence(name)}


def shared_identity(receipt):
    """Everything that must be equal in all members: only the realization may differ."""
    execution, record = receipt["executions"][0], receipt["execution_receipt"]
    return {"candidate build": execution["candidate_build"], "adapter": execution["runtime_adapter"],
            "adapter policy": record["adapter_environment"], "consumed inputs": shared_inputs(execution),
            "route": execution.get("candidate_route"),
            "execution path": record["execution_path"],
            "particle addressing": record["logical_particle_rng_addressing"]}


# --- Index -------------------------------------------------------------------------------


def execution_summary(request, receipts):
    """Name the route, adapter and input set of the ensemble; the receipts hold the details."""
    if not receipts:
        return None
    receipt = next(iter(receipts.values()))[0]
    execution, record = receipt["executions"][0], receipt["execution_receipt"]
    return {"adapter": execution["runtime_adapter"], "evidence": EVIDENCE[request["adapter_policy"]["class"]],
            "execution_path": record["execution_path"], "qualification": record["qualification"],
            "inputs_identity_sha256": provenance.hash_bytes(provenance.canonical_json(shared_inputs(execution)))}


def check_index(project, index):
    """Check an index as a document: schema, identity, exact request and completeness."""
    def resolve(request):
        selection = request["selection"]
        return resolve_request(project, request["case"]["case_id"], adapter_policy=request["adapter_policy"],
                               build=request["build"],
                               leading=None if selection["kind"] == "declared" else selection["count"],
                               identity=request.get("route", {}).get("build"), evidence=request.get("evidence"))
    version = index["schema"]["version"]
    require(type(version) is int and version == index_version(index["request"]),
            f"{version!r} is not the version of an index with this request")
    check_index_document(project, index, f"schemas/candidate-ensemble-index-v{version}.schema.json", resolve)


def ensembles(project, request):
    return corpus_root(project) / "candidate-ensembles" / request["case"]["case_id"]


def load_complete_ensemble(index_path, project=ROOT, *, allow_leading_subset=False):
    """Return the verified members of a complete ensemble; the entry point of #58 and #60.

    Every run manifest, output, consumed input and the executable are checked again. A complete
    leading subset is not the ensemble that the case declares and needs explicit consent. Any
    gap or change raises ``EnsembleError``.
    """
    index_path = Path(index_path).resolve()
    try:
        index = json.loads(index_path.read_bytes())
        check_index(project, index)
        request, ensemble = index["request"], index_path.parent
        require(allow_leading_subset or request["selection"]["kind"] == "declared",
                f"only {request['selection']['count']} of {request['selection']['declared_count']} "
                "declared members were requested")
        require(ensemble.parent == ensembles(project, request).resolve() and ensemble.name == index["ensemble_name"],
                "the index is outside the directory of its ensemble")
        require(json.loads((ensemble / "request.json").read_bytes()) == request, "the recorded request changed")
        require(digest(ensemble / "bin" / EXECUTABLE) == request["build"]["executable_sha256"],
                "the candidate executable changed")
        members, receipts = [], {}
        for requested, entry in zip(request["members"], index["members"]):
            member_id, directory = entry["member_id"], ensemble / "members" / entry["member_id"]
            require(entry["run_directory"] == directory.relative_to(corpus_root(project)).as_posix(),
                    f"{member_id}: the index names a foreign run directory")
            manifest = directory / "run_manifest.json"
            receipt = verify_member(project, request, requested, directory)
            require((digest(manifest), receipt["run_id"], receipt["executions"][0]["execution_id"])
                    == (entry["run_manifest_sha256"], entry["run_id"], entry["execution_id"]),
                    f"{member_id}: the run manifest differs from the index")
            require(digest(ensemble / "logs" / f"{member_id}.log") == entry["log_sha256"],
                    f"{member_id}: the runner log changed")
            receipts[member_id] = (receipt, entry["run_directory"])
            members.append({**requested, "execution_id": entry["execution_id"], "run_id": entry["run_id"],
                            "run_manifest": manifest, "raw": raw_output(request, requested, directory),
                            "search_root": directory, "receipt": receipt})
        problems = member_problems(receipts, shared_identity)
        require(not problems, f"inconsistent members: {problems}")
        require(index["execution"] == execution_summary(request, receipts), "the index names another execution")
    except EnsembleError:
        raise
    except RECEIPT_ERRORS as error:
        raise EnsembleError(f"{index_path}: {type(error).__name__}: {error}") from error
    return index, members


# --- Execution ---------------------------------------------------------------------------


def member_arguments(request, member):
    """The corpus-run selection of one member; the runner derives the identity itself."""
    return ["--case", request["case"]["case_id"], "--seed-index", str(member["seed_index"])]


def execute_member(project, request, member, directory, log):
    """Run one realization in the existing corpus runner; its output is the member log."""
    environment = {name: value for name, value in os.environ.items()
                   if name not in (SOFTWARE_VARIABLE, SOFTWARE_ALIAS, BACKEND_VARIABLE)}
    environment.update(adapter_environment(request["adapter_policy"]))
    executable = directory.parents[1] / "bin" / EXECUTABLE
    with log.open("xb") as stream:
        return subprocess.run([str(executable), *member_arguments(request, member), "--out-dir", str(directory)],
                              cwd=project, env=environment, stdout=stream, stderr=subprocess.STDOUT).returncode


def finish_member(project, request, member, directory, log, exit_code):
    """Turn one execution into its index entry; a failed member stays visible."""
    entry = {"member_id": member["member_id"], "state": "FAILED",
             "run_directory": directory.relative_to(corpus_root(project)).as_posix(),
             "run_manifest_sha256": None, "run_id": None, "execution_id": None,
             "log_sha256": digest(log), "failure": None}
    try:
        require(exit_code == 0, f"corpus-run exited with {exit_code}")
        build = request["build"]
        require(candidate_revision(project) == (build["revision"], False),
                "the candidate checkout changed during the ensemble")
        require(digest(directory.parents[1] / "bin" / EXECUTABLE) == build["executable_sha256"],
                "the candidate executable changed during the ensemble")
        member_receipt(project, request, member, directory)
        receipt = verify_member(project, request, member, directory)
    except RECEIPT_ERRORS as error:
        entry["failure"] = f"{type(error).__name__}: {error}"
        return entry, None
    entry.update(state="COMPLETED", run_manifest_sha256=digest(directory / "run_manifest.json"),
                 run_id=receipt["run_id"], execution_id=receipt["executions"][0]["execution_id"])
    return entry, receipt


def run_ensemble(project, request, executable, name=None, execute=execute_member, evidence=None):
    """Execute every requested member once and publish the index. ``evidence`` is the folder that the request describes.

    All members run one private copy of the executable, so a later build cannot replace it.
    """
    ensemble = new_directory(ensembles(project, request), name)
    (ensemble / "bin").mkdir()
    (ensemble / "members").mkdir()
    shutil.copy2(executable, ensemble / "bin" / EXECUTABLE)
    require(digest(ensemble / "bin" / EXECUTABLE) == request["build"]["executable_sha256"],
            "the executable is not the declared candidate build")
    if request.get("evidence") is not None:
        copy_evidence(evidence, request, ensemble)

    def start(member, log):
        directory = ensemble / "members" / member["member_id"]
        directory.mkdir()
        return execute(project, request, member, directory, log)

    def finish(member, log, exit_code):
        return finish_member(project, request, member, ensemble / "members" / member["member_id"], log, exit_code)

    members, receipts = execute_members(ensemble, request, start, finish)
    index = finish_index({"schema": {"id": SCHEMA_ID, "version": index_version(request)}, "ensemble_name": ensemble.name, "request": request,
                          "execution": execution_summary(request, receipts), "members": members,
                          "problems": member_problems(receipts, shared_identity)})
    write_json(ensemble / INDEX_NAME, index)
    return ensemble / INDEX_NAME, index


# --- Characterization --------------------------------------------------------------------


def particle_evidence(member):
    return evaluate_case.seed_evidence(member["raw"], io_corpus.read_seed_file(member["raw"]))


def compare_members(members):
    """Apply the exact-repeat rule of INV-DETERMINISTIC-REPEAT: one identity repeats bit by bit.

    Different identities must differ. That shows separate realizations, not independence.
    """
    evidence = {member["member_id"]: particle_evidence(member) for member in members}
    pairs = {True: [], False: []}
    for left, right in combinations(members, 2):
        same = all(left[key] == right[key] for key in NO_IDENTITY)
        names = [left["member_id"], right["member_id"]]
        pairs[same].append({"members": names,
                            "first_difference": invariants._first_difference(*(evidence[name] for name in names))})
    return {"repeated_identity_pairs": pairs[True],
            "distinct_identity_pairs": {
                "compared": len(pairs[False]),
                "indistinguishable": [pair["members"] for pair in pairs[False] if pair["first_difference"] is None]}}


def member_report(project, request, member):
    """The evaluation report of one member alone, with its #54 gate and #55 metric records."""
    arguments = evaluate_case.build_parser().parse_args([
        "--case", "corpus-seeds", "--candidate-seeds", str(member["raw"]),
        "--case-def", str(project / request["case"]["manifest_path"]),
        "--run-manifest", str(member["run_manifest"]), "--output", os.devnull])
    return evaluate_case.run_corpus_seeds(arguments, evaluate_case.load_oracle_manifest(arguments.oracle_manifest))


def evaluate_member(project, request, member):
    """Pass one member alone through the evaluation command and summarize the result."""
    report = member_report(project, request, member)
    realization, = report["deterministic_invariants"]["realizations"]
    return {"member_id": member["member_id"], "overall_status": report["overall_status"],
            "status_detail": report["status_detail"],
            "bound_execution_id": (realization["execution_identity"] or {}).get("execution_id"),
            "invariants": {record["invariant_id"]: record["verdict"] for record in realization["invariants"]},
            "metric_records": dict(Counter(record["status"] for record in report["distributional_metrics"]["records"]))}


def member_is_consumable(member, evaluation):
    """#54 binds the output to this execution, finds no violation, and #55 extracts metrics."""
    verdicts = evaluation["invariants"]
    return (evaluation["bound_execution_id"] == member["execution_id"]
            and verdicts["INV-PROVENANCE-BINDING"] == "PASS"
            and not {"FAIL", "INTEGRITY_ERROR"} & {evaluation["overall_status"], *verdicts.values()}
            and evaluation["metric_records"].get("COMPUTED", 0) > 0)


def characterize(index_path, project=ROOT):
    """Show repeats, distinct output and single-member consumption of a complete ensemble."""
    index, members = load_complete_ensemble(index_path, project, allow_leading_subset=True)
    comparison = compare_members(members)
    evaluations = [evaluate_member(project, index["request"], member) for member in members]
    passed = (all(pair["first_difference"] is None for pair in comparison["repeated_identity_pairs"])
              and not comparison["distinct_identity_pairs"]["indistinguishable"]
              and all(map(member_is_consumable, members, evaluations)))
    report = {"schema": "flexpart-gpu.candidate-ensemble-characterization.v1", "ensemble_id": index["ensemble_id"],
              "index_sha256": digest(index_path), "case_id": index["request"]["case"]["case_id"],
              "state": "CHARACTERIZED" if passed else "FAILED", "execution": index["execution"], **comparison,
              "member_evaluation": evaluations, "scientific_verdict": SCIENTIFIC_VERDICT}
    write_json(Path(index_path).parent / CHARACTERIZATION_NAME, report)
    return report


def compare_ensembles(index_path, repeated_path, project=ROOT):
    """Compare two executions of one request on one adapter, member by member.

    The #53 execution identity contains the output hash, so an exact repeat has the same one.
    """
    require(Path(index_path).resolve() != Path(repeated_path).resolve(), "an ensemble is no repetition of itself")
    (first, left), (second, right) = (
        load_complete_ensemble(path, project, allow_leading_subset=True) for path in (index_path, repeated_path))
    for name in ("request", "execution"):
        require(first[name] == second[name], f"the ensembles differ in their {name}; this is no repetition")
    rows = [{"member_id": member["member_id"], "execution_id": member["execution_id"],
             "repeated_execution_id": repeated["execution_id"],
             "first_difference": invariants._first_difference(particle_evidence(member), particle_evidence(repeated))}
            for member, repeated in zip(left, right)]
    passed = all(row["first_difference"] is None and row["execution_id"] == row["repeated_execution_id"]
                 for row in rows)
    report = {"schema": "flexpart-gpu.candidate-ensemble-repetition.v1", "case_id": first["request"]["case"]["case_id"],
              "state": "REPEATED" if passed else "DEVIATED",
              "ensembles": [{"ensemble_name": index["ensemble_name"], "ensemble_id": index["ensemble_id"],
                             "index_sha256": digest(path)}
                            for index, path in ((first, index_path), (second, repeated_path))],
              "execution": first["execution"], "members": rows, "scientific_verdict": SCIENTIFIC_VERDICT}
    write_json(Path(repeated_path).parent / f"repetition-of.{first['ensemble_name']}.json", report)
    return report


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="execute every requested realization and write the index")
    run.add_argument("--case", required=True, help="registered FLEXPART 11.2 case, for example WIND-UNI-002-FP112")
    run.add_argument("--adapter", choices=tuple(EVIDENCE), required=True,
                     help="adapter class that every member must use; there is no default")
    run.add_argument("--backend", help="wgpu backend that every member must use, for example vulkan")
    run.add_argument("--leading", type=int, metavar="N", help="run only the first N declared realizations")
    run.add_argument("--evidence", type=Path, metavar="FOLDER",
                     help="input evidence of every member of a revised PBL case, which a scored comparison needs")
    run.add_argument("--name", help="name of the new ensemble directory (default: a unique name)")
    commands.add_parser("verify", help="check a complete ensemble again").add_argument("index", type=Path)
    commands.add_parser("characterize", help="compare the members and evaluate each one alone").add_argument(
        "index", type=Path)
    compare = commands.add_parser("compare", help="compare two executions of the same request")
    compare.add_argument("index", type=Path)
    compare.add_argument("repeated", type=Path)
    options = parser.parse_args(arguments)
    try:
        if options.command == "run":
            is_canonical = canonical_route.is_registered(options.case)
            executable, build, identity = candidate_build(ROOT, is_canonical)
            selected = {"leading": options.leading, "build": build,
                        "adapter_policy": {"class": options.adapter, "backend": options.backend}}
            if is_canonical:
                selected["identity"] = identity
            request = resolve_request(ROOT, options.case, **selected)
            if options.evidence is not None:
                require(is_canonical, f"{options.case}: input evidence belongs to the canonical route")
                request = resolve_request(ROOT, options.case, **selected, evidence=describe_evidence(options.evidence, request))
            path, index = run_ensemble(ROOT, request, executable, options.name, evidence=options.evidence)
            print(json.dumps({"state": index["state"], "ensemble_id": index["ensemble_id"],
                              "selection": request["selection"], "counts": index["counts"],
                              "execution": index["execution"], "problems": index["problems"],
                              "index": path.as_posix()}))
            return 0 if index["state"] == "COMPLETE" else 1
        if options.command == "verify":
            index, _ = load_complete_ensemble(options.index, allow_leading_subset=True)
            print(json.dumps({"state": index["state"], "ensemble_id": index["ensemble_id"],
                              "selection": index["request"]["selection"], "counts": index["counts"]}))
            return 0
        if options.command == "characterize":
            report, passed = characterize(options.index), "CHARACTERIZED"
        else:
            report, passed = compare_ensembles(options.index, options.repeated), "REPEATED"
        print(json.dumps({key: report[key] for key in ("schema", "case_id", "state")}))
        return 0 if report["state"] == passed else 1
    except (*RECEIPT_ERRORS, subprocess.CalledProcessError) as error:
        print(f"CANDIDATE_ENSEMBLE_REJECTED: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
