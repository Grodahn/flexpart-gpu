#!/usr/bin/env python3
"""Run the early-11.1-v2 canonical hardware and pristine 11.1 timings (#199, #225).

One immutable candidate revision, fresh result directories, and no speedup verdict.
The existing oracle build cache, input generator, decoder and #52 input-equivalence
gate remain their owners. The historical early-11.1-v1 series is immutable: this
launcher rejects it and never writes into it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import shlex
import shutil
import statistics
import struct
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts/corpus"))
import generate_fortran_fixtures as fixtures
import input_equivalence as equivalence
import oracle_build_cache as oracle
import oracle_release_build as release
from oracle_reference import resolve_reference, require_run_reference
from write_oracle_run_manifest import qualified_meteo, release_container, provenance

MANIFEST = REPO / "fixtures/benchmarks/early-11.1-v2.json"
SCHEMA = "flexpart-gpu.early-benchmark.v2"
SERIES = "early-11.1-v2"
RUN_SCHEMA = "flexpart-gpu.canonical-benchmark-run.v2"
REPORT_SCHEMA = "flexpart-gpu.early-benchmark-report.v2"
HISTORICAL_SERIES = "stage-a-pre-197-pre-198"
# Immutable v1 records as git blob ids. Manifest and receipts are byte-identical to
# 27d9229; the report carries only the authorized #259 mass erratum (36429e6).
HISTORICAL_BLOBS = {
    "fixtures/benchmarks/early-11.1-v1.json": "6db19a66cfe00cb4c8646bfb165a177690c78e81",
    "fixtures/benchmarks/results/stage-a-20261021.json": "3a3ecb1821db9e6520d83b7cb6abd2eb8bf3ce8c",
    "docs/benchmarks/early-11.1-stage-a-20261021.md": "2611effc200963952033eac0a8ba98a325d41796",
}
# The v2 series is the measured manifest plus the binary that consumes it; any change
# to either is a new series, never another early-11.1-v2 run.
SERIES_BLOBS = {
    "fixtures/benchmarks/early-11.1-v2.json": "66ae4707db939e1b4777459cf5cc532807037248",
    "src/bin/bench-canonical.rs": "f5fd64abd9671ea94de9a4d6577f591783370082",
}
# Normalized start/end snapshot identities that the pinned binary derives from the
# hash-bound #30 column; a stale derivation must not pass as the same series input.
EXPECTED_NORMALIZED_SNAPSHOTS = [
    "4788daeaafc94d0d63b1df90c54e81fef3c5f4485df263896ef4cdfd72cd5f41",
    "5de7fa894a59693bef0ec4558aebd5f689351999dd19a0e444c3174f59cac760",
]
# Oracle-side provenance citations (normalized SHA-256). The cited SPECIES_024
# fixture must equal the pristine checkout's tracer that the Fortran run consumes.
ORACLE_CITATIONS = {
    "fixtures/corpus/fortran/ADV-ANA-001/COMMAND": "c77ed0cbc8ecdb45521a49a97dcf9aac4868a7c64d70256fae6d636b9249f3a1",
    "fixtures/corpus/fortran/ADV-ANA-001/RELEASES": "87182b4dd826046dc9decc410346da4480914d03a6a486de25d4be3d70109a9c",
    "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024": "bca206e6b79baefbad0478d0e95ae21ef50a5958ee0463df159d3d0a63386020",
    "reference/oracle-meteorology/synthetic-grib-v1.json": "2081292d3c083a8253fcb9c7ebddf03698222d40cb942b821e184734f0c41e35",
    "scripts/generate_synthetic_grib.py": "0b70c35024ce89709c762f2b5b5281ece79e4452bb2e3fa228cba04911c220fe",
}
TRACER_CITATION = "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024"
# Exit messages of the binary when no usable hardware adapter exists.
HARDWARE_UNAVAILABLE = ("performance requires hardware GPU", "no suitable GPU adapter found")
PRODUCTION_PATHS = ["src", ":(exclude)src/bin/bench-canonical.rs", "Cargo.toml"]
GPU_ENV = {"FLEXPART_GPU_PROFILE": "1", "FLEXPART_GPU_PBL_CPU": "0",
           "FLEXPART_GPU_VALIDATION": "0", "FLEXPART_GPU_COMPACTION": "0",
           "FLEXPART_GPU_SOFTWARE": "0", "FLEXPART_WG_AUTOTUNE_DISABLE_CACHE": "1"}
NOT_COMPARABLE = "NON_COMPARABLE"
# Quantities whose value, unit, source hash and consumer the v2 manifest must record.
REQUIRED_PROVENANCE = {
    "surface_pressure", "pbl_surface_fields", "wind_u_model_levels", "wind_v_model_levels",
    "wind_u_10m", "wind_v_10m", "native_vertical_motion", "vertical_coordinate", "orography",
    "model_level_temperature", "model_level_specific_humidity", "temperature_2m",
    "dewpoint_2m", "horizontal_grid", "shared_agl_target", "transport_top",
    "physics_operators", "x_displacement_scaling", "synchronization_interval",
    "release_point", "species_carrier",
}
RELATIONS = {"same_value", "different", "not_comparable", "not_demonstrated", "not_consumed"}
TRANSPORT_PATH = {
    "driver": "ForwardTimeLoopDriver::run_timestep",
    "bracket_constructor": "CanonicalMeteorologyBracket::from_shared_height_vector",
    "uv_preparation": "SharedHeightSource/SharedHeightPreparer RegionalMother",
    "w_preparation": "SharedHeightWSource/SharedHeightWPreparer",
    "context": "ForwardTimeLoopDriver::meteorology_context",
    "legacy_bracket": False, "legacy_diagnostic_timestep": False, "cpu_fallback": False,
}
NATIVE_MOTION = {"source_kind": "pressure_velocity_omega", "source_unit": "pascal_per_second",
                 "source_sign": "positive_pressure_increasing",
                 "source_vertical_staggering": "level_interface",
                 "output_vertical_staggering": "level_interface",
                 "algorithm_id": "omega_interface_flexpart11_pinmconv_v1"}
PHASES = ("surface_interpolation_ms", "pbl_preparation_upload_ms", "forcing_ms",
          "deposition_upload_ms", "previous_wait_ms", "encode_submit_ms",
          "submit_to_poll_ms", "post_submit_sync_ms", "reported_total_ms")
# The binary's own source; a v2 run must not reach these legacy routes.
FORBIDDEN_BINARY_ROUTES = ("CanonicalMeteorologyBracket::new(", "run_legacy_diagnostic_timestep",
                           "new_legacy_diagnostic", "MetTimeBracket", "prepare_canonical_meteorology_legacy")
REQUIRED_BINARY_ROUTES = ("CanonicalMeteorologyBracket::from_shared_height_vector",
                          "SharedHeightPreparer::new", "SharedHeightWPreparer::new",
                          "SharedHeightInitialization::RegionalMother", "meteorology_context()",
                          "ForwardTimeLoopMode::DeterministicAdvectionOnly", ".run_timestep(")


def sha(path):
    return oracle.sha256(Path(path))


def text_sha(path):
    """The manifest hash rule: SHA-256 after CRLF->LF normalization."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def write(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def command(args, log, *, env=None, cwd=REPO):
    """Retain exact argv, subprocess status, duration and complete output."""
    start = time.perf_counter()
    record = {"argv": list(map(str, args)), "log": str(log)}
    with Path(log).open("wb") as stream:
        try:
            result = subprocess.run(record["argv"], cwd=cwd, env=env,
                                    stdout=stream, stderr=subprocess.STDOUT, check=False)
            record["returncode"] = result.returncode
        except OSError as exc:
            record.update(returncode=127, error=str(exc))
            stream.write(str(exc).encode())
    record["wall_seconds"] = time.perf_counter() - start
    record["log_sha256"] = sha(log)
    return record


