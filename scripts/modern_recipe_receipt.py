#!/usr/bin/env python3
"""Hash receipt of the M1 and MET-C recipes in the modern environment (#415).

``write`` compares one run of each recipe with the evidence that already exists:
the #360 probe receipt, the retained #320 originals, the committed #334 outputs
and the #357 reader rows. Any difference fails; nothing is copied. ``check``
re-derives every committed statement offline. Original and producer evidence
only: no candidate, no comparison verdict and no admission.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
for entry in ("scripts", "scripts/provenance", "scripts/corpus"):
    sys.path.insert(0, str(ROOT / entry))

import oracle_eccodes_identity as eccodes  # noqa: E402
from oracle_environment import environment_manifest  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402
import probe_environment_impact as impact  # noqa: E402
from probe_environment_impact import ENVIRONMENT, files_below, require, set_digest, sha256  # noqa: E402

SCHEMA = "flexpart-gpu.modern-recipe-receipt.v1"
RECEIPT = ROOT / "docs/environment-impact-360/recipes-415.json"
PROBES = impact.RECEIPT
MET_C = "scripts/precipitation/regenerate_met_c_11_2.sh"
OBSERVER = "scripts/corpus/m1_reference_11_2_observer_resolute.Dockerfile"
RECIPES = ("scripts/corpus/m1_reference_11_2.py", "scripts/corpus/m1_reference_11_2_original.sh",
           "scripts/corpus/m1_reference_11_2_run.sh", OBSERVER, MET_C, "scripts/oracle_eccodes_identity.py")
FROZEN_MET_C = ROOT / "fixtures/accumulation/grib2-cp-units-v2/recipe.json"
MATRIX = "fixtures/accumulation/grib2-compatibility-matrix-v1.json"
READER = f"fixtures/accumulation/grib2-compatibility-357-v1/readers/{ENVIRONMENT}/runs/issue-211"
PREPARED = "fixtures/accumulation/grib2-compatibility-357-v1/shared/prepared/issue-211"
# #357 producer class: the name of the same files in the MET-C recipe.
PRODUCERS = {"grib1": "grib1", "grib2-eccodes-2.24.2": "grib2-eccodes-2.24.2", "grib2-eccodes-2.34.1": "grib2"}
DECODED = {"fixtures/accumulation/precipitation-member-mapping-evidence-v2.json":
           ("precipitation-member-mapping-evidence-v2.json", "interpol_rain_cases"),
           "fixtures/interpolation/precipitation-temporal-v2.json": ("precipitation-temporal-v2.json", "cases")}


def read(path):
    return json.loads(Path(path).read_bytes())


def blob(path):
    """Git blob of the current bytes after the repository's clean filter."""
    return subprocess.run(["git", "-C", str(ROOT), "hash-object", path], check=True,
                          capture_output=True, text=True).stdout.strip()


def observer_pins():
    """Base image and package pins; a second stage or an unpinned install is rejected."""
    lines = (ROOT / OBSERVER).read_text(encoding="utf-8").splitlines()
    code = [line for line in lines if line and not line.startswith("#")]
    require(len(code) == 5 and code[0].startswith("FROM ") and code[1].startswith("COPY <<'PINS' ")
            and code[3] == "PINS" and code[4] == f"RUN pinned-install {code[1].split()[-1]}",
            "the observer is not one locked image plus one pinned package")
    digest, package, version = code[2].split()
    return {"base_image": code[0].split()[1], "package": package, "version": version, "archive_sha256": digest}


def met_c_expected():
    """Committed files and the run files of the MET-C recipe that must equal them."""
    pairs = {}
    for committed, produced in impact.ROUTINE_OUTPUTS["met-c"]:
        for path in files_below(ROOT / committed):
            pairs[path.relative_to(ROOT).as_posix()] = f"{produced}/{path.name}"
    for producer, edition in PRODUCERS.items():
        for path in files_below(ROOT / PREPARED / producer):
            pairs[path.relative_to(ROOT).as_posix()] = f"inputs/issue-211/prepared-{edition}/{path.stem}"
            for kind in ("output", "exit"):
                pairs[f"{READER}/{producer}/{path.stem}-cp-{kind}.txt"] = (
                    f"cp-reader/runs/{edition}-{path.stem}-{kind}.txt")
    return pairs


def met_c_result(run):
    work, files = run / "probe", {}
    for committed, produced in met_c_expected().items():
        files[committed] = sha256(ROOT / committed)
        require((work / produced).is_file() and sha256(work / produced) == files[committed],
                f"MET-C output differs from {committed}: {produced}")
    expected_runs = {Path(name).name for name in met_c_expected().values() if name.startswith("cp-reader/runs/")}
    produced_runs = {path.name for path in (work / "cp-reader/runs").iterdir() if path.suffix == ".txt"}
    require(produced_runs == expected_runs, "the CP reader wrote another output set")
    for committed, (name, section) in DECODED.items():
        require(read(work / "decoded" / name)[section] == read(ROOT / committed)[section],
                f"decoded {section} differ from {committed}")
    conversion = read(work / "decoded/grib2-cp-units-evidence-v2.json")["conversions"]["GRIB2"]
    powers = {field.upper(): conversion["summary"][field]["reader_grib2_powers_of_1000"] for field in ("cp", "lsp")}
    view = read(run / "view/view.json")
    return {
        "files": files, "decoded_equal": {path: section for path, (_, section) in DECODED.items()},
        "stored_over_prepared_powers_of_1000": powers,
        "build_cache_key": view["build"]["cache_key"],
        "producer_image": (work / "inputs/producer-image.txt").read_text().strip(),
        "eccodes": {"producer": read(work / "inputs/producer-eccodes.json"),
                    "reader": read(work / "cp-reader/eccodes-identity.json")},
    }, view["repository_tree"]


