#!/usr/bin/env python3
"""Run the registered M1 cases A-E in both programs and score them (#446).

The registration of #292 owns cases, limits and fates. ``m1_registration.verify`` with
``for_execution=True`` is the only lock, and this tool cannot open it: it needs a maintainer
acceptance, a reviewed revision, unchanged bound sources and the observed identity.

Subcommands, in order. Every one writes new files below one new run directory:

* ``stage``    renders the options of the cases from their manifests and copies the recipe.
* ``observe``  builds the traced original, runs the field probe of the original and prepares
  the GPU fields and drivers. It writes the observed execution identity. No time step.
* ``admit``    gives that identity to the registration verifier and writes the permit.
* ``execute``  runs the original cases (with repeats) and two fresh GPU processes.
* ``compare``  observes the identity again, verifies the #53 manifest and scores.
* ``publish``  copies the compact evidence of one compared run into a fixture directory.
* ``verify``   scores the published evidence again (offline).

``stage --qualification`` stages the accepted #320 case instead. ``qualify`` runs only the
original on it and requires the published #320 trace. It is a regression of the runner, not
a registered case.

Evidence level of a scored run: paired FLEXPART 11.2 oracle validation on hardware.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/provenance"), str(Path(__file__).resolve().parent)]
import m1_execution_permit as permits  # noqa: E402
from m1_execution_permit import QUALIFICATION_CASE, Blocked, require, sha256  # noqa: E402
import m1_reference_11_2 as reference  # noqa: E402
import m1_registered_score as scoring  # noqa: E402
import m1_registration as registered  # noqa: E402
import oracle_reference  # noqa: E402
import run_provenance as provenance  # noqa: E402

IDENTITY_SCHEMA = registered.binding.IDENTITY_SCHEMA
FIXTURE = ROOT / "fixtures/etex/m1-validation-446-v1"
TEMPLATE_RUN = "Target/issue-320/run-4/inputs"
READER = "Target/issue-266/reader-review-4"
# Copies in the run directory. The field stage and observe_identity require the same bytes as in READER.
READER_COPY = "field-probe/fields/readers"
OBSERVER_IMAGE = "flexpart-415-observer:resolute"
DECODER_IMAGE = "flexpart-gpu-cdo-302:2.6.5"
ADAPTER_NAME = "NVIDIA GeForce MX150"
DECODED = "decode/cases.json"
CANDIDATES = ("candidate", "candidate-repeat")
IDENTITY_TEST = "test_m1_registered_identity_observation"
TRAJECTORY_TEST = "test_m1_registered_trajectories"
BUILD = ("cargo", "test", "--locked", "--features", "era5-petterssen-replay", "--lib", "--no-run", "--message-format=json")
# Files of this repository that produce or judge the evidence and that the registration does not bind.
RECIPE = (
    "scripts/corpus/m1_registered_run.py", "scripts/corpus/m1_registered_score.py",
    "scripts/corpus/m1_execution_permit.py", "scripts/corpus/m1_trajectory.py",
    "scripts/corpus/m1_reference_11_2.py", "scripts/corpus/m1_reference_11_2_original.sh",
    "scripts/corpus/trace_m1_wind_decision.gdb.py", "scripts/corpus/decode_m1_reference_11_2.py",
    "scripts/corpus/m1_reference_11_2_observer_resolute.Dockerfile", "scripts/provenance/run_provenance.py",
    "scripts/oracle_reference.py", "scripts/oracle_environment.py", "scripts/oracle_routine_probe.py",
    "src/gpu/meteorology/m1_paired_production.rs", "src/gpu/meteorology/m1_registered_cases.rs", "Cargo.lock",
)
PUBLISHED = ("verdict.json", "evidence.json", "report.md", "identity.json", "permit.json", "run-manifest.json")


def load(path):
    return json.loads(Path(path).read_bytes())


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=1, sort_keys=True, allow_nan=False)
        stream.write("\n")


def digest(path):
    return provenance.digest(path)


def source_state():
    return {"revision": registered.git("rev-parse", "HEAD"), "dirty": bool(registered.git("status", "--porcelain"))}


def files_below(directory):
    return {path.relative_to(directory).as_posix(): digest(path) for path in sorted(directory.rglob("*")) if path.is_file()}


# ------------------------------------------------------------------- stage


def stage_case(directory, options, template):
    """One run directory of the original: rendered options, qualified ancillary files and paths."""
    (directory / "options/SPECIES").mkdir(parents=True)
    (directory / "output").mkdir()
    for name, text in options.items():
        (directory / "options" / name).write_bytes(text)
    for name in load(reference.FIXTURE / "preflight-11.2.json")["ancillary_options_sha256"]:
        shutil.copyfile(template / "options" / name, directory / "options" / name)
    for name in ("pathnames", "AVAILABLE"):
        shutil.copyfile(template / name, directory / name)
    directory.with_name(f"{directory.name}.sha256").write_bytes(reference.sha256_listing(directory))


def stage(args):
    source = source_state()
    require(args.qualification or not source["dirty"], "a registered run needs a clean commit")
    run, root = args.run.resolve(), registered.data_root().resolve()
    require(run.is_relative_to(root / "Target") and not run.exists(), "the run directory must be new and below FLEXPART_DATA_ROOT/Target")
    selection = oracle_reference.resolve_reference()
    build = reference.verify_build(args.build_status, selection)
    checkout = reference.verify_source(args.source.resolve(), selection)
    template = root / TEMPLATE_RUN / "trajectory"
    bound = {name.removeprefix("trajectory/"): value for name, value in
             load(reference.FIXTURE / "run-manifest.json")["artifacts"]["inputs"].items() if name.startswith("trajectory/")}
    require(files_below(template) == bound, "the qualified #320 inputs changed")
    cases = run / "inputs/cases"
    if args.qualification:
        options = {name: (template / "options" / name).read_bytes() for name in registered.OPTION_FILES}
        stage_case(cases / QUALIFICATION_CASE, options, template)
    else:
        for name in registered.CASES:
            manifest = load(registered.CASE_DIR / f"{registered.case_id(name)}.json")
            options = {key: text.encode() for key, text in registered.run_options(name, manifest).items()}
            stage_case(cases / registered.case_id(name), options, template)
    for path in RECIPE:
        # Hashes of the committed text, independent of the line endings of this checkout.
        target = run / "recipe" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / path).read_bytes().replace(b"\r\n", b"\n"))
    write_json(run / "inputs/stage.json", {
        "schema": "flexpart-gpu.m1-registered-stage.v1", "issue": 446, "qualification": args.qualification,
        "candidate_source": source, "build": build, "build_status": str(args.build_status.resolve()), "source": checkout,
        "environment": selection.environment, "inputs_sha256": files_below(run / "inputs"), "recipe_sha256": files_below(run / "recipe"),
        "registration_file_sha256": digest(permits.REGISTRATION),
        "images": {name: image_id(name) for name in (OBSERVER_IMAGE, DECODER_IMAGE)}})
    print(json.dumps({"state": "STAGED", "run": str(run), "cases": sorted(p.name for p in cases.iterdir() if p.is_dir())}))


def image_id(name):
    return subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", name], check=True, capture_output=True,
                          text=True).stdout.strip()


def staged(run):
    """The stage receipt, if the inputs, the recipe and the source still are what it names."""
    receipt = load(run / "inputs/stage.json")
    inputs = files_below(run / "inputs")
    del inputs["stage.json"]
    require(inputs == receipt["inputs_sha256"] and files_below(run / "recipe") == receipt["recipe_sha256"],
            "staged inputs changed")
    for path in RECIPE:
        require(registered.source_hash(path) == receipt["recipe_sha256"][path], f"recipe changed after the stage: {path}")
    require(receipt["registration_file_sha256"] == digest(permits.REGISTRATION), "registration changed after the stage")
    require(receipt["qualification"] or source_state() == receipt["candidate_source"], "candidate source changed after the stage")
    require(receipt["images"] == {name: image_id(name) for name in receipt["images"]}, "container image changed after the stage")
    return receipt


# ---------------------------------------------------------------- programs


def container(run, receipt, image, command, *, reference_mounts):
    """Run one stage without a network. Everything except the run directory is read-only."""
    def mount(source, target, read_only=True):
        return ["--mount", f"type=bind,source={source},target={target}" + (",readonly" if read_only else "")]
    line = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "", "-e", "PYTHONDONTWRITEBYTECODE=1",
            *mount(ROOT, "/repo"), *mount(run, "/run", False)]
    if reference_mounts:
        line += [*mount(receipt["build"]["cache_dir"], "/cache"), *mount(receipt["source"]["path"], "/source"),
                 *mount(registered.data_root(), "/data")]
    log = run / "logs" / f"{command[-1].strip('/').replace('/', '-')}.log"
    log.parent.mkdir(exist_ok=True)
    with log.open("xb") as stream:
        code = subprocess.run([*line, receipt["images"][image], *command], stdout=stream, stderr=subprocess.STDOUT,
                              env=os.environ | {"MSYS_NO_PATHCONV": "1"}, check=False).returncode
    tail = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
    require(code == 0, f"{command[-1]} failed with exit code {code}: {' | '.join(tail)}")


def original_stage(run, receipt, name):
    container(run, receipt, OBSERVER_IMAGE, ["bash", "/repo/scripts/corpus/m1_reference_11_2_original.sh", name], reference_mounts=True)


def decode(run, receipt):
    # The decoder image has an unprivileged user, so the host makes its output directory.
    (run / "decode").mkdir()
    container(run, receipt, DECODER_IMAGE, ["/opt/conda/bin/python3", "/repo/scripts/corpus/decode_m1_reference_11_2.py", "--cases",
                                            "/run/original/cases", f"/run/{DECODED}"], reference_mounts=False)


def build_candidate(run):
    """Build once and keep a copy, so that every GPU process runs the same bytes."""
    result = subprocess.run(BUILD, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)
    require(result.returncode == 0, f"the candidate does not build: {result.stderr[-2000:]}")
    found = [row["executable"] for row in map(json.loads, filter(lambda line: line.startswith("{"), result.stdout.splitlines()))
             if row.get("reason") == "compiler-artifact" and row.get("executable") and row["profile"]["test"]]
    require(len(found) == 1, "ambiguous candidate executable")
    target = run / "candidate-build" / "flexpart_gpu_tests.exe"
    target.parent.mkdir()
    shutil.copyfile(found[0], target)
    target.chmod(0o755)
    return target


def candidate_environment(run, name):
    target = registered.data_root() / "Target"
    kept = {key: value for key, value in os.environ.items() if not key.startswith(("FLEXPART_", "WGPU_"))}
    return kept | {
        "FLEXPART_GPU_BACKEND": "vulkan", "WGPU_BACKEND": "vulkan", "FLEXPART_GPU_SOFTWARE": "0",
        "WGPU_FORCE_FALLBACK_ADAPTER": "0", "WGPU_ADAPTER_NAME": ADAPTER_NAME, "FLEXPART_GPU_VALIDATION": "0",
        "FLEXPART_GPU_COMPACTION": "0", "FLEXPART_270_HANDOFF": str(target / "issue-374/handoff"),
        "FLEXPART_270_MEMBERS": str(target / "issue-374/members"),
        "FLEXPART_270_ORACLE": str(target / "issue-424/run-1/views/petterssen"),
        "FLEXPART_281_READER": str(registered.data_root() / READER), "FLEXPART_446_CASES": str(run / "inputs/cases"),
        "FLEXPART_446_FIELDS": str(run / name), "FLEXPART_446_REPORT": str(run / name / "observation.json"),
        "FLEXPART_446_PERMIT": str(run / "permit.json")}


def candidate_process(run, name, test):
    """One fresh GPU process. Its report stays, whatever happened."""
    directory = run / name
    directory.mkdir()
    environment = candidate_environment(run, name)
    with (directory / "process.log").open("xb") as stream:
        code = subprocess.run([str(run / "candidate-build/flexpart_gpu_tests.exe"), test, "--ignored", "--nocapture", "--test-threads=1"],
                              cwd=ROOT, env=environment, stdout=stream, stderr=subprocess.STDOUT, check=False).returncode
    text = (directory / "process.log").read_text(encoding="utf-8", errors="replace")
    passed = re.findall(r"^test result: ok\. (\d+) passed;", text, re.MULTILINE)
    record = {"test": test, "exit_code": code, "passed_tests": sum(map(int, passed)),
              "executable_sha256": digest(run / "candidate-build/flexpart_gpu_tests.exe"),
              "environment": {key: value for key, value in environment.items() if key.startswith(("FLEXPART_", "WGPU_"))}}
    write_json(directory / "process.json", record)
    return record


# ---------------------------------------------------------------- identity


def check_process(run, name):
    """The report of one GPU process, bound to its executable, shaders and observer sources."""
    process, report = load(run / name / "process.json"), load(run / name / "observation.json")
    check_report(report, process, digest(permits.REGISTRATION))
    require(process["executable_sha256"] == digest(run / "candidate-build/flexpart_gpu_tests.exe"), "changed candidate executable")
    return process, report


def check_report(report, process, registration_file):
    require(report["schema"] == scoring.OBSERVATION_SCHEMA, "unknown candidate report")
    require(report["registration_file_sha256"] == registration_file, "the candidate read another registration")
    require(report["candidate_executable_sha256"] == process["executable_sha256"], "another candidate executable")
    bound = load(permits.REGISTRATION)["bound_sources"]
    shaders = {path: value for path, value in bound.items() if path.endswith(".wgsl")}
    require({f"src/shaders/{name}.wgsl" for name in report["shader_sha256"]} == set(shaders), "another set of shaders")
    for path, value in [*((f"src/shaders/{n}.wgsl", v) for n, v in report["shader_sha256"].items()),
                        *((f"src/gpu/meteorology/{n}", v) for n, v in report["observer_sha256"].items())]:
        # The build embeds the bytes of the checkout. The registration binds the text with LF.
        require(value == digest(ROOT / path), f"the executable was built from another {path}")
        require(path not in shaders or registered.source_hash(path) == shaders[path], f"changed bound shader {path}")


def adapter_label(report):
    adapter = report["adapter"]
    require(adapter["adapter_class"] == "hardware_gpu" and adapter["backend"] == "vulkan"
            and adapter["software_fallback_requested"] is False, "BLOCKED: no hardware Vulkan adapter")
    return f"{adapter['name']}/Vulkan"


def support_hash(block, grids):
    """Hash of the node block of one case, in the order of ``m1_registration.publish``."""
    (i, j, k), (nx, ny, nz) = block["origin"], block["shape"]
    data = bytearray()
    for program in grids:
        for member in program:
            for component in range(3):
                for level in range(k, k + nz):
                    for row in range(j, j + ny):
                        at = component * registered.NODES + i + registered.GRID["nx"] * (row + registered.GRID["ny"] * level)
                        data += member[at:at + nx].tobytes()
    return sha256(bytes(data))


def observe_identity(run, receipt, report, name):
    """Assemble the execution identity from the bytes that both programs consumed.

    The registration only selects what to look at: the node block of a case. Every value
    is measured here, in the container or in the GPU process.
    """
    execution = load(run / "original/execution.json")
    selection = oracle_reference.resolve_reference()
    build = reference.verify_build(receipt["build_status"], selection)
    require(build == receipt["build"] and execution["oracle_executable_sha256"] == build["oracle_executable_sha256"]
            and execution["build_receipt_sha256"] == build["build_receipt_sha256"], "the container used another build")
    reference.verify_source(Path(receipt["source"]["path"]), selection)
    profile = load(selection.manifest_path)["execution_profile"]
    require(profile["runtime_environment"] == execution["runtime_environment"], "another runtime environment of the original")
    for case, files in execution["cases"].items():
        require({f"cases/{case}/{path}": value for path, value in files.items()}.items() <= receipt["inputs_sha256"].items(),
                "the container read other options")

    originals = [(run / f"field-probe/fields/output/{m}.prepared.f32").read_bytes() for m in registered.MEMBERS]
    parts = [registered.read_prepared(data) for data in originals]
    heights = {sha256(data[:4 * registered.LEVELS]) for data in originals}
    winds = [(run / name / f"{m}.prepared.f32").read_bytes() for m in registered.MEMBERS]
    observed = report["observed_identity"]
    prepared = observed["prepared"]
    require(heights == {prepared["heights_sha256"]}, "the programs use different target heights")
    require([sha256(data) for data in winds] == prepared["candidate_sha256"], "the dumped winds are not the reported ones")
    probe = [digest(run / f"{READER_COPY}/{m}/complete.grib") for m in registered.MEMBERS]
    envelopes = [execution["envelope_sha256"][m] for m in registered.MEMBERS]
    require(envelopes == probe == prepared["envelope_sha256"], "the programs read different envelopes")

    ancillary = tuple(load(reference.FIXTURE / "preflight-11.2.json")["ancillary_options_sha256"])
    grids = [[part[2] for part in parts], [registered.floats(data) for data in winds]]
    blocks = {case["id"]: case["support"] for case in load(permits.REGISTRATION)["cases"]}
    require(set(execution["cases"]) == set(observed["cases"]) == set(blocks), "the programs hold different cases")
    cases, shared = {}, set()
    for case in blocks:
        options = {path.removeprefix("options/"): value for path, value in execution["cases"][case].items()
                   if path.startswith("options/")}
        shared.add(json.dumps({key: options.pop(key) for key in ancillary}))
        cases[case] = {"manifest_sha256": observed["cases"][case]["manifest_sha256"],
                       "support_sha256": support_hash(blocks[case], grids), "options_sha256": options,
                       **{key: value for key, value in observed["cases"][case].items() if key != "manifest_sha256"}}
    require(len(shared) == 1, "the cases use different ancillary files")
    return {
        "schema": IDENTITY_SCHEMA,
        "original": {
            "revision": execution["revision"], "environment": selection.environment, "build_profile": execution["build_profile"],
            "oracle_executable_sha256": execution["oracle_executable_sha256"],
            "execution_profile": {"id": profile["id"], "runtime_environment": execution["runtime_environment"],
                                  "version": profile["version"]},
            "ancillary_options_sha256": json.loads(shared.pop())},
        "candidate": observed["candidate"],
        "prepared": {"envelope_sha256": envelopes, "heights_sha256": heights.pop(),
                     "original_sha256": [sha256(data) for data in originals], "candidate_sha256": prepared["candidate_sha256"]},
        "cases": cases}


def observe(args):
    run = args.run.resolve()
    receipt = staged(run)
    require(not receipt["qualification"], "the qualification case has no registered identity")
    require(not (run / "original").exists(), "this run was observed before")
    original_stage(run, receipt, "cases-build")
    subprocess.run([sys.executable, str(ROOT / "scripts/oracle_routine_probe.py"), "view", "--build-status", receipt["build_status"],
                    "--output", str(run / "view"), "--oracle-checkout", receipt["source"]["path"]], check=True)
    registered.run_original(run, "field-probe")
    build_candidate(run)
    process = candidate_process(run, "identity", IDENTITY_TEST)
    require((process["exit_code"], process["passed_tests"]) == (0, 1), "the GPU identity observation failed")
    _, report = check_process(run, "identity")
    require((report["mode"], report["state"], report["cases"]) == ("IDENTITY", "COMPLETE", {}), "incomplete identity observation")
    adapter_label(report)
    write_json(run / "identity.json", observe_identity(run, receipt, report, "identity"))
    changed = registered.binding.differences(load(permits.REGISTRATION)["execution_identity"], load(run / "identity.json"))
    print(json.dumps({"state": "OBSERVED", "differences_from_registration": changed}))


def admit(args):
    """The lock. The verifier of #445 decides; this function only records its result."""
    run = args.run.resolve()
    receipt = staged(run)
    require(not receipt["candidate_source"]["dirty"], "a registered run needs a clean commit")
    raw, identity = permits.REGISTRATION.read_bytes(), load(run / "identity.json")
    registered.verify(for_execution=True, identity=identity)
    permit = permits.create(raw, identity)
    permits.check(raw, permit)
    write_json(run / "permit.json", permit)
    print(json.dumps({"state": "ADMITTED", "registration_sha256": permit["registration_sha256"]}))


