#!/usr/bin/env python3
"""Observe the registered #630 R2 runs using the qualified #57 controls."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
from functools import partial

import observe_timestep as observer

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_release_build as release
import oracle_seedable_release as seedable
from corpus.decode_oracle_output import read_record
from oracle_reference import resolve_reference
from write_oracle_run_manifest import require_instrument_environment

require = observer.require
MODULES = ("advance_mod", "initialise_mod", "turbulence_mod", "timemanager_mod")
LOCK = ROOT / "docs/research/turbulence-timestep-630-original-r2-inputs.json"
RESTART_PARTICLE = struct.Struct("<3d6i8f")


def patch_source(module, source, *, cell_rows):
    """Reuse the pinned timestep observer and add read-only R2 records at native boundaries."""
    insert, emit = observer.insert, observer.emit
    if module != "timemanager_mod":
        source = observer.instrument(module, source)
    if module == "advance_mod":
        geometry = "  if (itime.eq.0.and.ipart.eq.1) then\n" + emit(
            "D", "nxmin1+1, nymin1+1, xlon0, ylat0, dx, dy") + "  endif\n"
        grid = emit("G", "ipart, itime, ngrid, ix, jy, zeta") if cell_rows else ""
        return insert(source, "  zeta=real(part(ipart)%z)/h", geometry + grid)
    if module == "turbulence_mod":
        return insert(source, "      if (i.ne.ifine) then",
                      emit("Q", "ipart, i, dtf, zts, part(ipart)%z, h, ust, 1./ol, wst"),
                      before=True)
    if module == "timemanager_mod":
        snapshot = "j, {time}, part(j)%xlon, part(j)%ylat, part(j)%z, mass(j,1), part(j)%nstop"
        source = insert(source, "        call init_particle(itime,j,thread)",
                        emit("P", snapshot.format(time="itime")))
        return insert(source, "      call advance(itime,j,thread)",
                      emit("P", snapshot.format(time="itime+lsynctime")))
    return source


def build(project, output, index):
    """Link the logging modules against the unchanged seed-instrument objects."""
    reference = resolve_reference(root=project)
    cache = release.shared_cache(project)
    qualification = index["build"]
    pristine_meta, = [path for path in (cache / "flexpart-11.2").glob("*/build.json")
                      if observer.sha(path) == qualification["build_receipt_sha256"]]
    instrument_meta, = [path for path in (cache / seedable.INSTRUMENTS[1].cache).glob("*/build.json")
                         if observer.sha(path) == qualification["instrument_build_sha256"]]
    pristine, instrument = map(observer.load, (pristine_meta, instrument_meta))
    require(release.valid_release(pristine_meta.parent, pristine["identity"]), "pristine build changed")
    seedable.validate_instrument(instrument_meta.parent, instrument["identity"], pristine)
    require_instrument_environment(project, reference, pristine_meta, pristine, instrument)
    require(pristine["identity"]["build_profile"]["effective_fortran_flags"] == observer.FLAGS,
            "observer compile flags differ from reference")
    checkout = cache / "sources/flexpart-11.2"
    source_state = release.verify_release(reference, checkout)
    artifacts = instrument_meta.parent / "artifacts"
    image = pristine["identity"]["docker_image_reference"]
    builds = {}
    objects = sorted(path.name for path in artifacts.glob("*.o") if path.stem not in MODULES)
    require("FLEXPART.o" in objects and "random_mod.o" in objects, "seed instrument objects missing")
    for name in ("observer", "trace-only"):
        folder = output / name
        folder.mkdir()
        sources = {}
        for module in MODULES:
            source = f"{module}.f90"
            original = subprocess.check_output(["git", "-C", str(checkout), "show",
                                                f"{reference.pinned_commit}:src/{source}"])
            observed = patch_source(module, original.decode().replace("\r\n", "\n"), cell_rows=name == "observer")
            path = folder / source
            path.write_text(observed, encoding="utf-8", newline="\n")
            sources[source] = {"original_sha256": hashlib.sha256(original).hexdigest(),
                               "observer_sha256": observer.sha(path)}
        instructions = ["set -euo pipefail", "gfortran --version"]
        for module in MODULES:
            instructions.append(f"gfortran {observer.FLAGS} -I. -I/oracle-obj -c {module}.f90")
        link = " ".join([*(f"/oracle-obj/{name}" for name in objects),
                         *(f"{module}.o" for module in MODULES)])
        instructions.append(f"gfortran {observer.FLAGS} -o FLEXPART {link} -leccodes -leccodes_f90 "
                            "-lm -lnetcdff -Wl,-rpath=/opt/eccodes/2.34.1/lib "
                            "-Wl,-rpath=/usr/lib/x86_64-linux-gnu")
        observer.docker(image, [(folder, "/work", False), (artifacts, "/oracle-obj", True)],
                        ["bash", "-c", "\n".join(instructions)], folder / "build.log")
        builds[name] = {"sources": sources, "executable_sha256": observer.sha(folder / "FLEXPART"),
                        "build_log_sha256": observer.sha(folder / "build.log")}
    require(source_state == release.verify_release(reference, checkout), "original source changed")
    seedable.validate_instrument(instrument_meta.parent, instrument["identity"], pristine)
    return image, artifacts, builds, reference


def state_options(source, target):
    """Use the same native restart boundary control as #151 on both executions."""
    shutil.copytree(source, target)
    command = target / "COMMAND"
    text, changed = re.subn(r"(?m)^( IPOUT= *)2,$", r"\g<1>0,", command.read_text(encoding="ascii"))
    require(changed == 1 and "LOUTRESTART" not in text and text.rstrip().endswith("/"), "unexpected COMMAND")
    command.write_text(text.rstrip()[:-1] + "LOUTRESTART= 300,\n /\n", encoding="ascii", newline="\n")


