#!/usr/bin/env python3
"""Record the exact oracle environment and hashed inputs/outputs of a run.

This is provenance, not a scientific validation verdict. Missing artifacts or
an unpinned/modified FLEXPART checkout are errors.
"""

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT / "provenance"))

import run_provenance as provenance

from oracle_build_cache import atomic_json
import oracle_release_build as release
from oracle_ci_images import lock_path, locked_image
from corpus import corpus_selection, revised_oracle_admission
from oracle_environment import committed_build, require_committed_products, require_environment_build
from oracle_reference import release_pin, require_run_reference, resolve_reference
import oracle_seedable_release as seedable


def command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


def digest(path):
    sha = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def artifacts(paths):
    result = {}
    for name in paths:
        path = Path(name)
        files = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
        if not files or any(not p.is_file() for p in files):
            raise ValueError(f"missing or empty artifact path: {path}")
        for file in files:
            result[str(file.resolve())] = digest(file)
    return result


def git_state(path):
    checkout = Path(path).resolve().as_posix()
    git = ("git", "-c", f"safe.directory={checkout}", "-C", checkout)
    return {
        "commit": command(*git, "rev-parse", "HEAD"),
        "worktree_dirty": bool(command(*git, "status", "--porcelain")),
    }


def meteorology_contract_identity(candidate_checkout):
    """Read the canonical meteorology schema identity from the checked-in fixture.

    The synthetic fixture is validated by the Rust meteorology-contract CI tests
    before this writer runs, so it is the machine-readable bridge to the Rust
    schema constants without duplicating them in Python.
    """
    fixture = Path(candidate_checkout) / "fixtures" / "meteorology" / "synthetic-v1.json"
    if not fixture.is_file():
        raise ValueError(f"canonical meteorology schema fixture is missing: {fixture}")
    try:
        payload = json.loads(fixture.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError("canonical meteorology schema fixture is malformed") from error
    schema = payload.get("schema")
    if not isinstance(schema, dict):
        raise ValueError("canonical meteorology schema identity is missing")
    schema_id = schema.get("id")
    schema_version = schema.get("version")
    if not isinstance(schema_id, str) or not schema_id:
        raise ValueError("canonical meteorology schema id is missing or invalid")
    if not isinstance(schema_version, int) or isinstance(schema_version, bool) or schema_version <= 0:
        raise ValueError("canonical meteorology schema version is missing or invalid")
    return {
        "schema_id": schema_id,
        "schema_version": schema_version,
        "identity_source": str(fixture.resolve()),
        "identity_source_sha256": digest(fixture),
    }


def meteorology_input_provenance(paths, contract):
    """Bind run provenance to the actual canonical meteorology snapshots used.

    Callers that do not consume canonical meteorology leave paths empty; the
    manifest records that explicitly instead of implying that the checked-in
    schema fixture was a runtime input.
    """
    if not paths:
        return {
            "status": "NOT_BOUND_TO_RUN",
            "inputs": {},
        }

    inputs = {}
    for name in paths:
        path = Path(name)
        if not path.is_file():
            raise ValueError(f"canonical meteorology runtime input is missing: {path}")
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"canonical meteorology runtime input is malformed: {path}") from error
        schema = payload.get("schema")
        if not isinstance(schema, dict):
            raise ValueError(f"canonical meteorology runtime input lacks schema identity: {path}")
        if (schema.get("id") != contract["schema_id"]
                or schema.get("version") != contract["schema_version"]):
            raise ValueError(f"canonical meteorology runtime input schema mismatch: {path}")
        inputs[str(path.resolve())] = {
            "sha256": digest(path),
            "schema_id": schema["id"],
            "schema_version": schema["version"],
        }

    return {
        "status": "BOUND_TO_CANONICAL_INPUTS",
        "inputs": inputs,
    }


def adapter_line(path):
    with open(path, encoding="utf-8", errors="replace") as source:
        matches = [line.strip() for line in source
                   if "wgpu adapter:" in line or
                   "wgpu adapter (software fallback requested):" in line]
    if len(matches) != 1:
        raise ValueError("candidate log lacks one unambiguous wgpu adapter record")
    return matches[0]


def validate_runtime_profile(manifest_path, environment):
    reference = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    profile = reference.get("execution_profile", {})
    toolchain = reference.get("environment", {}).get("id")
    expected_id = f"flexpart-{reference.get('version')}-single-thread" + (
        f".{toolchain}" if toolchain else "")
    if (profile.get("id") != expected_id
            or profile.get("version") != 1):
        raise ValueError("missing or unsupported oracle execution profile")
    expected = profile.get("runtime_environment", {})
    required = {
        "OMP_NUM_THREADS", "OMP_THREAD_LIMIT", "OMP_DYNAMIC", "OMP_NESTED",
        "OMP_MAX_ACTIVE_LEVELS", "OMP_SCHEDULE", "OMP_PROC_BIND", "OMP_WAIT_POLICY",
    }
    if set(expected) != required or any(not isinstance(v, str) or not v for v in expected.values()):
        raise ValueError("incomplete oracle runtime environment contract")
    if expected["OMP_NUM_THREADS"] != "1" or expected["OMP_THREAD_LIMIT"] != "1":
        raise ValueError("canonical oracle profile requires one thread")
    unexpected = sorted(
        key for key in environment
        if key.startswith(("OMP_", "GOMP_", "KMP_")) and key not in expected
    )
    if unexpected:
        raise ValueError(f"uncontracted OpenMP settings: {', '.join(unexpected)}")
    for key, value in expected.items():
        if environment.get(key) != value:
            raise ValueError(f"oracle runtime setting {key}: expected {value!r}, got {environment.get(key)!r}")
    return {
        "status": "RUNTIME_SETTINGS_VERIFIED_ONLY",
        "execution_profile": {"id": profile["id"], "version": profile["version"]},
        "reference_manifest_sha256": digest(manifest_path),
        "runtime_environment": {key: environment[key] for key in sorted(expected)},
    }