def check_permit(run):
    """Before the first step and before the score: the permit still belongs to this checkout."""
    path = run / "permit.json"
    require(path.is_file(), "no execution permit")
    permit = load(path)
    document = permits.check(permits.REGISTRATION.read_bytes(), permit)
    require(permit["identity"] == load(run / "identity.json"), "the permit names another observed identity")
    registered.verify(for_execution=True, identity=permit["identity"])
    return document, permit


# ----------------------------------------------------------------- execute


def execute(args):
    """Every program runs, also after a failure of another one. ``compare`` judges the evidence."""
    run = args.run.resolve()
    receipt = staged(run)
    check_permit(run)
    require(not (run / "execution.json").exists() and not (run / "original/cases").exists(), "this run was executed before")
    result = {}
    try:
        original_stage(run, receipt, "cases")
        decode(run, receipt)
        result["original"] = "COMPLETE"
    except Blocked as error:
        result["original"] = str(error)
    for name in CANDIDATES:
        process = candidate_process(run, name, TRAJECTORY_TEST)
        result[name] = "COMPLETE" if (process["exit_code"], process["passed_tests"]) == (0, 1) else "FAILED"
    staged(run)
    write_json(run / "execution.json", {"schema": "flexpart-gpu.m1-registered-execution.v1", "programs": result,
                                        "outputs_sha256": executed_files(run)})
    print(json.dumps(result))
    require(set(result.values()) == {"COMPLETE"}, "a program did not complete; run compare for the verdict")


