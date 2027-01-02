#!/usr/bin/env python3
"""Fresh originals of the reference for the technical gate (#327, #414).

One verified build of the unmodified FLEXPART 11.2 serves the whole gate:

``environment`` compares both locked toolchains with their qualification
receipts and proves that foreign definitions are rejected.
``originals`` compares the build with its committed receipt, runs the
direct-routine recipes and the flex_extract ``darain`` route and requires the
committed fixtures byte for byte. Candidate tests may then use those fixtures
instead of repeating an original per consumer.
``vertical`` compares the candidate #30 columns with these fresh outputs.
``corpus`` runs ADV-ANA-001 through the public runner and requires the
qualified native output and a valid receipt chain.

A missing, stale or different output fails; there is no tolerance and no
candidate parity claim.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import oracle_environment as environment
from oracle_ci_images import default_status, locked_image
from oracle_environment import ROOT, differences, sha256, write_json
from oracle_reference import resolve_reference
import oracle_release_build as release
import oracle_routine_probe as probe

SCRIPTS = "/workspace/flexpart-gpu/scripts"
PROBE = probe.CONTAINER_OUTPUT
CASE = "ADV-ANA-001"
DARAIN = ROOT / "fixtures/accumulation/precipitation-darain-oracle-v1.json"

SCHEMA = "flexpart-gpu.gate-originals.v1"
W_REPORT = "w-production-oracle/w-production-oracle-v2.json"
# Scratch binaries and link maps; their receipts stay in the retained files.
SCRATCH = ("build", "oracle-build", "repository", "grib2-param-dispatch-oracle")
EVIDENCE_MARKER = "Oracle execution evidence: "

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
    "turbulence-substep": [("fixtures/turbulence/substep-500-v1/output.txt", "output.txt")],
    "normal-limit": [("fixtures/turbulence/normal-limit-739-v1/output.txt", "output.txt")],
    "density-gradient": [("fixtures/turbulence/density-gradient-625-v1/output", "output")],
    "density-drift": [("fixtures/turbulence/density-drift-625-v1/output", "output")],
    "release-state": [("fixtures/turbulence/release-state-635-v1/output.txt", "output.txt")],
    "release-ensemble": [("fixtures/turbulence/release-ensemble-650-v1/output.txt", "output.txt")],
    "timestep-route": [("fixtures/turbulence/timestep-route-630-v1/output.txt", "output.txt")],
    "turbulence-boundary": [("fixtures/turbulence/vertical-boundaries-62-v1/output.txt", "output.txt")],
    "zero-surface-stress": [("fixtures/turbulence/zero-surface-stress-649-v1/output", "output")],
    "particle-pbl": [("fixtures/turbulence/particle-pbl-113-v1/output", "output")],
    "convective-pbl": [(f"fixtures/turbulence/convective-pbl-63-v1/{name}", name) for name in ("output.txt", "failure.txt")],
    "above-pbl": [("fixtures/turbulence/above-pbl-643-v1/output.txt", "output.txt")],
    "timestep-local": [("fixtures/turbulence/timestep-local-steps-630-v1/output.txt", "output.txt")],
    "turbulent-x": [("fixtures/turbulence/turbulent-x-743-v1/output.txt", "output.txt")],
    "wind-frame": [("fixtures/turbulence/wind-frame-757-v1/output.txt", "output.txt")],
    "ustar-floor": [("fixtures/turbulence/ustar-floor-746-v1/output.txt", "output.txt")],
    "tropopause": [("fixtures/meteorology/tropopause-651-v1/output.txt", "output.txt")],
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


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_bytes())


def fortran_proof(selection):
    return ROOT / f"fixtures/corpus/proofs/flexpart-{selection.version}-{selection.environment}-v1"


def flex_extract_proof(selection):
    return ROOT / f"fixtures/corpus/proofs/flex-extract-7.1.2-{selection.environment}-v1"


def qualify_environment(retained):
    """Resolve both images by digest and compare each toolchain with its qualification receipt."""
    selection = resolve_reference(root=ROOT)
    manifest = environment.environment_manifest(selection)
    images = {}
    for name, proof in (("fortran", fortran_proof(selection)), ("flex_extract", flex_extract_proof(selection))):
        image = locked_image(ROOT, name, pull=False, environment=selection.environment)
        changed = differences(load(proof / "environment.json")["identity"],
                              environment.inspect_image(image["image_id"], manifest))
        require(not changed, f"{name} toolchain differs from its receipt: {changed}")
        images[name] = image
    write_json(retained / "images.json", {"environment": selection.environment, "images": images})
    write_json(retained / "environment.json", environment.qualify(selection))
    print(f"environment {selection.environment}: both locked toolchains equal their receipts")


def execute(command, log):
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as stream:
        result = subprocess.run([str(part) for part in command], cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT,
                                env=dict(os.environ, MSYS_NO_PATHCONV="1"))
    require(result.returncode == 0, f"probe command failed ({result.returncode}): {log}")


def routine_probe(work, name, command, script=None):
    if script is not None:
        path = work / name / "run.sh"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(script.encode())
    execute([sys.executable, "scripts/oracle_routine_probe.py", "run", "--view", work / "view",
             "--output", work / name, "--", *command], work / f"logs/{name}.log")


def flex_extract_run(work, name, checkout, command):
    """Run a producer script on the pinned flex_extract checkout in its locked image."""
    selection = resolve_reference(root=ROOT)
    image = locked_image(ROOT, "flex_extract", pull=False, environment=selection.environment)
    mounts = [(work / "view/repository", "/workspace/flexpart-gpu", True),
              (checkout, "/workspace/flex_extract", True), (work / name, PROBE, False)]
    argv = ["docker", "run", "--rm", "--network", "none", "--entrypoint", "python3"]
    for source, target, readonly in mounts:
        argv += ["--mount", release.bind(source, target, readonly=readonly)]
    execute([*argv, image["image_id"], *command], work / f"logs/{name}-producer.log")


def run_met_a(work, _checkout):
    routine_probe(work, "met-a", ["bash", f"{SCRIPTS}/interpolation/met_a_recipe.sh"])


def run_met_b(work, _checkout):
    routine_probe(work, "met-b", ["bash", f"{SCRIPTS}/interpolation/met_b_recipe.sh"])


def run_met_c(work, checkout):
    """The flex_extract member trace and the unchanged rain driver."""
    (work / "met-c/inputs").mkdir(parents=True)
    flex_extract_run(work, "met-c", checkout, [
        "-I", f"{SCRIPTS}/precipitation/flex_extract_member_trace.py",
        "--flex-extract-git", "/workspace/flex_extract", "--out", f"{PROBE}/inputs/issue-202"])
    routine_probe(work, "met-c", ["bash", f"{PROBE}/run.sh"], RAIN_RECIPE)


def run_darain(work, checkout):
    (work / "darain").mkdir()
    flex_extract_run(work, "darain", checkout, [
        f"{SCRIPTS}/flex_extract_probe.py", "precipitation",
        "--checkout", "/workspace/flex_extract", "--out", f"{PROBE}/precipitation"])


def run_settling(work, _checkout):
    import settling_oracle as settling
    directory = work / "settling"
    directory.mkdir()
    (directory / "inputs.txt").write_bytes(settling.input_bytes())
    (directory / "recipe.sh").write_bytes(settling.RECIPE.encode())
    routine_probe(work, "settling", ["bash", "-O", "extglob", "-euo", "pipefail", "-c",
                                     "export ORACLE_BUILD=$ORACLE_SRC REPOSITORY=/workspace/flexpart-gpu; "
                                     ". ./recipe.sh"])


def run_top_boundary(work, _checkout):
    routine_probe(work, "top-boundary", ["bash", "-euo", "pipefail", "-c",
                                         f"ln -s {PROBE} /probe; "
                                         "export ORACLE_BUILD=$ORACLE_SRC REPOSITORY=/workspace/flexpart-gpu; "
                                         f"bash {SCRIPTS}/transport/top_boundary_oracle_11_2.sh"])


def run_turbulence_substep(work, _checkout):
    routine_probe(work, "turbulence-substep", ["bash", f"{SCRIPTS}/turbulence/substep_oracle.sh"])


def run_normal_limit(work, _checkout):
    routine_probe(work, "normal-limit", ["bash", f"{SCRIPTS}/turbulence/normal_limit_oracle.sh"])


def run_density_gradient(work, _checkout):
    routine_probe(work, "density-gradient", ["bash", f"{SCRIPTS}/turbulence/density_gradient_oracle.sh"])


def run_density_drift(work, _checkout):
    routine_probe(work, "density-drift", ["bash", f"{SCRIPTS}/turbulence/density_drift_oracle.sh"])


def run_release_state(work, _checkout):
    routine_probe(work, "release-state", ["bash", f"{SCRIPTS}/turbulence/release_state_oracle.sh"])


def run_release_ensemble(work, _checkout):
    routine_probe(work, "release-ensemble", ["bash", f"{SCRIPTS}/turbulence/release_ensemble_oracle.sh"])


def run_timestep_route(work, _checkout):
    routine_probe(work, "timestep-route", ["bash", f"{SCRIPTS}/turbulence/timestep_route_oracle.sh"])


def run_turbulence_boundary(work, _checkout):
    routine_probe(work, "turbulence-boundary", ["bash", f"{SCRIPTS}/turbulence/boundary_oracle.sh"])


def run_zero_surface_stress(work, _checkout):
    routine_probe(work, "zero-surface-stress", ["bash", f"{SCRIPTS}/turbulence/zero_stress_oracle.sh"])


def run_particle_pbl(work, _checkout):
    routine_probe(work, "particle-pbl", ["bash", f"{SCRIPTS}/turbulence/particle_pbl_oracle.sh"])


def run_convective_pbl(work, _checkout):
    routine_probe(work, "convective-pbl", ["bash", f"{SCRIPTS}/turbulence/convective_oracle.sh"])


def run_above_pbl(work, _checkout):
    routine_probe(work, "above-pbl", ["bash", f"{SCRIPTS}/turbulence/above_pbl_oracle.sh"])


def run_timestep_local(work, _checkout):
    routine_probe(work, "timestep-local", ["bash", f"{SCRIPTS}/turbulence/timestep_local_oracle.sh"])


def run_turbulent_x(work, _checkout):
    routine_probe(work, "turbulent-x", ["bash", f"{SCRIPTS}/turbulence/turbulent_x_oracle.sh"])


def run_wind_frame(work, _checkout):
    routine_probe(work, "wind-frame", ["bash", f"{SCRIPTS}/turbulence/wind_frame_oracle.sh"])


def run_ustar_floor(work, _checkout):
    routine_probe(work, "ustar-floor", ["bash", f"{SCRIPTS}/turbulence/ustar_floor_oracle.sh"])


def run_tropopause(work, _checkout):
    routine_probe(work, "tropopause", ["bash", f"{SCRIPTS}/meteorology/tropopause_oracle.sh"])


GROUPS = {"met-a": run_met_a, "met-b": run_met_b, "met-c": run_met_c, "darain": run_darain,
          "settling": run_settling, "top-boundary": run_top_boundary,
          "turbulence-substep": run_turbulence_substep, "normal-limit": run_normal_limit, "density-gradient": run_density_gradient,
          "density-drift": run_density_drift,
          "release-state": run_release_state, "release-ensemble": run_release_ensemble,
          "timestep-route": run_timestep_route,
          "turbulence-boundary": run_turbulence_boundary, "zero-surface-stress": run_zero_surface_stress,
          "convective-pbl": run_convective_pbl, "above-pbl": run_above_pbl, "timestep-local": run_timestep_local,
          "turbulent-x": run_turbulent_x, "wind-frame": run_wind_frame,
          "ustar-floor": run_ustar_floor, "tropopause": run_tropopause, "particle-pbl": run_particle_pbl}


def run_groups(work, status_path, checkout):
    """Run every recipe once against one linkable view; report all failures."""
    require(not work.exists(), f"probe directory already exists: {work}")
    work.mkdir(parents=True)
    execute([sys.executable, "scripts/oracle_routine_probe.py", "view", "--build-status", status_path,
             "--output", work / "view"], work / "logs/view.log")
    failures = []
    with ThreadPoolExecutor(4) as pool:
        futures = {name: pool.submit(group, work, checkout) for name, group in GROUPS.items()}
        for name, future in futures.items():
            try:
                future.result()
                print(f"PROBE_EXECUTED: {name}", flush=True)
            except Exception as error:  # every group reports before the run fails
                failures.append(name)
                print(f"PROBE_FAILED: {name}: {error}", flush=True)
    require(not failures, f"probe groups failed: {failures}")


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


def compare_receipt(selection, receipt):
    """Every compiled product and linked library must equal the committed build receipt."""
    environment.require_committed_products(selection, receipt)
    committed = load(environment.committed_build(selection.environment))
    require(committed["source_before"] == receipt["source_before"] == receipt["source_after"],
            "the build consumed another source than its committed receipt")
    return {"compared_products": len(committed["artifacts_sha256"]),
            "oracle_executable_sha256": receipt["oracle_executable_sha256"]}


def compare_darain(selection, result):
    """The darain route against the #207 oracle and the #359 receipt."""
    receipt = load(flex_extract_proof(selection) / "run.json")["stages"]["precipitation"]
    oracle = load(DARAIN)

    def view(stage):
        # The #266 ERA5 rain needs archived inputs that are not in the repository.
        precipitation = {key: value for key, value in stage["precipitation"].items() if key != "era5_rain"}
        # RRINT 1 never calls darain. Its trace includes rr_grib_dummy.grb, which flex_extract copies from
        # the first input in directory order, so this hash depends on the file system. flux_sha256 covers its result.
        precipitation["variants_sha256"] = {
            key: value for key, value in precipitation["variants_sha256"].items() if key != "rrint1"}
        return {"precipitation": precipitation,
                "calc_etadot_sha256": stage["build"]["executable_sha256"],
                **{key: stage[key] for key in ("checkout", "runtime", "stage", "toolchain")}}

    sections = {key: result["precipitation"][key] for key in ("genuine", "direct")}
    return {
        "darain_calls": result["precipitation"]["calls"]["rrint0"]["darain"],
        "rrint1_trace_sha256_not_compared": result["precipitation"]["variants_sha256"]["rrint1"],
        "differences": differences({"oracle-207": {key: oracle[key] for key in sections}, "receipt-359": view(receipt)},
                                   {"oracle-207": sections, "receipt-359": view(result)}),
    }