def _partition_output_artifacts(
        output_sha256, candidate_artifacts, oracle_artifacts,
        validation_artifacts):
    """Assign every output to one explicit producer root, failing closed.

    Declared paths may name files or directory roots. When roots nest, the
    most-specific matching root owns the file. Equal-specificity matches for
    different roles and outputs outside every declared root are rejected.
    """
    declared = {
        "candidate": candidate_artifacts,
        "oracle": oracle_artifacts,
        "validation": validation_artifacts,
    }
    roots = []
    for role, paths in declared.items():
        for raw in paths:
            root = Path(raw).resolve()
            roots.append((role, root, len(root.parts), str(raw)))
    if output_sha256 and not roots:
        raise ValueError(
            "output artifacts require explicit --candidate-artifact, "
            "--oracle-artifact or --validation-artifact ownership")

    outputs = {role: {} for role in declared}
    matched_roots: set[tuple[str, str]] = set()
    for path, value in output_sha256.items():
        resolved = Path(path).resolve()
        matches = []
        for role, root, specificity, raw in roots:
            try:
                resolved.relative_to(root)
            except ValueError:
                if resolved != root:
                    continue
            matches.append((specificity, role, raw))
        if not matches:
            raise ValueError(
                f"output artifact has no explicit producer ownership: {path}")
        matched_roots.update((role, raw) for _specificity, role, raw in matches)
        most_specific = max(specificity for specificity, _role, _raw in matches)
        owners = {(role, raw) for specificity, role, raw in matches
                  if specificity == most_specific}
        roles = {role for role, _raw in owners}
        if len(roles) != 1:
            raise ValueError(
                f"output artifact matches multiple producer roles: {path}: "
                f"{sorted(roles)}")
        role = roles.pop()
        outputs[role][path] = value

    unmatched = [(role, raw) for role, _root, _specificity, raw in roots
                 if (role, raw) not in matched_roots]
    if unmatched:
        role, raw = unmatched[0]
        raise ValueError(
            f"declared {role} artifact root matches no recorded output: {raw}")
    return outputs["candidate"], outputs["oracle"], outputs["validation"]


def synthetic_case_binding(case_label, input_sha256):
    """Fallback case binding when no versioned case file is supplied.

    Hashes the content of the consumed inputs, not just their path names:
    identical paths with different bytes must not produce the same
    binding.
    """
    return {
        "case_id": case_label,
        "case_manifest_sha256": provenance.hash_bytes(
            provenance.canonical_json(sorted(input_sha256.items()))),
        "case_schema_version": provenance.CASE_SCHEMA_VERSION,
    }