def executed_files(run):
    """Hash of every file that the programs and the decoder wrote."""
    return {f"{name}/{path}": value for name in ("original/cases", "decode", *CANDIDATES) if (run / name).is_dir()
            for path, value in files_below(run / name).items()}


def qualify(args):
    """Original only: the case path must reproduce the published #320 trace and native output."""
    run = args.run.resolve()
    receipt = staged(run)
    require(receipt["qualification"], "qualify needs a run of stage --qualification")
    original_stage(run, receipt, "cases-build")
    original_stage(run, receipt, "cases")
    decode(run, receipt)
    print(json.dumps(check_qualification(load(run / DECODED))))


def check_qualification(decoded):
    modes = decoded["cases"][QUALIFICATION_CASE]
    require(scoring.original_repeats(modes), "the original runs differ from each other")
    published = [json.loads(line) for line in (reference.FIXTURE / "trajectory/frozen-trace.txt").read_text().splitlines()]
    placed = [row for row in modes[scoring.TRACE]["trace"] if row["stage"] == "predictor_placed"]
    rest = [row for row in modes[scoring.TRACE]["trace"] if row["stage"] != "predictor_placed"]
    require(rest == published, "the trace differs from the published #320 trace")
    endpoints = {(row["itime"], row["ipart"]): row["position"] for row in rest if row["stage"] == "endpoint"}
    require({(row["itime"], row["ipart"]): row["position"] for row in placed} == endpoints
            and all(row["nstop"] == 0 for row in placed), "a placed predictor differs from its wind query")
    return {"state": "REPRODUCED", "case": QUALIFICATION_CASE, "trace_rows": len(rest), "placed_predictors": len(placed)}


