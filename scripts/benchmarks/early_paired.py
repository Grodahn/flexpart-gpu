#!/usr/bin/env python3
"""Paired early benchmark of the GPU driver and FLEXPART 11.2 (#199).

``prepare`` creates the shared weather and observes it with the original routines.
``admit`` runs both programs once with few particles and writes the #52 report.
``run`` refuses to time anything without that admission. It then runs the campaign and
binds every input and output in #53 manifests. All three need an otherwise idle machine.
"""

import argparse
import itertools
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / "scripts/corpus")]
import input_equivalence as audit  # noqa: E402
from oracle_ci_images import locked_image  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402
from oracle_routine_probe import load_build  # noqa: E402
from write_oracle_run_manifest import digest, provenance, release_container, tree_hashes  # noqa: E402

MANIFEST = ROOT / "fixtures/benchmarks/early-11.2-paired-v1.json"
SPECIES = ROOT / "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024"
VELOCITY_POLICY = ROOT / "fixtures/interpolation/shared-height-v2/report.json"
ANCILLARY = ("IGBP_int1.dat", "sfcdata.t", "sfcdepo.t")
OPTION_FILES = ("AGECLASSES", "COMMAND", "OUTGRID", "RECEPTORS", "RELEASES", "SPECIES/SPECIES_024")
GPU_ENV = {"WGPU_BACKEND": "vulkan", "FLEXPART_GPU_PROFILE": "0", "FLEXPART_GPU_PBL_CPU": "0",
           "FLEXPART_GPU_VALIDATION": "0", "FLEXPART_GPU_COMPACTION": "0", "FLEXPART_GPU_SOFTWARE": "0"}
ADMISSION_PARTICLES = 1000
# After a driver reset the GPU program can wait forever, so a run that takes this long has failed.
GPU_TIMEOUT_SECONDS = 600
PATHNAMES = "./options/\n./output/\n/weather/\n/weather/AVAILABLE\n" + "=" * 44 + "\n"
PARTICLE = np.dtype([("fraction", "<f4", 2), ("z", "<f4"), ("cell", "<i4", 2), ("flags", "<u4"),
                     ("mass", "<f4", 4), ("rest", "<f4", 14)])
# Inputs and outputs stay on the container's own file system while the clock runs, so the
# host mount does not slow the original. Copying out and hashing happen afterwards.
TIMER = """
import hashlib, json, os, resource, shutil, subprocess, sys, time
run = '/tmp/run'
shutil.copytree('/run-case', run)
shutil.copytree('/weather-host', '/weather')
shutil.copy2('/oracle-build/FLEXPART', '/tmp/FLEXPART')
executable = hashlib.sha256(open('/tmp/FLEXPART', 'rb').read()).hexdigest()
with open('/run-case/execution.log', 'xb') as log:
    start = time.perf_counter()
    status = subprocess.run(['/tmp/FLEXPART'], cwd=run, stdout=log, stderr=subprocess.STDOUT).returncode
    seconds = time.perf_counter() - start
for name in sorted(os.listdir(run + '/output')):
    shutil.copy2(f'{run}/output/{name}', '/run-case/output/')
usage = resource.getrusage(resource.RUSAGE_CHILDREN)
with open('/run-case/model-timing.json', 'x') as out:
    json.dump({'model_wall_seconds': seconds, 'returncode': status, 'executable_sha256': executable,
               'child_peak_rss_kib': usage.ru_maxrss, 'child_cpu_seconds': usage.ru_utime + usage.ru_stime,
               'container_logical_cpus': len(os.sched_getaffinity(0)),
               'openmp': {k: v for k, v in sorted(os.environ.items()) if k.startswith('OMP_')}}, out)
raise SystemExit(status)
"""


class PairedError(ValueError):
    """A prerequisite, input or output of the paired benchmark is missing or inconsistent."""


