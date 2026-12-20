#!/usr/bin/env python3
"""Rebaseline the production GPU M1 route against the FLEXPART 11.2 reference (#325).

Evidence level: paired original FLEXPART 11.2 (#320) and real-hardware GPU
diagnostic/field checks. This is not a trajectory acceptance: no tolerance is
introduced or changed, and #292 keeps the scientific trajectory contract.

Subcommands

* ``stage``   admits the #320 handoff (rehashing the data-root outputs) and builds
  read-only views of the 11.2 original outputs in the layout the unchanged
  candidate harnesses read. Views are hard links/junctions, never copies.
* ``execute`` runs the existing candidate harnesses on the hardware adapter:
  #272 initializer, #293 native geometry, #294 prepared wind (run and repeat),
  #281 same-point winds, #286 stage-local X, #270 forward replay and the
  #288 uninterrupted production trajectory (run and repeat).
* ``compare`` recomputes every comparison against the 11.2 original bytes with
  the existing policies and publishes the versioned fixture.
* ``verify``  re-checks the committed fixture offline (CI).

The candidate harnesses keep their compile-time #277/#280 input locks. Those
locks only admit candidate inputs; ``compare`` proves that every locked byte
string equals the corresponding #320 11.2 artifact before using a harness
observation, and all verdicts here are computed against the 11.2 originals.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "provenance"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_provenance as provenance  # noqa: E402

ISSUE = 325
CASE_ID = "M1-ERA5-DET-320"
REFERENCE_FIXTURE = ROOT / "fixtures/etex/m1-reference-11.2-v1"
FIXTURE = ROOT / "fixtures/etex/m1-rebaseline-11.2-v1"
PIN_11_2 = "d511c8cf8877a7fd1e57c48308706d0930687a62"
RUN_320 = "Target/issue-320/run-4"
MEMBERS = ("1994102321", "1994102400", "1994102403")
INITIALIZER_CASES = ("era5", "first", "no_match", "ordering")
ADAPTER_NAME = "NVIDIA GeForce MX150"

# Candidate harnesses in execution order: (name, cargo selector, report env, extra env).
LIB = ("--locked", "--features", "era5-petterssen-replay", "--lib")
HARNESSES = (
    ("initializer-272", ("--locked", "--test", "shared_height_era5_gpu",
                         "test_shared_height_era5_matches_original_initializer"), True),
    ("geometry-293", (*LIB, "test_m1_native_geometry_observation"), True),
    ("wind-294", (*LIB, "test_m1_prepared_wind_observation"), True),
    ("wind-294-repeat", (*LIB, "test_m1_prepared_wind_observation"), True),
    ("same-point-281", (*LIB, "test_era5_frozen_original_winds_on_resident_gpu"), False),
    ("petterssen-x-286", (*LIB, "test_m1_frozen_petterssen_x_displacement"), False),
    ("forward-270", (*LIB, "test_era5_petterssen_forward_production"), False),
    ("trajectory-288", (*LIB, "test_m1_paired_production_trajectory"), False),
    ("trajectory-288-repeat", (*LIB, "test_m1_paired_production_trajectory"), False),
)


class RebaselineError(ValueError):
    """A prerequisite, identity or observation is missing or contradicts the contract."""


def require(condition, detail):
    if not condition:
        raise RebaselineError(detail)


def load(path):
    with Path(path).open(encoding="utf-8") as stream:
        return json.load(stream)


def write_json(path, value):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=2, allow_nan=False, sort_keys=True)
        stream.write("\n")


def digest(path):
    return provenance.digest(Path(path))


def data_root():
    root = os.environ.get("FLEXPART_DATA_ROOT")
    require(root, "FLEXPART_DATA_ROOT is required")
    return Path(root)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def candidate_source_state():
    """Candidate revision and cleanliness; the harness build must be attributable."""
    return {"revision": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}


# --------------------------------------------------------------------- stage


def admitted_reference(root):
    """Admit the #320 fixture and its data-root outputs fail-closed (11.2 only)."""
    import m1_reference_11_2 as reference

    try:
        handoff = reference.verify_handoff(REFERENCE_FIXTURE, reference.target_selection(), data_root=root)
    except ValueError as error:
        raise RebaselineError(f"#320 handoff rejected: {error}") from error
    verdict = "ADMITTED_WITH_DATA_ROOT_REHASH"
    require(handoff["reference"]["pinned_commit"] == PIN_11_2
            and handoff["case"]["successor_case_id"] == CASE_ID
            and handoff["state"] == "ORIGINAL_REFERENCE_COMPLETE",
            "the #320 handoff is not the 11.2 M1-ERA5-DET-320 reference")
    return verdict, handoff


