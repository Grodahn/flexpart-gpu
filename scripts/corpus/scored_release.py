"""Initial turbulent velocities of the two runs of a scored pair (#744).

``release_distribution.py`` judges the registered ensembles of both programs: the pristine seed of the original and one
Philox key. A scored run starts from another random state. So a scored pair needs two ensembles more, one from the state of
each run, and both have to meet the same unchanged rule of #650. ``field_evidence.py`` asks for them as soon as it has the
#53 records of a pair.

* Candidate: ``corpus-run --release-ensembles`` makes its ensembles in the process that writes the input evidence, and a
  receipt names the program, the run and the random states. Here every entry is compared with the scored run. The sums are
  bound to this run by ``draws.txt`` and not by the receipt alone, see ``check_draws``.
* Original: ``seeded_release_ensemble.py`` holds one committed document for the identities of the seed instrument. A run
  without an identity has the ensemble of #650.

Rule: ``fixtures/corpus/release-records-744-v1/registration.json``. Requirements: docs/input-field-evidence.md.
"""

import bisect
import hashlib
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
DRAWS = "scored_candidate_release_draws"
ARTIFACTS = (RECEIPT, SCORED, DRAWS, ORIGINALS)
# Registered bound of one draw on two profiles. It identifies an address and is no accuracy claim.
SAME_DRAW_RELATIVE = 1e-6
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
    bind(receipt["draws"]["sha256"] == hashes[DRAWS], f"{RECEIPT} names other draws")
    recorded = evidence.artifact(distribution.RECORD)["candidate"]
    bind(recorded["executable_sha256"] == run["execution"]["executable_sha256"],
         "the distribution record names another executable than the scored candidate")


def read_draws(path):
    """Velocities as binary32 words: of the particles of the case (``C``), and of the first cell of the ensemble (``D``)."""
    rows = {"C": [], "D": []}
    for line in Path(path).read_text(encoding="ascii").splitlines():
        kind, *words = line.split()
        if len(words) != 3 or any(len(word) != 8 for word in words):
            raise ValueError(f"unexpected row of {DRAWS}: {line[:40]}")
        rows[kind].append(words)
    return rows["C"], rows["D"]


def state_sha256(words):
    """Hash of these velocities as the release state of a run names it."""
    return hashlib.sha256(b"".join(bytes.fromhex(word)[::-1] for row in words for word in row)).hexdigest()


def same_draw(case, cell):
    """Repeat of ``same_draw`` in ``src/bin/corpus-run/release_ensemble.rs``, or None for two draws."""
    if not 0 < len(case) <= len(cell) or any(one[2] != other[2] for one, other in zip(case, cell)):
        return None
    factors, largest = [], 0.0
    for k in range(2):
        pairs = [(ensemble.real(one[k]), ensemble.real(other[k])) for one, other in zip(case, cell)]
        norm = product = 0.0
        for one, other in pairs:  # Not sum(), which rounds in another way since Python 3.12.
            norm += other * other
            product += one * other
        factor = product / norm if norm else 0.0
        for one, other in pairs:
            gap = abs(one - factor * other)
            if not (factor > 0 and gap <= SAME_DRAW_RELATIVE * abs(factor * other)):
                return None
            largest = max(largest, gap / abs(factor * other) if gap else 0.0)
        factors.append(factor)
    return {"particles": len(case), "sigma_ratio_u_v": factors, "largest_relative_gap": largest}


