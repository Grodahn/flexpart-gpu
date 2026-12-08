#!/usr/bin/env python3
"""Decode the #280 original-only diagnostic using the #51/#52/#53 contracts."""

import argparse
import json
import math
from pathlib import Path
import shutil
import sys

from netCDF4 import Dataset

import stage_m1_wind_decision as stage

ROOT = stage.audit.REPO
sys.path.insert(0, str(ROOT / "scripts"))
from provenance import run_provenance as provenance

TIMES = (0, 900, 1800, 2700)
PARTICLES = range(1, 17)
STAGES = ("current_pbl", "predictor_raw_pbl", "endpoint", "corrector_raw", "final")
NATIVE_PARTICLES = "partoutput_19941023233000_init.nc"


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def json_bytes(value):
    return (json.dumps(value, indent=2, allow_nan=False) + "\n").encode()


def trace(directory):
    raw = b"".join(line[len(b"M1_TRACE "):] + b"\n"
                   for line in (directory / "gdb.log").read_bytes().splitlines()
                   if line.startswith(b"M1_TRACE "))
    rows = {}
    for line in raw.splitlines():
        row = json.loads(line)
        key = row["itime"], row["ipart"], row["stage"]
        require(key not in rows, f"duplicate row: {key}")
        rows[key] = row
    return raw, rows


def check_trace(rows, times, particles):
    require(set(rows) == {(t, p, s) for t in times for p in particles for s in STAGES},
            "trace stage, time or particle coverage is incomplete")
    for t in times:
        members = [-9000, 1800] if t < 1800 else [1800, 12600]
        for p in particles:
            current, predictor, endpoint, corrector, final = (rows[t, p, s] for s in STAGES)
            height = current["pbl"]["h"]
            require(current["position"]["z"] <= height
                    and height == max(map(max, current["hmix_corners_m"])), "invalid PBL branch")
            require(current["grid"] == endpoint["grid"] == 0
                    and current["member_times_s"] == endpoint["member_times_s"] == members
                    and endpoint["sample_time_s"] == t + 900, "invalid grid/time bracket")
            raw_z = predictor["position"]["z"]
            corrected_z = corrector["position"]["z"]
            require(endpoint["position"]["z"] == (min(height, -raw_z) if raw_z < 0 else raw_z)
                    and final["position"]["z"] == (min(height, -corrected_z)
                                                    if corrected_z < 0 else corrected_z)
                    and final["nstop"] is False, "invalid lower boundary or stop state")


def native_particles(directory):
    with Dataset(directory / "output" / NATIVE_PARTICLES) as ds:
        require(ds["time"].units == "seconds since 1994-10-23 23:30"
                and ds["time"][:].tolist() == [1800, 3600]
                and ds["particle"][:].tolist() == list(PARTICLES), "native particle/time identity")
        result = {}
        for name, units in (("lon", "degrees_east"), ("lat", "degrees_north"),
                            ("z", "meters"), ("m001", "kg")):
            var = ds[name]
            values = var[:]
            require(var.units == units and var.dimensions == ("particle", "time")
                    and not values.mask.any(), f"invalid native {name} field")
            result[name] = values.tolist()
        return result