def link(source, target):
    """Expose an original file under the harness layout without copying bytes."""
    require(source.is_file(), f"missing original output {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    os.link(source, target)
    return {"source": str(source), "sha256": digest(target)}


def junction(source, target):
    require(source.is_dir(), f"missing original directory {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(source), str(target))
    else:
        target.symlink_to(source, target_is_directory=True)
    return {"source": str(source)}


def stage(args):
    root = data_root()
    run = root / RUN_320
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    verdict, handoff = admitted_reference(root)
    stage_320 = load(run / "inputs/stage.json")
    views = output / "views"
    entries = {}

    # #272 harness layout: inputs, outputs, executable and a run receipt.
    initializer = views / "initializer"
    for name in ("inputs.json", *(f"{case}.input" for case in INITIALIZER_CASES)):
        entries[f"initializer/{name}"] = link(run / "inputs/initializer" / name, initializer / name)
    for case in INITIALIZER_CASES:
        name = f"{case}.output"
        entries[f"initializer/{name}"] = link(run / "original/fields/initializer" / name, initializer / name)
    executable = "shared-height-initializer-oracle"
    entries[f"initializer/{executable}"] = link(run / "original/probes/initializer" / executable,
                                                initializer / executable)
    lock = dict(line.split("  ", 1)[::-1] for line in
                (REFERENCE_FIXTURE / "initializer/oracle-output.sha256.txt").read_text().splitlines())
    build = dict(line.split("  ", 1)[::-1] for line in
                 (run / "original/probes/initializer/build.sha256").read_text().splitlines())
    require(entries[f"initializer/{executable}"]["sha256"] == build[executable],
            "11.2 initializer probe executable differs from its #320 build receipt")
    for case in INITIALIZER_CASES:
        require(entries[f"initializer/{case}.output"]["sha256"] == lock[f"{case}.output"],
                f"11.2 initializer output {case} differs from the #320 lock")
    for case in INITIALIZER_CASES:
        require(entries[f"initializer/{case}.input"]["sha256"] ==
                stage_320["initializer"]["inputs"][case]["sha256"],
                f"11.2 initializer input {case} differs from the #320 stage")
    receipt = "".join(f"{entries[f'initializer/{name}']['sha256']}  {name}\n"
                      for name in (executable, *(f"{case}.output" for case in INITIALIZER_CASES)))
    (initializer / "run.sha256").write_text(receipt, encoding="utf-8", newline="\n")
    entries["initializer/run.sha256"] = {"derived_from": "#320 build.sha256 and oracle-output.sha256.txt",
                                         "sha256": digest(initializer / "run.sha256")}

    # #270/#281/#288/#293/#294 read the original reference heights and native U/V here.
    petterssen = views / "petterssen"
    probe_lock = dict(line.split("  ", 1)[::-1] for line in
                      (REFERENCE_FIXTURE / "petterssen/oracle-outputs.sha256.txt").read_text().splitlines())
    for name in ("oracle.txt", *(f"{member}.uv.f32" for member in (*MEMBERS, "1994102406"))):
        entries[f"petterssen/{name}"] = link(run / "original/fields/petterssen" / name, petterssen / name)
        require(entries[f"petterssen/{name}"]["sha256"] == probe_lock.get(name, probe_lock.get(f"./{name}")),
                f"11.2 Petterssen output {name} differs from the #320 lock")
    name = "era5-petterssen-oracle"
    entries[f"petterssen/{name}"] = link(run / "original/probes/petterssen" / name, petterssen / name)
    require(entries[f"petterssen/{name}"]["sha256"] == probe_lock[name],
            "11.2 Petterssen probe executable differs from the #320 lock")
    manifest = load(REFERENCE_FIXTURE / "run-manifest.json")
    probe, = (row for row in manifest["executions"] if row["realization"]["mode"] == "probe/petterssen")
    require(probe["oracle_executable_sha256"] == probe_lock[name], "#320 probe execution identity")
    (petterssen / "inputs.sha256").write_text(
        "".join(f"{value}  {key}\n" for key, value in sorted(probe["inputs_sha256"].items())),
        encoding="utf-8", newline="\n")
    entries["petterssen/inputs.sha256"] = {
        "derived_from": f"#320 run-manifest probe/petterssen execution {probe['execution_id']} inputs_sha256",
        "sha256": digest(petterssen / "inputs.sha256")}
    # #288 reads the staged physical options below `frozen/options`.
    entries["trajectory/frozen"] = junction(run / "inputs/trajectory", views / "trajectory" / "frozen")

    write_json(output / "stage.json", {
        "schema": "flexpart-gpu.m1-rebaseline-stage.v1", "issue": ISSUE, "case_id": CASE_ID,
        "reference": handoff["reference"], "reference_verdict": verdict,
        "reference_handoff_sha256": digest(REFERENCE_FIXTURE / "handoff.json"),
        "data_root_run": RUN_320, "views": entries,
        "inputs": {"handoff": str(args.handoff.resolve()), "members": str(args.members.resolve()),
                   "reader": str(args.reader.resolve())},
        "candidate_source": candidate_source_state(),
    })
    print(json.dumps({"state": "STAGED", "output": str(output)}))
    return 0


# ------------------------------------------------------------------- execute


EXECUTABLE = re.compile(r"Running .*?\((?P<path>[^)]+)\)")


def harness_environment(output, staged, name):
    candidate = output / "candidate"
    env = os.environ | {
        "FLEXPART_GPU_BACKEND": "vulkan", "WGPU_BACKEND": "vulkan", "FLEXPART_GPU_SOFTWARE": "0",
        "WGPU_FORCE_FALLBACK_ADAPTER": "0", "WGPU_ADAPTER_NAME": ADAPTER_NAME,
        "FLEXPART_GPU_VALIDATION": "0", "FLEXPART_GPU_COMPACTION": "0",
        "FLEXPART_270_HANDOFF": staged["inputs"]["handoff"], "FLEXPART_270_MEMBERS": staged["inputs"]["members"],
        "FLEXPART_270_ORACLE": str(output / "views/petterssen"),
        "FLEXPART_281_READER": staged["inputs"]["reader"],
    }
    specific = {
        "initializer-272": {"FLEXPART_272_REFERENCE": "11.2",
                            "FLEXPART_272_ORACLE": str(output / "views/initializer"),
                            "FLEXPART_272_HANDOFF": staged["inputs"]["handoff"],
                            "FLEXPART_272_MEMBERS": staged["inputs"]["members"],
                            "FLEXPART_272_REPORT": str(candidate / "initializer-272.json"),
                            "FLEXPART_311_CANDIDATE": str(candidate / "initializer-272-observation.json")},
        "geometry-293": {"FLEXPART_293_SUPPORT": str(ROOT / "fixtures/etex/m1-native-geometry-v1/support.json"),
                         "FLEXPART_293_CANDIDATE": str(candidate / "geometry-293.json")},
        "wind-294": {"FLEXPART_294_CANDIDATE": str(candidate / "wind-294")},
        "wind-294-repeat": {"FLEXPART_294_CANDIDATE": str(candidate / "wind-294-repeat")},
        "same-point-281": {"FLEXPART_281_REPORT": str(candidate / "same-point-281.json")},
        "petterssen-x-286": {"FLEXPART_286_REPORT": str(candidate / "petterssen-x-286.json")},
        "forward-270": {"FLEXPART_270_REFERENCE": "11.2",
                        "FLEXPART_270_REPORT": str(candidate / "forward-270.json")},
        "trajectory-288": {"FLEXPART_288_ORIGINAL": str(output / "views/trajectory"),
                           "FLEXPART_288_REPORT": str(candidate / "trajectory-288.json")},
        "trajectory-288-repeat": {"FLEXPART_288_ORIGINAL": str(output / "views/trajectory"),
                                  "FLEXPART_288_REPORT": str(candidate / "trajectory-288-repeat.json")},
    }[name]
    for key in ("wind-294", "wind-294-repeat"):
        if name == key:
            (candidate / key).mkdir()
    return env | specific


def passed_tests(text):
    """Count passed tests from libtest summaries; test names interleave with --nocapture output."""
    return sum(int(count) for count in re.findall(r"^test result: ok\. (\d+) passed;", text, re.MULTILINE))


def execute(args):
    output = args.output.resolve()
    staged = load(output / "stage.json")
    source = candidate_source_state()
    require(not source["dirty"], "commit the candidate before executing the harnesses")
    candidate = output / "candidate"
    logs = candidate / "logs"
    logs.mkdir(parents=True, exist_ok=args.resume)
    records = load(candidate / "execution.json")["harnesses"] if args.resume else {}
    for name, selector, ignored in HARNESSES:
        if name in records and records[name]["exit_code"] == 0 and records[name]["passed_tests"] == 1:
            continue
        command = ["cargo", "test", *selector[:-1], selector[-1], "--", "--exact", "--nocapture",
                   "--test-threads=1", *(["--ignored"] if ignored else [])]
        if "--lib" in selector:
            # Library test paths are module-qualified; match the function name only.
            command.remove("--exact")
        env = harness_environment(output, staged, name)
        log = logs / f"{name}.log"
        with log.open("wb") as stream:
            exit_code = subprocess.run(command, cwd=ROOT, env=env, stdout=stream,
                                       stderr=subprocess.STDOUT, check=False).returncode
        text = log.read_text(encoding="utf-8", errors="replace")
        executables = [Path(match.group("path")) for match in EXECUTABLE.finditer(text)]
        records[name] = {"command": command, "exit_code": exit_code, "log": log.relative_to(output).as_posix(),
                         "log_sha256": digest(log), "passed_tests": passed_tests(text),
                         "executable": str(executables[-1]) if executables else None,
                         "executable_sha256": digest(ROOT / executables[-1]) if executables else None,
                         "environment": {key: env[key] for key in sorted(env)
                                         if key.startswith(("FLEXPART_", "WGPU_"))
                                         and key != "FLEXPART_DATA_ROOT"}}
        print(json.dumps({"harness": name, "exit_code": exit_code, "tests": records[name]["passed_tests"]}),
              flush=True)
        (candidate / "execution.json").unlink(missing_ok=True)
        write_json(candidate / "execution.json", {"schema": "flexpart-gpu.m1-rebaseline-execution.v1",
                                                  "candidate_source": source, "harnesses": records})
        require(exit_code == 0 and records[name]["passed_tests"] == 1, f"harness {name} failed; see {log}")
    require(candidate_source_state() == source, "candidate source changed during execution")
    print(json.dumps({"state": "EXECUTED", "harnesses": len(records)}))
    return 0


# -------------------------------------------------------------------- driver


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    staging = commands.add_parser("stage")
    staging.add_argument("--output", type=Path, required=True)
    staging.add_argument("--handoff", type=Path, required=True, help="#264 typed snapshot/motion handoff")
    staging.add_argument("--members", type=Path, required=True, help="#270 staged candidate members")
    staging.add_argument("--reader", type=Path, required=True, help="#266 reader-review-4 envelopes")
    running = commands.add_parser("execute")
    running.add_argument("--output", type=Path, required=True)
    running.add_argument("--resume", action="store_true", help="skip harnesses that already passed")
    args = parser.parse_args(argv)
    try:
        return {"stage": stage, "execute": execute}[args.command](args)
    except (RebaselineError, OSError, KeyError, subprocess.CalledProcessError) as error:
        print(json.dumps({"state": "BLOCKED", "reason": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