# ----------------------------------------------------------------- compare


def original_paths(run, document, decoded):
    result = {}
    for record in document["cases"]:
        name = record["id"]
        try:
            require(name in decoded["cases"], "no decoded case")
            for path, value in decoded["sha256"].items():
                require(not path.startswith(f"{name}/") or digest(run / "original/cases" / path) == value, f"changed original output {path}")
            result[name] = scoring.normalize_original(record | {"lanes": document["scope"]["lanes"]}, decoded["cases"][name], decoded["units"])
        except Blocked as error:
            result[name] = error
        except (KeyError, TypeError, IndexError, ValueError, OSError) as error:
            result[name] = Blocked(f"malformed evidence: {error!r}")
    return result


def candidate_paths(document, report):
    result = {}
    for record in document["cases"]:
        name = record["id"]
        try:
            require(name in report["cases"], f"not executed: {report.get('blocked_reason')}")
            require(report["cases"][name]["state"] == "COMPLETE", f"incomplete execution: {report.get('blocked_reason')}")
            result[name] = scoring.normalize_candidate(record | {"lanes": document["scope"]["lanes"]}, report["cases"][name], report["units"])
        except Blocked as error:
            result[name] = error
        except (KeyError, TypeError, IndexError, ValueError) as error:
            result[name] = Blocked(f"malformed evidence: {error!r}")
    return result