def make_manifest(args):
    reference = json.loads(Path(args.oracle_manifest).read_text(encoding="utf-8"))
    oracle = git_state(args.oracle_checkout)
    if oracle["commit"] != reference["pinned_commit"] or oracle["worktree_dirty"]:
        raise ValueError("oracle checkout is not the pinned unmodified FLEXPART source")
    image = json.loads(command("docker", "image", "inspect", args.image))[0]
    packages = command("docker", "run", "--rm", args.image, "dpkg-query", "-W")
    compiler = command("docker", "run", "--rm", args.image, "gfortran", "--version").splitlines()[0]
    meteorology_contract = meteorology_contract_identity(args.candidate_checkout)
    build = reference["execution_profile"]["build"]
    oracle_profile = {"id": reference["execution_profile"]["id"],
                      "version": reference["execution_profile"]["version"]}
    report = {
        "status": "PROVENANCE_ONLY_NO_PARITY_VERDICT",
        "scenario": args.scenario,
        "oracle": oracle,
        "candidate": git_state(args.candidate_checkout),
        "meteorology_contract": meteorology_contract,
        "meteorology_input": meteorology_input_provenance(
            args.meteorology_input, meteorology_contract),
        "container": {
            "image": args.image,
            "image_id": image["Id"],
            "ubuntu_snapshot": image.get("Config", {}).get("Labels", {}).get(
                "org.opencontainers.image.ubuntu.snapshot"),
            "packages": packages.splitlines(),
        },
        "compiler": {"version": compiler,
                     "make_arguments": build["make_arguments"],
                     "makefile_sha256": digest(Path(args.oracle_checkout) / build["makefile"])},
        "random_seed": args.seed,
        "random_seed_note": ("candidate seed is not exposed by this runner"
                             if args.seed is None else None),
        "input_sha256": artifacts(args.input),
        "output_sha256": artifacts(args.artifact),
        "oracle_executable_sha256": digest(args.oracle_executable),
        "candidate_executable_sha256": (digest(args.candidate_executable)
                                        if args.candidate_executable else None),
        "adapter": adapter_line(args.candidate_log),
    }
    # --- Issue #53 authoritative v1 overlay --------------------------------
    # Legacy keys above are preserved for compatibility; the v1 envelope
    # below is the authoritative path. Oracle kind reuses the #50
    # vocabulary and is never collapsed into a generic identity.
    oracle_exe_sha = report["oracle_executable_sha256"]
    candidate_exe_sha = report["candidate_executable_sha256"]
    candidate_state = report["candidate"]
    case_label = args.case or args.scenario
    if args.case_manifest:
        case_binding = provenance.case_manifest_identity(args.case_manifest)
        if case_binding["case_id"] != case_label:
            raise ValueError(
                f"case manifest declares {case_binding['case_id']}, "
                f"expected {case_label}")
        v1_cases = [case_binding]
    else:
        v1_cases = [{
            "case_id": case_label,
            "case_manifest_sha256": "0" * 64,
            "case_schema_version": provenance.CASE_SCHEMA_VERSION,
            "manifest_path": "",
        }]
    realization: dict = {}
    if args.seed is not None:
        realization["candidate_seed"] = args.seed
    candidate_build = provenance.candidate_build_identity(
        candidate_state.get("commit"), candidate_exe_sha)
    has_case_binding = v1_cases[0]["case_manifest_sha256"] != "0" * 64
    effective_case = v1_cases[0] if has_case_binding else synthetic_case_binding(
        case_label, report["input_sha256"])
    candidate_outputs, oracle_outputs, validation_outputs = _partition_output_artifacts(
        report["output_sha256"], args.candidate_artifact,
        args.oracle_artifact, args.validation_artifact)
    candidate_execution = provenance.build_execution_record(
        role="candidate",
        case=effective_case,
        realization=dict(realization),
        candidate_revision=candidate_state.get("commit"),
        candidate_build=candidate_build,
        candidate_executable_sha256=candidate_exe_sha,
        oracle_kind=provenance.ORACLE_PRISTINE,
        oracle_revision=reference.get("pinned_commit"),
        oracle_executable_sha256=oracle_exe_sha,
        oracle_profile=dict(oracle_profile),
        runtime_adapter=report["adapter"],
        inputs_sha256=dict(report["input_sha256"]),
        outputs_sha256=candidate_outputs,
    )
    oracle_execution = provenance.build_execution_record(
        role="oracle",
        case=effective_case,
        realization={},
        candidate_revision=candidate_state.get("commit"),
        candidate_build=candidate_build,
        candidate_executable_sha256=candidate_exe_sha,
        oracle_kind=provenance.ORACLE_PRISTINE,
        oracle_revision=reference.get("pinned_commit"),
        oracle_executable_sha256=oracle_exe_sha,
        oracle_profile=dict(oracle_profile),
        runtime_adapter=None,
        cpu_runtime=oracle_profile["id"],
        inputs_sha256=dict(report["input_sha256"]),
        outputs_sha256=oracle_outputs,
    )
    validation_execution = provenance.build_execution_record(
        role="validation",
        case=effective_case,
        realization=dict(realization),
        candidate_revision=candidate_state.get("commit"),
        candidate_build=candidate_build,
        candidate_executable_sha256=candidate_exe_sha,
        oracle_kind=provenance.ORACLE_PRISTINE,
        oracle_revision=reference.get("pinned_commit"),
        oracle_executable_sha256=oracle_exe_sha,
        oracle_profile=dict(oracle_profile),
        runtime_adapter="validation-provenance-writer-v1",
        inputs_sha256=dict(report["input_sha256"]),
        outputs_sha256=validation_outputs,
    ) if validation_outputs else None
    # Without an explicit --case-manifest the case binding is a placeholder
    # and the manifest must stay PARTIAL with a machine-readable gap.
    v1_notes = ["v1 authoritative provenance overlay (issue #53); "
                "legacy top-level keys preserved for compatibility."]
    if v1_cases[0]["case_manifest_sha256"] == "0" * 64:
        v1_notes.append("case-manifest hash is a placeholder; pass "
                        "--case-manifest for VERIFIED case binding")
    v1_manifest = provenance.create_run_manifest(
        cases=v1_cases if v1_cases[0]["case_manifest_sha256"] != "0" * 64
        else [{"case_id": case_label,
               "case_manifest_sha256": candidate_execution["case_manifest_sha256"],
               "case_schema_version": provenance.CASE_SCHEMA_VERSION,
               "manifest_path": args.case_manifest or ""}],
        candidate={
            "revision": candidate_state.get("commit", "unknown"),
            "worktree_dirty": candidate_state.get("worktree_dirty"),
            "executable_sha256": candidate_exe_sha,
            "build": candidate_build,
        },
        oracle={
            "kind": provenance.ORACLE_PRISTINE,
            "pinned_commit": reference.get("pinned_commit", ""),
            "worktree_dirty": oracle.get("worktree_dirty"),
            "executable_sha256": oracle_exe_sha,
            "execution_profile": dict(oracle_profile),
            "strategy": None,
            "requested_identity": None,
            "patch_sha256": None,
        },
        runtime={"adapter": report["adapter"],
                 "cpu_runtime": oracle_profile["id"]},
        executions=[candidate_execution, oracle_execution] +
        ([validation_execution] if validation_execution else []),
        base="target/etex" if case_label.startswith("ETEX") else "target/corpus",
        notes=v1_notes,
    )
    # A placeholder case binding can never be VERIFIED: surface the gap
    # machine-readably instead of promoting partial attribution.
    if not args.case_manifest:
        v1_manifest["attribution"]["state"] = provenance.ATTRIBUTION_PARTIAL
        v1_manifest["attribution"]["missing"].append({
            "name": "case.case_manifest_sha256",
            "reason": "no --case-manifest supplied; case binding is unverified",
        })
    for key, value in v1_manifest.items():
        report[key] = value
    return report


def tree_hashes(directory):
    return {path.relative_to(directory).as_posix(): digest(path)
            for path in sorted(directory.rglob("*")) if path.is_file()}


def release_container(image, mounts, workdir, command, environment=None):
    argv = ["docker", "run", "--rm", "--network", "none", "--workdir", workdir]
    if hasattr(os, "getuid"):
        argv += ["--user", f"{os.getuid()}:{os.getgid()}"]
    for path, target, readonly in mounts:
        argv += ["--mount", release.bind(path, target, readonly=readonly)]
    for key, value in (environment or {}).items():
        argv += ["--env", f"{key}={value}"]
    return argv + [image, *command]


