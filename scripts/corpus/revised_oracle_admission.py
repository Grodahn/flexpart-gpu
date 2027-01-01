"""Admit a revised oracle case only with a complete, input-locked seed qualification."""

import json
from pathlib import Path
import re

from oracle_ci_images import load_lock
from oracle_release_build import sha256
import oracle_seedable_release as seedable

ADMISSION = Path("fixtures/corpus/proofs/pbl-r2-seed-848-v1/admission.json")
ENVIRONMENT_ADMISSION = Path("docs/corpus-stochastic-environment-admission-11.2-v1.json")
CONCENTRATION_FILES = {"grid_conc_20240101003000_001", "grid_conc_20240101010000_001"}


def files(directory):
    """Hash every versioned Fortran fixture file, including its input derivation."""
    return {path.relative_to(directory).as_posix(): sha256(path)
            for path in directory.rglob("*") if path.is_file()}


def same_physics(left, right):
    """Compare native concentration and logical particle values, omitting file metadata."""
    return all(left[key] == right[key] for key in ("grid_sha256", "particle_values"))


def verify_campaign(case_id, evidence, contract):
    """Require the complete #323 identity matrix and both qualification controls."""
    identities = contract["prescribed_identities"]
    repeat = contract["repeatability_identity"]
    repeats = [f"{repeat}-repeat-{index}" for index in range(2, contract["repeatability_repetitions"] + 1)]
    runs = evidence["runs"]
    requested = {"pristine": None, "default": None,
                 **{str(identity): str(identity) for identity in identities},
                 **{member: str(repeat) for member in repeats}}
    if set(runs) != set(requested):
        raise ValueError(f"{case_id}: incomplete or unexpected seed qualification campaign")
    for label, identity in requested.items():
        run = runs[label]
        expected = None if label == "pristine" else seedable.requested_state(identity)
        if (run["seed_state"] != expected or set(run["grid_sha256"]) != CONCENTRATION_FILES
                or not run["particle_values"]
                or not run["log_sha256"] or not run["decoded_sha256"]):
            raise ValueError(f"{case_id}: invalid seed qualification member {label}")
    if not same_physics(runs["pristine"], runs["default"]):
        raise ValueError(f"{case_id}: seed instrument default changed native results")
    if any(not same_physics(runs[str(repeat)], runs[label]) for label in repeats):
        raise ValueError(f"{case_id}: seed identity did not repeat")
    for index, left in enumerate(identities):
        if any(same_physics(runs[str(left)], runs[str(right)]) for right in identities[index + 1:]):
            raise ValueError(f"{case_id}: duplicate seed qualification realizations")


def read_admission(project, revision, selection):
    """Bind the case and Fortran bytes to original-execution qualification evidence."""
    case_id = revision["id"]
    path = project / ADMISSION
    if not path.is_file():
        raise ValueError(f"{case_id}: missing seed qualification for the scientific case revision")
    admission = json.loads(path.read_bytes())
    entry = admission["cases"].get(case_id)
    if admission["schema"] != "flexpart-gpu.revised-oracle-seed-admission.v1" or not entry:
        raise ValueError(f"{case_id}: missing seed qualification for the scientific case revision")
    evidence_path = path.with_name("qualification.json")
    if sha256(evidence_path) != admission["qualification_sha256"]:
        raise ValueError(f"{case_id}: seed qualification receipt changed")
    report = json.loads(evidence_path.read_bytes())
    environment_path = project / ENVIRONMENT_ADMISSION
    environment = json.loads(environment_path.read_bytes())
    contract, _ = seedable.contract(project, selection)
    image = load_lock(project, selection.environment)["images"]["fortran"]
    if (report["schema"] != "flexpart-gpu.pbl-r2-seed-qualification.v1"
            or report["reference_revision"] != selection.pinned_commit
            or report["environment_manifest_sha256"] != selection.manifest_sha256
            or report["environment_admission_sha256"] != sha256(environment_path)
            or report["docker_image_id"] not in (image["config_id"], image["reference"].split("@")[1])
            or report["instrument_executable_sha256"] != environment["instrument_executable_sha256"]
            or report["pristine_executable_sha256"] != environment["pristine_executable_sha256"]):
        raise ValueError(f"{case_id}: foreign seed qualification instrument or environment")
    evidence = report["cases"][case_id]
    if (evidence["case_sha256"] != sha256(project / revision["manifest"])
            or evidence["fixture_sha256"] != files(project / revision["fixture"])):
        raise ValueError(f"{case_id}: qualified case or Fortran fixture bytes changed")
    declaration = {"kind": seedable.KIND,
                   "strategy": {"strategy": contract["strategy"], "version": contract["version"],
                                "contract_path": seedable.CONTRACT},
                   "mode": "requested_identity", "seed": contract["prescribed_identities"][0],
                   "repetitions": 1}
    if entry["oracle_seed"] != declaration or entry["case_manifest_sha256"] != evidence["case_sha256"]:
        raise ValueError(f"{case_id}: invalid revised-case stochastic declaration")
    verify_campaign(case_id, evidence, contract)
    return declaration, evidence["native_inputs_sha256"], path, evidence_path


def verify_native_inputs(case, expected, inputs):
    """Require the concrete options, pathnames and weather of the qualified case."""
    prefix = f"{case}/"
    receipt = "meteo/meteo.json"
    selected = {name.removeprefix(prefix): sha for name, sha in inputs.items()
                if name == prefix + "pathnames" or name.startswith((prefix + "options/", prefix + "meteo/"))}
    # The cache verifies the producer and payload maps independently. JSON key
    # ordering and host newlines are not Fortran input, but its actual digest
    # remains mandatory in #53 and is rechecked against the cache by #57.
    actual_receipt = selected.pop(receipt, "")
    physical = {name: sha for name, sha in expected.items() if name != receipt}
    if not re.fullmatch(r"[a-f0-9]{64}", actual_receipt) or selected != physical:
        raise ValueError(f"{case}: unqualified consumed Fortran options or weather")