def checked(record):
    if record["returncode"]:
        raise RuntimeError(f"subprocess exited {record['returncode']}: {record['log']}")
    return record


def build_binary(record):
    """Use Cargo's artifact receipt, including configured target directories/triples."""
    checked(record)
    executables = set()
    for line in Path(record["log"]).read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            artifact = json.loads(line)
        except ValueError:
            continue
        if (isinstance(artifact, dict) and artifact.get("reason") == "compiler-artifact"
                and artifact.get("target", {}).get("name") == "bench-canonical"
                and artifact.get("executable")):
            executables.add(Path(artifact["executable"]).resolve())
    if len(executables) != 1 or not next(iter(executables)).is_file():
        raise ValueError("Cargo did not identify one existing bench-canonical executable")
    return executables.pop()


def freeze_manifest(source, output, root=REPO):
    """Bind parsing, provenance and every candidate run to the same source bytes."""
    payload = source.read_bytes()
    manifest = json.loads(payload)
    audit = validate_manifest(manifest, root)
    output.write_bytes(payload)
    return manifest, sha(output), audit


def tree_hashes(root):
    return {p.relative_to(root).as_posix(): sha(p) for p in sorted(root.rglob("*")) if p.is_file()}


def distribution(values):
    if not values:
        return None
    if any(not isinstance(v, (int, float)) or not 0 < v < float("inf") for v in values):
        raise ValueError("timing must be finite and positive")
    return {"count": len(values), "mean": statistics.mean(values),
            "median": statistics.median(values), "min": min(values), "max": max(values),
            "stddev": statistics.stdev(values) if len(values) > 1 else None}


def git_blob(path, root=REPO):
    return subprocess.check_output(["git", "hash-object", "--", str(path)], cwd=root, text=True).strip()


def historical_series_intact(root=REPO):
    """The v1 manifest, receipts and report must keep their recorded blob identities."""
    changed = [path for path, blob in HISTORICAL_BLOBS.items() if git_blob(path, root) != blob]
    if changed:
        raise ValueError("historical early-11.1-v1 records changed: " + ", ".join(changed))


def series_identity_intact(manifest_path, root=REPO):
    """Only the tracked, unchanged v2 manifest and binary source may produce v2 runs."""
    if Path(manifest_path).resolve() != (root / "fixtures/benchmarks/early-11.1-v2.json").resolve():
        raise ValueError(f"{SERIES} runs only from the tracked series manifest")
    changed = [path for path, blob in SERIES_BLOBS.items() if git_blob(path, root) != blob]
    if changed:
        raise ValueError(f"{SERIES} manifest or binary source changed; use a new versioned series: "
                         + ", ".join(changed))


def production_tree(revision, root=REPO):
    """Hash the production-path listing (blob ids) that the series pins."""
    included = [path for path in PRODUCTION_PATHS if not path.startswith(":(exclude)")]
    excluded = {path.removeprefix(":(exclude)") for path in PRODUCTION_PATHS if path.startswith(":(exclude)")}
    listing = subprocess.check_output(["git", "ls-tree", "-r", revision, "--", *included],
                                      cwd=root, text=True)
    kept = [line for line in listing.splitlines() if line.split("\t", 1)[1] not in excluded]
    return hashlib.sha256("\n".join(kept).encode()).hexdigest()


def require_candidate(manifest):
    # Host-only dependency: the frozen oracle worker runs Python 3.10.
    import tomllib
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=REPO, text=True).strip():
        raise ValueError("benchmark candidate must be committed and clean")
    subprocess.run(["git", "merge-base", "--is-ancestor", manifest["baseline_commit"], revision],
                   cwd=REPO, check=True)
    changed = subprocess.check_output(["git", "diff", "--name-only", manifest["baseline_commit"],
                                       revision, "--", *PRODUCTION_PATHS], cwd=REPO, text=True)
    if changed.strip():
        raise ValueError(f"{manifest['series']} production sources changed; use a new versioned series: " + changed)
    baseline_lock = subprocess.check_output(["git", "show", manifest["baseline_commit"] + ":Cargo.lock"], cwd=REPO, text=True)
    # Cargo may reorder identical lock entries when normalizing the existing file.
    def normalized_lock(text):
        value = tomllib.loads(text)
        value["package"] = sorted(value["package"], key=lambda p: (p["name"], p["version"]))
        return value
    if normalized_lock(baseline_lock) != normalized_lock((REPO / "Cargo.lock").read_text()):
        raise ValueError(f"{manifest['series']} dependencies changed; use a new versioned series")
    return revision


def validate_manifest(manifest, root=REPO):
    """Keep the finite v2 campaign from passing an empty, scaled, mixed or unaudited matrix."""
    if manifest.get("series") == HISTORICAL_SERIES or manifest.get("schema") == "flexpart-gpu.early-benchmark.v1":
        raise ValueError("early-11.1-v1 is an immutable historical series; it cannot receive new results")
    counts = manifest["particle_counts"]
    candidate = manifest["candidate"]
    if (manifest["schema"] != SCHEMA or manifest["series"] != SERIES
            or counts != [100000, 1000000] or manifest["repetitions"] < 3
            or not 2 <= manifest["warmup_seconds"] < float("inf")
            or candidate["steps"] <= 0 or candidate["dt_seconds"] <= 0
            or not 2 <= candidate["max_warmup_steps"]
            or manifest.get("scientific_verdict") != NOT_COMPARABLE
            or "speedup" not in manifest or manifest["speedup"] is not None):
        raise ValueError("invalid v2 benchmark matrix")
    if text_sha(root / candidate["source_snapshot"]) != candidate["source_snapshot_sha256"]:
        raise ValueError("stale candidate source snapshot hash")
    return audit_provenance(manifest, root)