def qualified_meteo(project, fixture, image, environment=None):
    """Reuse the existing synthetic weather generator and its exact inputs.

    An additive environment has its own cache: equal weather from a second image
    would make the content lookup of the retained originals ambiguous.
    """
    args_file = fixture / "METEO_ARGS.txt"
    arguments = shlex.split(args_file.read_text())
    profile = project / arguments[arguments.index("--profile") + 1]
    generator = project / json.loads(profile.read_bytes())["generator_path"]
    writer = project / "scripts/generate_synthetic_grib.py"  # the v2 generator uses its message writer
    inputs = {path.relative_to(project).as_posix(): digest(path)
              for path in {generator, writer, args_file, profile}}
    key = hashlib.sha256(json.dumps([image, inputs], sort_keys=True).encode()).hexdigest()
    directory = release.shared_cache(project) / f"meteo-{environment}" / key
    with release.publication_lock(directory.with_suffix(".lock")):
        receipt = directory / "meteo.json"
        if not directory.exists():
            with tempfile.TemporaryDirectory(dir=directory.parent, prefix=".meteo-") as stage:
                staged = Path(stage) / "meteo"
                staged.mkdir()
                subprocess.run(release_container(image, [
                    (project, "/workspace/flexpart-gpu", True), (staged, "/meteo", False),
                ], "/workspace/flexpart-gpu", ["python3", f"/workspace/flexpart-gpu/{generator.relative_to(project).as_posix()}",
                                             "--output-dir", "/meteo", *arguments]), check=True)
                payload = tree_hashes(staged)
                if "AVAILABLE" not in payload or len(payload) < 2:
                    raise ValueError("synthetic meteorology output is incomplete")
                atomic_json(staged / receipt.name, {"inputs": inputs, "weather": payload})
                staged.rename(directory)
        record = json.loads(receipt.read_bytes())
        payload = tree_hashes(directory)
        del payload[receipt.name]
        if record != {"inputs": inputs, "weather": payload} or "AVAILABLE" not in payload or len(payload) < 2:
            raise ValueError(f"shared synthetic meteorology is incomplete or modified: {directory}")
    return directory, inputs


STOCHASTIC_ADMISSIONS = Path("docs/corpus-stochastic-admissions-11.2-v1.json")


def require_seedable_case(project, case, selection):
    """Admit only input-locked cases under the unchanged #323 instrument."""
    seedable.contract(project, selection)
    if case == "WIND-UNI-002":
        return None
    index = json.loads((project / corpus_selection.INDEX).read_bytes())
    if "superseded_cases" in index:
        corpus_selection.reject_superseded(index, case)
    if case in index.get("superseded_cases", {}).values():
        revision = corpus_selection.oracle_case_revision(project, index, case, selection.version)
        return revised_oracle_admission.read_admission(project, revision, selection)
    admission_path = project / STOCHASTIC_ADMISSIONS
    admissions = json.loads(admission_path.read_bytes())
    entry = admissions["cases"].get(case)
    if (admissions["schema"] != "flexpart-gpu.corpus-stochastic-admissions.v1"
            or admissions["contract_sha256"] != digest(project / seedable.CONTRACT)
            or not entry or not entry["decision"]
            or entry["case_manifest_sha256"] != digest(project / f"fixtures/corpus/cases/{case}.json")
            or entry["fixture_sha256"] != tree_hashes(project / f"fixtures/corpus/fortran/{case}")):
        raise ValueError("seedable 11.2 instrument case is not qualified")
    return None


ENVIRONMENT_ADMISSION = "docs/corpus-stochastic-environment-admission-11.2-v1.json"
# Each instrument version has its own admission and the issue that qualified it.
ENVIRONMENT_ADMISSIONS = {
    1: (ENVIRONMENT_ADMISSION, 360),
    2: ("docs/corpus-stochastic-environment-admission-11.2-v2.json", 444),
}


def require_instrument_environment(project, selection, metadata=None, build=None, instrument=None, version=1):
    """Bind the selected instrument to its pristine parent and explicit environment admission."""
    _, patch = seedable.contract(project, selection, version)
    contract_path = project / seedable.INSTRUMENTS[version].contract
    admission_path, issue = ENVIRONMENT_ADMISSIONS[version]
    if build is not None:
        require_environment_build(selection, build)
        require_committed_products(selection, build)
    if instrument is not None:
        identity = instrument["identity"]
        if (identity["pristine_build_sha256"] != digest(metadata)
                or identity["pristine_executable_sha256"] != build["oracle_executable_sha256"]
                or identity["docker_image_id"] != build["identity"]["docker_image_id"]
                or identity["contract_sha256"] != digest(contract_path)
                or identity["patch_sha256"] != digest(patch)):
            raise ValueError("seedable instrument belongs to another parent build or contract")
    admission = json.loads((project / admission_path).read_bytes())
    expected = {
        "schema": "flexpart-gpu.oracle-seedable-environment-admission.v1",
        "environment": selection.environment,
        "environment_manifest_sha256": selection.manifest_sha256,
        "contract_sha256": digest(contract_path),
        "patch_sha256": digest(patch),
        "qualification_issue": issue,
    }
    if build is not None:
        expected["pristine_executable_sha256"] = build["oracle_executable_sha256"]
    if instrument is not None:
        expected["instrument_executable_sha256"] = instrument["oracle_executable_sha256"]
    # The admission names the committed receipt; a rebuild must equal its products.
    if (any(admission.get(key) != value for key, value in expected.items())
            or admission["pristine_build_sha256"] != digest(committed_build(selection.environment))):
        raise ValueError("seedable instrument is not qualified for this environment or build")


