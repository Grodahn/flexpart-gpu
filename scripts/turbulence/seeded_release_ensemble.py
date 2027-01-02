#!/usr/bin/env python3
"""Initial turbulent velocities of the original from the seeds of the scored runs (#744).

The ensemble of #650 starts from the pristine seeds. A scored run of the seed instrument with the identity N has another
number table and another sequence of places in it, so it gets an ensemble of its own. The driver, the 15 cells, the sizes and
the rule are those of #650. Registration: ``fixtures/corpus/release-records-744-v1/registration.json``.

    seeded_release_ensemble.py view --build-status STATUS --output VIEW
    oracle_routine_probe.py run --view VIEW --output RUN -- bash .../seeded_release_ensemble.sh 1 2 ... 10   (twice)
    seeded_release_ensemble.py record --view VIEW RUN RUN
    seeded_release_ensemble.py check

``view`` is a probe view with the objects of the instrument that writes the scored runs. ``record`` keeps two equal runs,
``check`` tests the stored document without Docker, and prints what the rule gives for each identity. No parity verdict.
"""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_ensemble as ensemble  # noqa: E402
from release_ensemble import ROOT, load, probe, require, sha256  # noqa: E402
import oracle_release_build as release  # noqa: E402
import oracle_seedable_release as seedable  # noqa: E402

FIXTURE = ROOT / "fixtures/corpus/release-records-744-v1"
REGISTRATION = FIXTURE / "registration.json"
DOCUMENT = FIXTURE / "seeded-original.json"
PROGRAMS = ROOT / "docs/corpus-stochastic-environment-admission-11.2-v1.json"
DRIVER, LAUNCHER = ensemble.SOURCES[0], ROOT / "scripts/turbulence/seeded_release_ensemble.sh"
INPUTS = (DRIVER, ensemble.FIXTURE / "input.txt", ensemble.FIXTURE / "output.txt", ensemble.FIXTURE / "registration.json")
# The stored rows leave out a part of the output, so ``output_sha256`` of a run cannot be repeated from them. This pins the
# document as a whole, and with it which rows belong to which identity. ``record`` writes another one: compare, then change it.
DOCUMENT_SHA256 = "b85e5873eae596a0449c9714e5b9f5b48643f83fdf1c11c996cca39a0b55a92e"
SCHEMA = "flexpart-gpu.seeded-release-ensembles.v1"
VERSION = 1  # Of the instrument. run-corpus.sh runs this one.
# The profile rows do not depend on the seed except for their numbers, and #650 has checked them.
LEFT_OUT = ("P",)


def text_sha256(path):
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def seeded_driver():
    """The driver that the launcher derives from that of #650."""
    text = DRIVER.read_bytes().replace(b"\r\n", b"\n").decode("utf-8")
    for old, new in (("  use random_mod, only: alloc_random,", "  use random_mod, only: validation_seed_offset, iseed2, alloc_random,"),
                     ("    idummy=-320\n", "    idummy=-320-validation_seed_offset()\n"
                      "    write(*,'(A,3(1X,I0))') 'VALIDATION_RNG_INITIAL_STATE', iseed1(0), iseed2(0), idummy\n")):
        require(text.count(old) == 1, "the driver of #650 has no unique place for the seed")
        text = text.replace(old, new)
    return text


def identities():
    return load(REGISTRATION)["original_ensembles"]["identities"]


# ---------------------------------------------------------------- original runs

def instrument_build():
    """Folder and record of the admitted instrument build."""
    admitted = load(PROGRAMS)["instrument_executable_sha256"]
    root = release.shared_cache(ROOT) / seedable.INSTRUMENTS[VERSION].cache
    for path in sorted(root.glob("*/build.json")):
        record = load(path)
        if record["oracle_executable_sha256"] == admitted:
            require(release.build_artifacts(path.parent / "artifacts/FLEXPART") == record["artifacts_sha256"],
                    f"{path.parent} has other objects than its receipt")
            return path.parent, record
    raise ValueError(f"no build of the admitted instrument {admitted} below {root}")