def m1_result(run, ctx):
    original, retained = run / "original", impact.data_root() / impact.M1_RETAINED
    expected = read(PROBES)["m1"]["files"]
    produced = {name: sha256(original / name) for name in
                (path.relative_to(original).as_posix() for path in files_below(original))
                if impact.m1_scientific(name)}
    changed = sorted(name for name in expected.keys() | produced.keys() if expected.get(name) != produced.get(name))
    require(not changed, f"M1 outputs differ from #360: {changed}")
    decoded = [read(base / "decode/trajectory.json") for base in (retained, run)]
    keys = sorted(set(decoded[0]) - {"sha256"})
    require(set(decoded[0]) == set(decoded[1]) and all(decoded[0][key] == decoded[1][key] for key in keys),
            "decoded M1 trajectory differs")
    pairs = [(path, original / path.relative_to(retained / "original"))
             for path in files_below(retained / "original/trajectory") if path.suffix == ".nc"]
    stage = read(run / "inputs/stage.json")
    toolchain = (original / "toolchain.txt").read_text(encoding="utf-8").splitlines()
    return {
        "files": len(produced), "set_sha256": set_digest(produced), "decoded_equal": keys,
        "netcdf": impact.netcdf_summary(ctx, run, "m1", pairs),
        "build_cache_key": stage["build"]["cache_key"], "toolchain": toolchain,
        "reused_inputs": {key: stage["reused_inputs"][key] for key in ("files", "run_manifest_sha256")},
        "eccodes": read(original / "eccodes-identity.json"),
    }, stage["recipe_source_blobs"]


def rejected_controls(ctx):
    """Live controls: an image without the environment, and a second library in the modern image."""
    from oracle_ci_images import locked_image
    historical = locked_image(ROOT, "fortran", pull=False)["image_id"]
    tool = f"python3 /repo/scripts/oracle_eccodes_identity.py --environment {ENVIRONMENT} --output /tmp/identity.json"
    # The installed tools and libraries carry an RPATH, so LD_LIBRARY_PATH cannot mix them; a second prefix does.
    mixed = ("mkdir -p /tmp/other/bin /tmp/other/lib; cp $ECCODES_DIR/bin/codes_info /tmp/other/bin; "
             "cp $ECCODES_DIR/lib/libeccodes.so /tmp/other/lib; PATH=/tmp/other/bin:$PATH ")
    result = {}
    for name, image, command in (("jammy_image", historical, tool), ("second_library", ctx.image, mixed + tool)):
        argv = ctx.docker(image, [(ROOT, "/repo", True), (ctx.metadata.parent, "/cache", True)],
                          ["bash", "-c", f"{command} /cache/artifacts/FLEXPART"])
        run = subprocess.run([str(part) for part in argv], capture_output=True, text=True,
                             env=dict(os.environ, MSYS_NO_PATHCONV="1"))
        message = run.stderr.strip().splitlines()[-1:]
        require(run.returncode == 1 and message and message[0].startswith("ecCodes identity rejected: "),
                f"control {name} was not rejected: {run.stderr}")
        result[name] = message[0]
    return result


def jammy_records(run):
    """The unselected recipes still write the package records of #320 and #334."""
    committed = ROOT / "fixtures/accumulation/grib2-cp-units-v2"
    pairs = {
        "m1/toolchain.txt": (run / "jammy-m1/original/toolchain.txt",
                             impact.data_root() / impact.M1_RETAINED / "original/toolchain.txt"),
        "met-c/eccodes-version.txt": (run / "jammy-met-c/probe/cp-reader/eccodes-version.txt",
                                      committed / "eccodes-version.txt"),
        "met-c/producer-eccodes.txt": (run / "jammy-met-c/probe/inputs/producer-eccodes.txt",
                                       committed / "producer/producer-eccodes.txt"),
    }
    for path in files_below(committed / "runs"):
        if path.suffix == ".txt":
            pairs[f"met-c/runs/{path.name}"] = (run / "jammy-met-c/probe/cp-reader/runs" / path.name, path)
    for name, (new, old) in pairs.items():
        require(sha256(new) == sha256(old), f"the Jammy record changed: {name}")
    return {name: sha256(old) for name, (_, old) in pairs.items()}