# The ETEX release has its own options and needs instrument version 2 (#444).
ETEX_CASE = "ETEX-MINI-013"
ETEX_FIXTURE = "fixtures/etex/mini/config"
ETEX_INSTRUMENT = 2


def etex_oracle_seed(project, selection):
    """Return the oracle identity that the #444 admission allows for the ETEX successor."""
    sys.path.insert(0, str(REPO_ROOT / "etex"))
    import seed_qualification

    record = json.loads(seed_qualification.CAMPAIGNS[ETEX_INSTRUMENT][1].read_bytes())
    if (seed_qualification.record_version(record) != ETEX_INSTRUMENT or record["decision"] != "ADMITTED"
            or record["uncontrolled_consumers"]):
        raise ValueError("the ETEX release is not admitted for the seed instrument")
    seed_qualification.check_record(record)
    contract, _ = seedable.contract(project, selection, ETEX_INSTRUMENT)
    return {"kind": provenance.ORACLE_SEEDABLE,
            "strategy": {"strategy": contract["strategy"], "version": ETEX_INSTRUMENT,
                         "contract_path": seedable.INSTRUMENTS[ETEX_INSTRUMENT].contract},
            "seed": contract["repeatability_identity"], "repetitions": contract["repeatability_repetitions"],
            "mode": "requested_identity"}


def require_successor_case(project, case, fixture_case, selection):
    """Bind the versioned case to the existing, unchanged physical inputs."""
    if case == fixture_case:
        return
    index = json.loads((project / "fixtures/corpus/corpus.json").read_bytes())
    registered = [entry for entry in index["reference_successors"] if entry["id"] == case]
    expected = {"id": case, "predecessor": fixture_case, "reference": selection.version,
                "manifest": f"fixtures/corpus/cases/{case}.json",
                "fixture": ETEX_FIXTURE if fixture_case == ETEX_CASE else f"fixtures/corpus/fortran/{fixture_case}"}
    if registered != [expected]:
        raise ValueError("unregistered or ambiguous reference successor")
    predecessor = json.loads((project / f"fixtures/corpus/cases/{fixture_case}.json").read_bytes())
    successor = json.loads((project / expected["manifest"]).read_bytes())
    # Case files name the release manifest that every environment derives from.
    base = release_pin(root=project)
    manifest = base.manifest_path
    if selection.environment:
        declared = json.loads(selection.manifest_path.read_bytes())["base_manifest"]
        if declared != {"path": manifest.relative_to(project).as_posix(), "sha256": base.manifest_sha256}:
            raise ValueError("successor environment has a foreign base manifest")
    profile = json.loads(manifest.read_bytes())["execution_profile"]
    if fixture_case == ETEX_CASE:
        # The predecessor text names the retired release. The notes state the resolved native
        # facts, which the reference check derives from the output; all other fields are bound here.
        predecessor = json.loads(json.dumps(predecessor).replace("FLEXPART 11.1", f"FLEXPART {selection.version}"))
        predecessor["notes"] = successor["notes"]
    predecessor["case_id"] = case
    predecessor["execution_profile"] = {"id": profile["id"], "version": profile["version"],
                                         "manifest_path": manifest.relative_to(project).as_posix()}
    if fixture_case == ETEX_CASE:
        predecessor["stochastic"]["oracle_seed"] = etex_oracle_seed(project, selection)
    elif predecessor["stochastic"]["oracle_seed"] is not None:
        require_seedable_case(project, fixture_case, selection)
        predecessor["stochastic"]["oracle_seed"]["strategy"] = {
            "strategy": "flexpart-11.2-validation-seed-offset", "version": 1,
            "contract_path": seedable.CONTRACT}
    elif any(predecessor["physics_switches"].values()):
        raise ValueError("unqualified deterministic successor")
    # Version 1 does not control the positions of an extended release.
    geometry, timing = ("box", "window") if fixture_case == ETEX_CASE else ("point", "instant")
    if (successor != predecessor
            or successor["release"]["geometry"]["kind"] != geometry
            or successor["release"]["timing"]["kind"] != timing):
        raise ValueError("successor physical input changed or stochastic identity is unqualified")


def qualified_inputs(project, case, fixture, rundir, meteo, meteo_inputs, selection, metadata):
    options = tree_hashes(rundir / "options")
    fixture_options = tree_hashes(fixture)
    for name in ("METEO_ARGS.txt", "METEO.txt", "INPUT_DERIVATION.json"):
        fixture_options.pop(name)
    if any(options.get(name) != expected for name, expected in fixture_options.items()):
        raise ValueError("consumed options differ from the normalized Fortran fixture")
    paths = [selection.manifest_path, project / f"fixtures/corpus/cases/{case}.json",
             fixture / "INPUT_DERIVATION.json", fixture / "METEO.txt",
             Path(__file__), project / "scripts/run-corpus.sh",
             project / "scripts/corpus/decode_oracle_output.py",
             project / "scripts/corpus/decode_native_particle_mass.py",
             project / "scripts/corpus/inspect_oracle_netcdf.py",
             project / "scripts/provenance/run_provenance.py"]
    if fixture.name != case:
        paths += [project / "fixtures/corpus/corpus.json",
                  project / f"fixtures/corpus/cases/{fixture.name}.json",
                  project / "reference/species-physics/flexpart-11.2-sources-v2.json"]
    paths += [release_pin(root=project).manifest_path, lock_path(project, selection.environment),
              project / "scripts/oracle_environment.py"]
    return {
        **{f"{case}/repository/{p.relative_to(project).as_posix()}": digest(p) for p in paths},
        **{f"{case}/repository/{name}": sha for name, sha in meteo_inputs.items()},
        **{f"{case}/options/{name}": sha for name, sha in options.items()},
        **{f"{case}/meteo/{name}": sha for name, sha in tree_hashes(meteo).items()},
        f"{case}/pathnames": digest(rundir / "pathnames"),
        f"{case}/build.json": digest(metadata),
    }