def compare_execution(selection, run):
    """Native bytes, generated weather and options against the committed #358 run."""
    proof = fortran_proof(selection)
    native = {path.name: sha256(path) for path in (run / "raw").iterdir()}
    inputs = {name: load(directory / "run_manifest.json")["artifacts"]["inputs"]
              for name, directory in (("expected", proof), ("observed", run))}
    consumed = {name: {key: digest for key, digest in values.items()
                       if key.startswith((f"{CASE}/options/", f"{CASE}/meteo/")) and not key.endswith("/meteo.json")}
                for name, values in inputs.items()}
    # NetCDF files carry their creation time, so only their presence is compared.
    expected = {path.name: sha256(path) for path in (proof / "raw").iterdir()}
    netcdf = {name: digest for name, digest in native.items() if name.endswith(".nc")}
    return {
        "native_sha256": {name: digest for name, digest in native.items() if name not in netcdf},
        "netcdf_sha256_not_compared": netcdf,
        "differences": differences(
            {"native": {name: digest for name, digest in expected.items() if not name.endswith(".nc")},
             "netcdf_files": sorted(name for name in expected if name.endswith(".nc")), "inputs": consumed["expected"]},
            {"native": {name: digest for name, digest in native.items() if name not in netcdf},
             "netcdf_files": sorted(netcdf), "inputs": consumed["observed"]}),
    }