def require(condition, message):
    if not condition:
        raise PairedError(message)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def save(path, document):
    with Path(path).open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(document, stream, indent=1, allow_nan=False)
        stream.write("\n")


def text_digest(path):
    """Hash of the committed LF text, independent of the checkout's line endings."""
    return provenance.hash_bytes(Path(path).read_bytes().replace(b"\r\n", b"\n"))


def load_workload(path=MANIFEST):
    """Return the workload after checking every file hash that it pins."""
    workload = load(path)
    require((workload["schema"], workload["series"])
            == ("flexpart-gpu.early-benchmark.v3", "early-11.2-paired-v1"), "not the paired series")
    candidate, weather = workload["candidate"], workload["weather"]
    pinned = workload["predecessors"] | {
        candidate["source_snapshot"]: candidate["source_snapshot_sha256"], weather["decoded"]: weather["decoded_sha256"]}
    for name, expected in pinned.items():
        require(text_digest(ROOT / name) == expected, f"{name} differs from the pinned bytes")
    return workload


def binary32(values):
    return np.asarray(values, dtype="<f4")


# --- original deck -----------------------------------------------------------------------

def case_document(workload, count, heights):
    """The #51 case of one size, with the target heights that the original computed."""
    case = load(ROOT / workload["original"]["case"])
    case["release"]["particle_count"] = count
    case["release"]["inventory"]["quantity_kg"] = count * workload["candidate"]["release"]["mass_kg_per_particle"]
    case["domain"]["wind_heights_m"] = [float(height) for height in heights]
    return case


def render_case(case):
    files = audit.GEN.validate_and_normalize_case_for_generation(
        case["case_id"], case, MANIFEST.with_suffix("") / "case.json", SPECIES, None)["files"]
    files["SPECIES/SPECIES_024"] = files.pop("SPECIES")
    return {name: files[name] for name in OPTION_FILES}


def set_particle_output(text, wanted):
    """Switch the 11.2 PARTOPTIONS fields so that exactly ``wanted`` is written."""
    head, body = text.split("&PARTOPTIONS", 1)
    lines, seen = [], set()
    for line in body.splitlines():
        name, assigned, _ = line.partition("=")
        if assigned:
            seen.add(name.strip())
            line = f"  {name.strip()}={'.true.' if name.strip() in wanted else '.false.'},"
        lines.append(line)
    require(set(wanted) <= seen, "unknown particle output field")
    return head + "&PARTOPTIONS" + "\n".join(lines) + "\n"


def write_options(workload, case, checkout_options, directory):
    """Write the complete option directory that the original reads."""
    files = render_case(case)
    for key, value in workload["original"]["output_setting"].items():
        files["COMMAND"], _ = audit.GEN.set_namelist_key(files["COMMAND"], key, str(value))
    files["PARTOPTIONS"] = set_particle_output(
        (checkout_options / "PARTOPTIONS").read_text(encoding="utf-8"), workload["original"]["particle_output"])
    (directory / "SPECIES").mkdir(parents=True)
    for name, text in files.items():
        (directory / name).write_text(text, encoding="utf-8", newline="\n")
    for name in ANCILLARY:
        shutil.copyfile(checkout_options / name, directory / name)


# --- #52 admission -----------------------------------------------------------------------

def read_probe(path):
    """Read the grid, heights and winds that the original routines produced."""
    data = Path(path).read_bytes()
    nx, ny, nz, members = np.frombuffer(data, "<i4", 4).tolist()
    values = np.frombuffer(data, "<f4", offset=16)
    nodes = nx * ny * nz
    require(len(values) == 4 + members * (nz + 3 * nodes), "incomplete original probe output")
    rows = values[4:].reshape(members, -1)
    return {"grid": [nx, ny, *values[:4].tolist()],
            "heights": [row[:nz] for row in rows],
            "winds": [{name: row[nz + i * nodes:nz + (i + 1) * nodes] for i, name in enumerate("uvw")}
                      for row in rows]}


