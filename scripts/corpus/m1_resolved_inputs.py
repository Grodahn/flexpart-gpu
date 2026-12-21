"""Resolved-input evidence for the frozen #277 original / #288 production pair."""

import math
import os
from bisect import bisect_right
from pathlib import Path
import struct
import subprocess
import sys

import input_equivalence as audit
import replay_m1_paired_production as replay
from replay_m1_paired_production import (
    ANALYSES, CASE_ID, ETEX, MEMBERS, ORIGINAL, ROOT, START,
    check_hash, load, provenance, require,
)

PREFLIGHT = ETEX / "m1-oracle-preflight-v1.json"
READER = ETEX / "reader-envelope-v1/comparison.json"
HANDOFF = ETEX / "eta-w-handoff-v1/handoff-manifest.json"
HEIGHTS = ROOT / "fixtures/interpolation/shared-height-initializer-v1/hardware-report.json"
WIND = ETEX / "m1-frozen-wind-281-v1/hardware-report.json"
X_SCALE = ETEX / "m1-petterssen-x-v2/hardware-report.json"
PROBE_LOCK = ETEX / "petterssen-v1/oracle-outputs.sha256.txt"
REPLAY_SOURCE = "src/gpu/meteorology/m1_paired_production.rs"
PRESSURE = "same_fort15_parameter_134_pa"
EVIDENCE_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, RuntimeError,
                   ImportError, StopIteration, OverflowError, struct.error)
CONVERSIONS = [
    {"id": "m1_era5_member_lineage", "version": "v1",
     "description": "Original complete envelope owns the fort.15, flux and surface lineage; derived reader, snapshot and motion artifacts carry individual digests."},
    {"id": "m1_era5_analysis_brackets", "version": "v1",
     "description": "Original signed offsets relative to the frozen release are converted to UTC epoch seconds. Exact bracket endpoints and the strict-right rotation are preserved."},
    {"id": "m1_era5_scan_to_southwest", "version": "v1",
     "description": "Reverse the original northwest-origin GRIB row index j to 40-j; both resolved grids use zero-based geographic coordinates from the southwest."},
]
FIELDS = (
    audit.FIELD_METEOROLOGY_IDENTITY, audit.FIELD_METEOROLOGY_COVERAGE,
    audit.FIELD_METEOROLOGY_CANDIDATE_TRANSFORMATION, audit.FIELD_METEOROLOGY_ORACLE_TRANSFORMATION,
    audit.FIELD_DOMAIN_GRID, audit.FIELD_VERTICAL_COORDINATE, audit.FIELD_REPRESENTATION_DIFFERENCES,
)


class InputMismatch(ValueError):
    """A verified observation contradicts the frozen mapping."""

    def __init__(self, field, detail):
        super().__init__(detail)
        self.field = field


def match(field, actual, expected, label):
    if actual != expected:
        raise InputMismatch(field, f"{label}: observed {actual!r}, expected {expected!r}")


def add_arguments(parser):
    """Expose the existing replay input locations for offline evaluation."""
    parser.add_argument("--m1-paired-dir", type=Path, help="Evaluate resolved M1 inputs from this #288 receipt directory.")
    for name in ("handoff", "members", "reader-probe", "reader", "vertical-replay", "rain", "original-run"):
        parser.add_argument(f"--{name}", type=Path)


def offline_paths(parser, args):
    """Use the shared data store for #266 inputs when paths are omitted."""
    root = os.environ.get("FLEXPART_DATA_ROOT")
    defaults = {"reader": "reader-review-4", "vertical_replay": "vertical-replay", "rain": "rain-review-4"}
    for name in ("handoff", "members", "reader_probe", "original_run", *defaults):
        if getattr(args, name) is None:
            if name in defaults and root:
                setattr(args, name, Path(root) / "Target/issue-266" / defaults[name])
            else:
                parser.error(f"--m1-paired-dir requires --{name.replace('_', '-')}")
    return args


