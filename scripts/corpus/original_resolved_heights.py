#!/usr/bin/env python3
"""Observe FLEXPART 11.2 at further heights that the vertical check of #673 needs (#151).

The first export (``original_resolved_inputs.py``) samples the heights that the gate requires if the candidate stores the
wind heights of the case. The canonical route stores the heights of the original instead, so the gate asks for other
midpoints. A folder with a registration names the highest particles and the added heights. ``heights`` derives both lists
with the function of the gate. ``observe`` runs the unchanged observer of the first export with the earlier and the added
heights, ``report`` writes complete exports, and ``check`` tests them offline against the first export.

The first tool is bound by the receipt of its export and cannot take another set of heights as an argument.
``registered`` therefore replaces its three names for the time of a call. The files describe one side only and hold no verdict.
"""

import argparse
import contextlib
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import field_evidence as gate  # noqa: E402
import original_resolved_inputs as original  # noqa: E402

ROOT = original.ROOT
FIXTURE = ROOT / "fixtures/corpus/original-resolved-151-v2"
CASES, require, load, f32 = original.inputs.CASES, original.require, original.load, original.f32
FIRST, first_heights, first_check = original.FIXTURE, original.sample_heights, original.check


def derive(case, stored, tops):
    """Required heights of the gate and those of them that the first export lacks.

    ``stored`` are the stored heights of the original, which the candidate shares. ``tops`` starts with the highest
    particle of the original. A later candidate with a higher particle adds its own.
    """
    require(max(tops) <= stored[-1], "a particle rises above the stored heights")
    release = case["release"]["geometry"]["z_m"]
    required = {z for top in tops for z in gate.required_heights(stored, release, top)}
    return sorted(required), sorted(required - set(first_heights(case, stored, tops[0])))


def registered_heights(registration, case, stored, highest):
    """All heights of one run: those of the first export and the added ones. The run has to confirm the registration."""
    entry = registration["cases"][case["case_id"]]
    require(entry["highest_particles_m"][0] == f32(highest), f"{case['case_id']}: other highest particle than registered")
    required, added = derive(case, stored, entry["highest_particles_m"])
    require((required, added) == (entry["required_heights_m"], entry["added_heights_m"]),
            f"{case['case_id']}: the gate requires other heights than registered")
    return sorted({*first_heights(case, stored, highest), *added})


@contextlib.contextmanager
def registered(folder):
    """The tool of the first export with the registration, heights and criteria of ``folder``."""
    registration = load(folder / "registration.json")
    names = {"FIXTURE": folder, "check": lambda documents, observation: check(folder, documents, observation),
             "sample_heights": lambda case, stored, highest: registered_heights(registration, case, stored, highest)}
    before = {name: getattr(original, name) for name in names}
    try:
        for name, value in names.items():
            setattr(original, name, value)
        yield registration
    finally:
        for name, value in before.items():
            setattr(original, name, value)


def trace_without(path, added):
    """Hash of a trace without the samples at the added heights."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for line in stream:
            if not (line.startswith(b"630:X") and original.single(line.split()[3]) in added):
                digest.update(line)
    return digest.hexdigest()


def observe(folder, args):
    git = lambda *words: subprocess.check_output(["git", "-C", str(ROOT), *words], text=True).strip()  # noqa: E731
    require(not git("status", "--porcelain"), "commit the registration and the tool before the run")
    identity = {"revision": git("rev-parse", "HEAD"), "registration_sha256": gate.text_sha256(folder / "registration.json")}
    with registered(folder) as registration:
        original.observe(args)
    path = args.output / "receipt.json"
    receipt = load(path) | identity
    for case, entry in registration["cases"].items():
        receipt["cases"][case]["trace_without_added_samples_sha256"] = trace_without(
            args.output / case / "observer/trace.txt", set(entry["added_heights_m"]))
    path.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8", newline="\n")


def require_identity(receipt):
    """The run names its revision and its files. These values have no counterpart in the first export."""
    def is_hex(value, digits):
        return isinstance(value, str) and re.fullmatch(f"[0-9a-f]{{{digits}}}", value) is not None

    require(is_hex(receipt.get("revision"), 40), "the run names no complete revision")
    require(is_hex(receipt.get("registration_sha256"), 64), "the run names no hash of its registration")
    for case in CASES:
        for name in ("trace_sha256", "trace_without_added_samples_sha256"):
            require(is_hex(receipt["cases"][case].get(name), 64), f"{case}: the run names no {name}")


def check(folder, documents=None, observation=None):
    """The criteria of the first export for all heights, and that nothing else than the added samples is new."""
    registration = load(folder / "registration.json")
    for name, digest in registration["extends"].items():
        require(gate.text_sha256(ROOT / name) == digest, f"changed file of the first export: {name}")
    documents = documents or {case: load(folder / f"{case}.json") for case in CASES}
    observation = observation or load(folder / "observation.json")
    with registered(folder):
        first_check(documents, observation)

    earlier, receipt = load(FIRST / "observation.json"), observation["receipt"]
    require_identity(receipt)
    require(receipt["registration_sha256"] == gate.text_sha256(folder / "registration.json"), "the run used another registration")
    require(all(receipt[key] == value for key, value in earlier["receipt"].items() if key != "cases"),
            "other original, build or observer than the first export")
    for case in CASES:
        run, before = dict(receipt["cases"][case]), dict(earlier["receipt"]["cases"][case])
        require(run.pop("trace_without_added_samples_sha256") == before.pop("trace_sha256"), f"{case}: the earlier trace is not reproduced")
        run.pop("trace_sha256")  # Of the complete trace. Only the archive can confirm it.
        require(run == before, f"{case}: other run or particle state than the first export")
        rest = lambda values, name: {key: value for key, value in values.items() if key != name}  # noqa: E731
        require(rest(observation["cases"][case], "sample_spread") == rest(earlier["cases"][case], "sample_spread"),
                f"{case}: other observations than the first export")
        document, first = documents[case], load(FIRST / f"{case}.json")
        require(rest(document, "samples") == rest(first, "samples"), f"{case}: other inputs than the first export")
        added = registration["cases"][case]["added_heights_m"]
        require([sample for sample in document["samples"] if sample["height_m"] not in added] == first["samples"],
                f"{case}: a sample of the first export is not reproduced")
    return documents


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--registration", type=Path, default=FIXTURE, metavar="FOLDER",
                        help="folder with registration.json; it receives the exports (default: %(default)s)")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("heights", help="derive the lists for the highest particles of the registration")
    run = commands.add_parser("observe", help="run the pinned original (Docker)")
    run.add_argument("--data-root", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True, help="new directory")
    commands.add_parser("report", help="write the exports of a run").add_argument("run", type=Path)
    commands.add_parser("check", help="offline check of the stored exports")
    args = parser.parse_args()
    folder = args.registration.resolve()
    if args.command == "heights":
        for case, entry in load(folder / "registration.json")["cases"].items():
            stored = load(FIRST / f"{case}.json")["model_heights_m"]
            required, added = derive(original.inputs.case_document(case), stored, entry["highest_particles_m"])
            print(json.dumps({"case": case, "required_heights_m": required, "added_heights_m": added}))
    elif args.command == "observe":
        observe(folder, args)
    elif args.command == "report":
        with registered(folder):
            original.report(args)
    else:
        for case, document in check(folder).items():
            print(f"{case}: {len(document['samples'])} samples up to {document['samples'][-1]['height_m']} m")


if __name__ == "__main__":
    main()