def read_candidate_winds(path, nodes):
    """Read the prepared winds of both members that the GPU program wrote, in probe order."""
    values = np.fromfile(path, "<f4")
    require(len(values) == 6 * nodes, "incomplete prepared GPU winds")
    return [dict(zip("uvw", member)) for member in values.reshape(2, 3, nodes)]


def velocity_deviation(ours, original):
    """Compare every node with the registered #80 velocity policy of this height remap."""
    policy = load(VELOCITY_POLICY)["comparison_policy"]
    ours, original = np.float64(ours), np.float64(original)
    difference = np.abs(ours - original)
    limit = policy["absolute_m_s"] + policy["relative"] * np.maximum(np.abs(ours), np.abs(original))
    return {"within_policy": bool(np.all(difference <= limit)), "nodes": difference.size,
            "different_nodes": int(np.count_nonzero(difference)), "largest_difference_m_s": float(difference.max()),
            "largest_share_of_limit": float((difference / limit).max())}


def input_audit(workload, weather, probe, candidate, case):
    """#52 report: the static audit, completed by what both programs actually prepared.

    Every input comparison is exact. The prepared winds are results of each program's own
    height remap. They follow the registered #80 velocity policy at every node.
    """
    with tempfile.TemporaryDirectory() as folder:
        options = Path(folder) / case["case_id"]
        (options / "SPECIES").mkdir(parents=True)
        for name, text in render_case(case).items():
            (options / name).write_text(text, encoding="utf-8", newline="\n")
        report = audit.build_report(case["case_id"], case, options)
    require(report["verdict"] == audit.VERDICT_NOT_DEMONSTRATED, f"static #52 audit: {report['verdict']}")
    fields = {row["field_id"]: row for row in report["fields"]}
    scenario = workload["candidate"]

    def decide(field, equal, conversion, detail, ours, original):
        build = audit._equivalent if equal else audit._mismatch
        fields[field] = build(field, detail, ours, original, conversion)

    source = {"decoded_weather_sha256": workload["weather"]["decoded_sha256"]}
    decide(audit.FIELD_METEOROLOGY_IDENTITY, weather == load(ROOT / workload["weather"]["decoded"]),
           "paired_weather_decode:v1", "The GPU column is the decoded value of the GRIB bytes that the original reads.",
           source | {"source_snapshot_sha256": scenario["source_snapshot_sha256"]}, source)
    start, end = audit_window(scenario)
    times = [member["epoch_seconds"] for member in weather["members"]]
    decide(audit.FIELD_METEOROLOGY_COVERAGE,
           len(times) == 2 and times[0] == start and end <= times[1] and times[1] - times[0] == scenario["coverage_seconds"],
           "paired_bracket:v1", "One analysis pair covers every current and endpoint time.",
           {"bracket": times}, {"bracket": times, "window": [start, end]})
    grid = scenario["grid"]
    ours = [grid["nx"], grid["ny"], *(float(binary32(grid[key])) for key in ("xlon0_deg", "ylat0_deg", "dx_deg", "dy_deg"))]
    decide(audit.FIELD_DOMAIN_GRID, ours == probe["grid"], "paired_regional_grid:v1",
           "Node counts, southwest origin and spacing held by both programs.", {"grid": ours}, {"grid": probe["grid"]})
    heights = binary32(candidate["shared_height"]["device_heights_m_agl"])
    decide(audit.FIELD_VERTICAL_COORDINATE,
           all(np.array_equal(heights, row) for row in probe["heights"]), "paired_target_heights:v1",
           "Target heights compared bit by bit for both members.",
           {"heights_m": heights.tolist()}, {"heights_m": [row.tolist() for row in probe["heights"]]})
    winds = {"candidate": candidate["prepared_winds"], "original": probe["winds"]}
    ranges = {side: [{name: [float(field.min()), float(field.max())] for name, field in member.items()} for member in members]
              for side, members in winds.items()}
    pairs = [{name: velocity_deviation(ours[name], theirs[name]) for name in "uvw"}
             for ours, theirs in zip(winds["candidate"], winds["original"], strict=True)]
    equal = all(row["within_policy"] for member in pairs for row in member.values())
    for field in (audit.FIELD_METEOROLOGY_CANDIDATE_TRANSFORMATION, audit.FIELD_METEOROLOGY_ORACLE_TRANSFORMATION):
        decide(field, equal, "paired_prepared_wind:v2", "Every prepared U/V/W node of both members within the #80 velocity policy.",
               {"ranges_m_s": ranges["candidate"], "deviation": pairs}, {"ranges_m_s": ranges["original"]})
    met = scenario["meteorology"]
    declared = {"u": met["wind_u_m_s"], "v": met["wind_v_m_s"], "w": 0.0}
    require(met["native_omega_pa_s"] == 0, "the workload needs zero pressure motion")
    uniform = all(velocity_deviation(member[name], np.full_like(member[name], value))["within_policy"]
                  for members in winds.values() for member in members for name, value in declared.items())
    decide(audit.FIELD_REPRESENTATION_DIFFERENCES, equal and uniform, "paired_uniform_wind:v2",
           "Every prepared node of both programs is the declared constant wind within the #80 velocity policy, so interpolation order and the PBL route select the same wind.",
           {"uniform": uniform}, {"uniform": uniform})
    report["fields"] = list(fields.values())
    report["verdict"] = audit._overall_verdict(report["fields"])
    report["oracle_dir"] = "rendered by scripts/benchmarks/early_paired.py"
    return audit._validate_report(report, expected_case_id=case["case_id"])


