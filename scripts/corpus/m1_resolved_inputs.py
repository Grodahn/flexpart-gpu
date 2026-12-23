"""Resolved-input evidence for the original / production pair of the M1 case."""

import math
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/provenance"))

import input_equivalence as audit  # noqa: E402
import m1_trajectory as replay  # noqa: E402
from m1_trajectory import ANALYSES, MEMBERS, START, load, require  # noqa: E402
import run_provenance as provenance  # noqa: E402

REFERENCE = ROOT / "fixtures/etex/m1-reference-11.2-v1"
PREFLIGHT = REFERENCE / "preflight-11.2.json"
READER = REFERENCE / "reader/comparison.json"
HANDOFF = REFERENCE / "eta-w/handoff-manifest.json"
PROBE_LOCK = REFERENCE / "petterssen/oracle-outputs.sha256.txt"
PRESSURE = "same_fort15_parameter_134_pa"
CONVERSIONS = [
    {"id": "m1_era5_member_lineage", "version": "v1",
     "description": "Original complete envelope owns the fort.15, flux and surface lineage; derived reader, snapshot and motion artifacts carry individual digests."},
    {"id": "m1_era5_analysis_brackets", "version": "v1",
     "description": "Original signed offsets relative to the frozen release are converted to UTC epoch seconds. Exact bracket endpoints and the strict-right rotation are preserved."},
    {"id": "m1_era5_scan_to_southwest", "version": "v1",
     "description": "Reverse the original northwest-origin GRIB row index j to 40-j; both resolved grids use zero-based geographic coordinates from the southwest."},
]


def check_hash(path, sha256):
    require(provenance.digest(path) == sha256, f"checksum mismatch for {path}")


class InputMismatch(ValueError):
    """A verified observation contradicts the frozen mapping."""

    def __init__(self, field, detail):
        super().__init__(detail)
        self.field = field


def match(field, actual, expected, label):
    if actual != expected:
        raise InputMismatch(field, f"{label}: observed {actual!r}, expected {expected!r}")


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
        reader_case = reader["cases"][member]
        sources = {name: reader_case["sha256"][name]
                   for name in ("fort.15", "surface.grib", f"flux{member}", "complete.grib", "complete.float32")}
        require(reader_case["positive_exit_code"] == 0 and reader_case["w_preprocessing"]["outside"] == 0
                and all(sources[key] == value for key, value in
                        preflight["original_reader_members"][member].items()),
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