def check_replay_source(revision, expected):
    """Bind a receipt to the harness source at its recorded candidate revision.

    The harness keeps evolving (#374 added the explicit release selection), so
    the working tree cannot attest an archived run. The digest covers the
    checkout bytes, which carry CRLF line ends on the recording Windows host.
    """
    try:
        blob = subprocess.run(["git", "show", f"{revision}:{REPLAY_SOURCE}"], cwd=ROOT,
                              check=True, capture_output=True).stdout
    except subprocess.CalledProcessError as error:
        raise ValueError(f"replay source at candidate revision {revision} is unavailable") from error
    checkouts = (blob, blob.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    require(expected in map(provenance.hash_bytes, checkouts),
            f"replay source checksum mismatch at candidate revision {revision}")


def verified_pair(case_path, directory, paths):
    case, original, trace, _ = replay.reference(paths.original_run, paths.reader, paths.vertical_replay, paths.rain)
    check_hash(case_path, case["case_manifest_sha256"])
    manifest_path = directory / "run-manifest.json"
    manifest = provenance.load_manifest(manifest_path)
    provenance.verify_manifest_integrity(manifest)
    require(manifest["attribution"]["state"] == "VERIFIED" and manifest["cases"] == [case],
            "resolved paired run case or attribution")
    candidate, *oracle = manifest["executions"]
    require(candidate["role"] == "candidate" and candidate["attribution"] == "VERIFIED"
            and candidate["realization"] == {"mode": "production", "repeated": True}
            and oracle == [row for row in original["executions"] if row["role"] == "oracle"]
            and manifest["oracle"] == original["oracle"],
            "paired candidate/original execution identity")
    consumed = [(name, directory / name, "candidate") for name in ("device.json", "device-repeat.json")]
    consumed += [("original trace", ORIGINAL / "frozen-trace.txt", "oracle")]
    verification = provenance.verify_artifact_set(manifest_path, consumed)
    require(verification["state"] == "VERIFIED", f"missing paired observation coverage: {verification['missing']}")
    device, repeat = (load(path) for _, path, _ in consumed[:2])
    for receipt in (device, repeat):
        require(receipt["schema"] == "flexpart-gpu.m1-production-observations.v1"
                and receipt["state"] == "PASS" and receipt["case_id"] == CASE_ID
                and receipt["calculation_path"] == "wgsl_device"
                and receipt["adapter"]["adapter_class"] == "hardware_gpu"
                and receipt["adapter"]["name"] + "/" + receipt["adapter"]["backend"] == candidate["runtime_adapter"]
                and receipt["candidate_executable_sha256"] == candidate["candidate_executable_sha256"]
                and receipt["oracle_revision"] == original["oracle"]["pinned_commit"],
                "device receipt does not belong to paired execution")
    check_replay_source(candidate["candidate_revision"], device["replay_source_sha256"])
    require({name: digest for name, digest in candidate["inputs_sha256"].items()
             if name.startswith("src/shaders/")} ==
            {f"src/shaders/{name}.wgsl": digest for name, digest in device["shader_sha256"].items()},
            "device shader identities disagree with paired execution")
    frozen, traced = oracle
    inputs = device["input"]
    links = {
        "case_sha256": case["case_manifest_sha256"],
        "preflight_sha256": provenance.digest(PREFLIGHT),
        "original_manifest_sha256": provenance.digest(ORIGINAL / "run-manifest.json"),
        "original_run_execution_id": traced["execution_id"],
        "original_executable_sha256": frozen["oracle_executable_sha256"],
        "original_trace_sha256": traced["outputs_sha256"]["frozen-trace.txt"],
        "original_decision_sha256": traced["outputs_sha256"]["decision.json"],
    }
    require(all(inputs[key] == expected for key, expected in links.items()), "device/original run binding")
    evidence = {"basis": "m1-resolved-inputs:v1", "run_id": manifest["run_id"],
                "run_manifest_sha256": provenance.digest(manifest_path),
                "candidate_execution_id": candidate["execution_id"],
                "oracle_execution_ids": [row["execution_id"] for row in oracle],
                "device_sha256": candidate["outputs_sha256"]["candidate/device.json"],
                "device_repeat_sha256": candidate["outputs_sha256"]["candidate/device-repeat.json"],
                "observation_source_sha256": device["replay_source_sha256"],
                "original_trace_sha256": links["original_trace_sha256"]}
    return candidate, oracle, device, repeat, trace, evidence


def verified_members(paths, candidate, oracle, inputs):
    case_field = audit.FIELD_METEOROLOGY_IDENTITY
    match(case_field, inputs["cases"], list(MEMBERS), "resolved source order")
    match(case_field, inputs["pressure_representation"], PRESSURE, "pressure provenance")
    for path, key, label in ((paths.members / "members.json", "staged_manifest_sha256", "members.json"),
                             (HANDOFF, "handoff_sha256", "handoff-manifest.json"),
                             (READER, "reader_comparison_sha256", "reader-comparison.json")):
        require(inputs[key] == candidate["inputs_sha256"][f"source/{label}"], f"candidate source receipt binding: {label}")
        check_hash(path, inputs[key])
    staged = load(paths.members / "members.json")
    handoff = load(HANDOFF)
    reader = load(READER)
    require(handoff["pressure_representation"] == PRESSURE and reader["state"] == "PASS", "unauthorized admission receipt")
    probes = dict(line.split("  ", 1)[::-1] for line in PROBE_LOCK.read_text().splitlines())
    check_hash(paths.reader_probe / "oracle.txt", probes["oracle.txt"])
    require(inputs["height_reference_sha256"] == probes["oracle.txt"], "different original height reference")
    preflight = load(PREFLIGHT)
    receipts = {}
    grids = {}
    verticals = {}
    motions = {}
    for member, observed, envelope_hash, uv_hash in zip(
            MEMBERS, inputs["staged_members"], inputs["complete_envelope_sha256"], inputs["reader_uv_sha256"], strict=True):
        locked = handoff["cases"][member]
        sources = preflight["original_reader_members"][member]
        reader_case = reader["cases"][member]
        require(reader_case["positive_exit_code"] == 0 and reader_case["w_preprocessing"]["outside"] == 0
                and all(reader_case["sha256"][key] == value for key, value in sources.items()),
                f"reader admission for {member}")
        match(case_field, observed, staged[member], f"observed staged member {member}")
        match(case_field, observed["sources_sha256"], sources, f"source lineage {member}")
        require(all(observed[key] == value for key, value in locked.items())
                and locked["fort15_sha256"] == sources["fort.15"]
                and locked["reader_slots_sha256"] == sources["complete.float32"], f"#264 lineage for {member}")
        key = f"meteo/{member}/complete.grib"
        match(case_field, [record["inputs_sha256"][key] for record in (candidate, *oracle)],
              [envelope_hash] * 3, f"both executions' full envelope {member}")
        match(case_field, envelope_hash, sources["complete.grib"], f"envelope {member}")
        for path, expected in ((paths.members / f"{member}.json", observed["candidate_snapshot_sha256"]),
                               (paths.handoff / member / "snapshot.json", locked["snapshot_sha256"]),
                               (paths.handoff / member / "motion.json", locked["motion_sha256"]),
                               (paths.reader_probe / f"{member}.uv.f32", probes[f"./{member}.uv.f32"])):
            check_hash(path, expected)
        match(case_field, uv_hash, probes[f"./{member}.uv.f32"], f"reader U/V lineage {member}")
        snapshot = load(paths.members / f"{member}.json")
        motion = load(paths.handoff / member / "motion.json")
        fort15 = paths.vertical_replay / f"run-{member[6:8]}-{member[8:10]}" / "fort.15"
        grids[member] = (snapshot["horizontal_grid"], original_grid(fort15, paths.reader / member / "complete.float32"))
        verticals[member] = {key: snapshot["vertical_coordinate"][key] for key in ("reference", "ordering")}
        verticals[member].update(levels=len(snapshot["vertical_coordinate"]["level_values"]),
                                 interfaces=len(snapshot["vertical_coordinate"]["interface_values"]))
        motions[member] = {key: motion[key] for key in ("kind", "sign", "unit", "vertical_staggering")}
        motions[member]["source_id"] = motion["provenance"]["source_id"]
        receipts[member] = dict(observed, original_reader_uv_sha256=uv_hash)
    return receipts, grids, verticals, motions


def original_grid(fort15, slots):
    # Reuse #266's admitted scan contract and read the original reader's first four words.
    etex_scripts = str(ROOT / "scripts/etex")
    if etex_scripts not in sys.path:
        sys.path.insert(0, etex_scripts)
    from prepare_reader_precipitation import grid, messages
    with slots.open("rb") as stream:
        lon, lat, dx, dy = struct.unpack("<4f", stream.read(16))
    samples = messages(fort15)
    try:
        try:
            meta = grid(next(samples))
        except ValueError as exc:
            raise InputMismatch(audit.FIELD_DOMAIN_GRID, str(exc)) from exc
    finally:
        samples.close()
    return {"nx": meta["Ni"], "ny": meta["Nj"], "xlon0_deg": lon, "ylat0_deg": lat,
            "dx_deg": dx, "dy_deg": dy, "longitude_domain": "minus180_to180",
            "source_scanning_mode": meta["scanningMode"]}


def grid_evidence(case, device, grids, trace):
    field = audit.FIELD_DOMAIN_GRID
    expected = {key: case["domain"][key] for key in ("nx", "ny", "xlon0_deg", "ylat0_deg", "dx_deg", "dy_deg")}
    expected["longitude_domain"] = "minus180_to180"
    runtime = device["target"]["identity"]["initial_source"]["grid"]
    match(field, runtime, expected, "candidate initial device grid")
    for member, (candidate, original) in grids.items():
        match(field, candidate, runtime, f"canonical grid {member}")
        match(field, original, dict(runtime, source_scanning_mode=0), f"reader origin, spacing and scan {member}")
    nx, ny = expected["nx"], expected["ny"]
    for row in trace.values():
        x, y, _ = replay.grid_xyz(row)
        match(field, 0 <= x < nx - 1 and 0 <= y < ny - 1 and row.get("grid", 0) == 0, True,
              "original regional mother-domain placement")
    for step in device["steps"]:
        for lane in step["lanes"]:
            for name, position in (("current_query", "current_grid_xyz"), ("endpoint_query", "predictor_grid_xyz")):
                query = lane[name]
                x, y, _ = lane[position]
                match(field, (query["cell_x"], query["cell_y"]), (math.floor(x), math.floor(y)), "GPU query cell")
                match(field, 0 <= x < nx - 1 and 0 <= y < ny - 1, True, "GPU regional mother-domain placement")
    return {"candidate": runtime, "original_members": {member: pair[1] for member, pair in grids.items()},
            "mapping": "GRIB (i,j) -> (i,40-j) in both runtimes; normalized (x,y) -> (-8+0.25*x, 43+0.25*y) degrees"}


def coverage_evidence(device, trace, paths):
    field = audit.FIELD_METEOROLOGY_COVERAGE
    expected_available = [(member[:8], member[8:] + "0000", f"{member}/complete.grib") for member in MEMBERS]
    for mode in ("frozen", "trace"):
        available = (paths.original_run / mode / "AVAILABLE").read_text().splitlines()[3:]
        match(field, [tuple(line.split()) for line in available], expected_available, f"original {mode} available")
    match(field, len(device["steps"]), 4, "production step inventory")
    rows = []
    runtime_members = {}
    for index, step in enumerate(device["steps"]):
        start = START + index * 900
        pair = ANALYSES[index // 2:index // 2 + 2]
        match(field, step["epoch_seconds"], start, "step clock")
        match(field, len(step["sampling"]), 6, "current and endpoint component inventory")
        try:
            replay.validate_sampling(step, pair, start)
        except ValueError as exc:
            raise InputMismatch(field, str(exc)) from exc
        source = step["sources"]
        match(field, [(entry["epoch_seconds"], entry["calendar"]) for entry in source["source_times"]],
              [(stamp, "gregorian") for stamp in pair], "resident member times")
        for timestamp, snapshot, geom in zip(pair, source["source_snapshot_sha256"], source["geometry_identity"], strict=True):
            require(len(snapshot) == 64 and geom.startswith(f"snapshot={snapshot}:"),
                    "missing or incoherent resident source identity")
            match(field, (snapshot, geom), runtime_members.setdefault(timestamp, (snapshot, geom)), "stale resident member")
        for stage, time, samples in (("current_pbl", start, step["sampling"][:3]),
                                     ("endpoint", start + 900, step["sampling"][3:])):
            for sample in samples:
                bracket = sample["bracket"]
                match(field, sample["time"]["instantaneous"], {"epoch_seconds": time, "calendar": "gregorian"}, "sample time")
                match(field, sample["sources"], source["source_snapshot_sha256"], "sample member identity")
                match(field, sample["geometry"], source["geometry_identity"], "sample geometry identity")
                match(field, (bracket["lower_index"], bracket["upper_index"], bracket["sampling_basis"],
                              bracket["weights"]["inverse_span_per_second"]),
                      (0, 1, "instantaneous_state", 1 / (pair[1] - pair[0])), "time interpolation basis")
            for lane in range(1, 17):
                original = trace[start - START, lane, stage]
                match(field, tuple(epoch + START for epoch in original["member_times_s"]), pair, "original trace pair")
                match(field, original.get("sample_time_s", original["itime"]), time - START, "original query time")
            rows.append({"stage": stage, "epoch_seconds": time, "member_epochs": list(pair),
                         "weights": samples[0]["bracket"]["weights"], "application": samples[0]["bracket"]["application"]})
    match(field, len({snapshot for snapshot, _ in runtime_members.values()}), len(MEMBERS),
          "distinct analyses must have distinct resident snapshots")
    terminal = device["mass_ledger"]
    match(field, [step["time_seconds"] for step in terminal["steps"]], [0, 900, 1800, 2700, 3600], "terminal acquisition")
    match(field, terminal["end_seconds"], 3600, "terminal time")
    return {"queries": rows, "members": {member: {"epoch_seconds": epoch, "snapshot_sha256": runtime_members[epoch][0]}
                                        for member, epoch in zip(MEMBERS, ANALYSES, strict=True)},
            "original_available": expected_available, "terminal_epoch_seconds": START + 3600}
def configuration_evidence(case, device):
    config = device["configuration"]
    release = config["release"]["release"]
    declared = case["release"]
    match(audit.FIELD_RELEASE_GEOMETRY, release["geometry"],
          {"kind": "point", "lon_deg": replay.f32(declared["geometry"]["lon_deg"]),
           "lat_deg": replay.f32(declared["geometry"]["lat_deg"])}, "normalized release geometry")
    match(audit.FIELD_RELEASE_VERTICAL_REF, (config["release_datum"], release["height"]),
          ("agl", {"kind": "fixed", "reference": "agl", "height_m": declared["geometry"]["z_m"]}), "release datum")
    match(audit.FIELD_RELEASE_TIMING, (release["profile"], release["sampling_seed"]),
          ({"kind": "instant", "at": START}, None), "release time and sampling")
    match(audit.FIELD_RELEASE_PARTICLE_COUNT, (config["particle_capacity"], release["particle_count"]),
          (16, 16), "candidate lane count")
    match(audit.FIELD_RELEASE_SPECIES_INVENTORY, release["inventories"],
          [{"mass_slot": 0, "quantity": {"kind": "mass", "kg": declared["inventory"]["quantity_kg"]},
            "species_id": "AIRTRACER"}], "native kg inventory")
    species, = config["species"]
    match(audit.FIELD_SPECIES_PHYSICS_CONTRACT,
          (species["source_file"], species["name"], species["molecular_weight"],
           *(species[key] for key in ("half_life_s", "decay_constant", "dry_deposition_velocity",
                                      "mean_diameter_um", "wet_a_gas", "wet_b_gas"))),
          ("SPECIES_024", "AIRTRACER", 29, None, None, None, None, None, None), "passive species")
    match(audit.FIELD_PHYSICS_SWITCHES, config["physics_switches"], case["physics_switches"], "candidate physics")
    match(audit.FIELD_PHYSICS_FORMULATION, (config["mode"], config["x_scaling"]),
          ("DeterministicAdvectionOnly", "StageLocalLatitude"), "candidate operators")
    match(audit.FIELD_TIMESTEP, config["dt_seconds"], case["integration"]["dt_s"], "candidate time step")
    match(audit.FIELD_SIMULATION_WINDOW, (config["start"], config["end"], config["duration_seconds"]),
          ("19941023233000", "19941024003000", case["integration"]["total_s"]), "candidate simulation window")
    match(audit.FIELD_OUTPUT_WINDOWS, config["particle_checkpoint_interval_seconds"], 1800, "candidate particle checkpoints")
    for step in device["steps"]:
        replay.validate_mass(step["lanes"], step["device_ledger"])
    replay.validate_mass(device["steps"][-1]["lanes"], device["terminal_device_ledger"])


def geometry_and_motion(device, verticals, motions, probe, trace):
    geometry_field = audit.FIELD_VERTICAL_COORDINATE
    motion_field = audit.FIELD_METEOROLOGY_CANDIDATE_TRANSFORMATION
    for member, vertical in verticals.items():
        match(geometry_field, vertical, {"reference": "model_native", "ordering": "increasing",
                                        "levels": 137, "interfaces": 138}, f"native ordering for {member}")
    target = device["target"]
    heights = target["heights_m_agl"]
    with (probe / "oracle.txt").open() as stream:
        reference = [float(item) for item in stream.readline().split()]
    control = load(HEIGHTS)["cases"]["era5"]
    require(control["state"] == "PASS", "#272 initializer control")
    match(geometry_field, target["status"], control["status"], "initializer selected column")
    match(geometry_field, target["identity"]["selection_rule"],
          "regional_mother_nonrestart_first_y_then_x_ps_gt_100000_ground_zero", "initializer search rule")
    match(geometry_field, target["identity"]["initial_source"]["time"]["valid_time_epoch_seconds"],
          ANALYSES[0], "initializer source")
    require(len(heights) == len(reference) == 138 and all(math.isfinite(value) for value in heights + reference),
            "incomplete or invalid AGL vectors")
    check = target["comparison"]
    policy = control["comparison"]["policy"]
    match(geometry_field, check["policy"], policy, "owning AGL comparison tolerance")
    match(geometry_field, (check["verdict"], check["compared_value_count"]), ("passed", 138), "device target comparison")
    errors = [abs(actual - expected) for actual, expected in zip(heights, reference, strict=True)]
    match(geometry_field, struct.pack("<f", heights[0]), bytes(4), "exact zero AGL origin")
    match(geometry_field, all(lo < hi for lo, hi in zip(heights, heights[1:])), True, "AGL target order")
    match(geometry_field, all(error <= max(policy["absolute_tolerance"], policy["relative_tolerance"] * abs(expected))
                              for error, expected in zip(errors, reference, strict=True)),
          True, "138-level paired AGL comparison")
    require(provenance.hash_bytes(struct.pack("<138f", *heights)) == target["height_sha256"],
            "AGL target digest")
    original_levels = list(map(replay.f32, reference))
    for row in trace.values():
        if row["stage"] in ("current_pbl", "endpoint"):
            upper = bisect_right(original_levels, replay.f32(row["position"]["z"]))
            match(geometry_field, row["levels"], original_levels[upper - 1:upper + 1], "original sampled AGL levels")

    algorithms = {}
    geometry = {}
    for step, observed in enumerate(device["steps"]):
        source = observed["sources"]
        members = MEMBERS[step // 2:step // 2 + 2]
        for member, geom, motion in zip(members, source["geometry_provenance"], source["motion_provenance"], strict=True):
            for key, expected in {
                "height_reference": "agl_integrated_from_local_surface; asl=agl+orography_asl",
                "terrain_reference": "above_mean_sea_level", "source_vertical_ordering": "increasing",
                "source_level_count": 137, "height_algorithm_id": "flexpart11_verttransform_ecmwf_heights_v1",
                "pressure_algorithm_id": "hybrid_interface_ab_local_ps_fulllevel_adjacent_mean_v1",
                "w_height_algorithm_id": "flexpart11_wzlev_from_uvzlev_v1",
            }.items():
                match(geometry_field, geom[key], expected, f"{member} runtime {key}")
            expected_motion = {"kind": "pressure_velocity_omega", "unit": "pascal_per_second",
                               "sign": "positive_pressure_increasing", "vertical_staggering": "level_interface"}
            match(motion_field, motions[member], dict(expected_motion,
                  source_id=f"fort.15:{device['input']['staged_members'][MEMBERS.index(member)]['fort15_sha256']}:{member}:full-grid"),
                  f"{member} typed motion origin, sign and staggering")
            for key, expected in (expected_motion | {"source_id": motions[member]["source_id"]}).items():
                runtime_key = key if key == "source_id" else f"source_{key}"
                match(motion_field, motion[runtime_key], expected, f"{member} runtime motion {key}")
            match(motion_field, (motion["algorithm_id"], motion["output_vertical_staggering"], motion["conversion"]),
                  ("omega_interface_flexpart11_pinmconv_v1", "level_interface",
                   "omega[Pa/s] * FLEXPART-style pinmconv dz/dp on W/interfaces -> geometric m/s positive upward"),
                  "candidate upward W normalization")
            match(geometry_field, geom, geometry.setdefault(member, geom), "stable member geometry")
            match(motion_field, motion, algorithms.setdefault(member, motion), "stable member motion")
        for sample in observed["sampling"]:
            shared = sample["shared_height"]
            match(motion_field, shared["preparation"], "shared_height_uvw_190", "candidate preparation")
            for row, motion in zip(shared["corrected_w"], source["motion_provenance"], strict=True):
                match(motion_field, row["normalization"], motion, "resident W normalization binding")
                match(motion_field, row["correction_algorithm"], "flexpart11_regional_interior_w_slope_v1",
                      "candidate interior W slope")
    return ({"native": verticals, "geometry": geometry, "target_height_sha256": target["height_sha256"],
             "selected_xy_zero_based": control["selected_xy_zero_based"], "compared_levels": len(heights),
             "max_abs_m": max(errors), "policy": policy, "heights_agl_m": heights,
             "original_heights_agl_m": reference},
            {"motion": algorithms, "pressure": PRESSURE, "remap": "shared_height_uvw_190",
             "slope": "flexpart11_regional_interior_w_slope_v1"})


def representation_evidence(device, trace):
    field = audit.FIELD_REPRESENTATION_DIFFERENCES
    heights = []
    for index, step in enumerate(device["steps"]):
        match(field, step["operators"],
              (["release"] if index == 0 else []) + ["resident-petterssen", "ledger-audit", "ledger-publish"],
              "candidate executed operator trace")
        for lane in step["lanes"]:
            heights.extend([lane["raw_predictor_z_m"], lane["corrector_grid_xyz"][2], lane["final_grid_xyz"][2]])
            match(field, (lane["active"], lane["stop_word"]), (True, 0), "candidate boundary/termination")
    original_heights = [row["position"]["z"] for row in trace.values()]
    match(field, all(not row["nstop"] for row in trace.values() if row["stage"] == "final"), True, "original termination")
    require(all(math.isfinite(z) for z in heights + original_heights), "nonfinite boundary observations")
    match(field, min(heights + original_heights) > 0, True, "observed ground crossing")
    match(field, max(heights) < device["ordinary_upper_placement_m_agl"], True, "observed GPU upper placement")
    return {"candidate_observed_agl_range_m": [min(heights), max(heights)],
            "original_observed_agl_range_m": [min(original_heights), max(original_heights)],
            "original_pbl": "active at each current query (#280)",
            "wind": "eight original positions, 24 component comparisons (#281)",
            "boundary": "ground actions inactive here; original reflection and GPU clamp remain different",
            "arithmetic": "binary32 GPU split placement and original binary64 accumulation; isolated X only (#286, #204)",
            "transport_forcing": "verified sources, brackets and grid; prepared field mapping incomplete",
            "trajectory_scoring": "no preregistered trajectory/exit tolerance; downstream scoring dependency"}


def check_control(path, expected):
    check_hash(path, expected)
    require(load(path)["state"] == "PASS", f"isolated control {path.name}")
    return {"path": path.relative_to(ROOT).as_posix(), "sha256": expected}


def compare_fields(case, device, trace, paths, candidate, oracle, basis):
    receipts, grids, verticals, motions = verified_members(paths, candidate, oracle, device["input"])
    coverage = coverage_evidence(device, trace, paths)
    grid = grid_evidence(case, device, grids, trace)
    configuration_evidence(case, device)
    vertical, motion = geometry_and_motion(device, verticals, motions, paths.reader_probe, trace)
    differences = representation_evidence(device, trace)
    height_control = load(PREFLIGHT)["prior_evidence_sha256"][HEIGHTS.relative_to(ROOT).as_posix()]
    check_hash(HEIGHTS, height_control)
    wind, x_scale = (check_control(path, candidate["inputs_sha256"][path.relative_to(ROOT).as_posix()])
                     for path in (WIND, X_SCALE))
    original = {
        "reader_comparison_sha256": device["input"]["reader_comparison_sha256"],
        "height_and_uv_probe_sha256": device["input"]["height_reference_sha256"],
        "pin": device["oracle_revision"],
        "chain": "flex_extract fort.15 -> #266 readwind_ecmwf -> non-ETA verttransform_ecmwf -> PBL/ordinary winds",
        "reader_parameters": [77, 129, 130, 131, 132, 133, 134, 142, 143, 165, 166, 167, 168],
        "height_reference": {"path": HEIGHTS.relative_to(ROOT).as_posix(), "sha256": height_control},
        "wind": wind,
    }
    vertical_field = vertical_evidence(device, trace, basis, vertical, original,
                                       getattr(paths, "m1_native_geometry", False))
    return [
        audit._equivalent(FIELDS[0], "All three verified source members are shared; derived snapshot and reader artifacts retain their own hashes.",
                          basis | {"members": receipts, "source_receipts_sha256": {
                              key: device["input"][key] for key in ("preflight_sha256", "handoff_sha256",
                                  "reader_comparison_sha256", "staged_manifest_sha256")}},
                          {"members": load(PREFLIGHT)["original_reader_members"]},
                          "m1_era5_member_lineage:v1"),
        audit._equivalent(FIELDS[1], "All four current/endpoint pairs and the terminal window are covered without extrapolation, including both midnight brackets.",
                          basis | coverage, {"original_available": coverage["original_available"], "trace": basis["original_trace_sha256"]},
                          "m1_era5_analysis_brackets:v1"),
        audit._not_demonstrated(FIELDS[2], "Verified prepared pressure/interface sign and candidate chain. Need paired prepared U/V/W and geometric-W slope evidence over a declared sufficient support set.", basis | motion, original),
        audit._not_demonstrated(FIELDS[3], "Verified pristine non-ETA reader inputs, independent native slots and isolated probes. Need original prepared U/V/W on the same preregistered support set as the GPU values.", basis | {"wind_control": wind}, original),
        audit._equivalent(FIELDS[4], "All three source grids and the runtime grid agree. Source scan is reversed by row; both normalize to zero-based southwest grid positions in the admitted cells.",
                          basis | grid, grid["original_members"], "m1_era5_scan_to_southwest:v1"),
        vertical_field,
        audit._not_demonstrated(FIELDS[6], "Scoped PBL wind and inactive boundary evidence leave the prepared-field/operation-order mapping open. Boundary actions differ conditionally; trajectory tolerances are a separate scoring dependency.",
                                basis | {"dispositions": differences, "wind_control": wind, "x_control": x_scale},
                                case["representation_differences"]),
    ]


def vertical_evidence(device, trace, basis, vertical, original, use_native_geometry):
    field = audit.FIELD_VERTICAL_COORDINATE
    if not use_native_geometry:
        return audit._not_demonstrated(
            field, "137/138 native geometry and the complete 138-slot initializer target are bound. Need paired terrain and native AGL/ASL height columns for the declared transformation support set.",
            basis | vertical, original)
    from m1_geometry_support import verify_handoff
    try:
        state, artifacts = verify_handoff(device, trace, basis)
    except EVIDENCE_ERRORS as error:
        return audit._integrity(field, f"Native geometry evidence rejected: {error}", candidate=basis)
    native = {"native_geometry_artifacts_sha256": artifacts}
    if state == "INPUT_MISMATCH":
        return audit._mismatch(field, "Native geometry exceeds its owning comparison policy on the frozen support set.",
                               basis | vertical | native, original | native)
    return audit._equivalent(
        field, "The three analyses agree on the declared native pressure, terrain, center and interface geometry support. The separate #272 shared target evidence covers all 138 slots.",
        basis | vertical | native, original | native)