def _pointer(document, pointer):
    value = document
    for token in pointer.lstrip("/").split("/") if pointer else []:
        token = token.replace("~1", "/").replace("~0", "~")
        value = value[int(token)] if isinstance(value, list) else value[token]
    return value


def _same(left, right):
    """Exact JSON-value equality; integral and float spellings of one number are equal."""
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left) == float(right)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same(left[k], right[k]) for k in left)
    return left == right


def _collapse(text):
    return re.sub(r"\s+", " ", text)


def _resolve(source, root, *, hashed=True):
    """Verify one cited file (hash, pointer or anchor) and return the cited value."""
    path = root / source["path"]
    if hashed and text_sha(path) != source.get("sha256"):
        raise ValueError(f"stale provenance hash: {source['path']}")
    if "anchor" in source:
        if _collapse(source["anchor"]) not in _collapse(path.read_text(encoding="utf-8")):
            raise ValueError(f"provenance anchor missing: {source['path']}: {source['anchor']}")
        return None
    if "pointer" in source:
        return _pointer(json.loads(path.read_text(encoding="utf-8")), source["pointer"])
    raise ValueError(f"provenance source cites neither a pointer nor an anchor: {source['path']}")


def _expected(entry, source):
    if "expect" in source:
        return source["expect"]
    if "value_key" in source:
        return entry["value"][source["value_key"]]
    return entry["value"]


def _oracle_citation(entry, oracle_side):
    """Hash-bind an oracle-side citation to the series' pinned oracle file identity."""
    if oracle_side["path"] not in ORACLE_CITATIONS:
        raise ValueError(f"provenance {entry['quantity']}: oracle citation {oracle_side['path']} is not hash-bound")
    return {**oracle_side, "sha256": ORACLE_CITATIONS[oracle_side["path"]]}


def _audit_entry(entry, manifest, root):
    quantity = entry["quantity"]
    for key in ("unit", "candidate", "value", "consumer", "reason", "sources", "oracle"):
        if key not in entry:
            raise ValueError(f"provenance {quantity}: missing {key}")
    if not entry["consumer"] or not entry["reason"] or not entry["sources"]:
        raise ValueError(f"provenance {quantity}: empty consumer, reason or sources")
    cited = []
    for source in entry["sources"]:
        value = _resolve(source, root)
        if "pointer" in source and not _same(value, _expected(entry, source)):
            raise ValueError(f"provenance {quantity}: {source['path']}{source['pointer']} = {value!r}")
        cited.append({"path": source["path"], "sha256": source["sha256"],
                      **{k: source[k] for k in ("pointer", "anchor") if k in source}})
    candidate = entry["candidate"]
    if candidate is not None:
        if "pointer" in candidate:
            consumed = _pointer(manifest, candidate["pointer"])
        elif "pointers" in candidate:
            consumed = {key: _pointer(manifest, pointer) for key, pointer in candidate["pointers"].items()}
        else:
            column = root / manifest["candidate"]["source_snapshot"]
            consumed = _pointer(json.loads(column.read_text(encoding="utf-8")), candidate["source_pointer"])
        if not _same(consumed, entry["value"]):
            raise ValueError(f"provenance {quantity}: candidate consumes {consumed!r}, not {entry['value']!r}")
    elif "runtime" not in entry and entry["oracle"].get("relation") != "not_consumed":
        raise ValueError(f"provenance {quantity}: no consumed candidate value or runtime record")
    if "replaces" in entry:
        replaced = _resolve(entry["replaces"], root)
        if not _same(replaced, entry["replaces"]["value"]) or _same(replaced, entry["value"]):
            raise ValueError(f"provenance {quantity}: replaced value is not the recorded difference")
    relation = entry["oracle"].get("relation")
    if relation not in RELATIONS:
        raise ValueError(f"provenance {quantity}: unknown oracle relation {relation!r}")
    oracle_side = entry["oracle"]
    if "path" in oracle_side and ("pointer" in oracle_side or "anchor" in oracle_side):
        observed = _resolve(_oracle_citation(entry, oracle_side), root)
        if "pointer" in oracle_side:
            matches = _same(observed, _expected(entry, oracle_side))
            if (relation == "same_value") != matches:
                raise ValueError(f"provenance {quantity}: oracle relation {relation} contradicts {observed!r}")
    elif relation in {"same_value", "different"}:
        raise ValueError(f"provenance {quantity}: {relation} needs a cited oracle value")
    return {"quantity": quantity, "unit": entry["unit"], "value": entry["value"],
            "consumer": entry["consumer"], "oracle_relation": relation, "sources": cited}


def audit_provenance(manifest, root=REPO):
    """Fail closed on missing, stale, contradicted or unconsumed v2 input provenance."""
    entries = manifest.get("provenance")
    if not isinstance(entries, list):
        raise ValueError("v2 manifest provenance table missing")
    quantities = [entry.get("quantity") for entry in entries]
    if len(set(quantities)) != len(quantities) or set(quantities) != REQUIRED_PROVENANCE:
        raise ValueError("v2 provenance must record each required quantity exactly once: "
                         + ", ".join(sorted(REQUIRED_PROVENANCE ^ set(quantities))))
    return [_audit_entry(entry, manifest, root) for entry in entries]