def audit_window(scenario):
    def epoch(stamp):
        return int(np.datetime64(f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[8:10]}:{stamp[10:12]}:{stamp[12:]}", "s").astype(int))
    return epoch(scenario["start_timestamp"]), epoch(scenario["end_timestamp"])


# --- final particle state ---------------------------------------------------------------

def candidate_state(path, scenario):
    """Longitude, latitude, height and mass of every GPU particle, binary64 positions."""
    rows = np.fromfile(path, PARTICLE)
    require(PARTICLE.itemsize == 96 and bool((rows["flags"] & 1).all()), "inactive GPU particle")
    grid = scenario["grid"]
    x = (rows["cell"].astype("f8") + rows["fraction"]) * [grid["dx_deg"], grid["dy_deg"]]
    return np.column_stack([x + [grid["xlon0_deg"], grid["ylat0_deg"]], rows["z"], rows["mass"][:, 0]])


def original_state(path, count):
    """The same four columns from the raw values decoded in the container."""
    values = np.fromfile(path, "<f4")
    require(len(values) == 4 * count, "incomplete original particle output")
    state = values.reshape(4, count).T
    require(bool((state != -1.0).all()), "original particle without a final state")
    return state


def state_difference(ours, original, count):
    """Report final differences and mass closure. No tolerance is applied to positions."""
    require(len(ours) == len(original) == count, "particle census differs")
    difference = np.abs(ours - original)
    return {"particles": count,
            "largest_absolute_difference": dict(zip(("longitude_deg", "latitude_deg", "height_m", "mass_kg"),
                                                    difference.max(axis=0).tolist())),
            "mass_sum_kg": {"candidate": float(ours[:, 3].sum()), "original": float(original[:, 3].astype("f8").sum())},
            "tolerance": None}


# --- execution --------------------------------------------------------------------------

class Session:
    """Verified executables, image and inputs of one campaign."""

    def __init__(self, args):
        self.output = args.output.resolve()
        self.workload = load_workload()
        self.selection = resolve_reference(root=ROOT)
        _, self.artifacts, self.build = load_build(args.build_status, self.selection)
        self.image = locked_image(ROOT, "fortran", pull=False, environment=self.selection.environment)["image_id"]
        self.checkout_options = args.checkout / "options"
        head = subprocess.check_output(["git", "-C", str(args.checkout), "rev-parse", "HEAD"], text=True).strip()
        dirty = subprocess.check_output(["git", "-C", str(args.checkout), "status", "--porcelain"], text=True).strip()
        require(head == self.selection.pinned_commit and not dirty, "the original checkout is not pristine")
        self.executable_sha256 = self.build["oracle_executable_sha256"]
        self.single = load(self.selection.manifest_path)["execution_profile"]

    def container(self, mounts, command, environment=None):
        return release_container(self.image, mounts, "/", command, environment)

    def profile(self, threads):
        """The contracted single-thread profile, or a performance profile that is no reference."""
        if threads == 1:
            return {"id": self.single["id"], "version": self.single["version"]}, self.single["runtime_environment"]
        environment = self.single["runtime_environment"] | {
            "OMP_NUM_THREADS": str(threads), "OMP_THREAD_LIMIT": str(threads)}
        return {"id": f"flexpart-11.2-performance-{threads}-threads", "version": 1}, environment


def run_logged(command, log, **kwargs):
    with Path(log).open("xb") as stream:
        start = time.perf_counter()
        status = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, **kwargs).returncode
        seconds = time.perf_counter() - start
    require(status == 0, f"exit {status}, see {log}")
    return seconds