def sums(words, scale):
    """Rows ``E`` and ``EB`` of a cell from its velocities, added in the order of the programs. ``scale`` is its row ``G``."""
    sigma, edges = (scale[5], scale[6], 1.0), ensemble.edges()
    largest, first, second, pair, squares, neighbour = ([0.0] * 3 for _ in range(6))
    bins, before = [[0] * ensemble.CLASSES for _ in range(3)], None
    for row in words:
        number = [ensemble.real(word) / divisor for word, divisor in zip(row, sigma)]
        pairs = (number[0] * number[1], number[0] * number[2], number[1] * number[2])
        for k in range(3):
            value = number[k]
            largest[k] = max(largest[k], abs(value))
            first[k] += value
            second[k] += value * value
            pair[k] += pairs[k]
            squares[k] += pairs[k] * pairs[k]
            neighbour[k] += before[k] * value if before else 0.0
            bins[k][bisect.bisect_right(edges, value)] += 1
        before = number
    return {"n": len(words), "largest": list(map(ensemble.f32, largest)), "first": first, "second": second, "pair": pair,
            "squares": squares, "neighbour": neighbour, "bins": bins}


def check_draws(path, receipt, scored, bind):
    """The scored ensemble holds the draw of the scored run.

    The hash in the resolved inputs of the run binds the velocities of its particles. They are one draw with the first
    releases of the first cell, and this cell gives its rows of the ensemble bit for bit. The other cells follow in the same
    file, whose hash the receipt names.
    """
    case, cell = read_draws(path)
    bind((len(case), state_sha256(case)) == (receipt["release_state"]["count"], receipt["release_state"]["turbulent_velocity_sha256"]),
         f"{DRAWS} does not hold the particles that the scored run released")
    bind(len(cell) == receipt["releases_per_cell"], f"{DRAWS} does not hold the first cell")
    found = same_draw(case, cell)
    bind(found is not None, "the scored ensemble is another draw than the release of the scored run")
    bind(found == receipt["same_draw"], f"{RECEIPT} names another comparison of the draws")
    bind(sums(cell, scored["G"][1]) == scored["E"][1], "the scored ensemble does not hold the draws of its first cell")


def original_ensemble(evidence, bind, show):
    """Name and records of the ensemble from the state of the scored original."""
    first = ensemble.read_original(evidence.file(distribution.ORIGINAL))
    scored = evidence.producers["oracle"]
    identity = None
    if scored["oracle_kind"] == seeded.seedable.KIND:
        identity = scored["realization"]["requested_identity"]
    document = evidence.artifact(ORIGINALS)
    bind(evidence.record["artifacts"][ORIGINALS]["sha256"] == seeded.DOCUMENT_SHA256, f"{ORIGINALS} is not the committed document")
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
    draws = evidence.file(DRAWS)
    candidate, registered = (ensemble.read_original(evidence.file(name)) for name in (SCORED, distribution.CANDIDATE))
    check_receipt(evidence, receipt, registration, bind)
    streams = [receipt["ensembles"][name]["stream"] for name in ("registered", "scored")]
    if streams[0] == streams[1]:
        bind(candidate == registered, "one random state has two ensembles")
    else:
        bind(not distribution.shared(*(list(data["E"].values()) for data in (candidate, registered))),
             "the registered and the scored ensemble hold the same numbers, but name two random states")
    check_draws(draws, receipt, candidate, bind)
    name, original = original_ensemble(evidence, bind, show)
    scales = ensemble.read_original(evidence.file(distribution.ORIGINAL))["G"]
    records, smallest = [], []
    for side, data in (("original", original), ("candidate", candidate)):
        verdict, found = distribution.judge(registration, data, scales, lambda ok, text, side=side: show(ok, f"scored {side}: {text}"))
        show(ensemble.passes(verdict), f"scored {side}: the ensemble does not meet the rule: {len(verdict['failed'])} of "
             f"{verdict['tests']} tests failed, {len(verdict['cells_outside_range'])} cells outside the range")
        records.append(found)
        smallest.append(f"{verdict['smallest_p']['p']:.2g}")
    show(not distribution.shared(*records), "both scored ensembles hold the same numbers")
    return (f"so do the ensembles from the random states of the scored runs (original {name}, smallest p {smallest[0]}; candidate "
            f"realization {receipt['seed_index']}, smallest p {smallest[1]})")