def compare_w_report(output):
    """The #80 verdict and values must match; only toolchain provenance may differ."""
    committed = json.loads((ROOT / "fixtures/interpolation/w-production-oracle-v2.json").read_bytes())
    fresh = json.loads((output / "met-a" / W_REPORT).read_bytes())
    edges = fresh["provenance"]["linked_flexpart"]["verified_call_edges"]
    require(edges and all(edge["verified_in_linked_executable"] for edge in edges),
            "the #80 driver does not call the original routines")
    committed.pop("provenance"), fresh.pop("provenance")
    changed = differences(committed, fresh)
    require(not changed, f"the #80 W report changed: {changed[:5]}")


def own_outputs(output, image):
    """Probe containers run as root; hand their files back so the next run can replace them."""
    if hasattr(os, "getuid"):
        subprocess.run(["docker", "run", "--rm", "--network", "none", "--entrypoint", "chown",
                        "--mount", f"type=bind,source={output.resolve().as_posix()},target=/out",
                        image, "-R", f"{os.getuid()}:{os.getgid()}", "/out"], check=True)


def originals(work, flex_extract, retained):
    selection = resolve_reference(root=ROOT)
    status_path = default_status(ROOT, selection)
    _, _, receipt = probe.load_build(status_path, selection)
    build = compare_receipt(selection, receipt)
    # The probe tool resolves its relative tools from the repository root.
    work = work.resolve()
    try:
        run_groups(work, status_path, flex_extract.resolve())
    finally:
        if work.exists():
            own_outputs(work, receipt["docker_image_id"])
        # Logs are evidence for a failed run too.
        if (work / "logs").is_dir():
            shutil.copytree(work / "logs", retained / "logs", dirs_exist_ok=True)
    reproduced = {group: compare_committed(work, group) for group in ROUTINE_OUTPUTS}
    require(all(reproduced.values()), "a probe group compared no committed fixture")
    compare_w_report(work)
    darain = compare_darain(selection, load(work / "darain/precipitation/result.json"))
    require(darain["darain_calls"] > 0 and not darain["differences"],
            f"the flex_extract darain route changed: {darain['differences'][:5]}")
    for group in ROUTINE_OUTPUTS:
        shutil.copytree(work / group, retained / group, symlinks=True,
                        ignore=shutil.ignore_patterns(*SCRATCH))
    shutil.copyfile(work / "darain/precipitation/result.json", retained / "darain.json")
    shutil.copyfile(work / "view/view.json", retained / "view.json")
    write_json(retained / "summary.json", {
        "schema": SCHEMA, "status": "REPRODUCED",
        "reference": {"version": selection.version, "environment": selection.environment,
                      "pinned_commit": selection.pinned_commit, "manifest_sha256": selection.manifest_sha256},
        "build": {"cache_key": receipt["identity"]["cache_key"],
                  "docker_image_id": receipt["docker_image_id"], **build},
        "committed_outputs_sha256": reproduced, "darain": darain,
        "claim": "fresh original outputs equal the committed 11.2 fixtures; no candidate parity",
    })
    counts = ", ".join(f"{group} {len(files)}" for group, files in reproduced.items())
    print(f"gate originals {selection.version}/{selection.environment}: REPRODUCED ({counts} files, "
          f"{darain['darain_calls']} darain calls)")