def prepare(session):
    """Generate the weather, compare its decode and observe it with the original routines."""
    session.output.mkdir(parents=True)
    weather, out = session.output / "weather", session.output / "probe"
    weather.mkdir()
    out.mkdir()
    decoded = subprocess.run(session.container(
        [(ROOT, "/repo", True), (weather, "/weather", False)],
        ["python3", "/repo/scripts/benchmarks/paired_weather.py", "generate", "--manifest",
         "/repo/" + MANIFEST.relative_to(ROOT).as_posix(), "--directory", "/weather"]),
        check=True, capture_output=True, text=True).stdout
    require(json.loads(decoded) == load(ROOT / session.workload["weather"]["decoded"]),
            "the generated weather differs from the committed decode")
    members = sorted(path.name for path in weather.glob("EN*"))
    run_logged(session.container(
        [(ROOT, "/repo", True), (session.artifacts, "/oracle-build", True), (weather, "/weather", True), (out, "/out", False)],
        ["bash", "/repo/scripts/benchmarks/paired_weather_oracle.sh", *members]), session.output / "probe.log")
    probe = read_probe(out / "original-fields.bin")
    save(session.output / "preparation.json", {
        "weather": tree_hashes(weather), "probe": tree_hashes(out), "grid": probe["grid"],
        "heights_m": probe["heights"][0].tolist(), "image": session.image,
        "original_executable_sha256": session.executable_sha256})


def run_candidate(session, executable, directory, count):
    directory.mkdir()
    report_path = directory / "candidate.json"
    seconds = run_logged([str(executable), str(MANIFEST), str(count), str(report_path)], directory / "execution.log",
                         env=os.environ | GPU_ENV, cwd=ROOT, timeout=GPU_TIMEOUT_SECONDS)
    report = load(report_path)
    require(report["particles"] == count and report["integration_steps"] == session.workload["candidate"]["steps"]
            and report["manifest_sha256"] == digest(MANIFEST)
            and report["measured"]["particle_output_sha256"] == digest(directory / "candidate.particles.bin"),
            "unexpected GPU workload or output")
    return {"process_wall_seconds": seconds, "model_wall_seconds": report["measured"]["model_wall_seconds"],
            "device_init_seconds": report["device_init_seconds"], "adapter": report["adapter"],
            "phases": report["measured"], "cold_first_run": report["warmup"]}