def writes_particle_mass(raw):
    """The original echoes the PARTOPTIONS it consumed; MASS must be stated exactly once."""
    values = re.findall(r"(?m)^\s*MASS\s*=\s*([TF])\s*,", (raw / "PARTOPTIONS.namelist").read_text())
    if len(values) != 1:
        raise ValueError("the consumed MASS option is ambiguous")
    return values[0] == "T"


def decode_particle_mass(project, image, evidence, output="raw"):
    """Transcribe the native particle masses with the NetCDF library of the original image."""
    transcript = subprocess.check_output(release_container(image, [
        (project, "/workspace/flexpart-gpu", True), (evidence, "/evidence", True)], "/workspace/flexpart-gpu",
        ["python3", "-B", "scripts/corpus/decode_native_particle_mass.py",
         f"/evidence/{output}", "/evidence/fortran.log"]))
    json.loads(transcript)
    return transcript


def evidence_inputs(project, args):
    """Input evidence of the candidates that this run is compared with (#52, #151)."""
    if not args.input_evidence:
        return {}
    from corpus import ensemble_evidence  # It reads this module, and the container has no use for it.

    return ensemble_evidence.original_inputs(project, args.case, args.input_evidence)


def qualified_corpus(args):
    project = Path(__file__).resolve().parents[1]
    selection = resolve_reference(root=project)
    if args.seedable_mode:
        require_instrument_environment(project, selection)
    checkout = release.selected_checkout(project, selection, args.oracle_checkout)
    pin = json.loads(selection.manifest_path.read_bytes())
    profile = pin["execution_profile"]
    mode = args.seedable_mode
    if mode in (None, "default") and args.seed is not None:
        raise ValueError("seed is permitted only with explicit identity/rejection mode")
    if mode == "identity" and args.seed is None:
        raise ValueError("missing requested stochastic identity")
    if mode == "reject" and args.seed is None:
        raise ValueError("rejection control requires explicit invalid spelling")
    if mode == "identity":
        seedable.requested_state(args.seed)
    if mode == "reject":
        try:
            seedable.requested_state(args.seed)
        except ValueError:
            pass
        else:
            raise ValueError("rejection control requires an invalid identity")
    fixture_case = args.fixture_case or args.case
    require_successor_case(project, args.case, fixture_case, selection)
    revision_admission = require_seedable_case(project, fixture_case, selection) if mode else None
    if args.case != fixture_case and not mode and fixture_case != "ADV-ANA-001":
        raise ValueError("stochastic successor requires explicit seedable mode")
    qualification_case = fixture_case == profile["qualified_corpus_case"]
    status = json.loads(args.build_status.read_bytes())
    metadata = Path(status["metadata"])
    build = json.loads(metadata.read_bytes())
    identity = build["identity"]
    image = locked_image(project, "fortran", pull=False, environment=selection.environment)
    toolchain = release.toolchain_identity(image["image_id"])
    expected = release.release_identity(project, selection, checkout, image, toolchain)
    source_before = expected["source"]
    if (identity != expected
            or metadata.resolve() != (release.shared_cache(project) / f"flexpart-{selection.version}"
                                      / identity["cache_key"] / "build.json").resolve()
            or identity["cache_key"] != status["cache_key"]
            or identity["docker_image_id"] != status["docker_image_id"]
            or identity["source"] != source_before
            or not release.valid_release(metadata.parent, identity)):
        raise ValueError("qualified corpus run requires the selected verified build")
    require_environment_build(selection, build)
    build_dir = metadata.parent
    instrument = None
    if mode:
        require_instrument_environment(project, selection, metadata, build)
        build_dir, instrument = seedable.build_instrument(project, selection, checkout, metadata, build)
        require_instrument_environment(project, selection, metadata, build, instrument)
    rundir, evidence = args.run_directory.resolve(), args.evidence.resolve()
    if any((evidence / "raw").iterdir()) or any((rundir / "output").iterdir()) or any(
            name.exists() for name in (evidence / "run_manifest.json", evidence / "fortran.log")):
        raise ValueError("refusing to overwrite prior execution evidence")
    case = args.case
    fixture = project / f"fixtures/corpus/fortran/{fixture_case}"
    if (any((rundir / "output").iterdir()) or any((evidence / "raw").iterdir())
            or {path.name for path in evidence.iterdir()} != {"raw"}):
        raise ValueError("qualified corpus execution requires fresh output directories")
    meteo, meteo_inputs = qualified_meteo(project, fixture, status["docker_image_id"], selection.environment)
    inputs = qualified_inputs(project, case, fixture, rundir, meteo, meteo_inputs, selection, metadata)
    inputs.update(evidence_inputs(project, args))
    if revision_admission is not None:
        _, native, admission_path, qualification_path = revision_admission
        revised_oracle_admission.verify_native_inputs(case, native, inputs)
        inputs[f"{case}/instrument/admission.json"] = digest(admission_path)
        inputs[f"{case}/instrument/case_qualification.json"] = digest(qualification_path)
    manifest_in_container = "/workspace/flexpart-gpu/" + selection.manifest_path.relative_to(project).as_posix()
    script_in_container = "/workspace/flexpart-gpu/scripts/write_oracle_run_manifest.py"
    runtime_settings = dict(profile["runtime_environment"])
    if instrument and args.seed is not None:
        runtime_settings[seedable.SEED_ENV] = args.seed
    if instrument:
        inputs[f"{case}/instrument/build.json"] = digest(build_dir / "build.json")
        inputs[f"{case}/instrument/contract.json"] = digest(project / seedable.CONTRACT)
        inputs[f"{case}/instrument/patch"] = instrument["identity"]["patch_sha256"]
        inputs[f"{case}/instrument/environment_admission.json"] = digest(project / ENVIRONMENT_ADMISSION)
        if fixture_case != "WIND-UNI-002" and revision_admission is None:
            inputs[f"{case}/instrument/admission.json"] = digest(project / STOCHASTIC_ADMISSIONS)
    command = release_container(status["docker_image_id"], [
        (project, "/workspace/flexpart-gpu", True), (meteo, "/oracle-meteo", True),
        (build_dir / "artifacts", "/oracle-build", True),
        (rundir, "/run-case", False), (evidence, "/evidence", False),
    ], "/run-case", ["bash", "-euc", '''
python3 "$1" check-runtime-profile --oracle-manifest "$2" > /evidence/runtime_profile.json
exec /oracle-build/FLEXPART
''', "--", script_in_container, manifest_in_container], runtime_settings)
    with (evidence / "fortran.log").open("wb") as stream:
        result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT)
    log = (evidence / "fortran.log").read_text(encoding="utf-8", errors="replace")
    runtime = json.loads((evidence / "runtime_profile.json").read_bytes())
    if runtime != validate_runtime_profile(selection.manifest_path, profile["runtime_environment"]):
        raise ValueError("recorded runtime profile differs from the required profile")
    if mode == "reject":
        if (result.returncode == 0 or "FLEXPART_VALIDATION_SEED" not in log
                or "ERROR STOP" not in log or seedable.INITIAL_STATE_MARKER in log):
            raise ValueError("invalid seed did not fail before initialization")
        if not release.valid_release(metadata.parent, identity):
            raise ValueError("pristine build changed")
        seedable.validate_instrument(build_dir, instrument["identity"], build)
        require_instrument_environment(project, selection, metadata, build, instrument)
        rejection = {"requested": args.seed, "exit_code": result.returncode,
                     "fortran_log_sha256": digest(evidence / "fortran.log"),
                     "runtime": runtime, "inputs_sha256": inputs,
                     "build_sha256": digest(build_dir / "build.json"),
                     "source_before": source_before,
                     "source_after": release.verify_release(selection, checkout)}
        if rejection["source_before"] != rejection["source_after"]:
            raise ValueError("pristine source changed during rejection control")
        atomic_json(evidence / "rejection.json", rejection)
        print(f"ORACLE_INVALID_IDENTITY_REJECTED: {evidence / 'rejection.json'}")
        return
    result.check_returncode()
    if instrument:
        applied = seedable.verify_applied(log, args.seed)
    elif seedable.INITIAL_STATE_MARKER in log:
        raise ValueError("patched program cannot be reported as pristine")
    if ("CONGRATULATIONS" not in log or selection.pinned_commit not in log
            or (qualification_case and "turbulence switched off" not in log)):
        raise ValueError(f"{case} lacks the expected execution markers: {evidence / 'fortran.log'}")
    for path in (rundir / "output").iterdir():
        if path.is_file():
            shutil.copyfile(path, evidence / "raw" / path.name)
    raw = evidence / "raw"
    if not (raw / "dates").stat().st_size:
        raise ValueError("empty native dates output")
    subprocess.run([sys.executable, str(project / "scripts/corpus/decode_oracle_output.py"),
                    "--raw-dir", str(raw), "--releases", str(rundir / "options/RELEASES"),
                    "--output", str(evidence / "oracle_summary.json")], check=True)
    if writes_particle_mass(raw):
        (evidence / "native_particle_mass.json").write_bytes(
            decode_particle_mass(project, status["docker_image_id"], evidence))
    source_after = release.verify_release(selection, checkout)
    if (source_before != source_after or not release.valid_release(metadata.parent, identity)
            or {k: v for k, v in inputs.items() if not k.startswith(f"{case}/instrument/")} !=
                {**qualified_inputs(project, case, fixture, rundir, meteo, meteo_inputs, selection, metadata),
                 **evidence_inputs(project, args)}):
        raise ValueError("oracle source, build or inputs changed during execution")
    strategy = None
    kind = provenance.ORACLE_PRISTINE
    if instrument:
        seedable.validate_instrument(build_dir, instrument["identity"], build)
        require_instrument_environment(project, selection, metadata, build, instrument)
        if revision_admission is not None:
            if (inputs[f"{case}/instrument/admission.json"] != digest(admission_path)
                    or inputs[f"{case}/instrument/case_qualification.json"] != digest(qualification_path)
                    or revision_admission != require_seedable_case(project, fixture_case, selection)):
                raise ValueError("revised case qualification changed during execution")
        kind = provenance.ORACLE_SEEDABLE
        strategy = {"id": "flexpart-11.2-validation-seed-offset", "version": 1,
                    "contract_sha256": inputs[f"{case}/instrument/contract.json"],
                    "patch_sha256": instrument["identity"]["patch_sha256"],
                    "build_sha256": digest(build_dir / "build.json"),
                    "pristine_executable_sha256": build["oracle_executable_sha256"],
                    "applied_state": applied, "requested_env_value": args.seed}
        atomic_json(evidence / "stochastic_identity.json", strategy)
    outputs = {f"{case}/{name}": sha for name, sha in tree_hashes(evidence).items()}
    case_path = f"fixtures/corpus/cases/{case}.json"
    case_identity = provenance.case_manifest_identity(str(project / case_path))
    case_identity["manifest_path"] = case_path
    base = f"target/corpus/oracle-releases/{selection.version}" + (
        "-seedable" if instrument else "") + f"-{selection.environment}"
    executable = (instrument or build)["oracle_executable_sha256"]
    cpu_runtime = status["docker_image_id"]
    oracle_profile = runtime["execution_profile"]
    execution = provenance.build_execution_record(
        role="oracle", case=case_identity,
        realization={"requested_identity": applied["requested_identity"], "mode": mode} if instrument else {},
        oracle_kind=kind, oracle_strategy=strategy,
        oracle_revision=selection.pinned_commit, oracle_executable_sha256=executable,
        oracle_profile=oracle_profile, cpu_runtime=cpu_runtime,
        inputs_sha256=inputs, outputs_sha256=outputs)
    report = provenance.create_run_manifest(
        cases=[case_identity], candidate={},
        oracle={"kind": kind, "pinned_commit": selection.pinned_commit,
                "executable_sha256": executable, "execution_profile": oracle_profile,
                "worktree_dirty": False, "strategy": strategy},
        runtime={"cpu_runtime": cpu_runtime}, executions=[execution],
        base=base, run_dir=f"{base}/{rundir.parent.parent.name}/oracle/{case}",
        notes=["Oracle-only execution infrastructure qualification."],
    )
    receipt_status = "ORACLE_EXECUTION_QUALIFIED" if qualification_case else "ORACLE_EXECUTION_COMPLETED"
    if instrument:
        receipt_status = "SEEDABLE_ORACLE_EXECUTION_COMPLETED"
    report["execution_receipt"] = {
        "status": receipt_status,
        "reference_manifest_sha256": selection.manifest_sha256,
        "build_receipt_sha256": digest(metadata),
        "build_cache_key": identity["cache_key"],
        "source_before": source_before, "source_after": source_after,
        "exit_code": result.returncode, "executable": "/oracle-build/FLEXPART",
        "runtime": runtime,
        "instrument_build_sha256": digest(build_dir / "build.json") if instrument else None,
        "environment": selection.environment,
    }
    require_run_reference(selection, report)
    provenance.verify_manifest_integrity(report)
    payload = (json.dumps(report, indent=2) + "\n").encode()
    provenance.ensure_non_overwriting_write(evidence / "run_manifest.json", payload)
    print(f"{receipt_status}: {evidence / 'run_manifest.json'}")