def run_manifest(run, receipt, document, reports):
    """#53 records: one original execution per case and mode, one candidate execution per case and process."""
    executable = digest(run / "candidate-build/flexpart_gpu_tests.exe")
    revision = receipt["candidate_source"]["revision"]
    build = provenance.candidate_build_identity(revision, executable)
    adapter = adapter_label(next(iter(reports.values())))
    execution = load(run / "original/execution.json")
    selection = oracle_reference.resolve_reference()
    profile = load(selection.manifest_path)["execution_profile"]
    profile = {"id": profile["id"], "version": profile["version"]}
    pristine = execution["oracle_executable_sha256"]
    observer = reference.first_token(run / "original/observation-executable.sha256")
    relative = lambda path: path.relative_to(run).as_posix()  # noqa: E731
    common = {f"recipe/{path}": value for path, value in receipt["recipe_sha256"].items()}
    common |= {name: digest(run / name) for name in ("inputs/stage.json", "identity.json", "permit.json")}
    common |= {f"{READER_COPY}/{m}/complete.grib": execution["envelope_sha256"][m] for m in registered.MEMBERS}
    fields = {relative(path): digest(path) for path in sorted((run / "field-probe/fields/output").iterdir()) if path.is_file()}
    cases, records = [], []
    for record in document["cases"]:
        name = record["id"]
        case = provenance.case_manifest_identity(ROOT / record["manifest"]["path"])
        case["manifest_path"] = record["manifest"]["path"]
        cases.append(case)
        inputs = common | {record["manifest"]["path"]: case["case_manifest_sha256"]}
        options = {f"inputs/cases/{name}/{path}": value for path, value in execution["cases"][name].items()}
        for mode in (scoring.PRISTINE, *scoring.REPEAT_MODES):
            directory = run / "original/cases" / name / mode
            if not directory.is_dir():
                continue
            outputs = {relative(path): digest(path) for path in sorted([*(directory / "output").iterdir(), *directory.iterdir()])
                       if path.is_file() and path.name not in ("pathnames", "AVAILABLE")}
            native = mode.startswith(scoring.PRISTINE)
            # The traced executable is another build of the same source, so it is no oracle record.
            records.append(provenance.build_execution_record(
                role="oracle" if native else "validation", case=case, realization={"mode": mode},
                oracle_kind=provenance.ORACLE_PRISTINE, oracle_revision=execution["revision"],
                oracle_executable_sha256=pristine if native else observer, oracle_profile=profile,
                cpu_runtime="single-thread Linux gfortran in the pinned observer image", inputs_sha256=inputs | options, outputs_sha256=outputs))
        for process in reports:
            directory = run / process
            outputs = {relative(path): digest(path) for path in sorted(directory.iterdir()) if path.is_file()}
            records.append(provenance.build_execution_record(
                role="candidate", case=case, realization={"process": process}, candidate_revision=revision, candidate_build=build,
                candidate_executable_sha256=executable, runtime_adapter=adapter,
                inputs_sha256=inputs | fields | {path: digest(ROOT / path) for path in document["bound_sources"] if path.endswith(".wgsl")},
                outputs_sha256=outputs))
    manifest = provenance.create_run_manifest(
        cases=cases, executions=records,
        candidate={"revision": revision, "worktree_dirty": receipt["candidate_source"]["dirty"], "executable_sha256": executable, "build": build},
        oracle={"kind": provenance.ORACLE_PRISTINE, "pinned_commit": execution["revision"], "worktree_dirty": False,
                "executable_sha256": pristine, "execution_profile": profile},
        runtime={"adapter": adapter, "cpu_runtime": "single-thread Linux gfortran in the pinned observer image"},
        base="FLEXPART_DATA_ROOT", run_dir=run.relative_to(registered.data_root().resolve()).as_posix(),
        notes=["#446: paired execution of the registered M1 cases A-E.",
               "Observation and trace runs use an -O0 -g build of the same pinned source and are validation records."])
    return manifest | {"execution_receipt": {
        "environment": selection.environment, "reference_manifest_sha256": selection.manifest_sha256,
        "build_receipt_sha256": execution["build_receipt_sha256"], "docker_image_id": execution["docker_image_id"],
        "observer_images": receipt["images"]}}