def emit(run, reader_dir, output):
    receipt = json.loads((ROOT / "fixtures/etex/m1-oracle-preflight-v1.json").read_bytes())
    case = provenance.case_manifest_identity(ROOT / receipt["case_path"])
    case["manifest_path"] = receipt["case_path"]
    require(case["case_manifest_sha256"] == receipt["case_sha256"], "case bytes changed")
    revision = receipt["pinned_reference"]["commit"]
    for marker in ("checkout-before.txt", "checkout-after.txt"):
        require((run / marker).read_text().strip() == revision, "original revision changed")
    source_blobs = {}
    for line in (run / "source-blobs.txt").read_text().splitlines():
        metadata, name = line.split("\t", 1)
        source_blobs[name] = metadata.split()[2]
    for name, digest in receipt["pinned_reference"]["source_git_blobs"].items():
        require(source_blobs.get(name) == digest, f"original source blob changed: {name}")
    for mode in ("frozen", "trace", "ground"):
        directory = run / mode
        require((directory / "exit-code.txt").read_text().strip() == "0", f"{mode} did not exit 0")
        require(json.loads((run / f"{mode}-equivalence.json").read_bytes())["verdict"]
                == stage.audit.VERDICT_NOT_DEMONSTRATED, f"unexpected #52 verdict for {mode}")
        for line in (directory / "staged.sha256").read_text().splitlines():
            digest, name = line.split(maxsplit=1)
            require(provenance.digest(directory / name) == digest, f"staged bytes changed: {name}")
        for name, digest in receipt["staged_options_sha256"].items():
            require(provenance.digest(directory / "options" / name) == digest,
                    f"#277 staged bytes changed: {name}")

    frozen_raw, rows = trace(run / "trace")
    check_trace(rows, TIMES, PARTICLES)
    ground_raw, ground = trace(run / "ground")
    check_trace(ground, (0,), range(1, 4))
    ground_cases = []
    for p, expected in enumerate(((0, 0, 10, 10, 10), (-0.03125, -0.03125, -18.125, 18.125, 18.125),
                                  (0, -0.03125, 10, 10, 4.0625)), 1):
        a, b, c, _, e = (ground[0, p, s] for s in STAGES)
        observed = (a["applied_wind_m_s"][2], c["applied_wind_m_s"][2],
                    b["position"]["z"], c["position"]["z"], e["position"]["z"])
        require(observed == expected, f"ground control {p} did not hit intended path")
        ground_cases.append(observed)
    require(all(row["sampled_wind_m_s"] == row["applied_wind_m_s"] for row in rows.values()
                if "sampled_wind_m_s" in row), "frozen wind changed by diagnostics")
    native = native_particles(run / "frozen")
    require(native_particles(run / "trace") == native, "debugger changed native particle output")
    require(all(record == [1, 1] for record in native["m001"]), "native mass differs from preregistration")
    pred_min = min(r["position"]["z"] for r in rows.values() if r["stage"] == STAGES[1])
    corr_min = min(r["position"]["z"] for r in rows.values() if r["stage"] == STAGES[3])
    for t in TIMES:
        for s in STAGES:
            sample = rows[t, 1, s]
            require(all({**rows[t, p, s], "ipart": 1} == sample for p in PARTICLES),
                    "point-release lanes differ")
    for index, t in enumerate((900, 2700)):
        pos = rows[t, 1, "final"]["position"]
        expected = (-8 + pos["xlon"] / 4, 43 + pos["ylat"] / 4, pos["z"])
        require(all(math.isclose(native[v][0][index], n, abs_tol=4e-6, rel_tol=0)
                    for v, n in zip(("lon", "lat", "z"), expected)), "trace/native decode mismatch")

    output.mkdir()
    for name in ("source.sha256", "source-blobs.txt", "toolchain.txt"):
        shutil.copyfile(run / name, output / name)
    (output / "frozen-trace.txt").write_bytes(frozen_raw)
    (output / "ground-trace.txt").write_bytes(ground_raw)
    shutil.copyfile(run / "trace" / "output" / NATIVE_PARTICLES, output / NATIVE_PARTICLES)
    (output / "native-particles.json").write_bytes(json_bytes(native))
    states = {
        "original_frozen_execution": "PASS",
        "original_pbl_branch_and_two_wind_stages": "PASS",
        "original_frozen_no_ground_crossing": "PASS" if min(pred_min, corr_min) > 0 else "FAIL",
        "original_controlled_ground_behaviors": "PASS",
        "paired_trajectory": "BLOCKED",
        "input_equivalence": stage.audit.VERDICT_NOT_DEMONSTRATED,
    }
    (output / "decision.json").write_bytes(json_bytes(dict(
        checks=states, route="C", predictor_min_m_agl=pred_min, corrector_min_m_agl=corr_min,
        ground_columns=["w0_m_s", "w1_m_s", "predictor_raw_m", "predictor_query_m", "final_m"],
        ground_controls=ground_cases, frozen_particle_steps=len(TIMES) * len(PARTICLES),
        frozen_summary=[[rows[t, 1, s] for s in STAGES] for t in TIMES],
    )))
    make_manifest(run, reader_dir, output, receipt, case, revision)
    require(states["original_frozen_no_ground_crossing"] == "PASS", "ground activation changed")


