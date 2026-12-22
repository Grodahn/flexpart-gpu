#!/usr/bin/env python3
"""Probe which 11.2 references change under resolute-eccodes-2.34.1 (#360).

``run`` executes the unchanged original recipes of the admitted families in the
modern #358/#359 images, on inputs that already exist. ``receipt`` compares the
outputs with the committed fixtures and the retained Jammy originals and writes
hashes only; no fixture is copied. Nothing here admits a reference: the seed
instrument runs in an isolated cache because the corpus runner still rejects it
for this environment, and the decisions live in
docs/environment-impact-360/matrix.json.

Needs FLEXPART_DATA_ROOT, both verified oracle builds (oracle_release_build.py),
the retained #320, #324 and #359 runs, and a local flexpart-320-observer:11.2
image (scripts/corpus/m1_reference_11_2_observer.Dockerfile). No network access.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
for entry in ("scripts", "scripts/provenance", "scripts/corpus"):
    sys.path.insert(0, str(ROOT / entry))

ENVIRONMENT = "resolute-eccodes-2.34.1"
FLEX_EXTRACT_IMAGE = ("ghcr.io/grodahn/flexpart-gpu-oracle-flex-extract@sha256:"
                      "48a1510aad40fea78ec8f1223a73b63045233cadf0a024fda33d8504fd63d7dc")
OBSERVER_IMAGE = "flexpart-360-observer:resolute"
DECODER_IMAGE = "flexpart-gpu-cdo-302:2.6.5"
SCHEMA = "flexpart-gpu.environment-impact-probes.v1"
RECEIPT = ROOT / "docs/environment-impact-360/probes.json"
STOCHASTIC_REPORT = ROOT / "fixtures/corpus/proofs/corpus-stochastic-11.2-v1/report.json"
ADV_RECEIPT = ROOT / "fixtures/corpus/proofs/corpus-11.2-v1/ADV-ANA-001-FP112/run_manifest.json"
M1_RETAINED = "Target/issue-320/run-4"
EA_RETAINED = "Target/issue-359/run-1/reanalysis/reanalysis"
INVALID_SEEDS = ("", "0x1", "-1", "1.5", "81")
PARALLEL = 5
SCRIPTS = "/workspace/flexpart-gpu/scripts"
PROBE = "/workspace/target/probe"

# Committed original outputs and the probe output that must reproduce them.
ROUTINE_OUTPUTS = {
    "met-a": [
        ("fixtures/interpolation/contract-v2.json", "interpolation/contract-v2.json"),
        *((f"fixtures/interpolation/contract-v2/oracle-input/{name}.txt",
           f"interpolation/oracle-input/{name}/{name}.txt") for name in (
            "horizontal-geographic-interior", "horizontal-interior", "horizontal-periodic-wrap",
            "rain-layer-fields", "real-era5-etex-temperature-column", "temporal-bilinear",
            "vertical-interface-wzlev", "vertical-model-levels")),
        ("fixtures/interpolation/contract-v2/oracle-output", "interpolation/oracle-output"),
        *((f"fixtures/interpolation/contract-v2/vertical-column/{name}", f"vertical-column/{name}")
          for name in ("oracle-input.txt", "real-oracle-input.txt", "real-column-snapshot.json",
                       "routine-oracle-output.txt", "real-routine-oracle-output.txt")),
        *((f"fixtures/interpolation/w-production-oracle-v2/{name}", f"w-production-oracle/{name}")
          for name in ("oracle-input.txt", "oracle-output.txt")),
        *((f"fixtures/meteorology/era5-etex-native-omega-v2/{name}", f"grib2-dispatch/{name}")
          for name in ("dispatch-input.txt", "dispatch-output.txt", "dispatch-stdout.txt")),
    ],
    "met-b": [(f"fixtures/interpolation/{family}-v2/{name}", f"{family}/{name}")
              for family in ("shared-height", "interior-w", "surface-flux-temporal")
              for name in ("input.txt", "output.txt")],
    "met-c": [
        ("fixtures/accumulation/precipitation-member-mapping-v2/rain-inputs", "inputs/issue-202/rain-inputs"),
        ("fixtures/accumulation/precipitation-member-mapping-v2/runs", "member-mapping/runs"),
        ("fixtures/interpolation/precipitation-temporal-v2/rain-inputs", "inputs/temporal/rain-inputs"),
        ("fixtures/interpolation/precipitation-temporal-v2/runs", "temporal/runs"),
    ],
    "settling": [("fixtures/settling/oracle-output-v2.txt", "outputs.txt"),
                 ("fixtures/settling/sampling-probe-v2.txt", "sampling.txt")],
    "top-boundary": [(f"fixtures/transport/top-boundary-v3/{name}", name) for name in (
        "direct-180/output.txt", "flagged-213/output.txt", "flagged-213/output-unwrapped.txt")],
}

RAIN_RECIPE = f"""set -euo pipefail
python3 {SCRIPTS}/precipitation/temporal_oracle.py prepare {PROBE}/inputs/temporal
for family in member-mapping:issue-202 temporal:temporal; do
    out={PROBE}/${{family%%:*}}
    mkdir -p "$out/runs"
    for input in {PROBE}/inputs/${{family##*:}}/rain-inputs/rain-*.txt; do
        name=$(basename "$input" .txt)
        bash {SCRIPTS}/interpolation/direct_oracle.sh "$out/build" "$input" "$out/runs/$name-output.txt" \\
            > "$out/$name.log" 2>&1
    done
done
"""

READER_RECIPE = f"""set -euo pipefail
cd {PROBE}
source=/workspace/flexpart/src
mkdir -p build
objects=$(find $source -maxdepth 1 -name '*.o' ! -name FLEXPART.o | sort)
gfortran -O0 -I$source -I$ECCODES_DIR/include -Jbuild -fopenmp -mcmodel=large \\
    {SCRIPTS}/precipitation/grib2_field_reader_oracle.f90 $objects \\
    -leccodes -leccodes_f90 -lm -lnetcdff -o build/field-reader
for kind in grib1-rrint0 grib2-rrint0; do
    mkdir -p runs/$kind
    for file in inputs/$kind/EA*; do
        name=$(basename $file)
        build/field-reader $PWD/inputs/$kind/ $name runs/$kind/$name.txt > runs/$kind/$name.log 2>&1
        grib_get -p edition,paramId,shortName,typeOfLevel,level $file > runs/$kind/$name.keys
    done
done
# RRINT 1 carries additional precipitation records; numpf=1 must reject them (#212).
rc=0
build/field-reader $PWD/inputs/grib2-rrint1/ EA18120112 runs/rrint1.txt > runs/rrint1.log 2>&1 || rc=$?
echo $rc > runs/rrint1.exit-code
"""

# The unchanged #320 script asks dpkg for Jammy packages that this image lacks.
M1_RECIPE = """dpkg-query() { command dpkg-query -W libnetcdff7 python3-numpy; echo "ecCodes $(codes_info -v)"; }
export -f dpkg-query
exec bash /repo/scripts/corpus/m1_reference_11_2_original.sh "$1"
"""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((json.dumps(document, indent=2) + "\n").encode("utf-8"))


def data_root():
    root = os.environ.get("FLEXPART_DATA_ROOT")
    require(root and Path(root).is_dir(), "FLEXPART_DATA_ROOT is not configured")
    return Path(root)


def execute(command, log):
    log.parent.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, MSYS_NO_PATHCONV="1")
    with log.open("wb") as stream:
        result = subprocess.run([str(part) for part in command], cwd=ROOT, env=environment,
                                stdout=stream, stderr=subprocess.STDOUT)
    require(result.returncode == 0, f"probe command failed ({result.returncode}): {log}")


class Context:
    """Verified builds, images and the new output directory of one probe run."""

    def __init__(self, output):
        import oracle_release_build as release
        from oracle_ci_images import locked_image
        from oracle_reference import resolve_reference
        self.output = output
        self.release = release
        self.selection = resolve_reference("target", environment=ENVIRONMENT, root=ROOT)
        self.status_path = ROOT / f"target/oracle-11.2/build-status-{ENVIRONMENT}.json"
        self.metadata = Path(json.loads(self.status_path.read_bytes())["metadata"])
        self.build = json.loads(self.metadata.read_bytes())
        self.checkout = release.selected_checkout(ROOT, self.selection, None)
        self.image = locked_image(ROOT, "fortran", pull=False, environment=ENVIRONMENT)["image_id"]
        self.profile = json.loads((ROOT / "reference/flexpart-11.2.json").read_bytes())["execution_profile"]

    def docker(self, image, mounts, command, workdir=None, entrypoint=None):
        argv = ["docker", "run", "--rm", "--network", "none"]
        argv += ["--workdir", workdir] if workdir else []
        argv += ["--entrypoint", entrypoint] if entrypoint else []
        for source, target, readonly in mounts:
            argv += ["--mount", self.release.bind(source, target, readonly=readonly)]
        return [*argv, image, *command]


def routine_probe(ctx, name, command, script=None):
    if script is not None:
        path = ctx.output / name / "run.sh"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(script.encode())
    execute([sys.executable, "scripts/oracle_routine_probe.py", "run", "--environment", ENVIRONMENT,
             "--view", ctx.output / "view", "--output", ctx.output / name, "--", *command],
            ctx.output / f"logs/{name}.log")


def run_met_a(ctx):
    routine_probe(ctx, "met-a", ["bash", f"{SCRIPTS}/interpolation/regenerate_met_a_11_2.sh", "--in-container"])


def run_met_b(ctx):
    routine_probe(ctx, "met-b", ["bash", f"{SCRIPTS}/interpolation/regenerate_met_b_11_2.sh",
                                 "--in-container", "cache"])


def run_met_c(ctx):
    """The flex_extract member trace and the unchanged rain driver."""
    work = ctx.output / "met-c"
    (work / "inputs").mkdir(parents=True)
    execute(ctx.docker(FLEX_EXTRACT_IMAGE, [
        (ctx.output / "view/repository", "/workspace/flexpart-gpu", True),
        (Path(os.environ["FLEX_EXTRACT_GIT"]), "/workspace/flex_extract", True),
        (work, PROBE, False)], ["-euc", f"python3 -I {SCRIPTS}/precipitation/flex_extract_member_trace.py "
                                f"--flex-extract-git /workspace/flex_extract --out {PROBE}/inputs/issue-202"],
        entrypoint="bash"), ctx.output / "logs/met-c-producer.log")
    routine_probe(ctx, "met-c", ["bash", f"{PROBE}/run.sh"], RAIN_RECIPE)


def run_settling(ctx):
    import generate_settling_oracle_v2 as settling
    work = ctx.output / "settling"
    work.mkdir()
    (work / "inputs.txt").write_bytes(settling.input_bytes())
    (work / "recipe.sh").write_bytes(settling.RECIPE.encode())
    routine_probe(ctx, "settling", ["bash", "-O", "extglob", "-euo", "pipefail", "-c",
                                    "export ORACLE_BUILD=$ORACLE_SRC REPOSITORY=/workspace/flexpart-gpu; "
                                    ". ./recipe.sh"])


def run_top_boundary(ctx):
    routine_probe(ctx, "top-boundary", ["bash", "-euo", "pipefail", "-c",
                                        f"ln -s {PROBE} /probe; "
                                        "export ORACLE_BUILD=$ORACLE_SRC REPOSITORY=/workspace/flexpart-gpu; "
                                        f"bash {SCRIPTS}/transport/top_boundary_oracle_11_2.sh"])


def run_ea_reader(ctx):
    """readwind_ecmwf on the retained #359 EA files, before and after GRIB2 conversion."""
    source = data_root() / EA_RETAINED
    for kind in ("grib1-rrint0", "grib2-rrint0", "grib2-rrint1"):
        target = ctx.output / "ea-reader/inputs" / kind
        target.mkdir(parents=True)
        for path in sorted((source / kind / "output").glob("EA*")):
            shutil.copyfile(path, target / path.name)
    routine_probe(ctx, "ea-reader", ["bash", f"{PROBE}/run.sh"], READER_RECIPE)


def run_packing(ctx):
    """The #216 ecCodes key and value dump of the retained provider messages."""
    work = ctx.output / "packing"
    work.mkdir()
    execute(ctx.docker(FLEX_EXTRACT_IMAGE, [(ROOT, "/repo", True), (work, "/out", False)], [
        "/repo/scripts/precipitation/grib_packing_decision.py", "eccodes-keys", "--grib-dir",
        "/repo/fixtures/accumulation/precipitation-202-accumulated-grib", "--out", "/out/keys.json"],
        entrypoint="python3"), ctx.output / "logs/packing.log")


def run_era5_native(ctx):
    """The existing offline check of all #237 value digests against the provider GRIB."""
    execute(ctx.docker(FLEX_EXTRACT_IMAGE, [(ROOT, "/repo", True)], [
        "/repo/scripts/fixtures/check_era5_etex_native_values.py"], entrypoint="python3"),
        ctx.output / "era5-native/check.log")


def run_m1(ctx):
    """All original stages of the #320 M1 reference on its retained prepared inputs."""
    work = ctx.output / "m1"
    shutil.copytree(data_root() / M1_RETAINED / "inputs", work / "inputs")
    (work / "stage.sh").write_bytes(M1_RECIPE.encode())
    dockerfile = ROOT / "scripts/corpus/m1_reference_11_2_observer_resolute.Dockerfile"
    context = ctx.output / "observer-context"
    context.mkdir()
    execute(["docker", "build", "--network", "none", "-q", "-t", OBSERVER_IMAGE, "-f", dockerfile, context],
            ctx.output / "logs/m1-observer.log")
    mounts = [(ROOT, "/repo", True), (ctx.metadata.parent, "/cache", True), (ctx.checkout, "/source", True),
              (data_root(), "/data", True), (work, "/run", False)]

    def stage(name):
        execute(ctx.docker(OBSERVER_IMAGE, mounts, ["bash", "/run/stage.sh", name]),
                ctx.output / f"logs/m1-{name}.log")

    stage("probes")
    with ThreadPoolExecutor(2) as pool:
        trajectory = pool.submit(stage, "trajectory")
        fields = pool.submit(lambda: (stage("reader"), stage("fields")))
        trajectory.result(), fields.result()
    execute(ctx.docker(DECODER_IMAGE, [(ROOT, "/repo", True), (work, "/run", False)], [
        "python3", "decode_m1_reference_11_2.py", "/run/original/trajectory", "/run/trajectory.json"],
        workdir="/repo/scripts/corpus"), ctx.output / "logs/m1-decode.log")


def native_options(ctx, case, options, overrides=()):
    """Stage the frozen Fortran options as the corpus runner does."""
    from generate_fortran_fixtures import set_namelist_key
    shutil.copytree(ROOT / f"fixtures/corpus/fortran/{case}", options)
    for name in ("METEO_ARGS.txt", "METEO.txt", "INPUT_DERIVATION.json"):
        (options / name).unlink()
    for name in ("IGBP_int1.dat", "sfcdata.t", "sfcdepo.t", "PARTOPTIONS"):
        shutil.copyfile(ctx.checkout / "options" / name, options / name)
    for file, key, value in overrides:
        text, _ = set_namelist_key((options / file).read_text(encoding="utf-8"), key, value)
        (options / file).write_text(text, encoding="utf-8", newline="\n")


def native_run(ctx, folder, case, executables, seed=None, overrides=()):
    """One full FLEXPART execution under the frozen single-thread profile."""
    import oracle_seedable_release as seedable
    from write_oracle_run_manifest import qualified_meteo, release_container
    native_options(ctx, case, folder / "options", overrides)
    (folder / "output").mkdir()
    (folder / "pathnames").write_bytes(b"./options/\n./output/\n/meteo/\n/meteo/AVAILABLE\n")
    weather, _ = qualified_meteo(ROOT, ROOT / f"fixtures/corpus/fortran/{case}", ctx.image, ENVIRONMENT)
    environment = dict(ctx.profile["runtime_environment"])
    if seed is not None:
        environment[seedable.SEED_ENV] = seed
    with (folder / "fortran.log").open("wb") as stream:
        result = subprocess.run(release_container(ctx.image, [
            (weather, "/meteo", True), (executables, "/oracle-build", True), (folder, "/run-case", False)],
            "/run-case", ["/oracle-build/FLEXPART"], environment), stdout=stream, stderr=subprocess.STDOUT)
    (folder / "exit-code.txt").write_text(f"{result.returncode}\n")
    return result.returncode, (folder / "fortran.log").read_text(encoding="utf-8", errors="replace")


def run_corpus(ctx):
    """Pristine corpus, benchmark and mass controls, then the seed instrument."""
    import oracle_seedable_release as seedable
    report = json.loads(STOCHASTIC_REPORT.read_bytes())
    work = ctx.output / "corpus"
    cache = ctx.output / "instrument-cache"
    (cache / "flexpart-11.2-seedable").mkdir(parents=True)
    shared, ctx.release.shared_cache = ctx.release.shared_cache, lambda project: cache
    try:
        instrument, record = seedable.build_instrument(ROOT, ctx.selection, ctx.checkout, ctx.metadata, ctx.build)
    finally:
        ctx.release.shared_cache = shared
    write_json(ctx.output / "instrument.json", record)
    pristine = ctx.metadata.parent / "artifacts"
    jobs = [("ADV-ANA-001", "pristine", None, ())]
    jobs += [("ADV-ANA-001", f"benchmark-{count}", None,
              (("RELEASES", "PARTS", str(count)), ("RELEASES", "MASS", f"{count:.4E}")))
             for count in (100000, 1000000)]
    jobs += [("ADV-ANA-001", f"mass-{variant}", None,
              (("COMMAND", "IPOUT", "1"), ("PARTOPTIONS", "MASS", ".true."), ("RELEASES", "MASS", mass)))
             for variant, mass in (("corrected", "1.0240E+03"), ("legacy", "1.0240E+06"))]
    for case, entry in report["cases"].items():
        jobs += [(case, name, None if name in ("pristine", "default") else name.split("-")[0], ())
                 for name in entry["runs"]]
    jobs += [("WIND-UNI-002", f"reject-{index}", value, ()) for index, value in enumerate(INVALID_SEEDS)]

    def run(job):
        case, name, seed, overrides = job
        patched = case != "ADV-ANA-001" and name != "pristine"
        code, log = native_run(ctx, work / case / name, case,
                               instrument / "artifacts" if patched else pristine, seed, overrides)
        if name.startswith("reject"):
            require(code != 0 and "ERROR STOP" in log and seedable.SEED_ENV in log
                    and seedable.INITIAL_STATE_MARKER not in log, f"invalid seed accepted: {seed!r}")
            return
        require(code == 0 and "CONGRATULATIONS" in log and ctx.selection.pinned_commit in log,
                f"incomplete run {case}/{name}")
        if patched:
            seedable.verify_applied(log, seed)
        else:
            require(seedable.INITIAL_STATE_MARKER not in log, "patched program reported as pristine")

    # Generate each weather set once before the parallel runs share it.
    from write_oracle_run_manifest import qualified_meteo
    for case in ("ADV-ANA-001", *report["cases"]):
        qualified_meteo(ROOT, ROOT / f"fixtures/corpus/fortran/{case}", ctx.image, ENVIRONMENT)
    with ThreadPoolExecutor(PARALLEL) as pool:
        list(pool.map(run, jobs))


GROUPS = {"met-a": run_met_a, "met-b": run_met_b, "met-c": run_met_c, "settling": run_settling,
          "top-boundary": run_top_boundary, "ea-reader": run_ea_reader, "packing": run_packing,
          "era5-native": run_era5_native, "m1": run_m1, "corpus": run_corpus}


def run(output, only):
    groups = only or sorted(GROUPS)
    require(not any((output / group).exists() for group in groups), "a probe group already has an output")
    require(Path(os.environ.get("FLEX_EXTRACT_GIT", "missing")).is_dir(),
            "FLEX_EXTRACT_GIT must name a clone that holds the pinned flex_extract commit")
    output.mkdir(parents=True, exist_ok=bool(only))
    ctx = Context(output)
    if not (output / "view").exists():
        execute([sys.executable, "scripts/oracle_routine_probe.py", "view", "--environment", ENVIRONMENT,
                 "--build-status", ctx.status_path, "--output", output / "view"], output / "logs/view.log")
    failures = []
    with ThreadPoolExecutor(4) as pool:
        futures = {name: pool.submit(GROUPS[name], ctx) for name in groups}
        for name, future in futures.items():
            try:
                future.result()
                print(f"PROBE_EXECUTED: {name}", flush=True)
            except Exception as error:  # every group reports before the run fails
                failures.append(name)
                print(f"PROBE_FAILED: {name}: {error}", flush=True)
    require(not failures, f"probe groups failed: {failures}")
    for name in groups:
        write_json(output / f"complete/{name}.json", {"group": name})


def files_below(path):
    return [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())


def compare_committed(output, group):
    """Hashes of the committed files that the probe reproduced; any difference fails."""
    result = {}
    for committed, produced in ROUTINE_OUTPUTS[group]:
        base = ROOT / committed
        for path in files_below(base):
            other = output / group / produced / path.relative_to(base) if base.is_dir() else output / group / produced
            digest = sha256(path)
            require(other.is_file() and sha256(other) == digest, f"{group}: {committed} is not reproduced: {other}")
            result[path.relative_to(ROOT).as_posix()] = digest
    return result


def changed_float_values(left, right, name):
    """Largest distance of one float32 variable, in steps and in its own unit."""
    import ctypes
    import struct
    import inspect_oracle_netcdf as netcdf
    values = []
    for path in (left, right):
        ncid, varid, dtype, rank = (ctypes.c_int() for _ in range(4))
        netcdf.call("nc_open", str(path).encode(), 0, ctypes.byref(ncid))
        netcdf.call("nc_inq_varid", ncid, name.encode(), ctypes.byref(varid))
        netcdf.call("nc_inq_var", ncid, varid, None, ctypes.byref(dtype), ctypes.byref(rank), None, None)
        require(dtype.value == 5, f"changed variable {name} is not float32")
        dims, length = (ctypes.c_int * rank.value)(), 1
        netcdf.call("nc_inq_vardimid", ncid, varid, dims)
        for dim in dims:
            size = ctypes.c_size_t()
            netcdf.call("nc_inq_dimlen", ncid, dim, ctypes.byref(size))
            length *= size.value
        values.append(netcdf.primitive_bytes(ncid, 5, length, "nc_get_var", varid))
        netcdf.call("nc_close", ncid)
    count = len(values[0]) // 4
    floats = [struct.unpack(f"<{count}f", raw) for raw in values]
    ordered = [[v if v >= 0 else -(v & 0x7FFFFFFF) for v in struct.unpack(f"<{count}i", raw)] for raw in values]
    steps = [abs(a - b) for a, b in zip(*ordered)]
    return {"count": count, "changed": sum(step > 0 for step in steps), "max_float32_steps": max(steps),
            "max_absolute": max(abs(a - b) for a, b in zip(*floats))}


def compare_netcdf(pairs):
    """Logical comparison inside the image: structure, values, then attributes."""
    from inspect_oracle_netcdf import inspect
    result = []
    for left, right in pairs:
        old, new = inspect(Path(left)), inspect(Path(right))
        require(old["dimensions"] == new["dimensions"] and old["unlimited"] == new["unlimited"]
                and list(old["variables"]) == list(new["variables"]), f"NetCDF structure differs: {left}")
        values, attributes = {}, set()
        scopes = [("", old["attributes"], new["attributes"])]
        for name, before in old["variables"].items():
            after = new["variables"][name]
            require((before["type"], before["dimensions"]) == (after["type"], after["dimensions"]),
                    f"NetCDF variable {name} changed its shape: {left}")
            if before["values_sha256"] != after["values_sha256"]:
                values[name] = changed_float_values(left, right, name)
            scopes.append((f"{name}:", before["attributes"], after["attributes"]))
        for scope, before, after in scopes:
            attributes |= {scope + key for key in set(before) | set(after) if before.get(key) != after.get(key)}
        result.append({"variables": len(old["variables"]), "changed_values": values,
                       "changed_attributes": sorted(attributes)})
    return result


def netcdf_summary(ctx, output, name, pairs):
    """Compare retained and new NetCDF files in the image that wrote the new ones."""
    require(pairs, f"no NetCDF pairs for {name}")
    roots = {data_root(): "/data", ROOT: "/repo"}

    def inside(path):
        for root, target in roots.items():
            if path.resolve().is_relative_to(root.resolve()):
                return f"{target}/{path.resolve().relative_to(root.resolve()).as_posix()}"
        raise ValueError(f"NetCDF file is outside the mounted roots: {path}")

    work = output / "netcdf"
    work.mkdir(exist_ok=True)
    write_json(work / f"{name}.pairs.json", [[inside(old), inside(new)] for old, new in pairs])
    report = work / f"{name}.json"
    report.unlink(missing_ok=True)
    execute(ctx.docker(ctx.image, [(ROOT, "/repo", True), (data_root(), "/data", True), (work, "/work", False)], [
        "python3", "/repo/scripts/probe_environment_impact.py", "compare-netcdf",
        f"/work/{name}.pairs.json", f"/work/{name}.json"]), output / f"logs/netcdf-{name}.log")
    results = json.loads(report.read_bytes())
    changed = {}
    for item in results:
        for variable, value in item["changed_values"].items():
            entry = changed.setdefault(variable, {"files": 0, "max_float32_steps": 0, "max_absolute": 0.0})
            entry["files"] += 1
            for key in ("max_float32_steps", "max_absolute"):
                entry[key] = max(entry[key], value[key])
    return {"files": len(results), "changed_values": dict(sorted(changed.items())),
            "changed_attributes": sorted({key for item in results for key in item["changed_attributes"]})}


def set_digest(mapping):
    """One digest over named hashes, so that a large set stays compact."""
    return hashlib.sha256(json.dumps(mapping, sort_keys=True).encode()).hexdigest()


def native_hashes(expected):
    """Every native output except NetCDF, whose container bytes carry versions and times."""
    return {name: sha for name, sha in expected.items() if not name.endswith(".nc")}


def compare_native(folder, expected, label):
    produced = {path.name: sha256(path) for path in (folder / "output").iterdir()}
    require(set(produced) == set(expected), f"{label}: native output set differs")
    require(native_hashes(produced) == native_hashes(expected), f"{label}: native output differs")
    return native_hashes(expected)


def netcdf_pairs(retained, folder, expected):
    pairs = []
    for name in sorted(expected):
        if name.endswith(".nc"):
            require(sha256(retained / name) == expected[name], f"retained original changed: {retained / name}")
            pairs.append((retained / name, folder / "output" / name))
    return pairs


def corpus_receipt(ctx, output):
    report = json.loads(STOCHASTIC_REPORT.read_bytes())
    cases, jobs = {}, []
    for case, entry in report["cases"].items():
        hashes, pairs = {}, []
        for name, reference in entry["runs"].items():
            folder = output / "corpus" / case / name
            expected = reference["raw_sha256"]
            hashes[name] = compare_native(folder, expected, f"{case}/{name}")
            retained = next((data_root() / reference["shared_directory"]).glob("oracle/*/raw"))
            pairs += netcdf_pairs(retained, folder, expected)
        cases[case] = {"realizations": sorted(hashes), "native_files": sum(map(len, hashes.values())),
                       "native_set_sha256": set_digest(hashes)}
        jobs.append((case, pairs))
    deterministic = {}
    raw = ADV_RECEIPT.parent / "raw"
    controls = {"pristine": raw}
    controls |= {f"mass-{variant}": ROOT / f"fixtures/corpus/proofs/forward-mass-v2/{variant}/output"
                 for variant in ("corrected", "legacy")}
    for count in (100000, 1000000):
        controls[f"benchmark-{count}"] = (
            data_root() / f"Target/benchmarks/early-11.2-oracle-v1/issue-324/n{count}-rep1/output")
    for name, retained in controls.items():
        expected = {path.name: sha256(path) for path in retained.iterdir()}
        if name.startswith("benchmark"):
            manifest = json.loads((ROOT / "fixtures/benchmarks/early-11.2-oracle-v1-receipts" / retained.parent.name
                                   / "run_manifest.json").read_bytes())
            bound = {key.removeprefix("output/"): sha for key, sha in
                     manifest["executions"][0]["outputs_sha256"].items() if key.startswith("output/")}
            require(expected == bound, "retained benchmark output differs from its receipt")
        folder = output / "corpus/ADV-ANA-001" / name
        deterministic[name] = {"native_sha256": compare_native(folder, expected, name)}
        jobs.append((name, netcdf_pairs(retained, folder, expected)))
    with ThreadPoolExecutor(PARALLEL) as pool:
        summaries = dict(zip([name for name, _ in jobs],
                             pool.map(lambda job: netcdf_summary(ctx, output, *job), jobs)))
    for name, entry in (cases | deterministic).items():
        entry["netcdf"] = summaries[name]
    rejected = sorted(path.parent.name for path in (output / "corpus/WIND-UNI-002").glob("reject-*/exit-code.txt")
                      if path.read_text().strip() != "0")
    require(len(rejected) == len(INVALID_SEEDS), "an invalid seed was not rejected")
    record = json.loads((output / "instrument.json").read_bytes())
    return {"deterministic": deterministic, "stochastic": cases, "rejected_seed_values": list(INVALID_SEEDS),
            "instrument": {"patch_sha256": record["identity"]["patch_sha256"],
                           "contract_sha256": record["identity"]["contract_sha256"],
                           "pristine_executable_sha256": record["identity"]["pristine_executable_sha256"],
                           "oracle_executable_sha256": record["oracle_executable_sha256"],
                           "changed_products": record["changed_products"]}}



def m1_scientific(relative):
    """Scientific outputs and inputs; build products, tool identities and logs are not compared."""
    parts = relative.split("/")
    return (parts[0] in ("reader", "fields", "trajectory")
            and "instrumented" not in parts
            and not relative.endswith((".log", ".nc", "comparison.json")))


def m1_receipt(ctx, output):
    old, new = data_root() / M1_RETAINED / "original", output / "m1/original"
    handoff = json.loads((ROOT / "fixtures/etex/m1-reference-11.2-v1/handoff.json").read_bytes())
    files, pairs = {}, []
    names = {path.relative_to(old).as_posix() for path in files_below(old)}
    produced = {path.relative_to(new).as_posix() for path in files_below(new)}
    require({n for n in names if m1_scientific(n)} == {n for n in produced if m1_scientific(n)},
            "M1 output set differs")
    for name in sorted(names):
        if m1_scientific(name):
            files[name] = sha256(old / name)
            require(sha256(new / name) == files[name], f"M1 output differs: {name}")
        elif name.startswith("trajectory/") and name.endswith(".nc"):
            pairs.append((old / name, new / name))
    for path, digest in handoff["data_root_artifacts"].items():
        require(files.get(path.removeprefix(f"{M1_RETAINED}/original/")) == digest, f"handoff mismatch: {path}")
    decoded = [json.loads(path.read_bytes()) for path in
               (data_root() / M1_RETAINED / "decode/trajectory.json", output / "m1/trajectory.json")]
    keys = sorted(set(decoded[0]) - {"sha256"})
    require(all(decoded[0][key] == decoded[1][key] for key in keys), "decoded M1 trajectory differs")
    reader = [json.loads((base / "reader/comparison.json").read_bytes()) for base in (old, new)]
    for document in reader:
        document.pop("reader_sha256"), document.pop("independent_eccodes")
        for case in document["cases"].values():  # the expected abort prints stack addresses
            case["sha256"].pop("missing-rain.log")
    require(reader[0] == reader[1], "M1 reader comparison differs beyond the executable identity")
    return {"retained": f"{M1_RETAINED}/original", "files": files, "decoded_equal": keys,
            "netcdf": netcdf_summary(ctx, output, "m1", pairs)}


def ea_receipt(output):
    work = output / "ea-reader"
    analyses = {}
    for path in sorted((work / "inputs/grib2-rrint0").iterdir()):
        name = path.name
        fields = [work / f"runs/{kind}/{name}.txt" for kind in ("grib1-rrint0", "grib2-rrint0")]
        require(fields[0].read_bytes() == fields[1].read_bytes(), f"EA fields differ after conversion: {name}")
        rows = [line.split() for line in fields[1].read_text().splitlines()]
        require(not any("NOT_STORED" in row for row in rows), f"field not stored: {name}")
        log = (work / f"runs/grib2-rrint0/{name}.log").read_text()
        mapping = {tuple(map(int, line.split()[1:4:2])) for line in log.splitlines() if "parId" in line}
        require((228004, 167) in mapping, f"paramId 228004 was not mapped to 167: {name}")
        temperature = [float(row[-1]) for row in rows if row[:2] == ["VALUE", "TT2"]]
        analyses[name] = {
            "input_sha256": {kind: sha256(work / f"inputs/{kind}/{name}") for kind in ("grib1-rrint0", "grib2-rrint0")},
            "fields_sha256": sha256(fields[1]), "fields": len({row[1] for row in rows if row[0] == "VALUE"}),
            "values": sum(row[0] == "VALUE" for row in rows),
            "ignored_param_ids": sorted(param for param, kind in mapping if kind == -1),
            "tt2_range_k": [min(temperature), max(temperature)]}
    committed = ROOT / f"fixtures/corpus/proofs/flex-extract-7.1.2-{ENVIRONMENT}-v1/native/grib2-rrint0.EA18120112"
    require(sha256(committed) == analyses["EA18120112"]["input_sha256"]["grib2-rrint0"],
            "retained EA file differs from the committed #359 output")
    require((work / "runs/rrint1.exit-code").read_text().strip() == "1"
            and "set numpf=3 in par_mod.f90" in (work / "runs/rrint1.log").read_text(),
            "RRINT 1 did not stop at the known numpf limit")
    return {"retained": EA_RETAINED, "param_id_mapping": {"228004": 167}, "analyses": analyses,
            "rrint1": "ERROR STOP: set numpf=3 in par_mod.f90 (#212)"}


def packing_receipt(output):
    committed = ROOT / "fixtures/accumulation/grib-packing-eccodes-keys-v1.json"
    old, new = json.loads(committed.read_bytes()), json.loads((output / "packing/keys.json").read_bytes())
    versions = [document.pop("eccodes") for document in (old, new)]
    require(old == new, "ecCodes keys or decoded values differ")
    return {"committed": committed.relative_to(ROOT).as_posix(), "sha256": sha256(committed),
            "eccodes": versions, "equal": "all keys and values except the library version"}


def era5_native_receipt(output):
    line = (output / "era5-native/check.log").read_text().strip()
    require(line.startswith("Verified ") and line.endswith("Python ecCodes 2.34.1"), "ERA5 value check failed")
    committed = sorted((ROOT / "fixtures/meteorology").glob("era5-etex-native*.value-digests.json"))
    return {"result": line, "digests": {path.relative_to(ROOT).as_posix(): sha256(path) for path in committed}}


def runner_receipts(ctx):
    """The #53 manifests that scripts/run-corpus.sh wrote for this environment."""
    import run_provenance as provenance
    from oracle_reference import require_run_reference
    receipts = {}
    base = data_root() / f"Target/corpus/oracle-releases/11.2-{ENVIRONMENT}"
    for path in sorted(base.glob("run.*/oracle/*/run_manifest.json")):
        manifest = json.loads(path.read_bytes())
        require_run_reference(ctx.selection, manifest)
        provenance.verify_manifest_integrity(manifest)
        require(manifest["execution_receipt"]["build_cache_key"] == ctx.metadata.parent.name, f"stale run: {path}")
        case = path.parent.name
        receipts[case] = {"path": path.relative_to(data_root()).as_posix(), "sha256": sha256(path),
                          "status": manifest["execution_receipt"]["status"]}
    return receipts


def weather_receipt(ctx):
    """Synthetic GRIB weather generated by either image from the same definition."""
    cache = ctx.release.shared_cache(ROOT)
    sets = []
    for name in ("meteo", f"meteo-{ENVIRONMENT}"):
        sets.append({tuple((p.name, sha256(p)) for p in sorted(folder.glob("EN*")))
                     for folder in (cache / name).iterdir() if folder.is_dir()})
    require(sets[1] and sets[1] <= sets[0], "synthetic weather differs between the environments")
    return {"weather_sets": len(sets[1]), "set_sha256": set_digest(sorted(sets[1]))}


def receipt(output):
    missing = [name for name in GROUPS if not (output / f"complete/{name}.json").is_file()]
    require(not missing, f"probe run is incomplete: {missing}")
    ctx = Context(output)
    document = {
        "schema": SCHEMA, "issue": 360, "environment": ENVIRONMENT,
        "run_directory": output.resolve().relative_to(data_root().resolve()).as_posix(),
        "reference_manifest_sha256": sha256(ROOT / "reference/flexpart-11.2.json"),
        "tool_sha256": hashlib.sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "build": {"cache_key": ctx.metadata.parent.name, "receipt_sha256": sha256(ctx.metadata),
                  "oracle_executable_sha256": ctx.build["oracle_executable_sha256"],
                  "docker_image_id": ctx.image},
        "flex_extract_image": FLEX_EXTRACT_IMAGE,
        "routines": {group: compare_committed(output, group) for group in ROUTINE_OUTPUTS},
        "m1": m1_receipt(ctx, output), "corpus": corpus_receipt(ctx, output),
        "ea_reader": ea_receipt(output), "packing": packing_receipt(output),
        "era5_native": era5_native_receipt(output), "runner": runner_receipts(ctx), "weather": weather_receipt(ctx),
    }
    write_json(RECEIPT, document)
    print(f"ENVIRONMENT_IMPACT_RECEIPT: {RECEIPT}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("run", "receipt"):
        actions.add_parser(name).add_argument("--output", type=Path, required=True)
    actions.choices["run"].add_argument("--only", nargs="+", choices=sorted(GROUPS),
                                        help="run these groups, also into an existing output")
    netcdf = actions.add_parser("compare-netcdf")
    netcdf.add_argument("pairs", type=Path)
    netcdf.add_argument("report", type=Path)
    args = parser.parse_args()
    if args.action == "run":
        run(args.output.resolve(), args.only)
    elif args.action == "receipt":
        receipt(args.output.resolve())
    else:
        write_json(args.report, compare_netcdf(json.loads(args.pairs.read_bytes())))


if __name__ == "__main__":
    main()