def compare(args):
    """Verify everything that both programs consumed and produced, then score. A gap gives BLOCKED, not an exception."""
    run = args.run.resolve()
    receipt = staged(run)
    document, permit = check_permit(run)
    require((run / "execution.json").is_file(), "this run was not executed")
    require(load(run / "execution.json")["outputs_sha256"] == executed_files(run), "outputs changed after the execution")
    reports = {}
    for name in CANDIDATES:
        _, report = check_process(run, name)
        require(report["mode"] == "TRAJECTORIES" and report["permit_sha256"] == digest(run / "permit.json"), "the GPU process had another permit")
        if report["state"] == "COMPLETE":
            require(observe_identity(run, receipt, report, name) == permit["identity"], "the consumed identity differs from the permit")
        reports[name] = report
    envelopes = load(run / "original/execution.json")["envelope_sha256"]
    require(all(digest(registered.data_root() / READER / m / "complete.grib") == envelopes[m] for m in registered.MEMBERS),
            "meteorological input changed after the execution")
    manifest = run_manifest(run, receipt, document, reports)
    oracle_reference.require_run_reference(oracle_reference.resolve_reference(), manifest)
    score = run / "score"
    score.mkdir()
    provenance.write_run_manifest(manifest, score / "run-manifest.json")
    checked = provenance.verify_run_manifest(score / "run-manifest.json", search_roots=[run, ROOT, registered.data_root()])
    complete = checked["state"] == provenance.ATTRIBUTION_VERIFIED

    path = run / DECODED
    decoded = load(path) if path.is_file() else {"cases": {}, "sha256": {}, "units": {}}
    first, second = (reports[name] for name in CANDIDATES)
    repeats = {
        "original": bool(decoded["cases"]) and all(scoring.original_repeats(modes) for modes in decoded["cases"].values()),
        "candidate": first["state"] == second["state"] == "COMPLETE" and scoring.candidate_repeats(first, second)}
    evidence = {"original": original_paths(run, document, decoded), "candidate": candidate_paths(document, first), "repeats": repeats,
                "attribution": checked["state"]}
    if not complete:
        # Results without full attribution are no evidence of a case.
        for program in ("original", "candidate"):
            evidence[program] = {name: Blocked(f"incomplete provenance: {checked['missing']}") for name in evidence[program]}
    evidence = portable(evidence)
    verdict = verdict_of(document, permit, evidence)
    write_json(score / "evidence.json", evidence)
    write_json(score / "verdict.json", verdict)
    (score / "report.md").write_text(render(verdict, document), encoding="utf-8", newline="\n")
    for name in ("identity.json", "permit.json"):
        shutil.copyfile(run / name, score / name)
    print(json.dumps({key: verdict[key] for key in ("gate", "outcome", "projection", "reasons")}))
    return verdict


