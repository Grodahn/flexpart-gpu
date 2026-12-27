#!/usr/bin/env python3
"""Replay archived PBL cases with a logging-only observer of the pinned FLEXPART."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[2]
ENVIRONMENT = "resolute-eccodes-2.34.1"
REVISION = "d511c8cf8877a7fd1e57c48308706d0930687a62"
PARTICLES = {"PBL-STABLE-004": 1000, "PBL-NEUTRAL-005": 500, "PBL-UNSTABLE-006": 1000}
MODULES = ("advance_mod", "initialise_mod", "turbulence_mod")
FLAGS = ("-O3 -m64 -cpp -mcmodel=large -fconvert=little-endian -frecord-marker=4 "
         "-DUSE_NCF -UETA -march=x86-64 -fopenmp")


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def insert(source, anchor, code, *, before=False):
    """Insert only at a unique complete line in the pinned source."""
    anchor = anchor.rstrip() + "\n"
    require(source.count(anchor) == 1, f"Observer anchor missing or ambiguous: {anchor!r}")
    return source.replace(anchor, code + anchor if before else anchor + code)


def emit(tag, fields):
    return f"    write(*,'(a,*(1x,g0))') '630:{tag}', &\n      {fields}\n"


def instrument(module, source):
    if module == "advance_mod":
        source = insert(source, "  part(ipart)%idt=abs(lsynctime-itimec+itime)",
                        emit("A", "ipart, itime, itimec, part(ipart)%idt"))
        source = insert(source, "    if (method.eq.1) then",
                        emit("S", "ipart, itime, itimec, ldirect, part(ipart)%idt"), before=True)
        return insert(source, "    part(ipart)%idt=max(part(ipart)%idt,mintime)",
                      emit("N", "ipart, itime, itimec, part(ipart)%idt, &\n"
                           "      h, tlw, part(ipart)%turbvel%w, sigw, dsigwdz, ol, ust, wst, &\n"
                           "      zts, w, rhoa, rhograd, nrand"))
    if module == "initialise_mod":
        return insert(source, "    part(ipart)%idt=max(part(ipart)%idt,mintime)",
                      emit("I", "ipart, itime, part(ipart)%idt, &\n"
                           "      h, tlw, part(ipart)%turbvel%w, sigw, dsigwdz, ol, ust, wst, zt"))
    source = insert(source, "    dtftlw=dtf/tlw",
                    emit("T", "ipart, ifine, dtf, tlw, zts, nrand"))
    source = insert(source, "      if (abs(delz).gt.h) delz=mod(delz,h)",
                    "      if (abs(delz).gt.h) then\n"
                    + emit("R", "ipart, i, 0")
                    + "      endif\n", before=True)
    source = insert(source, "        call set_z(ipart,-zts-delz)",
                    emit("R", "ipart, i, 1"))
    return insert(source, "        call set_z(ipart,-zts-delz+2.*h)",
                  emit("R", "ipart, i, 2"))


def docker(image, mounts, command, log, *, cwd="/work", runtime=None):
    argv = ["docker", "run", "--rm", "--pull=never", "--network", "none", "-w", cwd]
    for path, target, read_only in mounts:
        spec = f"type=bind,source={path},target={target}"
        argv += ["--mount", spec + (",readonly" if read_only else "")]
    for key, value in (runtime or {}).items():
        argv += ["--env", f"{key}={value}"]
    with log.open("wb") as stream:
        subprocess.run([*argv, image, *command], check=True, stdout=stream,
                       stderr=subprocess.STDOUT, timeout=180)


def build_observer(source, objects, output, image):
    require(subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"],
                                    text=True).strip() == REVISION, "Wrong original source")
    require(not subprocess.check_output(["git", "-C", str(source), "status", "--porcelain"]),
            "The original source checkout must be clean")
    hashes = {}
    for module in MODULES:
        name = f"{module}.f90"
        original = subprocess.check_output(
            ["git", "-C", str(source), "show", f"{REVISION}:src/{name}"]
        )
        observed = output / name
        observed.write_text(instrument(module, original.decode().replace("\r\n", "\n")),
                            encoding="utf-8", newline="\n")
        hashes[name] = {"original": hashlib.sha256(original).hexdigest(),
                        "observer": sha(observed)}
    object_names = sorted(path.name for path in objects.glob("*.o")
                          if path.stem not in MODULES)
    require("FLEXPART.o" in object_names and len(object_names) > 20,
            "Incomplete validated build objects")
    instructions = ["set -euo pipefail", "gfortran --version"]
    for module in MODULES:
        instructions += [f"gfortran {FLAGS} -I/oracle-obj -c {module}.f90"]
    link_inputs = " ".join([*(f"/oracle-obj/{name}" for name in object_names),
                            *(f"{module}.o" for module in MODULES)])
    instructions += [f"gfortran {FLAGS} -o flexpart-observer {link_inputs} "
                     "-leccodes -leccodes_f90 -lm -lnetcdff "
                     "-Wl,-rpath=/opt/eccodes/2.34.1/lib "
                     "-Wl,-rpath=/usr/lib/x86_64-linux-gnu"]
    docker(image, [(output, "/work", False), (objects, "/oracle-obj", True)],
           ["bash", "-c", "\n".join(instructions)], output / "build.log")
    return hashes


def archived_inputs(case, archive, caches):
    run = archive / "fortran_run" / case
    evidence = archive / "oracle" / case
    manifest = load(evidence / "run_manifest.json")
    require(manifest["oracle"]["kind"] == "pristine-oracle"
            and manifest["oracle"]["pinned_commit"] == REVISION
            and manifest["oracle"]["worktree_dirty"] is False, f"{case}: wrong oracle")
    require(len(manifest["cases"]) == 1 and manifest["cases"][0]["case_id"] == case,
            f"{case}: wrong archived case")
    inputs = manifest["artifacts"]["inputs"]
    expected_options = {key.split("/", 1)[1]: digest for key, digest in inputs.items()
                        if key.startswith(f"{case}/options/") or key == f"{case}/pathnames"}
    require(set(expected_options) == {"pathnames"} | {
        path.relative_to(run).as_posix() for path in (run / "options").rglob("*")
        if path.is_file()
    }, f"{case}: incomplete option inventory")
    for name, digest in expected_options.items():
        require(sha(run / name) == digest, f"{case}: archived input changed: {name}")
    meteo_files = {key.split("/", 2)[2]: digest for key, digest in inputs.items()
                   if key.startswith(f"{case}/meteo/")}
    require("AVAILABLE" in meteo_files and len(meteo_files) >= 3, "Incomplete weather receipt")
    matches = [path for path in (caches / f"meteo-{ENVIRONMENT}").iterdir()
               if path.is_dir() and all((path / name).is_file() and sha(path / name) == digest
                                        for name, digest in meteo_files.items())]
    require(len(matches) == 1, f"{case}: no unique hash-identical weather cache")
    outputs = {key.split("/", 2)[2]: digest
               for key, digest in manifest["artifacts"]["outputs"].items()
               if key.startswith(f"{case}/raw/grid_conc_")}
    require(len(outputs) == 2, f"{case}: incomplete concentration receipt")
    runtime = load(evidence / "runtime_profile.json")["runtime_environment"]
    require(runtime["OMP_NUM_THREADS"] == runtime["OMP_THREAD_LIMIT"] == "1",
            "Observer requires single-thread original")
    return run, matches[0], outputs, runtime, manifest


def run_case(case, archive, caches, objects, output, image, build):
    run, meteo, concentrations, runtime, manifest = archived_inputs(case, archive, caches)
    require(manifest["oracle"]["executable_sha256"] == build["oracle_executable_sha256"],
            f"{case}: archived executable differs from pristine control")
    trace_hash = None
    for name, executable in (("pristine", "/oracle-obj/FLEXPART"),
                             ("observer", "/work/flexpart-observer"),
                             ("repeat", "/work/flexpart-observer")):
        folder = output / case / name
        folder.mkdir(parents=True)
        shutil.copytree(run / "options", folder / "options")
        shutil.copyfile(run / "pathnames", folder / "pathnames")
        (folder / "output").mkdir()
        log = folder / "fortran.log"
        docker(image, [(output, "/work", False), (objects, "/oracle-obj", True),
                       (meteo, "/oracle-meteo", True)], [executable], log,
               cwd=f"/work/{case}/{name}", runtime=runtime)
        with log.open("rb") as stream, (folder / "trace.txt").open("wb") as trace:
            completed = False
            for line in stream:
                if line.lstrip().startswith(b"630:"):
                    trace.write(line.strip() + b"\n")
                if b"COMPLETED A FLEXPART MODEL RUN" in line:
                    completed = True
        require(completed, f"{case}/{name}: run did not finish")
        for field, digest in concentrations.items():
            require(sha(folder / "output" / field) == digest,
                    f"{case}/{name}: archived concentration bytes differ: {field}")
        digest = sha(folder / "trace.txt")
        if name == "pristine":
            require((folder / "trace.txt").stat().st_size == 0, f"{case}: unexpected pristine trace")
        if name == "observer":
            require((folder / "trace.txt").stat().st_size > 0, f"{case}: no trace")
            trace_hash = digest
        if name == "repeat":
            require(digest == trace_hash, f"{case}: independent trace repeat differs")
    manifest_path = archive / "oracle" / case / "run_manifest.json"
    return {"archive": archive.name, "archive_manifest_sha256": sha(manifest_path),
            "weather_cache_key": meteo.name, "runtime": runtime,
            "native_concentrations_sha256": concentrations, "trace_sha256": trace_hash}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=os.environ.get("FLEXPART_DATA_ROOT"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--archives", nargs=3, required=True, metavar="RUN_ID",
                        help="Archived pristine run IDs, in stable, neutral, unstable order")
    args = parser.parse_args()
    if args.data_root is None:
        parser.error("--data-root or FLEXPART_DATA_ROOT is required")
    for run_id in args.archives:
        if Path(run_id).name != run_id or not run_id.startswith("run."):
            parser.error(f"not an archived run ID: {run_id}")
    target = args.data_root.resolve(strict=True) / "Target"
    caches = target / "oracle-cache"
    archives = target / "corpus" / "oracle-releases" / f"11.2-{ENVIRONMENT}"
    paths = [archives / run_id for run_id in args.archives]
    status = load(paths[0] / "build-status.json")
    build_dir = caches / "flexpart-11.2" / status["cache_key"]
    objects = build_dir / "artifacts"
    build = load(build_dir / "build.json")
    image = load(ROOT / "docker" / f"oracle-ci-images.{ENVIRONMENT}.json")["images"]["fortran"]
    require(build["identity"]["oracle_commit"] == REVISION
            and build["identity"]["docker_image_reference"] == image["reference"]
            and build["identity"]["build_profile"]["effective_fortran_flags"] == FLAGS,
            "Archive was built with a different source or environment")
    artifact_hashes = build["artifacts_sha256"]
    require({path.name for path in objects.glob("*.o")} ==
            {name for name in artifact_hashes if name.endswith(".o")},
            "Build has undeclared or missing link objects")
    for name, digest in artifact_hashes.items():
        require(sha(objects / name) == digest, f"Validated build artifact changed: {name}")
    args.output.mkdir(parents=True, exist_ok=False)
    output = args.output.resolve()
    source = caches / "sources" / "flexpart-11.2"
    files = build_observer(source, objects, output, image["reference"])
    cases = {case: run_case(case, archive, caches, objects, output, image["reference"], build)
             for case, archive in zip(PARTICLES, paths, strict=True)}
    receipt = {"reference_revision": REVISION, "environment": ENVIRONMENT,
               "image": image["reference"], "build_sha256": sha(build_dir / "build.json"),
               "pristine_executable_sha256": build["oracle_executable_sha256"],
               "observer_executable_sha256": sha(output / "flexpart-observer"),
               "observer_driver_sha256": sha(Path(__file__)).lower(),
               "sources": files, "cases": cases}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
