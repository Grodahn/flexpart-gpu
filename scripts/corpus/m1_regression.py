#!/usr/bin/env python3
"""Run the M1 cases A-E on a changed implementation and compare them bit by bit (#471).

The registered run of #446 needs unchanged bound sources and a maintainer acceptance. A change
of a bound source therefore blocks it, and this tool does not open that lock: it starts another
test, whose report has another schema and which the registered score rejects. The result says
only whether the changed code repeats the accepted device observation. It is no registered
result, no comparison with the original and no scientific acceptance.

Compared are the prepared winds and, for all five cases, every recorded value of every step:
particle positions, queries, sampled winds, predictor words, stops, status words, fates and
mass ledgers. The accepted observation is bound by its hash in the #446 run manifest.

The accepted observation names its meteorology by JSON digests, a new one by the binary identity
of #553. The new report records both digests of each snapshot and native motion. The comparison
restates the new names in the old scheme, so other content still differs from the accepted one.
"""
import argparse
import json
from pathlib import Path
import shutil
import sys

import m1_registered_run as registered_run
from m1_registered_run import FIXTURE, digest, load, require, write_json

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from meteorology_identity import CURRENT, JSON_V1  # noqa: E402

TEST = "test_m1_unregistered_regression"
SCHEMA = "flexpart-gpu.m1-unregistered-regression.v1"
ACCEPTED, ACCEPTED_REPEAT = "candidate/observation.json", "candidate-repeat/observation.json"
# These differ between two runs of the same executable: wall times, and hashes that include the
# identity of the device context of one process. The accepted run and its repeat prove the list.
PROCESS_KEYS = {"observed_wall_ms", "submit_wall_ms", "device_context_identity", "identity_sha256",
                "target_identity_sha256", "prepared_uv_sha256"}
# The accepted code published a copy of the particles in each step. #511 removed that pass, and no value
# belongs to it. All other operators and their order are still compared.
RETIRED_OPERATOR = "ledger-publish"
# The accepted code wrote the lane as the owner of a predictor state. Since #548 the buffer is reused, so the
# word also names the step. Exactly this one value is accepted for it.
OWNER_WORD = 5
PARTS = ("adapter", "input", "target", "units", "observed_identity", "cases")
SHOWN_DIFFERENCES = 20
# The snapshots and the native motions of the three analyses.
CONTENTS = 6
GEOMETRY, GEOMETRY_SCHEME = "snapshot=", f":identity={CURRENT}"


def accepted_observation(run):
    """The archived observation, if it and its repeat still have the hashes of the accepted run manifest."""
    lines = (FIXTURE / "run-manifest.json").read_text(encoding="utf-8").splitlines()
    for name in (ACCEPTED, ACCEPTED_REPEAT):
        locked = {line.split('"')[3] for line in lines if f'"{name}":' in line}
        require(len(locked) == 1 and digest(run / name) == locked.pop(), "this is not the accepted observation")
    accepted, repeat = load(run / ACCEPTED), load(run / ACCEPTED_REPEAT)
    require(not any(differences(accepted[name], repeat[name], name) for name in PARTS), "the accepted runs differ")
    return accepted


def differences(accepted, observed, path=""):
    """Paths of all leaves that differ. JSON keeps the shortest exact text of every value."""
    if isinstance(accepted, dict) and isinstance(observed, dict):
        return [item for key in sorted((accepted.keys() | observed.keys()) - PROCESS_KEYS)
                for item in (differences(accepted[key], observed[key], f"{path}/{key}")
                             if key in accepted and key in observed else [f"{path}/{key}"])]
    if isinstance(accepted, list) and isinstance(observed, list) and len(accepted) == len(observed):
        return [item for index, pair in enumerate(zip(accepted, observed)) for item in differences(*pair, f"{path}/{index}")]
    return [] if type(accepted) is type(observed) and repr(accepted) == repr(observed) else [path]


def historical_digests(observed):
    """JSON digest of each binary digest, as the new run computed both for the same content."""
    recorded = observed.get("content_identities", {})
    require(recorded.get("schemes") == [CURRENT, JSON_V1], "no content identities in both schemes")
    digests = dict(recorded["sha256"])
    require(len(digests) == len(set(digests.values())) == CONTENTS, "incomplete content identities")
    return digests