def write(run):
    ctx = impact.Context(run)
    met_c, tree = met_c_result(run / "met-c")
    m1, m1_blobs = m1_result(run / "m1", ctx)
    recipes = {path: {"blob": blob(path)} for path in RECIPES}
    snapshot = subprocess.run(["git", "-C", str(ROOT), "ls-tree", tree, "--", *RECIPES], check=True,
                              capture_output=True, text=True).stdout.splitlines()
    executed = {line.split("\t")[1]: line.split()[2] for line in snapshot}
    for path, record in recipes.items():
        require(m1_blobs.get(path, record["blob"]) == executed[path] == record["blob"],
                f"{path} changed after the run")
    recipes[MET_C]["replaces_frozen_blob"] = read(FROZEN_MET_C)["sources"][MET_C]
    image = subprocess.check_output(["docker", "image", "inspect", "flexpart-415-observer:resolute",
                                     "--format", "{{.Id}}"], text=True).strip()
    impact.write_json(RECEIPT, {
        "schema": SCHEMA, "issue": 415, "environment": ENVIRONMENT,
        "run_directory": run.resolve().relative_to(impact.data_root().resolve()).as_posix(),
        "recipes": recipes, "observer": observer_pins() | {"image_id": image},
        "probes_sha256": sha256(PROBES), "m1": m1, "met_c": met_c,
        "rejected_controls": rejected_controls(ctx), "jammy_records_unchanged": jammy_records(run)})


def check(document=None):
    """Offline: current recipes, identities and every hash against its committed owner."""
    receipt = document or read(RECEIPT)
    require(receipt["schema"] == SCHEMA and receipt["environment"] == ENVIRONMENT, "unknown recipe receipt")
    require(set(receipt["recipes"]) == set(RECIPES), "recipe set differs")
    for path, record in receipt["recipes"].items():
        require(blob(path) == record["blob"], f"{path} changed after its recorded run")
    require(receipt["recipes"][MET_C]["replaces_frozen_blob"] == read(FROZEN_MET_C)["sources"][MET_C],
            "the receipt replaces another MET-C recipe")
    manifest = environment_manifest(resolve_reference("target", environment=ENVIRONMENT, root=ROOT))
    lock = read(ROOT / f"docker/oracle-ci-images.{ENVIRONMENT}.json")["images"]
    pins = observer_pins()
    require(pins["base_image"] == lock["fortran"]["reference"]
            and pins == {key: receipt["observer"][key] for key in pins}, "observer pins differ")
    probes, m1, met_c = read(PROBES), receipt["m1"], receipt["met_c"]
    require(receipt["probes_sha256"] == sha256(PROBES) and m1["files"] == len(probes["m1"]["files"])
            and m1["set_sha256"] == set_digest(probes["m1"]["files"])
            and m1["decoded_equal"] == probes["m1"]["decoded_equal"] and m1["netcdf"] == probes["m1"]["netcdf"],
            "M1 evidence differs from the #360 probe receipt")
    require(f"{pins['package']}\t{pins['version']}" in m1["toolchain"], "M1 ran with another GDB")
    require(m1["build_cache_key"] == met_c["build_cache_key"] == probes["build"]["cache_key"],
            "the recipes used another build")
    require(met_c["producer_image"] in (lock["flex_extract"]["config_id"],
                                        lock["flex_extract"]["reference"].rsplit("@", 1)[1]),
            "MET-C used another producer image")
    for record in (m1["eccodes"], met_c["eccodes"]["producer"], met_c["eccodes"]["reader"]):
        require(record["environment"] == ENVIRONMENT, "ecCodes was measured for another environment")
        eccodes.verify(record, manifest)
    require(met_c["files"] == {path: sha256(ROOT / path) for path in met_c_expected()},
            "MET-C evidence differs from the committed outputs")
    [row] = [row for row in read(ROOT / MATRIX)["combinations"]
             if (row["producer_class"], row["reader"]) == ("fe712-grib2-eccodes-2.34.1", ENVIRONMENT)]
    require(met_c["stored_over_prepared_powers_of_1000"].items()
            <= row["stored_over_prepared_powers_of_1000"].items(), "CP reader rows differ from the #357 matrix")
    require(set(receipt["rejected_controls"]) == {"jammy_image", "second_library"}
            and receipt["jammy_records_unchanged"], "a control is missing")
    return receipt


def replaced_blob(path):
    """Frozen blob whose outputs the current, receipt-bound recipe reproduces, if any."""
    record = read(RECEIPT)["recipes"].get(path, {})
    return record.get("replaces_frozen_blob") if record.get("blob") == blob(path) else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("write", "check"))
    parser.add_argument("--run", type=Path, help="write: directory holding m1, met-c, jammy-m1 and jammy-met-c")
    args = parser.parse_args()
    if args.action == "write":
        if args.run is None:
            parser.error("write requires --run")
        write(args.run)
    receipt = check()
    print(json.dumps({"receipt": RECEIPT.relative_to(ROOT).as_posix(), "m1_files": receipt["m1"]["files"],
                      "met_c_files": len(receipt["met_c"]["files"]), "status": "PASS"}))


if __name__ == "__main__":
    main()