def main():
    if sys.argv[1:2] == ["qualified-corpus"]:
        parser = argparse.ArgumentParser()
        parser.add_argument("command")
        parser.add_argument("--case", required=True)
        parser.add_argument("--fixture-case")
        parser.add_argument("--build-status", type=Path, required=True)
        parser.add_argument("--run-directory", type=Path, required=True)
        parser.add_argument("--evidence", type=Path, required=True)
        parser.add_argument("--oracle-checkout", type=Path)
        parser.add_argument("--seedable-mode", choices=["default", "identity", "reject"])
        parser.add_argument("--seed")
        parser.add_argument("--input-evidence", type=Path, action="append",
                            help="record of a candidate member that this run is compared with")
        qualified_corpus(parser.parse_args())
        return
    if sys.argv[1:2] == ["check-runtime-profile"]:
        parser = argparse.ArgumentParser()
        parser.add_argument("command")
        parser.add_argument("--oracle-manifest", required=True)
        args = parser.parse_args()
        print(json.dumps(validate_runtime_profile(args.oracle_manifest, os.environ), indent=2))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--scenario", required=True)
    parser.add_argument("--oracle-manifest", required=True)
    parser.add_argument("--oracle-checkout", required=True)
    parser.add_argument("--oracle-executable", required=True)
    parser.add_argument("--candidate-checkout", required=True)
    parser.add_argument("--candidate-executable")
    parser.add_argument("--candidate-log", required=True)
    parser.add_argument(
        "--meteorology-input", action="append", default=[],
        help="actual canonical meteorology snapshot used by this run; may be repeated")
    parser.add_argument("--image", required=True, help="immutable image that ran the oracle")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--input", action="append", default=[])
    parser.add_argument("--artifact", action="append", default=[])
    parser.add_argument(
        "--case", default=None,
        help="Validation case id this run belongs to (e.g. ETEX-MINI-013). "
             "When omitted, --scenario is used as the case label.")
    parser.add_argument(
        "--case-manifest", default=None,
        help="Versioned #51 case file for --case; enables the v1 "
             "case-manifest hash binding. When omitted the v1 overlay "
             "records an explicit PARTIAL gap instead of inventing one.")
    parser.add_argument(
        "--candidate-artifact", action="append", default=[],
        help="Output artifact produced by the candidate execution; may be repeated")
    parser.add_argument(
        "--oracle-artifact", action="append", default=[],
        help="Output artifact produced by the oracle execution; may be repeated")
    parser.add_argument(
        "--validation-artifact", action="append", default=[],
        help="Output artifact produced by the validation pipeline; may be repeated")
    args = parser.parse_args()
    if not args.input or not args.artifact:
        parser.error("at least one --input and --artifact are required")
    report = make_manifest(args)
    output = Path(args.output)
    payload = (json.dumps(report, indent=2) + "\n").encode("utf-8")
    # Non-overwriting for every existing file: a v1 manifest with a
    # different run_id, a legacy manifest, or any other prior evidence at
    # this path is never silently replaced.
    provenance.ensure_non_overwriting_write(output, payload)
    print(f"Oracle run manifest: {output} (v1 run {report.get('run_id', '?')[:16]})")


if __name__ == "__main__":
    main()