def run_original(session, prepared, heights, directory, count, threads):
    directory.mkdir()
    case = case_document(session.workload, count, heights)
    write_options(session.workload, case, session.checkout_options, directory / "options")
    save(directory / "case.json", case)
    (directory / "output").mkdir()
    (directory / "pathnames").write_text(PATHNAMES, encoding="ascii", newline="\n")
    profile, environment = session.profile(threads)
    guard = ('python3 /repo/scripts/write_oracle_run_manifest.py check-runtime-profile --oracle-manifest "$1" '
             '> /run-case/runtime-profile.json\n' if threads == 1 else "")
    seconds = run_logged(session.container(
        [(ROOT, "/repo", True), (prepared / "weather", "/weather-host", True),
         (session.artifacts, "/oracle-build", True), (directory, "/run-case", False)],
        ["bash", "-euc", guard + 'exec python3 -c "$2"', "--",
         "/repo/" + Path(session.selection.manifest_path).relative_to(ROOT).as_posix(), TIMER], environment),
        directory / "container.log")
    timing = load(directory / "model-timing.json")
    log = (directory / "execution.log").read_text(errors="replace")
    require(timing["executable_sha256"] == session.executable_sha256 and timing["openmp"] == environment
            and "CONGRATULATIONS" in log and session.selection.pinned_commit in log
            and "turbulence switched off" in log, "the original did not run as registered")
    [dump] = (directory / "output").glob("partoutput_*.nc")
    run_logged(session.container([(ROOT, "/repo", True), (directory, "/run-case", False)], [
        "python3", "/repo/scripts/benchmarks/paired_particles.py", f"/run-case/output/{dump.name}",
        "/run-case/original.particles.f32"]), directory / "decode.log")
    original_state(directory / "original.particles.f32", count)
    return {"process_wall_seconds": seconds, "threads": threads, "profile": profile, **timing}


def admit(session, executable):
    """Run both programs with few particles and require exact input equivalence."""
    preparation = load(session.output / "preparation.json")
    require(preparation["weather"] == tree_hashes(session.output / "weather")
            and preparation["probe"] == tree_hashes(session.output / "probe"), "the preparation changed")
    folder = session.output / "admission"
    folder.mkdir()
    heights, count = preparation["heights_m"], ADMISSION_PARTICLES
    run_candidate(session, executable, folder / "gpu", count)
    run_original(session, session.output, heights, folder / "original", count, 1)
    probe = read_probe(session.output / "probe/original-fields.bin")
    candidate = load(folder / "gpu/candidate.json")
    candidate["prepared_winds"] = read_candidate_winds(folder / "gpu/candidate.winds.bin", len(probe["winds"][0]["u"]))
    # The committed decode was compared with the generated bytes by ``prepare``.
    report = input_audit(session.workload, load(ROOT / session.workload["weather"]["decoded"]), probe, candidate,
                         case_document(session.workload, count, heights))
    save(folder / "input-equivalence.json", report)
    difference = compare_state(session, folder / "gpu", folder / "original", count)
    save(folder / "admission.json", {
        "verdict": report["verdict"], "candidate_executable_sha256": digest(executable), "manifest_sha256": digest(MANIFEST),
        "report_sha256": digest(folder / "input-equivalence.json"), "final_state": difference})
    require(report["verdict"] == audit.VERDICT_EQUIVALENT, f"no admission: {report['verdict']}")


def compare_state(session, gpu, original, count):
    return state_difference(candidate_state(gpu / "candidate.particles.bin", session.workload["candidate"]),
                            original_state(original / "original.particles.f32", count), count)


def attempt_order(arms, repetitions):
    """Attempt zero is the excluded warm-up. The arm order rotates to spread drift."""
    for index in range(repetitions + 1):
        shift = index % len(arms)
        yield from ((index, arm) for arm in arms[shift:] + arms[:shift])


