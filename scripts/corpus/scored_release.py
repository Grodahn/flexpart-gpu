"""Initial turbulent velocities of the two runs of a scored pair (#744).

``release_distribution.py`` judges the registered ensembles of both programs: the pristine seed of the original and one
Philox key. A scored run starts from another random state. So a scored pair needs two ensembles more, one from the state of
each run, and both have to meet the same unchanged rule of #650. ``field_evidence.py`` asks for them as soon as it has the
#53 records of a pair.

* Candidate: ``corpus-run --release-ensembles`` makes its ensembles in the process that writes the input evidence, and a
  receipt names the program, the run and the random states. Here every entry is compared with the scored run.
* Original: ``seeded_release_ensemble.py`` holds one committed document for the identities of the seed instrument. A run
  without an identity has the ensemble of #650.

Rule: ``fixtures/corpus/release-records-744-v1/registration.json``. Requirements: docs/input-field-evidence.md.
"""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / name) for name in ("turbulence", "corpus", "")]

import release_distribution as distribution  # noqa: E402
import seeded_release_ensemble as seeded  # noqa: E402
import validation_case_schema as schemas  # noqa: E402

SCHEMA = ROOT / "schemas/release-ensembles-v1.schema.json"
RECEIPT, SCORED, ORIGINALS = "candidate_release_receipt", "scored_candidate_release_ensemble", "seeded_original_release_ensembles"
ARTIFACTS = (RECEIPT, SCORED, ORIGINALS)
# A record cannot bring other ensembles of the original.
FIXED_PATHS = {ORIGINALS: seeded.DOCUMENT}
# Entries that the receipt shares with that of the run.
SHARED = ("case_id", "case_sha256", "seed_index", "execution", "build", "adapter")
ensemble = distribution.ensemble


def scored_stream(case, run):
    """Random numbers of this realization, from the declaration of the case (``wrapping_add_key0_v1``)."""
    declared = case["stochastic"]["candidate_philox"]
    if declared["derivation"] != "wrapping_add_key0_v1" or not 0 <= run["seed_index"] < declared["count"]:
        raise ValueError(f"the case declares no realization {run['seed_index']}")
    first, second = declared["base_key"]
    return {"key": [(first + run["seed_index"]) % 2**32, second], "base_counter": declared["base_counter"],
            "vertical_substeps": run["integration"]["vertical_substeps"]}


def check_receipt(evidence, receipt, registration, bind):
    """The program that wrote the run of the candidate made both ensembles, and with the registered random states."""
    run, hashes = evidence.receipt, {name: item["sha256"] for name, item in evidence.record["artifacts"].items()}
    bind(receipt["registration_sha256"] == seeded.text_sha256(seeded.REGISTRATION), f"{RECEIPT} belongs to another registration")
    for name in SHARED:
        bind(receipt[name] == run[name], f"{RECEIPT} has another {name} than the run of the input evidence")
    bind(receipt["run_receipt_sha256"] == hashes["candidate_receipt"], f"{RECEIPT} belongs to another run than the input evidence")
    bind(receipt["release_state"] == evidence.resolved("candidate")["release_state"], f"{RECEIPT} names another release state")
    bind(receipt["same_draw"]["particles"] == evidence.case["release"]["particle_count"],
         f"{RECEIPT}: not every particle of the case was compared with the ensemble")
    limits = distribution.rule(registration)
    bind((receipt["cells"], receipt["releases_per_cell"]) == (limits["cells"], limits["particles_per_cell"]),
         f"{RECEIPT} names another size of the ensembles")
    for name, artifact, stream in (("registered", distribution.CANDIDATE, registration["candidate_rules"]["identity"]),
                                   ("scored", SCORED, scored_stream(evidence.case, run))):
        entry = receipt["ensembles"][name]
        bind(all(entry["stream"][key] == stream[key] for key in entry["stream"]), f"the {name} ensemble has another random stream")
        bind(entry["sha256"] == hashes[artifact], f"{RECEIPT} names another {name} ensemble")
    recorded = evidence.artifact(distribution.RECORD)["candidate"]
    bind(recorded["executable_sha256"] == run["execution"]["executable_sha256"],
         "the distribution record names another executable than the scored candidate")


def original_ensemble(evidence, bind, show):
    """Name and records of the ensemble from the state of the scored original."""
    first = ensemble.read_original(evidence.file(distribution.ORIGINAL))
    scored = evidence.producers["oracle"]
    identity = None
    if scored["oracle_kind"] == seeded.seedable.KIND:
        identity = scored["realization"]["requested_identity"]
    document = evidence.artifact(ORIGINALS)
    seeded.check_document(document)
    if identity is None:
        return "without an identity", first
    entry = document["ensembles"].get(str(identity))
    show(entry is not None, f"the identity {identity} of the scored original has no release ensemble")
    bind(entry["applied_state"] == scored["oracle_strategy"]["applied_state"],
         "the scored original started from another random state than its release ensemble")
    return f"with the identity {identity}", seeded.read(entry, first["G"])


def check(evidence, bind, show):
    """What the ensembles of the scored runs show, or raise through ``bind`` (identity) or ``show`` (evidence)."""
    receipt, registration = evidence.artifact(RECEIPT), evidence.artifact(distribution.RULE)
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    schemas._validate_node(schema, schema, receipt, RECEIPT)
    candidate = evidence.file(SCORED)
    check_receipt(evidence, receipt, registration, bind)
    name, original = original_ensemble(evidence, bind, show)
    scales = ensemble.read_original(evidence.file(distribution.ORIGINAL))["G"]
    records, smallest = [], []
    for side, data in (("original", original), ("candidate", ensemble.read_original(candidate))):
        verdict, found = distribution.judge(registration, data, scales, lambda ok, text, side=side: show(ok, f"scored {side}: {text}"))
        show(ensemble.passes(verdict), f"scored {side}: the ensemble does not meet the rule: {len(verdict['failed'])} of "
             f"{verdict['tests']} tests failed, {len(verdict['cells_outside_range'])} cells outside the range")
        records.append(found)
        smallest.append(f"{verdict['smallest_p']['p']:.2g}")
    show(not distribution.shared(*records), "both scored ensembles hold the same numbers")
    return (f"so do the ensembles from the random states of the scored runs (original {name}, smallest p {smallest[0]}; candidate "
            f"realization {receipt['seed_index']}, smallest p {smallest[1]})")