def vertical(retained, checkout, output):
    selection = resolve_reference(root=ROOT)
    column = retained / "met-a/vertical-column"
    fixtures = ROOT / "fixtures/vertical"
    motion = fixtures / "synthetic-omega-interface-v1.json"
    output.mkdir(parents=True, exist_ok=True)
    for prefix, snapshot, motions in (("", fixtures / "synthetic-column-v1.json", [motion]),
                                      ("real-", column / "real-column-snapshot.json", [])):
        candidate = output / f"{prefix}candidate.json"
        subprocess.run(["cargo", "run", "--quiet", "--bin", "vertical-column-report", "--",
                        str(snapshot), str(candidate), *map(str, motions)], cwd=ROOT, check=True)
        for mode, original, report in (
                ("pinned_routine", "routine-oracle-output.txt", "comparison-report.json"),
                ("conformance_harness", "conformance-output.txt", "conformance-comparison-report.json")):
            command = [sys.executable, str(ROOT / "scripts/vertical/compare_oracle_column.py"),
                       "--candidate", str(candidate), "--oracle", str(column / (prefix + original)),
                       "--oracle-checkout", str(checkout), "--reference-manifest", str(selection.manifest_path),
                       "--source-snapshot", str(snapshot), "--expect-execution-mode", mode,
                       "--output", str(output / (prefix + report))]
            if motions:
                command += ["--source-motion", str(motion)]
            if mode == "pinned_routine":
                command += ["--oracle-provenance", str(column / "routine-oracle-provenance.json")]
            subprocess.run(command, cwd=ROOT, check=True)
    print("vertical columns: candidate matches the fresh originals (synthetic, real)")


