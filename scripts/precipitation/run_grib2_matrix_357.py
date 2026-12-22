#!/usr/bin/env python3
"""Execute the GRIB2 producer/reader compatibility matrix (#357) into a new run directory.

Stages, each in a container without network:

1. the unchanged #211 producer rebuilds the controlled files with the unmodified
   flex_extract 7.1.2 in the locked Jammy flex_extract image (ecCodes 2.24.2);
2. the snow-depth/cloud-cover control set is derived from them;
3. the unmodified ``process_output`` converts both sets with ecCodes 2.24.2
   (locked Jammy flex_extract image) and 2.34.1 (#358 image), from the same
   pre-conversion bytes;
4. attribution controls convert again with an independent 2.34.1 build (Ubuntu
   24.04 archive package) and with only the ECMWF ``paramId.def`` of the other
   version laid over the installed definitions;
5. both reader images decode every file with their own ecCodes; the control
   files are decoded with 2.34.1;
6. ``oracle_routine_probe.py`` runs the original readers in both environments.

A failed conversion is recorded and stops only its own cell. ``fixtures/`` is
never written; ``grib2_matrix_357.py freeze`` does that.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_routine_probe as probe  # noqa: E402
from oracle_ci_images import locked_image  # noqa: E402

MODERN = "resolute-eccodes-2.34.1"
READERS = {"jammy-eccodes-2.24.2": None, MODERN: MODERN}
SETS = ("issue-211", "sd-tcc-control")
WORK = "/workspace/target/probe"
REPOSITORY = "/workspace/flexpart-gpu"
TOOL = f"{REPOSITORY}/scripts/precipitation/grib2_matrix_files.py"
# Same ecCodes release, but compiled and packaged by Ubuntu 24.04. The conversion
# record holds the SHA-256 of the executed tool, library and definitions.
INDEPENDENT_IMAGE = "ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09"
INDEPENDENT_PACKAGES = ("libeccodes-tools=2.34.1-1build2", "libeccodes0=2.34.1-1build2",
                        "libeccodes-data=2.34.1-1build2", "python3-eccodes", "python3-numpy", "dpkg-dev")
INDEPENDENT_TAG = "flexpart-grib2-matrix:noble-eccodes-2.34.1"
DEFINITIONS = {"2.24.2": "/usr/share/eccodes/definitions",
               "2.34.1": "/opt/eccodes/2.34.1/share/eccodes/definitions"}
PARAM_ID = "grib2/localConcepts/ecmf/paramId.def"


def container(image: str, work: Path, repository: Path, script: str, log: Path, *,
              flex_extract: Path | None = None) -> None:
    command = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "bash"]
    command += probe._bind(repository, REPOSITORY, True) + probe._bind(work, WORK, False)
    if flex_extract is not None:
        command += probe._bind(flex_extract, "/workspace/flex_extract", True)
    with log.open("wb") as stream:
        status = subprocess.run([*command, image, "-euc", script], stdout=stream, stderr=subprocess.STDOUT,
                                env=dict(os.environ, MSYS_NO_PATHCONV="1"), check=False).returncode
    probe.require(status == 0, f"container stage failed ({status}), see {log}")


def build_independent_image(log: Path) -> str:
    recipe = (f"FROM {INDEPENDENT_IMAGE}\n"
              "RUN apt-get update && "
              f"apt-get install -y --no-install-recommends {' '.join(INDEPENDENT_PACKAGES)}\n")
    with log.open("wb") as stream:
        subprocess.run(["docker", "build", "--platform", "linux/amd64", "-t", INDEPENDENT_TAG, "-"],
                       input=recipe.encode(), stdout=stream, stderr=subprocess.STDOUT, check=True)
    return subprocess.check_output(["docker", "image", "inspect", INDEPENDENT_TAG, "--format", "{{.Id}}"],
                                   text=True).strip()


def conversion_script(label: str, grib_format: str, overlay: tuple[str, str] | None) -> str:
    """Shell text converting both input sets; a failing conversion keeps its log and status."""
    lines = [f"mkdir -p {WORK}/producer/{label}"]
    if overlay is not None:
        installed, foreign = overlay
        lines += [f"install -D {WORK}/paramId-{foreign}.def /tmp/overlay/{PARAM_ID}",
                  f"export ECCODES_DEFINITION_PATH=/tmp/overlay:{DEFINITIONS[installed]}"]
    for name in SETS:
        source = f"{WORK}/trace/prepared-grib1" if name == "issue-211" else f"{WORK}/control"
        record = f"{WORK}/producer/{label}/{name}"
        lines.append(
            f"code=0; python3 {TOOL} convert --trace {WORK}/trace --format {grib_format} --record {record}.json "
            f"{source} {WORK}/converted/{name}/{label} > {record}.log 2>&1 || code=$?; "
            f"echo $code > {record}-exit.txt")
    return "\n".join(lines)


def dispatch_input(decoded: dict[str, dict]) -> str:
    """Every distinct GRIB2 key tuple that either ecCodes version decodes."""
    tuples = sorted({tuple(message[key] for key in ("discipline", "parameterCategory", "parameterNumber",
                                                     "typeOfFirstFixedSurface", "paramId"))
                     for document in decoded.values() for record in document["files"].values()
                     for message in record["messages"] if message["editionNumber"] == 2})
    probe.require(bool(tuples), "no GRIB2 message was decoded")
    lines = [str(len(tuples))]
    lines += [" ".join(["k" + "-".join(map(str, row)), *map(str, row)]) for row in tuples]
    return "\n".join(lines) + "\n"


def run(arguments: argparse.Namespace) -> None:
    output: Path = arguments.output
    probe.require(not output.exists(), f"run directory already exists: {output}")
    logs = output / "logs"
    logs.mkdir(parents=True)
    status = {"jammy-eccodes-2.24.2": arguments.jammy_status, MODERN: arguments.modern_status}
    for reader, environment in READERS.items():
        probe.prepare_view(status[reader], output / "view" / reader, environment=environment)
    repository = output / "view" / MODERN / "repository"
    work = output / "work"
    work.mkdir()
    producer_image = locked_image(ROOT, "flex_extract", pull=False)["image_id"]
    reader_image = {"jammy-eccodes-2.24.2": locked_image(ROOT, "fortran", pull=False)["image_id"],
                    MODERN: locked_image(ROOT, "fortran", pull=False, environment=MODERN)["image_id"]}
    images = {"grib1": producer_image, "grib2-eccodes-2.24.2": producer_image,
              "grib2-eccodes-2.34.1": reader_image[MODERN]}

    container(producer_image, work, repository,
              f"python3 -I {REPOSITORY}/scripts/precipitation/grib2_cp_units_trace.py "
              f"--flex-extract-git /workspace/flex_extract --out {WORK}/trace\n"
              f"python3 {TOOL} control {WORK}/trace/prepared-grib1 {WORK}/control\n"
              f"cp {DEFINITIONS['2.24.2']}/{PARAM_ID} {WORK}/paramId-2.24.2.def",
              logs / "trace.log", flex_extract=arguments.flex_extract)
    container(reader_image[MODERN], work, repository,
              f"cp {DEFINITIONS['2.34.1']}/{PARAM_ID} {WORK}/paramId-2.34.1.def", logs / "definitions.log")
    images["control-independent-build-2.34.1"] = build_independent_image(logs / "independent-image.log")

    images["control-eccodes-2.34.1-paramid-2.24.2"] = reader_image[MODERN]
    images["control-eccodes-2.24.2-paramid-2.34.1"] = producer_image
    overlays = {"control-eccodes-2.34.1-paramid-2.24.2": ("2.34.1", "2.24.2"),
                "control-eccodes-2.24.2-paramid-2.34.1": ("2.24.2", "2.34.1")}
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda item: container(
            item[1], work, repository,
            conversion_script(item[0], "GRIB1" if item[0] == "grib1" else "GRIB2", overlays.get(item[0])),
            logs / f"convert-{item[0]}.log"), images.items()))
    for label in ("grib1", "grib2-eccodes-2.24.2", "grib2-eccodes-2.34.1"):
        for name in SETS:
            code = (work / "producer" / label / f"{name}-exit.txt").read_text().strip()
            probe.require(code == "0", f"{label}/{name}: process_output failed with exit {code}")
            shutil.copytree(work / "converted" / name / label, work / "prepared" / name / label)
    for label in images:
        if label.startswith("control-"):
            for name in SETS:
                if (work / "producer" / label / f"{name}-exit.txt").read_text().strip() == "0":
                    shutil.copytree(work / "converted" / name / label, work / "controls" / name / label)
    container(reader_image[MODERN], work, repository,
              f"python3 {TOOL} decode {WORK}/controls {WORK}/decoded-controls.json", logs / "decode-controls.log")

    decoded = {}
    for reader, image in reader_image.items():
        container(image, work, repository, f"python3 {TOOL} decode {WORK}/prepared {WORK}/decoded-{reader}.json",
                  logs / f"decode-{reader}.log")
        decoded[reader] = json.loads((work / f"decoded-{reader}.json").read_text(encoding="utf-8"))
    tuples = dispatch_input(decoded)

    def read(item: tuple[str, str | None]) -> None:
        reader, environment = item
        target = output / "reader" / reader
        inputs = target / "inputs"
        shutil.copytree(work / "prepared", inputs / "prepared")
        installed, foreign = ("2.24.2", "2.34.1") if environment is None else ("2.34.1", "2.24.2")
        shutil.copyfile(work / f"paramId-{foreign}.def", inputs / "foreign-paramId.def")
        (inputs / "dispatch-input.txt").write_bytes(tuples.encode())
        code = probe.run_probe(output / "view" / reader, target, [
            "bash", f"{REPOSITORY}/scripts/precipitation/run_grib2_matrix_reader_357.sh",
            DEFINITIONS[installed]], environment)
        probe.require(code == 0, f"{reader}: reader stage failed with exit {code}")
        probe.load_view(output / "view" / reader, environment)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(read, READERS.items()))
    probe.write_json(output / "run.json", {
        "schema": "flexpart-gpu/grib2-compatibility-run/v1", "producer_images": images,
        "reader_images": reader_image, "independent_base_image": INDEPENDENT_IMAGE,
        "independent_packages": list(INDEPENDENT_PACKAGES)})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jammy-status", type=Path, required=True, help="#318 build status")
    parser.add_argument("--modern-status", type=Path, required=True, help="#358 build status")
    parser.add_argument("--flex-extract", type=Path, required=True, help="git checkout with the pinned 7.1.2 commit")
    parser.add_argument("output", type=Path, help="new run directory")
    arguments = parser.parse_args()
    try:
        run(arguments)
    except (probe.ProbeError, ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"GRIB2 matrix run failed: {exc}", file=sys.stderr)
        return 1
    print(f"GRIB2 matrix run complete: {arguments.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