def portable(evidence):
    """Replace every blocked case by its reason, so that the evidence is plain JSON."""
    plain = lambda table: {name: {"blocked": str(value)} if isinstance(value, Blocked) else value for name, value in table.items()}  # noqa: E731
    return json.loads(json.dumps(evidence | {key: plain(evidence[key]) for key in ("original", "candidate")}))


def verdict_of(document, permit, evidence):
    restore = lambda table: {name: Blocked(value["blocked"]) if "blocked" in value else value for name, value in table.items()}  # noqa: E731
    return json.loads(json.dumps(scoring.score(
        document, restore(evidence["original"]), restore(evidence["candidate"]), evidence["repeats"], scoring.PAIRED,
        permit["registration_sha256"]), sort_keys=True))


def render(verdict, document):
    """The compact scientific report. Every number comes from the verdict."""
    lines = [
        "# M1 validation of the registered cases A-E (#446)", "",
        f"- Verdict: **{verdict['gate']}** ({verdict['outcome']}, projection {verdict['projection']})",
        f"- Evidence level: {verdict['evidence_level']}", f"- Registration: `{verdict['registration_sha256']}`",
        f"- Repeats identical: {verdict['repeatability']}", "",
        "| Case | Outcome | First failure | Largest east / north / vertical error | Share of the budget | Fate original / candidate |",
        "| --- | --- | --- | --- | --- | --- |"]
    for case in verdict["cases"]:
        if case["outcome"] == "BLOCKED":
            lines.append(f"| {case['id']} | BLOCKED | {case['reason']} | - | - | - |")
            continue
        rows = [axis for stage in case["maxima"].values() for axis in stage.items()]
        size = [max((abs(row["signed_error_m"]) for name, row in rows if name == axis), default=None) for axis in scoring.AXES]
        share = max((row["largest_budget_fraction"] for _, row in rows), default=None)
        first = case["first_failure"]
        failure = f"step {first['step']} {first['stage']}: {first['check']}" if first else "none"
        fates = " / ".join(str(case["fate"][key] or "airborne") for key in ("original", "candidate"))
        numbers = " / ".join("-" if value is None else f"{value:.3g} m" for value in size)
        lines.append(f"| {case['id']} | {case['outcome']} | {failure} | {numbers} | {'-' if share is None else f'{share:.1%}'} | {fates} |")
    lines += ["", "A verdict covers only these cases. Not covered:", "", *(f"- {row}" for row in document["excluded_envelope"]), ""]
    return "\n".join(lines)