def campaign(session, executable, repetitions, threads, counts=None):
    """Time all arms of the admitted workload and write the raw evidence.

    ``counts`` selects registered sizes. The aggregate names every registered size left out.
    """
    registered = session.workload["particle_counts"]
    counts = counts or registered
    require(set(counts) <= set(registered) and len(set(counts)) == len(counts), "only registered particle counts are allowed")
    folder = session.output / "admission"
    admission = load(folder / "admission.json")
    require(admission["verdict"] == audit.VERDICT_EQUIVALENT
            and admission["report_sha256"] == digest(folder / "input-equivalence.json")
            and admission["candidate_executable_sha256"] == digest(executable)
            and admission["manifest_sha256"] == digest(MANIFEST), "no valid admission for this executable and workload")
    require(repetitions >= session.workload["repetitions"], "too few repetitions")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    require(not subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip(),
            "the campaign needs a clean committed checkout")
    heights = load(session.output / "preparation.json")["heights_m"]
    arms = ["gpu", "original-1"] + ([f"original-{threads}"] if threads > 1 else [])
    runs, rows, references = session.output / "runs", [], {}
    runs.mkdir()
    for count in counts:
        for index, arm in attempt_order(arms, repetitions):
            directory = runs / f"{arm}-{count}-{index}"
            row = {"arm": arm, "particles": count, "repetition": index, "warmup": index == 0, "directory": directory.name}
            result = (run_candidate(session, executable, directory, count) if arm == "gpu" else
                      run_original(session, session.output, heights, directory, count, int(arm.split("-")[1])))
            state = directory / ("candidate.particles.bin" if arm == "gpu" else "original.particles.f32")
            row |= result | {"final_state_sha256": digest(state)}
            # Every repetition of one arm must repeat its own final state.
            require(references.setdefault((arm, count), row["final_state_sha256"]) == row["final_state_sha256"],
                    f"{directory.name}: the final state is not reproducible")
            rows.append(row)
            print(directory.name, f"{row['model_wall_seconds']:.3f} s", flush=True)
        save(runs / f"final-state-{count}.json",
             compare_state(session, runs / f"gpu-{count}-0", runs / f"original-1-{count}-0", count))
    require(admission["candidate_executable_sha256"] == digest(executable), "the GPU executable changed")
    save(session.output / "runs.json", rows)
    save(session.output / "aggregate.json",
         summarize(rows) | {"sizes_not_measured": [count for count in registered if count not in counts]})
    for arm in arms[1:]:
        write_manifest(session, executable, revision, [row for row in rows if row["arm"] in ("gpu", arm)], arm)


def summarize(rows):
    """Spread per arm and size, and the ratio of the medians of the one common window."""
    series, ratios, qualified = {}, {}, {}
    for (arm, count), group in itertools.groupby(
            sorted(rows, key=lambda row: (row["arm"], row["particles"])), lambda row: (row["arm"], row["particles"])):
        group = list(group)
        values = [row["model_wall_seconds"] for row in group if not row["warmup"]]
        series[f"{arm}/{count}"] = {"repetitions": len(values), "median_s": statistics.median(values), "min_s": min(values),
                                    "max_s": max(values), "stdev_s": statistics.stdev(values)}
        qualified[arm, count] = group[0]["final_state_sha256"]
    for arm, count in qualified:
        if arm == "gpu":
            continue
        same = qualified[arm, count] == qualified["original-1", count]
        ratios[f"{arm}/{count}"] = {
            "final_state_equals_single_thread": same,
            "original_over_gpu": series[f"{arm}/{count}"]["median_s"] / series[f"gpu/{count}"]["median_s"] if same else None}
    return {"window": "model_wall_seconds", "series": series, "ratios": ratios,
            "statement": "Wall time of one synthetic advection-only workload on this machine. No scientific parity claim."}