def decode_restart(path, count):
    """Read the exact state words of restart_mod.f90:63–102 for eta=no and one species."""
    with path.open("rb") as stream:
        clock, largest, written, *_ = [struct.unpack("<i", read_record(stream, "<"))[0] for _ in range(6)]
        require(largest == written == count, "native restart has missing particles")
        particles = {}
        for _ in range(count):
            particle, = struct.unpack("<i", read_record(stream, "<"))
            data = RESTART_PARTICLE.unpack(read_record(stream, "<"))
            require(data[8] == 1 and particle not in particles, "native restart has dead or duplicate particles")
            particles[particle] = (*data[:3], data[-2])
        return clock, particles


def execute(output, name, model, weather, source, runtime, seed, image, expected_grids):
    """Run one observation or control with separately hashed diagnostics and native outputs."""
    run = output / name
    run.mkdir(parents=True)
    state_options(source / "options", run / "options")
    shutil.copyfile(source / "pathnames", run / "pathnames")
    (run / "output").mkdir()
    observer.docker(image, [(run, "/work", False), (model, "/oracle-build", True),
                           (weather, "/oracle-meteo", True)], ["/oracle-build/FLEXPART"],
                    run / "raw.log", runtime={**runtime, seedable.SEED_ENV: str(seed)})
    log, stripped = hashlib.sha256(), hashlib.sha256()
    marker, completed = None, False
    with (run / "raw.log").open("rb") as raw, (run / "trace.txt").open("xb") as trace:
        for line in raw:
            line = line.strip()
            if line.startswith(b"630:"):
                trace.write(line + b"\n")
                log.update(line + b"\n")
                if not line.startswith(b"630:G "):
                    stripped.update(line + b"\n")
            if seedable.INITIAL_STATE_MARKER.encode() in line:
                require(marker is None, "more than one applied identity row")
                marker = line.decode("ascii")
            completed |= b"COMPLETED A FLEXPART MODEL RUN" in line
    require(completed and marker is not None, f"{run}: execution did not complete")
    state = seedable.verify_applied(marker, str(seed))
    file_hashes = {path.name: observer.sha(path) for path in (run / "output").iterdir() if path.is_file()}
    require({key: sha for key, sha in file_hashes.items() if key.startswith("grid_conc_")} == expected_grids,
            f"{run}: concentrations differ from the unobserved #57 control")
    restarts = {key: sha for key, sha in file_hashes.items() if key.startswith("restart_")}
    require(len(restarts) == 12, f"{run}: missing registered state boundaries")
    return {"trace_sha256": log.hexdigest(), "trace_without_cells_sha256": stripped.hexdigest(),
            "log_sha256": observer.sha(run / "raw.log"), "native_sha256": file_hashes,
            "restart_sha256": restarts, "seed_state": state,
            "command_sha256": observer.sha(run / "options/COMMAND")}


def load_index(project, path):
    """Use the canonical verifier in the reviewed infrastructure checkout."""
    subprocess.run([sys.executable, "-B", str(project / "scripts/corpus/oracle_ensemble.py"),
                    "verify", str(path)], cwd=project, check=True)
    return observer.load(path)