# ----------------------------------------------------------- publish, verify


def publish(args):
    source, target = args.run.resolve() / "score", args.fixture.resolve()
    require(not target.exists(), f"refusing to overwrite {target}")
    check_published(source)
    target.mkdir(parents=True)
    for name in PUBLISHED:
        shutil.copyfile(source / name, target / name)
    write_json(target / "handoff.json", {"schema": "flexpart-gpu.m1-validation-handoff.v1", "issue": 446,
                                         "gate": load(source / "verdict.json")["gate"], "artifacts": {name: digest(target / name) for name in PUBLISHED}})


def check_published(directory):
    """Score the compact evidence again and compare it with the verdict and the report."""
    permit, manifest = load(directory / "permit.json"), load(directory / "run-manifest.json")
    document = permits.check(permits.REGISTRATION.read_bytes(), permit)
    require(load(directory / "identity.json") == permit["identity"], "the permit names another observed identity")
    provenance.verify_manifest_integrity(manifest)
    oracle_reference.require_run_reference(oracle_reference.resolve_reference(), manifest)
    recorded = manifest["artifacts"]["inputs"]
    require(all(recorded[name] == digest(directory / name) for name in ("identity.json", "permit.json")), "the run used another identity or permit")
    require([case["case_id"] for case in manifest["cases"]] == [case["id"] for case in document["cases"]], "the manifest holds other cases")
    evidence, verdict = load(directory / "evidence.json"), load(directory / "verdict.json")
    require(manifest["attribution"]["state"] == evidence["attribution"], "another attribution state")
    registered.same(verdict_of(document, permit, evidence), verdict, "verdict")
    require((directory / "report.md").read_text(encoding="utf-8") == render(verdict, document), "the report differs from the verdict")
    return verdict


def verify(args):
    fixture = args.fixture.resolve()
    require((fixture / "handoff.json").is_file(), "no published M1 validation")
    handoff = load(fixture / "handoff.json")
    require({name: digest(fixture / name) for name in PUBLISHED} == handoff["artifacts"], "changed published evidence")
    verdict = check_published(fixture)
    require(handoff["gate"] == verdict["gate"], "the handoff names another gate")
    print(json.dumps({key: verdict[key] for key in ("gate", "outcome", "projection")}))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("stage", "observe", "admit", "execute", "qualify", "compare", "publish"):
        commands.add_parser(name).add_argument("--run", type=Path, required=True)
    staging = commands.choices["stage"]
    staging.add_argument("--build-status", type=Path, required=True)
    staging.add_argument("--source", type=Path, required=True, help="pristine FLEXPART 11.2 checkout")
    staging.add_argument("--qualification", action="store_true", help="stage the #320 case instead of the registered cases")
    commands.choices["publish"].add_argument("--fixture", type=Path, default=FIXTURE)
    commands.add_parser("verify").add_argument("--fixture", type=Path, default=FIXTURE)
    args = parser.parse_args(argv)
    try:
        verdict = globals()[args.command](args)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        print(json.dumps({"state": "BLOCKED", "reason": str(error)}), file=sys.stderr)
        return 2
    return 0 if verdict is None or verdict["gate"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