def corpus(retained, environment_receipt):
    """Run the case through the public runner and check bytes, inputs and receipts."""
    selection = resolve_reference(root=ROOT)
    command = ["bash", "scripts/run-corpus.sh", "oracle", CASE]
    # Windows would search System32 (WSL) before PATH.
    result = subprocess.run([shutil.which("bash"), *command[1:]], cwd=ROOT, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    retained.mkdir(parents=True, exist_ok=True)
    (retained / "run.log").write_text(result.stdout, encoding="utf-8")
    require(result.returncode == 0, f"the corpus run failed: {retained / 'run.log'}")
    roots = [line.split(EVIDENCE_MARKER, 1)[1].strip()
             for line in result.stdout.splitlines() if EVIDENCE_MARKER in line]
    require(len(roots) == 1, "the runner reported no unambiguous evidence directory")
    run = retained / CASE
    shutil.copytree(Path(roots[0]) / "oracle" / CASE, run)
    comparison = compare_execution(selection, run)
    # The verifier of the committed proof also accepts exactly this run's own receipts.
    shutil.copyfile(load(default_status(ROOT, selection))["metadata"], run / "build.json")
    shutil.copyfile(environment_receipt, run / "environment.json")
    verified = environment.verify(run, selection)
    write_json(retained / "summary.json", {
        "schema": SCHEMA, "status": "DIFFERENT" if comparison["differences"] else "EQUAL",
        "command": command, "comparison": comparison, "receipts": verified})
    require(not comparison["differences"], f"the corpus run differs: {comparison['differences']}")
    print(f"corpus run {CASE}: {selection.version}/{selection.environment}, qualified native output reproduced")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    action = sub.add_parser("environment")
    action.add_argument("--retained", type=Path, required=True)
    action = sub.add_parser("originals")
    action.add_argument("--work", type=Path, required=True, help="new scratch directory; keeps the linkable view")
    action.add_argument("--flex-extract-checkout", type=Path, required=True)
    action.add_argument("--retained", type=Path, required=True, help="new evidence directory")
    action = sub.add_parser("vertical")
    action.add_argument("--retained", type=Path, required=True)
    action.add_argument("--oracle-checkout", type=Path, required=True)
    action.add_argument("--output", type=Path, required=True)
    action = sub.add_parser("corpus")
    action.add_argument("--retained", type=Path, required=True)
    action.add_argument("--environment-receipt", type=Path, required=True, help="output of the environment action")
    args = parser.parse_args()
    try:
        if args.action == "environment":
            args.retained.mkdir(parents=True, exist_ok=True)
            qualify_environment(args.retained)
        elif args.action == "originals":
            require(not args.retained.exists(), f"evidence directory already exists: {args.retained}")
            args.retained.mkdir(parents=True)
            originals(args.work, args.flex_extract_checkout, args.retained)
        elif args.action == "vertical":
            vertical(args.retained, args.oracle_checkout, args.output)
        else:
            require(not args.retained.exists(), f"evidence directory already exists: {args.retained}")
            corpus(args.retained, args.environment_receipt)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"gate oracle failed: {error}")


if __name__ == "__main__":
    main()