def view(status, output):
    """A probe view in which the objects of the instrument replace those of the pristine build."""
    folder, record = instrument_build()
    document = probe.prepare_view(status, output)
    require(document["build"]["oracle_executable_sha256"] == load(PROGRAMS)["pristine_executable_sha256"],
            "the view has another pristine build than the admitted one")
    objects = {name: digest for name, digest in record["artifacts_sha256"].items() if name.endswith((".o", ".mod"))}
    require(objects.keys() == document["objects_sha256"].keys(), "the instrument has other objects than the pristine build")
    for name in objects:
        shutil.copyfile(folder / "artifacts" / name, output / "flexpart/src" / name)
    changed = sorted(name for name in objects if objects[name] != document["objects_sha256"][name])
    require(changed == sorted(set(record["changed_products"]) - {"FLEXPART"}), "other objects changed than the instrument names")
    document["objects_sha256"] = objects
    document["instrument"] = {"build_sha256": sha256(folder / "build.json"), "changed_objects": changed,
                              "oracle_executable_sha256": record["oracle_executable_sha256"],
                              **{name: record["identity"][name] for name in ("pristine_executable_sha256", "contract_sha256", "patch_sha256")}}
    probe.write_json(output / "view.json", document)
    probe.load_view(output)


def record(view_path, runs):
    """Keep two equal runs, if the run without an identity has the bytes of #650."""
    document = probe.load_view(view_path)
    for path in (LAUNCHER, *INPUTS):
        require((view_path / "repository" / path.relative_to(ROOT)).read_bytes() == path.read_bytes().replace(b"\r\n", b"\n"),
                f"the runs used another {path.name}")
    names = ["default", *map(str, identities())]
    for name in [f"{kind}-{name}.txt" for kind in ("output", "state") for name in names] + ["compiler.txt", "driver.sha256"]:
        require(len({(run / name).read_bytes() for run in runs}) == 1, f"the two runs differ in {name}")
    first = runs[0]
    require((first / "output-default.txt").read_bytes() == (ensemble.FIXTURE / "output.txt").read_bytes(),
            "the instrument without an identity does not give the ensemble of #650")
    driver = (first / "driver.sha256").read_text(encoding="utf-8").split()[0]
    require(driver == hashlib.sha256(seeded_driver().encode()).hexdigest(), "the runs used another driver")
    ensembles = {}
    for name in names:
        state = seedable.verify_applied((first / f"state-{name}.txt").read_text(encoding="utf-8"), None if name == "default" else name)
        if name != "default":
            lines = (first / f"output-{name}.txt").read_text(encoding="ascii").splitlines()
            ensembles[name] = {"applied_state": state, "output_sha256": sha256(first / f"output-{name}.txt"),
                               "rows": [line for line in lines if line.split()[0] not in LEFT_OUT]}
    probe.write_json(DOCUMENT, {
        "schema": SCHEMA, "issue": 744, "claim": "Unmodified original routines on the synthetic fields of #650, with the seeds of the "
        "validation instrument. No model run, no candidate and no parity verdict.",
        "registration_sha256": text_sha256(REGISTRATION), "equal_runs": len(runs), "default_gives_the_bytes_of_650": True,
        "compiler": (first / "compiler.txt").read_text(encoding="utf-8").strip(), "driver_sha256": driver,
        "driver_executable_sha256": [(run / "executable.sha256").read_text(encoding="utf-8").split()[0] for run in runs],
        "sources_sha256": {path.relative_to(ROOT).as_posix(): text_sha256(path) for path in (LAUNCHER, *INPUTS)},
        "reference": document["reference"], "build": document["build"], "instrument": document["instrument"], "ensembles": ensembles},
        sort_keys=False)


# ---------------------------------------------------------------- offline check