def make_manifest(run, reader_dir, output, receipt, case, revision):
    executable_hash = provenance.digest(run / "build" / "FLEXPART")
    require(executable_hash == (run / "executable.sha256").read_text().split()[0],
            "executed binary hash changed")
    oracle_profile = {"id": provenance.ORACLE_PROFILE_ID, "version": provenance.ORACLE_PROFILE_VERSION}
    runtime = "single-thread Linux gfortran, observed with GDB for trace and ground modes"
    inputs = {f"meteo/{stamp}/complete.grib": dig
              for stamp, files in receipt["original_reader_members"].items()
              for dig in [provenance.digest(reader_dir / stamp / "complete.grib")]
              if dig == files["complete.grib"]}
    require(len(inputs) == len(receipt["original_reader_members"]), "ERA5 member hash changed")
    for name in ("source.sha256", "source-blobs.txt", "toolchain.txt"):
        inputs[name] = provenance.digest(output / name)
    for name in ("stage_m1_wind_decision.py", "trace_m1_wind_decision.gdb.py",
                 "replay_m1_wind_decision.sh", "report_m1_wind_decision.py"):
        script = ROOT / "scripts/corpus" / name
        inputs[f"scripts/corpus/{name}"] = provenance.hash_bytes(
            script.read_text(encoding="utf-8").encode())
    executions = []
    for mode in ("frozen", "trace", "ground"):
        folder = run / mode
        consumed = {f"{mode}/{p.relative_to(folder).as_posix()}": provenance.digest(p)
                    for p in folder.joinpath("options").rglob("*") if p.is_file()}
        consumed.update({f"{mode}/{name}": provenance.digest(folder / name)
                         for name in ("pathnames", "AVAILABLE")})
        produced = {f"{mode}/{p.relative_to(folder).as_posix()}": provenance.digest(p)
                    for p in folder.joinpath("output").rglob("*") if p.is_file()}
        names = ["exit-code.txt", "stdout.log", "stderr.log"]
        if mode != "frozen":
            names.append("gdb.log")
        produced.update({f"{mode}/{name}": provenance.digest(folder / name) for name in names})
        if mode == "trace":
            for name in ("frozen-trace.txt", NATIVE_PARTICLES, "native-particles.json", "decision.json"):
                produced[name] = provenance.digest(output / name)
        if mode == "ground":
            produced["ground-trace.txt"] = provenance.digest(output / "ground-trace.txt")
        executions.append(provenance.build_execution_record(
            role="oracle" if mode != "ground" else "validation", case=case,
            realization={"mode": mode}, oracle_kind=provenance.ORACLE_PRISTINE,
            oracle_revision=revision, oracle_executable_sha256=executable_hash,
            oracle_profile=oracle_profile, cpu_runtime=runtime,
            inputs_sha256={**inputs, **consumed}, outputs_sha256=produced,
        ))
    manifest = provenance.create_run_manifest(
        cases=[case], candidate={}, oracle={
            "kind": provenance.ORACLE_PRISTINE, "pinned_commit": revision, "worktree_dirty": False,
            "executable_sha256": executable_hash, "execution_profile": oracle_profile,
        }, runtime={"cpu_runtime": runtime}, executions=executions,
        notes=["Original-only. Ground control overrides W in debugger; it is validation only.",
               "Script hashes normalize checkout line endings to LF."],
    )
    provenance.verify_manifest_integrity(manifest)
    provenance.write_run_manifest(manifest, output / "run-manifest.json")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("reader_dir", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    emit(args.run, args.reader_dir, args.output)