def campaign(args):
    """Capture all registered identity runs and their passivity controls."""
    data_root = Path(os.environ["FLEXPART_DATA_ROOT"]).resolve(strict=True)
    output = args.output.resolve()
    require(output.is_relative_to(data_root), "raw observations must remain under FLEXPART_DATA_ROOT")
    output.mkdir(parents=True)
    project = args.ensemble_project.resolve(strict=True)
    lock = observer.load(LOCK)
    corpus = data_root / "Target/corpus"
    cases = {}
    for case, locked in lock["cases"].items():
        path = (corpus / "oracle-ensembles/seedable-validation-oracle" / case /
                args.ensemble_name / "ensemble-index.json")
        index = load_index(project, path)
        require(index["request"]["case"]["case_manifest_sha256"] == locked["case_sha256"]
                and [member["requested_identity"] for member in index["request"]["members"]] ==
                    lock["requested_identities"], f"{case}: ensemble request differs from registration")
        cases[case] = (path, index)
    image, artifacts, builds, reference = build(project, output, next(iter(cases.values()))[1])
    receipt = {"reference_revision": reference.pinned_commit, "environment_manifest_sha256": reference.manifest_sha256,
               "image": image, "input_lock_sha256": observer.sha(LOCK),
               "driver_sha256": release.text_sha256(Path(__file__)), "builds": builds, "cases": {}}
    for case, (path, index) in cases.items():
        locked = lock["cases"][case]
        results = {}
        weather_root = data_root / "Target/oracle-cache" / f"meteo-{reference.environment}"
        expected = locked["expected_native_options_and_weather_sha256"]
        weather, = [path.parent for path in weather_root.glob("*/meteo.json")
                    if observer.sha(path) == expected["meteo/meteo.json"]]
        for request, member in zip(index["request"]["members"], index["members"], strict=True):
            seed = request["requested_identity"]
            source = corpus / member["run_directory"] / "fortran_run" / case
            evidence = corpus / member["run_directory"] / "oracle" / case
            manifest = observer.load(evidence / "run_manifest.json")
            inputs = manifest["executions"][0]["inputs_sha256"]
            prefix = case + "/"
            require(all(inputs[prefix + key] == sha for key, sha in expected.items()),
                    f"{case}/{seed}: consumed inputs differ from registration")
            require(observer.sha(artifacts / "FLEXPART") == manifest["oracle"]["executable_sha256"],
                    f"{case}/{seed}: different instrument executable")
            runtime = manifest["execution_receipt"]["runtime"]["runtime_environment"]
            grids = {file.name: observer.sha(file) for file in (evidence / "raw").glob("grid_conc_*")}
            folder = output / case / str(seed)
            folder.mkdir(parents=True)
            print(f"{case} identity {seed}", flush=True)
            run = partial(execute, folder, weather=weather, source=source, runtime=runtime,
                          seed=seed, image=image, expected_grids=grids)
            observed = run("observed", output / "observer")
            control = run("unobserved", artifacts)
            require(observed["restart_sha256"] == control["restart_sha256"]
                    and observed["command_sha256"] == control["command_sha256"],
                    f"{case}/{seed}: observer changed native restart state")
            require((folder / "unobserved/trace.txt").stat().st_size == 0, "control unexpectedly emitted traces")
            repetitions = {}
            if seed == lock["repeat_identity_per_case"]:
                repeat = run("repeat", output / "observer")
                require(repeat["trace_sha256"] == observed["trace_sha256"]
                        and repeat["restart_sha256"] == observed["restart_sha256"],
                        f"{case}/{seed}: observed repeat differs")
                trace_only = run("trace-only", output / "trace-only")
                require(trace_only["trace_sha256"] == observed["trace_without_cells_sha256"]
                        and trace_only["restart_sha256"] == observed["restart_sha256"],
                        f"{case}/{seed}: cell rows changed trace or restart")
                repetitions = {"repeat": repeat, "trace_only": trace_only}
            results[str(seed)] = {"control_member": member, "observed": observed,
                                  "unobserved": control, **repetitions}
            (folder / "receipt.json").write_text(json.dumps(results[str(seed)], indent=2) + "\n",
                                                  encoding="utf-8", newline="\n")
        receipt["cases"][case] = {"ensemble_index_sha256": observer.sha(path), "members": results}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ensemble-project", type=Path, default=ROOT)
    parser.add_argument("--ensemble-name", required=True)
    parser.add_argument("--output", type=Path, required=True)
    campaign(parser.parse_args())