def check_document(document):
    """Identity of the stored ensembles: registration, sources, programs and initial states."""
    programs = load(PROGRAMS)
    require(document["schema"] == SCHEMA and document["registration_sha256"] == text_sha256(REGISTRATION),
            "the ensembles belong to another registration")
    for name, digest in document["sources_sha256"].items():
        require(text_sha256(ROOT / name) == digest, f"changed after the original runs: {name}")
    require(set(document["sources_sha256"]) == {path.relative_to(ROOT).as_posix() for path in (LAUNCHER, *INPUTS)}, "a source is missing")
    require(document["driver_sha256"] == hashlib.sha256(seeded_driver().encode()).hexdigest(), "the runs used another driver")
    instrument = document["instrument"]
    for name, found in (("instrument_executable_sha256", instrument["oracle_executable_sha256"]),
                        ("pristine_executable_sha256", instrument["pristine_executable_sha256"]),
                        ("pristine_executable_sha256", document["build"]["oracle_executable_sha256"]),
                        ("contract_sha256", instrument["contract_sha256"]), ("patch_sha256", instrument["patch_sha256"]),
                        ("environment", document["reference"]["environment"])):
        require(found == programs[name], f"the ensembles have another {name} than the admitted instrument")
    require(list(document["ensembles"]) == list(map(str, identities())), "not exactly the registered identities are stored")
    for name, entry in document["ensembles"].items():
        require(entry["applied_state"] == seedable.requested_state(name), f"identity {name} has another initial state")


def read(entry, scales):
    """Records of one stored ensemble. ``scales`` are the rows ``G`` of #650, whose last value is one drawn number."""
    data = ensemble.parse_original(entry["rows"])
    fixed = [{cell: row[:-1] for cell, row in rows.items()} for rows in (data["G"], scales)]
    require(data["D"][2] == 0 and fixed[0] == fixed[1], "releases with other bits or other scales than in #650")
    return data | {"G": scales}


def check():
    """What the rule of #650 gives for each identity."""
    require(text_sha256(DOCUMENT) == DOCUMENT_SHA256, f"{DOCUMENT.name} is not the committed document")
    document, registration = load(DOCUMENT), load(ensemble.FIXTURE / "registration.json")
    check_document(document)
    scales, found = ensemble.read_original(ensemble.FIXTURE / "output.txt")["G"], {}
    for name, entry in document["ensembles"].items():
        data = read(entry, scales)
        total, distinct, _ = data["D"]
        require(total == len(data["E"]) * registration["ensemble"]["particles_per_cell"], f"identity {name}: incomplete ensemble")
        verdict = ensemble.judge(registration, list(data["E"].values()), data["F"])
        found[name] = {"passes": ensemble.passes(verdict), "different_start_positions": distinct,
                       "table_mean": [value / data["T"]["n"] for value in data["T"]["first"]],
                       "table_second_moment": [value / data["T"]["n"] for value in data["T"]["second"]], "verdict": verdict}
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    prepared = commands.add_parser("view")
    prepared.add_argument("--build-status", type=Path, required=True)
    prepared.add_argument("--output", type=Path, required=True)
    keep = commands.add_parser("record")
    keep.add_argument("--view", type=Path, required=True)
    keep.add_argument("runs", type=Path, nargs=2)
    commands.add_parser("check")
    options = parser.parse_args()
    if options.command == "view":
        view(options.build_status, options.output)
    elif options.command == "record":
        record(options.view, options.runs)
    else:
        for name, entry in check().items():
            verdict = entry["verdict"]
            print(f"identity {name}: {'meets' if entry['passes'] else 'DOES NOT MEET'} the rule, {len(verdict['failed'])} of "
                  f"{verdict['tests']} tests failed, smallest p {verdict['smallest_p']['p']:.2g} ({verdict['smallest_p']['test']})")


if __name__ == "__main__":
    main()