def in_historical_scheme(value, digests):
    """Restate the meteorology identities as before #553. Everything else is unchanged."""
    if isinstance(value, dict):
        require(value.get("source_identity_scheme", CURRENT) == CURRENT, "unknown identity scheme")
        return {key: in_historical_scheme(item, digests) for key, item in value.items() if key != "source_identity_scheme"}
    if isinstance(value, list):
        return [in_historical_scheme(item, digests) for item in value]
    if isinstance(value, str) and value.startswith(GEOMETRY):
        require(value.endswith(GEOMETRY_SCHEME), "geometry identity without its scheme")
        name, separator, rest = value.removeprefix(GEOMETRY).removesuffix(GEOMETRY_SCHEME).partition(":")
        return GEOMETRY + digests.get(name, name) + separator + rest
    return digests.get(value, value) if isinstance(value, str) else value


def leaves(value):
    if isinstance(value, dict):
        return sum(leaves(item) for key, item in value.items() if key not in PROCESS_KEYS)
    if isinstance(value, list):
        return sum(map(leaves, value))
    return 1


def step_tag(step):
    """The step part of an owner word, as `RetirementRecords::tag` writes it."""
    return (step + 1) << 4


def with_step_owners(cases):
    """The accepted cases with the owner words that the reused predictor buffer needs. Unowned lanes stay."""
    def lane_of(lane, step):
        words = lane.get("predictor_state_words")
        if not words or words[OWNER_WORD] != lane["lane"]:
            return lane
        return lane | {"predictor_state_words": [*words[:OWNER_WORD], lane["lane"] ^ step_tag(step), *words[OWNER_WORD + 1:]]}
    return {name: case | {"steps": [step | {"lanes": [lane_of(lane, index) for lane in step["lanes"]]}
                                    for index, step in enumerate(case["steps"])]} for name, case in cases.items()}


def compare(accepted, observed):
    """Bitwise verdict of one regression report against the accepted observation."""
    require(observed["schema"] == SCHEMA and observed["claim"] == "NO_REGISTERED_RESULT", "no regression report")
    require(observed["state"] == "COMPLETE" and observed["permit_sha256"] is None, "incomplete regression report")
    require(len(accepted["cases"]) == 5 and all(case["state"] == "COMPLETE" for case in observed["cases"].values()),
            "incomplete cases")
    accepted = accepted | {"cases": with_step_owners({name: case | {"steps": [
        step | {"operators": [name for name in step["operators"] if name != RETIRED_OPERATOR]} for step in case["steps"]]}
        for name, case in accepted["cases"].items()})}
    digests = historical_digests(observed)
    observed = observed | {name: in_historical_scheme(observed[name], digests) for name in PARTS}
    parts = {name: differences(accepted[name], observed[name], name) for name in PARTS}
    changed = [path for paths in parts.values() for path in paths]
    return {
        "bit_identical": not changed, "differing_values": len(changed), "first_differences": changed[:SHOWN_DIFFERENCES],
        "cases": {name: {"steps": len(case["steps"]), "compared_values": leaves(case),
                         "differing_values": len(differences(case, observed["cases"].get(name)))}
                  for name, case in accepted["cases"].items()},
        "accepted_shaders_changed": sorted(name for name in accepted["shader_sha256"].keys() | observed["shader_sha256"].keys()
                                           if accepted["shader_sha256"].get(name) != observed["shader_sha256"].get(name))}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("accepted", type=Path, help="run directory of the accepted #446 run (read only)")
    parser.add_argument("output", type=Path, help="new directory")
    args = parser.parse_args()
    run, output = args.accepted.resolve(), args.output.resolve()
    accepted = accepted_observation(run)
    source = registered_run.source_state()
    output.mkdir(parents=True)
    shutil.copytree(run / "inputs/cases", output / "inputs/cases")
    registered_run.build_candidate(output)
    process = registered_run.candidate_process(output, "candidate", TEST)
    require((process["exit_code"], process["passed_tests"]) == (0, 1), "the regression run failed; read process.log")
    observed = load(output / "candidate/observation.json")
    require(observed["candidate_executable_sha256"] == process["executable_sha256"], "another executable")
    result = {"schema": "flexpart-gpu.m1-regression-comparison.v1", "claim": "NO_REGISTERED_RESULT", "candidate_source": source,
              "candidate_executable_sha256": process["executable_sha256"], "adapter": observed["adapter"],
              "accepted_observation_sha256": digest(run / ACCEPTED),
              "observation_sha256": digest(output / "candidate/observation.json"), **compare(accepted, observed)}
    write_json(output / "comparison.json", result)
    print(json.dumps(result, indent=2))
    require(result["bit_identical"], "the changed implementation does not repeat the accepted observation")


if __name__ == "__main__":
    main()
