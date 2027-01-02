#!/usr/bin/env python3
"""Whether a scored run of the seed instrument belongs to input evidence of the pristine original (#151).

``fixtures/corpus/seeded-original-151-v1/registration.json`` owns the rule. The two programs and their environment are
those of #360, and the admitted cases with their qualification those of #848 (``revised_oracle_admission.py``). This
module compares and decides nothing else: no tolerance, no field, no result.
"""

import json
from pathlib import Path

from corpus import corpus_selection, revised_oracle_admission
import oracle_seedable_release as seedable

ROOT = Path(__file__).resolve().parents[2]
REGISTRATION = Path("fixtures/corpus/seeded-original-151-v1/registration.json")


class RelationError(ValueError):
    """The scored run is not the registered instrument, or the evidence is not that of its pristine program."""


def need(condition, message):
    if not condition:
        raise RelationError(message)


def registered_sources(root, digest):
    """The registration and the three documents that it names, if they have the registered bytes."""
    registration = json.loads((root / REGISTRATION).read_text(encoding="utf-8"))
    documents = {}
    for name, source in registration["sources"].items():
        need(digest(root / source["path"]) == source["sha256"], f"{source['path']} is not the registered one")
        documents[name] = json.loads((root / source["path"]).read_text(encoding="utf-8"))
    return registration, documents


def relate(case_id, scored, evidence, reference, digest, root=ROOT):
    """Check the #53 record ``scored`` of the instrument against the pristine record ``evidence``, or raise.

    ``digest`` hashes the LF text of a file, as the input evidence does. Returns the relation in words.
    """
    registration, documents = registered_sources(root, digest)
    programs, sources = documents["programs"], registration["sources"]
    need(scored["oracle_kind"] == seedable.KIND, "the scored original is no seed instrument")
    # Checks the case, its Fortran input, and in the qualification that the instrument without a seed changes nothing.
    revision = corpus_selection.oracle_case_revision(root, corpus_selection.load_index(root), case_id, reference.version)
    need(revision is not None, f"{case_id} is no revised case with an admission")
    declaration, native, _, _ = revised_oracle_admission.read_admission(root, revision, reference)
    strategy, inputs, realization = scored["oracle_strategy"], scored["inputs_sha256"], scored["realization"]
    instrument = f"{case_id}/instrument/"
    environment = f"{case_id}/repository/{reference.manifest_path.relative_to(root).as_posix()}"
    identity = realization["requested_identity"]
    member = "default" if identity is None else str(identity)
    need(member in documents["qualification"]["cases"][case_id]["runs"], f"the qualification did not run the identity {identity}")
    for name, found, expected in (
            ("instrument", scored["oracle_executable_sha256"], programs["instrument_executable_sha256"]),
            ("pristine parent", strategy["pristine_executable_sha256"], programs["pristine_executable_sha256"]),
            ("pristine program of the evidence", evidence["oracle_executable_sha256"], programs["pristine_executable_sha256"]),
            ("strategy", (strategy["id"], strategy["version"]),
             tuple(declaration["strategy"][name] for name in ("strategy", "version"))),
            ("contract", (strategy["contract_sha256"], inputs.get(instrument + "contract.json")), (programs["contract_sha256"],) * 2),
            ("patch", (strategy["patch_sha256"], inputs.get(instrument + "patch")), (programs["patch_sha256"],) * 2),
            ("revision", scored["oracle_revision"], reference.pinned_commit),
            ("environment", inputs.get(environment), programs["environment_manifest_sha256"]),
            ("container image", scored["cpu_runtime"], evidence["cpu_runtime"]),
            ("execution profile", scored["oracle_profile"], evidence["oracle_profile"]),
            ("case", scored["case_manifest_sha256"], documents["admission"]["cases"][case_id]["case_manifest_sha256"]),
            ("programs document", inputs.get(instrument + "environment_admission.json"), sources["programs"]["sha256"]),
            ("admission", inputs.get(instrument + "admission.json"), sources["admission"]["sha256"]),
            ("qualification", inputs.get(instrument + "case_qualification.json"), sources["qualification"]["sha256"]),
            ("initial state", strategy["applied_state"], seedable.requested_state(identity))):
        need(found == expected, f"the scored original has another {name} than registered: {found}, registered {expected}")
    for run in (scored, evidence):
        revised_oracle_admission.verify_native_inputs(case_id, native, run["inputs_sha256"])
    return f"the scored original is the seed instrument of this pristine program by registration {digest(root / REGISTRATION)}"