def write_manifest(session, executable, revision, rows, original_arm):
    """Bind one original profile and the GPU runs in a #53 manifest and verify the files."""
    runs = session.output / "runs"
    weather = {f"meteo/{name}": value for name, value in tree_hashes(session.output / "weather").items()}
    shared = {"workload.json": digest(MANIFEST), "input-equivalence.json": digest(session.output / "admission/input-equivalence.json")}
    executable_sha256 = digest(executable)
    build = provenance.candidate_build_identity(revision, executable_sha256)
    cases, records, labeled, adapter = {}, [], [], None
    profile = next(row["profile"] for row in rows if row["arm"] == original_arm)
    for count in sorted({row["particles"] for row in rows}):
        path = runs / f"{original_arm}-{count}-0" / "case.json"
        cases[count] = provenance.case_manifest_identity(path) | {"manifest_path": path.relative_to(session.output).as_posix()}
    for row in rows:
        directory = runs / row["directory"]
        prefix = row["directory"] + "/"
        hashes = {prefix + name: value for name, value in tree_hashes(directory).items()}
        consumed = {name for name in hashes
                    if name[len(prefix):] in ("case.json", "pathnames") or name.startswith(prefix + "options/")}
        outputs = {name: value for name, value in hashes.items() if name not in consumed}
        inputs = shared | {name: hashes[name] for name in consumed}
        if row["arm"] == "gpu":
            info = row["adapter"]
            adapter = f"{info['name']} / {info['backend']} / {info['driver_info']}"
            snapshot = session.workload["candidate"]["source_snapshot"]
            inputs["source-column.json"] = digest(ROOT / snapshot)
            binding = {"candidate_revision": revision, "candidate_executable_sha256": executable_sha256,
                       "candidate_build": build, "runtime_adapter": adapter}
        else:
            inputs |= weather
            binding = {"oracle_kind": provenance.ORACLE_PRISTINE, "oracle_revision": session.selection.pinned_commit,
                       "oracle_executable_sha256": session.executable_sha256, "oracle_profile": profile,
                       "cpu_runtime": session.image}
        role = "candidate" if row["arm"] == "gpu" else "oracle"
        records.append(provenance.build_execution_record(
            role=role, case=cases[row["particles"]], realization={"repetition": row["repetition"], "warmup": row["warmup"]},
            inputs_sha256=inputs, outputs_sha256=outputs, **binding))
        labeled += [(name, runs / name, role) for name in outputs]
    note = ("The registered single-thread reference profile." if original_arm == "original-1" else
            "The original ran under a performance profile. It is no reference and carries no scientific evidence.")
    document = provenance.create_run_manifest(
        cases=list(cases.values()),
        candidate={"revision": revision, "build": build, "executable_sha256": executable_sha256, "worktree_dirty": False},
        oracle={"kind": provenance.ORACLE_PRISTINE, "pinned_commit": session.selection.pinned_commit,
                "executable_sha256": session.executable_sha256, "worktree_dirty": False, "execution_profile": profile},
        runtime={"adapter": adapter, "cpu_runtime": session.image}, executions=records,
        base="target/issue-199-paired", notes=[note])
    path = session.output / f"run-manifest-{original_arm}.json"
    provenance.write_run_manifest(document, path)
    result = provenance.verify_artifact_set(path, labeled, search_roots=[runs], expected_document=document)
    require(result["state"] == provenance.ATTRIBUTION_VERIFIED, f"unverified artifacts: {result['missing']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("prepare", "admit", "run"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--build-status", type=Path, required=True)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--threads", type=int, default=1, help="add an original arm with this many OpenMP threads")
    parser.add_argument("--particles", type=int, nargs="+", help="measure only these registered sizes")
    args = parser.parse_args()
    session = Session(args)
    if args.command == "prepare":
        prepare(session)
        return
    require(args.candidate is not None, "--candidate is required")
    executable = args.candidate.resolve()
    if args.command == "admit":
        admit(session, executable)
    else:
        campaign(session, executable, args.repetitions, args.threads, args.particles)


if __name__ == "__main__":
    main()