def _f32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def reject_claims(value, path="report"):
    """No v2 record may carry a computed speedup, parity or comparability claim."""
    if isinstance(value, dict):
        for key, item in value.items():
            # Reports key per-count records by integer particle count.
            key = str(key)
            if "speedup" in key and item is not None:
                raise ValueError(f"{path}.{key}: speedup must be null")
            if key == "scientific_verdict" and item != NOT_COMPARABLE:
                raise ValueError(f"{path}.{key}: v2 results are NON_COMPARABLE")
            if key in {"parity", "comparable", "scientifically_equivalent"} and item not in (None, False):
                raise ValueError(f"{path}.{key}: no parity or comparability claim")
            reject_claims(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            reject_claims(item, f"{path}[{index}]")


def _validate_shared_height(data, scenario):
    shared = data["shared_height"]
    heights = shared["device_heights_m_agl"]
    nx, ny = scenario["grid"]["nx"], scenario["grid"]["ny"]
    if (shared["target_status"] != 2 or type(shared["selected_column"]) is not int
            or not 0 <= shared["selected_column"] < nx * ny
            or len(heights) < 3 or heights[0] != 0
            or any(not math.isfinite(h) for h in heights)
            or any(a >= b for a, b in zip(heights, heights[1:]))
            or shared["transport_top_m_agl"] != heights[-1]
            or data["invariants"]["top_m"] != heights[-1]
            or shared["top_margin_m"] != _f32(100.0 * _f32(nx / 3.0e5))
            or not shared.get("target_identity_sha256")
            or shared["target_identity"]["identity_sha256"] != shared["target_identity_sha256"]):
        raise ValueError("shared-height target, top or margin evidence missing or inconsistent")
    members = shared["members"]
    if len(members) != 2 or any(m["uv_status"] != "all columns 2" or m["w_status"] != "all columns 2"
                                or m["w_correction_algorithm"] != "flexpart11_regional_interior_w_slope_v1"
                                for m in members):
        raise ValueError("prepared U/V/W status evidence incomplete")
    return shared


def _validate_native_motion(data, scenario, shared):
    identity = data["canonical_identity"]
    hashes = data["input_hashes"]
    motions = identity["motion_provenance"]
    columns = scenario["grid"]["nx"] * scenario["grid"]["ny"]
    interfaces = len(shared["device_heights_m_agl"])
    zeros = hashlib.sha256(struct.pack("<f", scenario["meteorology"]["native_omega_pa_s"])
                           * (columns * interfaces)).hexdigest()
    if (len(motions) != 2
            or any(any(m.get(k) != v for k, v in NATIVE_MOTION.items())
                   or m.get("source_id") != f"{SERIES}:candidate.meteorology.native_omega_pa_s"
                   or not re.fullmatch(r"[0-9a-f]{64}", m.get("source_native_motion_sha256", ""))
                   for m in motions)
            or any(m["w_source"]["normalization"] != motion for m, motion in zip(shared["members"], motions))
            or hashes["native_omega_values_f32le_sha256"] != zeros):
        raise ValueError("native vertical-motion provenance missing or not the declared omega")
    snapshots = identity["source_snapshot_sha256"]
    if (hashes["source_column_sha256"] != scenario["source_snapshot_sha256"]
            or hashes["normalized_snapshot_sha256"] != snapshots
            or snapshots != EXPECTED_NORMALIZED_SNAPSHOTS
            or [m["uv_source"]["snapshot_sha256"] for m in shared["members"]] != snapshots
            or shared["target_identity"]["initial_source"]["snapshot_sha256"]
            != snapshots[scenario["transport"]["initial_member"]]):
        raise ValueError("normalized input identities differ between bracket and prepared vector")


def validate_candidate(data, count, manifest_hash, manifest):
    """Reject absent device/identity/output evidence, never infer a hardware pass."""
    scenario = manifest["candidate"]
    steps, dt = scenario["steps"], scenario["dt_seconds"]
    if data.get("schema") != RUN_SCHEMA or data.get("series") != manifest["series"]:
        raise ValueError("candidate run belongs to another series or schema")
    if (data.get("regime") != "canonical-production" or data.get("calculation_path") != "wgsl_device"
            or data.get("adapter", {}).get("adapter_class") != "hardware_gpu"
            or data.get("particles") != count or data.get("measured_steps") != steps
            or data.get("manifest_sha256") != manifest_hash
            or data.get("invariants", {}).get("active_particles") != count
            or data.get("invariants", {}).get("no_boundary_contact") is not True
            or not data.get("canonical_identity") or len(data.get("steps", [])) != steps
            or not data.get("particle_output_sha256")):
        raise ValueError("missing/mismatched canonical hardware execution evidence")
    if data.get("transport_path") != TRANSPORT_PATH:
        raise ValueError("candidate did not record the #190 shared-height production path")
    operators = data["physics_operators"]
    if (operators.get("mode") != "DeterministicAdvectionOnly"
            or operators.get("x_displacement_scaling") != "StageLocalLatitude"
            or operators.get("executed_operators") != ["release", "resident-petterssen",
                                                       "ledger-audit", "ledger-publish"]):
        raise ValueError("candidate physics operator selection missing or unexpected")
    if data.get("configuration") != scenario or data.get("dt_seconds") != dt:
        raise ValueError("candidate configuration differs from frozen manifest")
    shared = _validate_shared_height(data, scenario)
    _validate_native_motion(data, scenario, shared)
    warmup_steps = data["warmup_steps"]
    start = data["measured_start_epoch_seconds"]
    if (type(warmup_steps) is not int or not 2 <= warmup_steps <= scenario["max_warmup_steps"]
            or not manifest["warmup_seconds"] <= data["warmup_wall_seconds"] < float("inf")
            or start != data["run_start_epoch_seconds"] + warmup_steps * dt
            or data["measured_end_epoch_seconds"] != start + steps * dt):
        raise ValueError("candidate warmup/measurement interval missing or inconsistent")
    invariants = data["invariants"]
    if (invariants.get("finite") is not True
            or invariants.get("mass_kg") != count * scenario["release"]["mass_kg_per_particle"]
            or not 0 < invariants["min_height_m"] <= invariants["max_height_m"] < invariants["top_m"] < float("inf")
            or type(data["particle_output_bytes"]) is not int or data["particle_output_bytes"] <= 0):
        raise ValueError("candidate particle invariant/artifact evidence incomplete")
    for step in data["steps"]:
        distribution([step["wall_seconds"]])
        if any(not 0 <= step["phases"][key] < float("inf") for key in PHASES):
            raise ValueError("candidate phase timing missing or invalid")
    distribution([data["measured_wall_seconds"], data["particle_steps_per_second"]])
    if "speedup" not in data or data.get("scientific_verdict") != NOT_COMPARABLE:
        raise ValueError("candidate must state NON_COMPARABLE with a null speedup")
    reject_claims(data, "candidate")


def candidate_run(binary, manifest_path, manifest_hash, manifest, count, folder, environment):
    report = folder / "candidate.json"
    process = command([binary, manifest_path, str(count), report], folder / "candidate.log", env=environment)
    record = {"regime": "canonical-production", "particles": count, "process": process, "state": "FAIL"}
    try:
        checked(process)
        data = json.loads(report.read_text())
        validate_candidate(data, count, manifest_hash, manifest)
        particle_path = report.with_suffix(".particles.bin")
        if (sha(manifest_path) != manifest_hash
                or sha(particle_path) != data["particle_output_sha256"]
                or particle_path.stat().st_size != data["particle_output_bytes"]):
            raise ValueError("frozen manifest or particle artifact identity mismatch")
        record.update(state="PASS", result=data, report_sha256=sha(report))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
        record["error"] = str(exc)
        log_text = Path(process["log"]).read_text(errors="replace")
        if any(marker in log_text for marker in HARDWARE_UNAVAILABLE):
            record["hardware_evidence"] = "BLOCKED"
    return record


def container_path(path):
    return "/workspace/flexpart-gpu/" + Path(path).resolve().relative_to(REPO).as_posix()


def docker_command(checkout, image, profile):
    args = ["docker", "run", "--rm", "--mount", f"type=bind,src={REPO},dst=/workspace/flexpart-gpu",
            "--mount", f"type=bind,src={checkout},dst=/workspace/flexpart,readonly"]
    for key, value in profile["runtime_environment"].items():
        args += ["-e", f"{key}={value}"]
    return args + [image]


def oracle_input_equivalence(case, fixture, output):
    """Record the existing #52 verdict for the generated oracle inputs, unchanged."""
    report = equivalence.build_report(case["case_id"], case, fixture)
    write(output, report)
    return {"case_verdict": report["verdict"], "report": str(output), "report_sha256": sha(output)}


def benchmark_pair_equivalence(oracle_reports):
    """The bench-canonical candidate is not a #51 case representation; #52 has no rule for it."""
    return {"rule_owner": "scripts/corpus/input_equivalence.py",
            "benchmark_pair_verdict": equivalence.VERDICT_NOT_DEMONSTRATED,
            "reason": "the #52 gate compares a #51 case with its generated Fortran inputs; no existing rule binds "
                      "the bench-canonical v2 candidate meteorology/geometry/operators to them",
            "oracle_case_reports": oracle_reports}


def prepare_fortran(checkout, output, manifest):
    """Delegate build identity and scientific input derivation to existing owners."""
    oracle.require_pristine(checkout, REPO)
    status = output / "oracle-build-status.json"
    oracle.prepare(REPO, checkout, status, False)
    build_status = json.loads(status.read_text())
    build = json.loads(Path(build_status["metadata"]).read_text())
    shutil.copyfile(build_status["metadata"], output / "oracle-build.json")
    shutil.copyfile(build_status["log"], output / "oracle-build.log")
    reference = json.loads((REPO / manifest["fortran"]["reference_manifest"]).read_text())
    docker = docker_command(checkout, build_status["docker_image_id"], reference["execution_profile"])
    inputs = {}
    for count in manifest["particle_counts"]:
        case = json.loads((REPO / manifest["fortran"]["case"]).read_text())
        case["release"]["particle_count"] = count
        case["release"]["inventory"]["quantity_kg"] = count
        case["release"]["mass_kg_per_particle"] = 1
        case_path = output / f"fortran-case-{count}.json"
        write(case_path, case)
        tracer = checkout / "examples/Tracer/SPECIES/SPECIES_024"
        if text_sha(tracer) != ORACLE_CITATIONS[TRACER_CITATION]:
            raise ValueError("pristine SPECIES_024 differs from the cited species-carrier oracle file")
        normalized = fixtures.validate_and_normalize_case_for_generation(
            case["case_id"], case, case_file=str(case_path),
            tracer=tracer, aerosol=None)
        root = output / f"inputs-{count}"
        fixtures.write_case_fixtures(normalized, root)
        fixture = root / case["case_id"]
        meteo = root / "meteo"
        generation = checked(command(docker + ["python3", "/workspace/flexpart-gpu/scripts/generate_synthetic_grib.py",
            "--output-dir", container_path(meteo), *shlex.split((fixture / "METEO_ARGS.txt").read_text())],
            output / f"meteorology-{count}.log"))
        inputs[count] = {"case":case, "fixture":fixture, "meteo":meteo,
                         "generation":generation, "case_sha256":sha(case_path),
                         "input_equivalence":oracle_input_equivalence(
                             case, fixture, output / f"input-equivalence-{count}.json"),
                         "input_sha256":tree_hashes(root)}
    return {"build":build, "status":build_status, "reference":reference, "docker":docker, "inputs":inputs}


def fortran_run(prepared, checkout, count, folder):
    record = {"regime":"pinned-11.1-fortran", "particles":count, "state":"FAIL"}
    try:
        oracle.require_pristine(checkout, REPO)
        executable_hash = prepared["build"]["oracle_executable_sha256"]
        if sha(checkout / "src/FLEXPART") != executable_hash:
            raise ValueError("reference binary changed")
        inputs = prepared["inputs"][count]
        if tree_hashes(inputs["fixture"].parent) != inputs["input_sha256"]:
            raise ValueError("prepared reference inputs changed before execution")
        run = folder / "fortran"
        shutil.copytree(inputs["fixture"], run / "options")
        (run / "output").mkdir()
        for name in ["IGBP_int1.dat", "sfcdata.t", "sfcdepo.t", "PARTOPTIONS"]:
            source = checkout / "options" / name
            if source.is_file():
                shutil.copyfile(source, run / "options" / name)
        met = container_path(inputs["meteo"])
        (run / "pathnames").write_text(f"./options/\n./output/\n{met}/\n{met}/AVAILABLE\n", encoding="utf-8")
        consumed = {"options":tree_hashes(run / "options"), "pathnames":sha(run / "pathnames"),
                    "meteorology":tree_hashes(inputs["meteo"]), "executable":executable_hash}
        write(run / "consumed-inputs.json", consumed)
        process = command(prepared["docker"] + ["python3", "/workspace/flexpart-gpu/scripts/benchmark_early.py",
                           "--fortran-worker", container_path(run)], folder / "fortran.log")
        record["process"] = process
        checked(process)
        text = (folder / "fortran.log").read_text(errors="replace")
        if "CONGRATULATIONS" not in text:
            raise ValueError("Fortran completion marker missing")
        counts = fortran_counts(text, count, inputs["case"]["integration"]["total_s"])
        oracle.require_pristine(checkout, REPO)
        if (sha(checkout / "src/FLEXPART") != executable_hash
                or consumed["options"] != tree_hashes(run / "options")
                or consumed["pathnames"] != sha(run / "pathnames")
                or consumed["meteorology"] != tree_hashes(inputs["meteo"])
                or inputs["input_sha256"] != tree_hashes(inputs["fixture"].parent)):
            raise ValueError("reference binary/consumed inputs changed during execution")
        record["decode_process"] = checked(command([sys.executable, REPO / "scripts/corpus/decode_oracle_output.py",
            "--raw-dir", run / "output", "--releases", run / "options/RELEASES",
            "--output", run / "oracle-summary.json"], folder / "decode.log"))
        timing = json.loads((run / "timing.json").read_text())
        distribution([timing["model_wall_seconds"]])
        record.update(state="PASS", timing=timing, consumed=consumed,
            particle_count_observations=counts,
            reference_reported_timers=reference_timers(text),
            meteorology_generation=inputs["generation"], case_sha256=inputs["case_sha256"],
            raw_output_sha256=tree_hashes(run / "output"), decoded_sha256=sha(run / "oracle-summary.json"),
            decoded=json.loads((run / "oracle-summary.json").read_text()),
            reference_revision=prepared["reference"]["pinned_commit"],
            executable_sha256=executable_hash, image=prepared["status"]["docker_image_id"],
            particle_steps_per_second=None,
            throughput_limitation="actual adaptive particle integration count is not exposed; no assumed particle-step denominator")
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        record["error"] = str(exc)
    finally:
        try:
            oracle.require_pristine(checkout, REPO)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            record.update(state="FAIL", cleanliness_error=str(exc))
    return record


def fortran_counts(text, expected, total_seconds):
    """Audit actual spawned/live/terminated counters, without assuming substeps."""
    rows = [dict(zip(("time_seconds", "spawned", "alive", "terminated"), map(int, values)))
            for values in re.findall(r"Time:\s*(-?\d+) seconds\. Total spawned:\s*(\d+) alive:\s*(\d+) terminated:\s*(\d+)", text)]
    positive = [row for row in rows if row["time_seconds"] > 0]
    if (not positive or positive[-1]["time_seconds"] < total_seconds
            or any(row["spawned"] != expected or row["alive"] != expected or row["terminated"] != 0 for row in positive)):
        raise ValueError("Fortran actual release/count/fate evidence missing or mismatched")
    return rows


def reference_timers(text):
    """Retain pinned SYSTEM_CLOCK diagnostics; these overlapping scopes do not add."""
    timers = {}
    for label in ["Read wind fields", "Timemanager", "first timestep", "Write particle files", "Total running time"]:
        found = re.search(re.escape(label) + r":\s*([+\-\d.EeDd]+)\s*seconds", text)
        if not found:
            raise ValueError(f"missing reference diagnostic timer: {label}")
        value = float(found[1].replace("D", "E").replace("d", "e"))
        if not math.isfinite(value) or value < 0:
            raise ValueError(f"invalid reference diagnostic timer: {label}")
        timers[label] = value
    return {"seconds":timers,"basis":"pinned SYSTEM_CLOCK, default-real diagnostic precision",
            "source":"FLEXPART.f90:112-142; timemanager_mod.f90:209-210,381-400,714-715",
            "scope":"overlapping; particle file timer excludes other concentration serialization; not transport-only"}


def worker(run, reference="reference/flexpart-11.1.json", executable="/workspace/flexpart/src/FLEXPART"):
    """Time the genuine full executable inside the frozen runtime environment."""
    import resource
    profile = subprocess.run([sys.executable, str(REPO / "scripts/write_oracle_run_manifest.py"),
        "check-runtime-profile", "--oracle-manifest", str(REPO / reference)],
        check=True, capture_output=True)
    (run / "runtime-profile.json").write_bytes(profile.stdout)
    start = time.perf_counter()
    result = subprocess.run([executable], cwd=run, check=False)
    elapsed = time.perf_counter() - start
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    write(run / "timing.json", {"model_wall_seconds":elapsed, "returncode":result.returncode,
        "child_peak_rss_kib":usage.ru_maxrss, "output_included":True,
        "container_logical_cpus":os.cpu_count(), "openmp_environment":{
            k:v for k,v in os.environ.items() if k.startswith(("OMP_", "GOMP_", "KMP_"))},
        "transport_only_seconds":None, "decode_seconds":None})
    return result.returncode



def target_oracle_series(output, checkout=None):
    """Run only the inventoried deterministic original workloads on the #318 build."""
    historical_series_intact()
    series_identity_intact(MANIFEST)
    selection = resolve_reference("target", root=REPO)
    manifest_path = REPO / "fixtures/benchmarks/early-11.2-oracle-v1.json"
    manifest = json.loads(manifest_path.read_bytes())
    legacy = json.loads(MANIFEST.read_bytes())
    if (manifest["predecessor"] != {"manifest": MANIFEST.relative_to(REPO).as_posix(), "sha256": sha(MANIFEST)}
            or manifest["particle_counts"] != legacy["particle_counts"]
            or manifest["repetitions"] != legacy["repetitions"]
            or manifest["overrides"] != legacy["fortran"]["overrides"]
            or manifest["reference_manifest"] != selection.manifest_path.relative_to(REPO).as_posix()):
        raise ValueError("11.2 workload differs from the inventoried oracle series")
    checkout = release.selected_checkout(REPO, selection, checkout)
    source = release.verify_release(selection, checkout)
    profile = json.loads(selection.manifest_path.read_bytes())["execution_profile"]
    output.mkdir(parents=True, exist_ok=False)
    status_path = output / "build-status.json"
    release.prepare_release(REPO, selection, checkout, status_path)
    status = json.loads(status_path.read_bytes())
    metadata_path = Path(status["metadata"])
    build = json.loads(metadata_path.read_bytes())
    identity = build["identity"]
    shutil.copyfile(metadata_path, output / "build.json")
    fixture = REPO / "fixtures/corpus/fortran/ADV-ANA-001"
    base_case_path = REPO / manifest["case"]
    base_case = json.loads(base_case_path.read_bytes())
    if base_case["physics_switches"] != {key: False for key in base_case["physics_switches"]}:
        raise ValueError("benchmark must use the admitted deterministic case")
    meteo, meteo_inputs = qualified_meteo(REPO, fixture, status["docker_image_id"])
    weather = tree_hashes(meteo)
    records = []
    for count in manifest["particle_counts"]:
        case = json.loads(base_case_path.read_bytes())
        case["case_id"] += f"-BENCH-{count}"
        case["release"]["particle_count"] = count
        case["release"]["inventory"]["quantity_kg"] = count
        case_path = output / f"case-{count}.json"
        write(case_path, case)
        case_binding = provenance.case_manifest_identity(case_path)
        case_binding["manifest_path"] = case_path.name
        for repetition in range(1, manifest["repetitions"] + 1):
            folder = output / f"n{count}-rep{repetition}"
            folder.mkdir()
            options = folder / "options"
            shutil.copytree(fixture, options)
            for name in ("METEO_ARGS.txt", "METEO.txt", "INPUT_DERIVATION.json"):
                (options / name).unlink()
            releases = options / "RELEASES"
            text, _ = fixtures.set_namelist_key(releases.read_text(), "PARTS", str(count))
            text, _ = fixtures.set_namelist_key(text, "MASS", f"{count:.4E}")
            releases.write_text(text, encoding="utf-8", newline="\n")
            for name in ("IGBP_int1.dat", "sfcdata.t", "sfcdepo.t", "PARTOPTIONS"):
                shutil.copyfile(checkout / "options" / name, options / name)
            (folder / "output").mkdir()
            (folder / "pathnames").write_bytes(b"./options/\n./output/\n/meteo/\n/meteo/AVAILABLE\n")
            options_hashes = tree_hashes(options)
            inputs = {"case.json": sha(case_path), "workload.json": sha(manifest_path),
                      "build.json": sha(metadata_path), "reference.json": selection.manifest_sha256,
                      "pathnames": sha(folder / "pathnames"),
                      **{f"options/{name}": value for name, value in options_hashes.items()},
                      **{f"meteo/{name}": value for name, value in weather.items()},
                      **{f"repository/{name}": value for name, value in meteo_inputs.items()},
                      "repository/scripts/benchmark_early.py": sha(Path(__file__)),
                      "repository/scripts/corpus/decode_oracle_output.py": sha(REPO / "scripts/corpus/decode_oracle_output.py")}
            argv = release_container(status["docker_image_id"], [
                (REPO, "/workspace/flexpart-gpu", True), (meteo, "/meteo", True),
                (metadata_path.parent / "artifacts", "/oracle-build", True),
                (folder, "/run", False)], "/run",
                ["python3", "/workspace/flexpart-gpu/scripts/benchmark_early.py",
                 "--fortran-worker", "/run", "--target-worker"], profile["runtime_environment"])
            process = checked(command(argv, folder / "fortran.log"))
            text = (folder / "fortran.log").read_text(errors="replace")
            if "CONGRATULATIONS" not in text or selection.pinned_commit not in text:
                raise ValueError("target benchmark lacks original completion/revision")
            counts = fortran_counts(text, count, case["integration"]["total_s"])
            decode = checked(command([sys.executable, REPO / "scripts/corpus/decode_oracle_output.py",
                                      "--raw-dir", folder / "output", "--releases", releases,
                                      "--output", folder / "oracle-summary.json"], folder / "decode.log"))
            timing = json.loads((folder / "timing.json").read_bytes())
            distribution([timing["model_wall_seconds"]])
            if (source != release.verify_release(selection, checkout)
                    or not release.valid_release(metadata_path.parent, identity)
                    or tree_hashes(options) != options_hashes or tree_hashes(meteo) != weather
                    or sha(case_path) != inputs["case.json"] or sha(manifest_path) != inputs["workload.json"]
                    or sha(folder / "pathnames") != inputs["pathnames"]
                    or sha(metadata_path) != inputs["build.json"]):
                raise ValueError("target benchmark inputs changed")
            outputs = {name: value for name, value in tree_hashes(folder).items()
                       if not name.startswith("options/") and name != "pathnames"}
            binding = {"id": profile["id"], "version": profile["version"]}
            execution = provenance.build_execution_record(
                role="oracle", case=case_binding, realization={}, oracle_kind=provenance.ORACLE_PRISTINE,
                oracle_revision=selection.pinned_commit,
                oracle_executable_sha256=build["oracle_executable_sha256"], oracle_profile=binding,
                cpu_runtime=status["docker_image_id"], inputs_sha256=inputs, outputs_sha256=outputs)
            receipt = provenance.create_run_manifest(
                cases=[case_binding], candidate={}, oracle={"kind": provenance.ORACLE_PRISTINE,
                    "pinned_commit": selection.pinned_commit, "executable_sha256": build["oracle_executable_sha256"],
                    "execution_profile": binding, "worktree_dirty": False, "strategy": None},
                runtime={"cpu_runtime": status["docker_image_id"]}, executions=[execution],
                base="target/benchmarks/early-11.2-oracle-v1",
                run_dir=f"target/benchmarks/early-11.2-oracle-v1/{output.name}/{folder.name}",
                notes=["Original-only benchmark workload; no paired or performance comparison verdict."])
            receipt["execution_receipt"] = {"exit_code": process["returncode"], "decode_exit_code": decode["returncode"],
                "source_before": source, "source_after": source, "reference_manifest_sha256": selection.manifest_sha256,
                "build_receipt_sha256": sha(metadata_path), "runtime": json.loads((folder / "runtime-profile.json").read_bytes())}
            require_run_reference(selection, receipt)
            provenance.verify_manifest_integrity(receipt)
            write(folder / "run_manifest.json", receipt)
            record = {"particles": count, "repetition": repetition, "timing": timing,
                      "counts": counts, "reference_reported_timers": reference_timers(text),
                      "receipt": f"{folder.name}/run_manifest.json", "receipt_sha256": sha(folder / "run_manifest.json")}
            records.append(record)
            print(json.dumps({"particles": count, "repetition": repetition, "state": "PASS",
                              "seconds": timing["model_wall_seconds"]}), flush=True)
            write(output / "report.json", {"series": manifest["series"], "workload_sha256": sha(manifest_path),
                  "reference": selection.version, "build_sha256": sha(metadata_path),
                  "scientific_verdict": "ORACLE_ONLY", "speedup": None, "records": records,
                  "complete": len(records) == len(manifest["particle_counts"]) * manifest["repetitions"]})

def aggregate(records, counts):
    result = []
    for count in counts:
        for regime in ["canonical-production", "pinned-11.1-fortran"]:
            selected = [r for r in records if r["particles"] == count and r["regime"] == regime]
            passed = [r for r in selected if r["state"] == "PASS"]
            values = [r["result"]["measured_wall_seconds"] if regime == "canonical-production"
                      else r["timing"]["model_wall_seconds"] for r in passed]
            # Fortran exposes no particle integration count, so its throughput stays null.
            throughput = (distribution([r["result"]["particle_steps_per_second"] for r in passed])
                          if regime == "canonical-production" else None)
            result.append({"particles":count,"regime":regime,"requested":len(selected),
                "passed":len(passed),"wall_seconds":distribution(values),
                "particle_steps_per_second":throughput,
                "state":"PASS" if passed and len(passed) == len(selected) else "FAIL"})
    return result


def hardware_evidence(records):
    """PASS only with every candidate sample on hardware; a missing adapter is BLOCKED."""
    candidates = [r for r in records if r["regime"] == "canonical-production"]
    if candidates and all(r["state"] == "PASS" for r in candidates):
        return "PASS"
    if any(r.get("hardware_evidence") == "BLOCKED" for r in candidates):
        return "BLOCKED"
    return "FAIL"


def output_directory(requested):
    """Only a new directory under target/ receives results; never a versioned series record."""
    output = (requested or REPO / "target/early-benchmark" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")).resolve()
    output.relative_to(REPO / "target")
    return output


def render_markdown(report, revision, manifest):
    lines = [f"# Early 11.1 benchmark {SERIES} (#225)", "",
        f"Candidate: `{revision}`. Series: `{manifest['series']}`. Hardware evidence: **{report['hardware_evidence']}**.",
        "", "Scientific verdict: **NON_COMPARABLE**. No speedup is calculated.", "",
        f"#52 benchmark pair: `{report['input_equivalence']['benchmark_pair_verdict']}`.", "",
        "| Regime | Particles | Successful/requested | Mean wall s | Stddev s | Mean particle-steps/s |",
        "|---|---:|---:|---:|---:|---:|"]
    for row in report["aggregates"]:
        d = row["wall_seconds"]
        rate = row["particle_steps_per_second"]
        lines.append(f"| {row['regime']} | {row['particles']} | {row['passed']}/{row['requested']} | "
            + (f"{d['mean']:.6f} | {d['stddev']} |" if d else "unavailable | unavailable |")
            + (f" {rate['mean']:.0f} |" if rate else " null |"))
    lines += ["", *[f"- {b}" for b in manifest["blockers"] + report["limitations"]], "",
        f"Oracle preparation error: {report['oracle_preparation_error']}", "",
        "Full provenance, phase timings, invariants, errors and hashes: `report.json`.",
        "Raw per-run logs, inputs and outputs are retained beside it."]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--checkout", type=Path, default=REPO / "target/flexpart-reference")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--fortran-worker", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--target-worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--oracle-only-target", action="store_true")
    args = parser.parse_args()
    if args.fortran_worker:
        if args.target_worker:
            return worker(args.fortran_worker, "reference/flexpart-11.2.json", "/oracle-build/FLEXPART")
        return worker(args.fortran_worker)
    if args.oracle_only_target:
        if args.output is None:
            parser.error("--oracle-only-target requires a new --output directory")
        target_oracle_series(args.output.resolve())
        return
    output = output_directory(args.output)
    historical_series_intact()
    series_identity_intact(args.manifest)
    output.mkdir(parents=True, exist_ok=False)
    manifest_path = output / "scenario.json"
    manifest, manifest_hash, provenance_audit = freeze_manifest(args.manifest, manifest_path)
    revision = require_candidate(manifest)
    environment = {k:v for k,v in os.environ.items() if not k.startswith(("FLEXPART_", "WGPU_"))}
    environment.update(GPU_ENV)
    build = command(["cargo", "build", "--release", "--bin", "bench-canonical",
                     "--message-format=json-render-diagnostics"], output / "candidate-build.log", env=environment)
    try:
        binary = build_binary(build)
    except (OSError, ValueError, RuntimeError) as exc:
        binary = None
        build["artifact_error"] = str(exc)
    provenance = {"revision":revision,"series":manifest["series"],"manifest_sha256":manifest_hash,
        "environment":GPU_ENV,"host":platform.platform(),"cpu":platform.processor(),
        "logical_cpus":os.cpu_count(),"build":build,"binary_path":str(binary) if binary else None,
        "binary_sha256":sha(binary) if binary else None,
        "rustc":subprocess.check_output(["rustc", "-Vv"], text=True),
        "reference_manifest_sha256":sha(REPO / manifest["fortran"]["reference_manifest"]),
        "source_tree":subprocess.check_output(["git","rev-parse","HEAD^{tree}"], cwd=REPO,text=True).strip(),
        "production_paths":PRODUCTION_PATHS,"production_paths_sha256":production_tree(revision),
        "baseline_production_paths_sha256":production_tree(manifest["baseline_commit"]),
        "historical_series_blobs":HISTORICAL_BLOBS}
    prepared = None
    prepare_error = None
    try:
        prepared = prepare_fortran(args.checkout.resolve(), output, manifest)
        provenance["oracle_build"] = {"metadata_sha256":sha(output / "oracle-build.json"),
                                      "log_sha256":sha(output / "oracle-build.log"),
                                      "record":prepared["build"]}
    except (OSError, ValueError, RuntimeError, SystemExit, subprocess.CalledProcessError) as exc:
        prepare_error = str(exc)
        print(json.dumps({"oracle_preparation_error":prepare_error}), flush=True)
    records = []
    for count in manifest["particle_counts"]:
        for repetition in range(manifest["repetitions"]):
            folder = output / f"n{count}-rep{repetition + 1}"
            folder.mkdir()
            order = ["candidate", "fortran"] if repetition % 2 == 0 else ["fortran", "candidate"]
            for engine in order:
                if engine == "candidate" and binary is not None:
                    record = candidate_run(binary, manifest_path, manifest_hash, manifest, count, folder, environment)
                elif engine == "fortran" and prepared is not None:
                    record = fortran_run(prepared, args.checkout.resolve(), count, folder)
                else:
                    record = {"regime":"canonical-production" if engine == "candidate" else "pinned-11.1-fortran",
                              "particles":count,"state":"BLOCKED", "error":prepare_error if engine == "fortran" else build["artifact_error"]}
                record.update(repetition=repetition + 1, cache_label="first-process" if repetition == 0 else "repeated-process")
                records.append(record)
                write(folder / f"{engine}-run.json", record)
                print(json.dumps({k:record[k] for k in ["regime","particles","repetition","state"]}), flush=True)
    aggregates = aggregate(records, manifest["particle_counts"])
    if (require_candidate(manifest) != revision
            or sha(manifest_path) != manifest_hash
            or sha(REPO / manifest["fortran"]["reference_manifest"]) != provenance["reference_manifest_sha256"]
            or (binary is not None and sha(binary) != provenance["binary_sha256"])):
        raise ValueError("campaign source, manifest or executable changed; retained runs are invalid")
    historical_series_intact()
    oracle_reports = ({count: value["input_equivalence"] for count, value in prepared["inputs"].items()}
                      if prepared else None)
    report = {"schema":REPORT_SCHEMA, "provenance":provenance,
        "series":manifest["series"],"scientific_verdict":NOT_COMPARABLE, "speedup":None,
        "input_provenance":provenance_audit,
        "input_equivalence":benchmark_pair_equivalence(oracle_reports),
        "blockers":manifest["blockers"], "oracle_preparation_error":prepare_error,
        "hardware_evidence":hardware_evidence(records),
        "aggregates":aggregates,"runs":records,
        "state":"PASS" if all(r["state"] == "PASS" for r in records) else "FAIL",
        "limitations":["No paired scientific comparison or full FLEXPART parity verdict.",
            "GPU strict per-step readback/profile timings include synchronization and auditing.",
            "GPU warm measurement follows >=3 s same-driver warmup and continues its trajectories; Fortran repetitions restart from release.",
            "Cold refers to fresh process/device, not flushed OS/disk/driver caches.",
            "Fortran model wall includes ingestion/output; Docker wrapper and decoder separate.",
            "No isolated transport timer, GPU timestamp, measured VRAM peak or Fortran particle-step counter."]}
    reject_claims(report)
    write(output / "report.json", report)
    (output / "report.md").write_text(render_markdown(report, revision, manifest), encoding="utf-8")
    print(json.dumps({"state":report["state"],"hardware_evidence":report["hardware_evidence"],
                      "scientific_verdict":NOT_COMPARABLE,"report":str(output / "report.json")}))
    return 0 if report["state"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
