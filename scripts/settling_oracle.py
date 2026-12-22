#!/usr/bin/env python3
"""Recipe and audit of the direct FLEXPART 11.2 settling vectors (#35, #322).

``oracle/settling_routine_11_2.f90`` calls the original ``get_settling`` for the
canonical vectors; ``oracle/settling_sampling_probe.f90`` observes which column
and memory slot that routine samples. The technical gate links both against the
verified original build and requires the committed raw outputs byte for byte
(``gate_oracle.py``, group ``settling``). This audit re-checks the committed
vectors, decoding, identities and receipt below fixtures/settling/.

Usage: python scripts/settling_oracle.py
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import sys

import probe_receipt as probe
from oracle_reference import release_pin

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = PROJECT_ROOT / "fixtures" / "settling"
HARNESS = PROJECT_ROOT / "oracle" / "settling_routine_11_2.f90"
SAMPLING_HARNESS = PROJECT_ROOT / "oracle" / "settling_sampling_probe.f90"
FAMILY = "PHYS-SETTLING-035"
ORACLE_IMPLEMENTATION = "FLEXPART-11.2 settling_mod::get_settling (sphere)"
ORACLE_SCHEMA = {"id": "flexpart-gpu.settling-oracle", "version": 1}
SEMANTICS_SCHEMA = {"id": "flexpart-gpu.settling-sampling-semantics", "version": 1}
NAMES = {
    "canonical": "canonical-vectors-v2.json",
    "oracle": "oracle-v2.json",
    "raw": "oracle-output-v2.txt",
    "sampling_raw": "sampling-probe-v2.txt",
    "sampling": "sampling-semantics-v2.json",
    "receipt": "oracle-v2-run-manifest.json",
    "reproducibility": "oracle-v2-reproducibility.json",
}
PROBE_POSITIONS = [(0.6, 0.4), (0.4, 0.6), (0.2, 0.2), (0.8, 0.8)]
PINNED_SOURCE_FILES = ("settling_mod.f90", "drydepo_mod.f90", "par_mod.f90", "readoptions_mod.f90")

# Canonical vectors spanning the declared #35 valid domain and regime
# boundaries (Cunningham slip below ~1 um, Stokes/Clift-Gauvin Re=0.02
# transition near 20-30 um, inertial settling above 50 um, plus
# temperature/air-density dependence and per-species density variations).
CANONICAL_VECTORS = [
    {"id": "SETTLE-001", "species": "AERO-01-fine", "diameter_um": 0.1, "density_kg_m3": 1000.0, "temperature_k": 293.15, "air_density_kg_m3": 1.2},
    {"id": "SETTLE-002", "species": "AERO-01-fine", "diameter_um": 0.5, "density_kg_m3": 1000.0, "temperature_k": 293.15, "air_density_kg_m3": 1.2},
    {"id": "SETTLE-003", "species": "AERO-02-std", "diameter_um": 1.0, "density_kg_m3": 1000.0, "temperature_k": 273.15, "air_density_kg_m3": 1.3},
    {"id": "SETTLE-004", "species": "AERO-03-dense", "diameter_um": 1.0, "density_kg_m3": 2000.0, "temperature_k": 273.15, "air_density_kg_m3": 1.3},
    {"id": "SETTLE-005", "species": "AERO-04-mid", "diameter_um": 5.0, "density_kg_m3": 1500.0, "temperature_k": 293.15, "air_density_kg_m3": 1.2},
    {"id": "SETTLE-006", "species": "AERO-02-std", "diameter_um": 10.0, "density_kg_m3": 1000.0, "temperature_k": 293.15, "air_density_kg_m3": 1.2},
    {"id": "SETTLE-007", "species": "AERO-05-cold-dense", "diameter_um": 10.0, "density_kg_m3": 2500.0, "temperature_k": 250.0, "air_density_kg_m3": 0.9},
    {"id": "SETTLE-008", "species": "AERO-02-std", "diameter_um": 20.0, "density_kg_m3": 1000.0, "temperature_k": 293.15, "air_density_kg_m3": 1.2},
    {"id": "SETTLE-009", "species": "AERO-02-std", "diameter_um": 30.0, "density_kg_m3": 1000.0, "temperature_k": 293.15, "air_density_kg_m3": 1.2},
    {"id": "SETTLE-010", "species": "AERO-06-coarse", "diameter_um": 50.0, "density_kg_m3": 1000.0, "temperature_k": 293.15, "air_density_kg_m3": 1.2},
    {"id": "SETTLE-011", "species": "AERO-06-coarse", "diameter_um": 100.0, "density_kg_m3": 1000.0, "temperature_k": 293.15, "air_density_kg_m3": 1.2},
    {"id": "SETTLE-012", "species": "AERO-07-thin-cold", "diameter_um": 10.0, "density_kg_m3": 1000.0, "temperature_k": 230.0, "air_density_kg_m3": 0.6},
    {"id": "SETTLE-013", "species": "AERO-08-light", "diameter_um": 5.0, "density_kg_m3": 800.0, "temperature_k": 300.0, "air_density_kg_m3": 1.0},
    {"id": "SETTLE-014", "species": "AERO-09-coarse-dense", "diameter_um": 50.0, "density_kg_m3": 2000.0, "temperature_k": 280.0, "air_density_kg_m3": 1.1},
]
# All corners exercise simultaneous extremes, rather than untested bounds.
for diameter in (0.1, 100.0):
    for density in (500.0, 3000.0):
        for temperature in (200.0, 320.0):
            for air_density in (0.4, 1.6):
                CANONICAL_VECTORS.append({
                    "id": f"SETTLE-{len(CANONICAL_VECTORS) + 1:03}",
                    "species": f"corner-{diameter}-{density}",
                    "diameter_um": diameter, "density_kg_m3": density,
                    "temperature_k": temperature, "air_density_kg_m3": air_density,
                })
# Tight bracket around the initial Re=0.02 switch at standard air conditions.
for diameter in (21.60, 21.62):
    CANONICAL_VECTORS.append({
        "id": f"SETTLE-{len(CANONICAL_VECTORS) + 1:03}", "species": "transition",
        "diameter_um": diameter, "density_kg_m3": 1000.0,
        "temperature_k": 293.15, "air_density_kg_m3": 1.2,
    })
# Same compiler flags as the frozen #35 driver; the original objects come
# from the qualified cache unchanged.
RECIPE = r"""
flags=(-O3 -march=x86-64 -fopenmp -mcmodel=large -I"$ORACLE_BUILD")
objects=("$ORACLE_BUILD"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
libs=(-L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu -leccodes -leccodes_f90 -lm -lnetcdff)
mkdir -p modules
gfortran "${flags[@]}" -Jmodules "$REPOSITORY/oracle/settling_routine_11_2.f90" "${objects[@]}" "${libs[@]}" -o settling_routine_11_2
gfortran "${flags[@]}" -Jmodules "$REPOSITORY/oracle/settling_sampling_probe.f90" "${objects[@]}" "${libs[@]}" -o settling_sampling_probe
for binary in settling_routine_11_2 settling_sampling_probe; do
  nm "$binary" > "$binary.nm"
  grep -q '__settling_mod_MOD_get_settling' "$binary.nm"
  grep -q '__drydepo_mod_MOD_part0' "$binary.nm"
done
gfortran --version | sed -n 1p > compiler.txt
(cd "$ORACLE_BUILD" && sha256sum !(FLEXPART).o) > linked-objects.txt
./settling_routine_11_2 inputs.txt outputs.txt
./settling_sampling_probe sampling.txt
"""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pinned_revision() -> str:
    return release_pin(root=PROJECT_ROOT).pinned_commit


def input_bytes() -> bytes:
    return "".join(
        f"{v['id']} {v['diameter_um']} {v['density_kg_m3']} "
        f"{v['temperature_k']} {v['air_density_kg_m3']}\n" for v in CANONICAL_VECTORS
    ).encode()


def decode_outputs(data: bytes, vectors: list[dict]) -> dict[str, float]:
    outputs = {}
    for line in data.decode("utf-8").splitlines():
        parts = line.split()
        if len(parts) != 2 or parts[0] in outputs:
            raise ValueError("malformed or duplicate oracle output row")
        value = float(parts[1])
        if not math.isfinite(value) or value >= 0:
            raise ValueError("oracle velocity must be finite and downward")
        outputs[parts[0]] = value
    if set(outputs) != {v["id"] for v in vectors}:
        raise ValueError("oracle output ids do not exactly cover canonical vectors")
    return outputs


def canonical_document() -> dict:
    """Define the input units, supported domain and finite oracle coverage."""
    return {
        "schema": {"id": "flexpart-gpu.settling-canonical-vectors", "version": 1},
        "pinned_flexpart_revision": pinned_revision(),
        "units": {
            "diameter_um": "micrometre",
            "particle_density_kg_m3": "kilogram_per_cubic_metre",
            "temperature_k": "kelvin",
            "air_density_kg_m3": "kilogram_per_cubic_metre",
            "settling_velocity_m_s": "metre_per_second (negative, downward)",
        },
        "valid_domain": {
            "diameter_um": [0.1, 100.0],
            "particle_density_kg_m3": [500.0, 3000.0],
            "temperature_k": [200.0, 320.0],
            "air_density_kg_m3": [0.4, 1.6],
        },
        "vectors": CANONICAL_VECTORS,
    }


def canonical_bytes() -> bytes:
    return json.dumps(canonical_document(), indent=2, sort_keys=True).encode()


def decode_sampling(data: bytes) -> dict:
    """Identify each sampled column/slot by exact equality with a REF velocity."""
    lines = data.decode("utf-8").splitlines()
    probe.require(bool(lines) and lines[0] == "FLEXPART_SETTLING_SAMPLING_PROBE_V1", "incorrect probe header")
    references: dict[tuple[int, int, int], float] = {}
    observations = []
    for line in lines[1:]:
        fields = line.split()
        probe.require(len(fields) == 5 and fields[0] in ("REF", "OBS"), "malformed probe row")
        value = float(fields[4])
        probe.require(math.isfinite(value) and value < 0, "probe velocity must be finite and downward")
        if fields[0] == "REF":
            key = (int(fields[1]), int(fields[2]), int(fields[3]))
            probe.require(key not in references, "duplicate REF state")
            references[key] = value
        else:
            observations.append((float(fields[1]), float(fields[2]), int(fields[3]), value))
    probe.require(set(references) == {(i, j, s) for i in (0, 1) for j in (0, 1) for s in (1, 2)},
                  "incomplete REF coverage")
    probe.require(len(set(references.values())) == len(references), "REF states are not distinguishable")
    probe.require([(x, y, m) for x, y, m, _ in observations]
                  == [(x, y, m) for m in (1, 2) for x, y in PROBE_POSITIONS], "incomplete OBS coverage")
    by_value = {value: key for key, value in references.items()}
    rows = []
    for x, y, pointer, value in observations:
        probe.require(value in by_value, f"OBS at ({x}, {y}, memind={pointer}) matches no single state")
        i, j, slot = by_value[value]
        rows.append({"xt_cells": x, "yt_cells": y, "memind_1": pointer,
                     "sampled_column": [i, j], "sampled_memory_slot": slot,
                     "settling_velocity_m_s": value})
    nearest = all(row["sampled_column"] == [round(row["xt_cells"]), round(row["yt_cells"])] for row in rows)
    southwest = all(row["sampled_column"] == [int(row["xt_cells"]), int(row["yt_cells"])] for row in rows)
    slot = all(row["sampled_memory_slot"] == row["memind_1"] for row in rows)
    return {
        "schema": SEMANTICS_SCHEMA,
        "pinned_revision": pinned_revision(),
        "harness": "oracle/settling_sampling_probe.f90",
        "raw_output": f"fixtures/settling/{NAMES['sampling_raw']}",
        "observations": rows,
        "conclusion": {
            "horizontal_sampling": "nearest_column" if nearest else ("south_west_column" if southwest else "other"),
            "memory_slot": "memind_1" if slot else "other",
            "vertical": "linear between the two bracketing levels (not exercised: zt at the lower level)",
        },
    }


def oracle_document(raw: bytes, provenance: dict) -> dict:
    decoded = decode_outputs(raw, CANONICAL_VECTORS)
    return {
        "schema": ORACLE_SCHEMA,
        "pinned_implementation": ORACLE_IMPLEMENTATION,
        "pinned_revision": pinned_revision(),
        "harness": "oracle/settling_routine_11_2.f90",
        "harness_sha256": probe.text_sha256(HARNESS),
        "provenance": provenance,
        "raw_output": f"fixtures/settling/{NAMES['raw']}",
        "executable_sha256": provenance["executable_sha256"],
        "canonical_sha256": sha256_bytes(canonical_bytes()),
        "output_sha256": sha256_bytes(raw),
        "values": [{"id": v["id"], "settling_velocity_m_s": decoded[v["id"]]}
                   for v in CANONICAL_VECTORS],
    }


def audit() -> None:
    """Fail closed on stale vectors, drivers, raw output, decoding or receipt."""
    paths = {key: FIXTURE_DIR / name for key, name in NAMES.items()}
    probe.require(paths["canonical"].read_bytes() == canonical_bytes(), "canonical vectors differ")
    oracle = json.loads(paths["oracle"].read_bytes())
    raw = paths["raw"].read_bytes()
    provenance = oracle["provenance"]
    probe.require(oracle == oracle_document(raw, provenance), "decoded oracle differs from its raw output")
    probe.require(provenance["pinned_commit"] == pinned_revision(), "oracle is not bound to the pin")
    probe.require(provenance["input_sha256"] == sha256_bytes(input_bytes()), "stale inputs")
    probe.require(provenance["recipe_sha256"] == sha256_bytes(RECIPE.encode()), "stale recipe")
    probe.require(set(provenance["source_files_sha256"]) == set(PINNED_SOURCE_FILES),
                  "missing pinned source identities")
    probe.require(re.fullmatch(r"sha256:[0-9a-f]{64}", provenance["docker_image_id"]) is not None,
                  "missing image identity")
    semantics = json.loads(paths["sampling"].read_bytes())
    probe.require(semantics == decode_sampling(paths["sampling_raw"].read_bytes()),
                  "decoded sampling semantics differ from the raw probe")
    reproducibility = json.loads(paths["reproducibility"].read_bytes())
    probe.require(reproducibility["state"] == "PASS"
                  and reproducibility["raw_output_sha256"] == sha256_bytes(raw)
                  and [r["build_origin"] for r in reproducibility["runs"]] == ["cache", "fresh"],
                  "missing independent-build reproducibility record")
    probe.verify(paths["receipt"], family=FAMILY, files={
        "case.json": paths["canonical"], "settling_routine_11_2.f90": HARNESS,
        "settling_sampling_probe.f90": SAMPLING_HARNESS,
        **{NAMES[key]: paths[key] for key in ("raw", "sampling_raw", "oracle", "sampling", "reproducibility")},
    })


def main() -> int:
    try:
        audit()
    except (ValueError, KeyError, OSError) as error:
        print(json.dumps({"state": "FAIL", "error": str(error)}))
        return 1
    print(json.dumps({"state": "PASS", "audit": "settling oracle (FLEXPART 11.2)"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
