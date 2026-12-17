#!/usr/bin/env python3
"""Regenerate the settling routine oracle against FLEXPART 11.2 (#322, package 322-B).

Successor of the #35 11.1 fixtures, which stay immutable and replayable with
``generate_settling_oracle.py``. The same canonical vectors are executed by
``oracle/settling_routine_11_2.f90`` linked to the unmodified objects of the
qualified #318 11.2 build cache. ``oracle/settling_sampling_probe.f90``
observes which column and memory slot the 11.2 routine samples.

Written artifacts (all under fixtures/settling/):

- canonical-vectors-v2.json: the unchanged #35 vectors bound to 11.2;
- oracle-output-v2.txt / oracle-v2.json: raw and decoded 11.2 velocities;
- sampling-probe-v2.txt / sampling-semantics-v2.json: raw and decoded probe;
- oracle-v2-run-manifest.json: #53 oracle-only receipt;
- oracle-v2-reproducibility.json: byte-identical repeat on an independent
  fresh build of the same pinned release.

Usage:
    python scripts/generate_settling_oracle_v2.py            # generate + repeat
    python scripts/generate_settling_oracle_v2.py --audit    # offline audit
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import uuid
from pathlib import Path

import generate_settling_oracle as legacy
import oracle_release_probe as probe
from oracle_reference import resolve_reference

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = PROJECT_ROOT / "fixtures" / "settling"
HARNESS = PROJECT_ROOT / "oracle" / "settling_routine_11_2.f90"
SAMPLING_HARNESS = PROJECT_ROOT / "oracle" / "settling_sampling_probe.f90"
FAMILY = "PHYS-SETTLING-035"
ORACLE_IMPLEMENTATION = "FLEXPART-11.2 settling_mod::get_settling (sphere)"
ORACLE_SCHEMA = {"id": "flexpart-gpu.settling-oracle", "version": 1}
SEMANTICS_SCHEMA = {"id": "flexpart-gpu.settling-sampling-semantics", "version": 1}
REPRODUCIBILITY_SCHEMA = {"id": "flexpart-gpu.settling-oracle-reproducibility", "version": 1}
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


def target_revision() -> str:
    return resolve_reference("target", root=PROJECT_ROOT).pinned_commit


def input_bytes() -> bytes:
    return "".join(
        f"{v['id']} {v['diameter_um']} {v['density_kg_m3']} "
        f"{v['temperature_k']} {v['air_density_kg_m3']}\n" for v in legacy.CANONICAL_VECTORS
    ).encode()


def canonical_document() -> dict:
    """The unchanged #35 vectors, units and domain, bound to the 11.2 revision."""
    document = legacy.canonical_document()
    document["pinned_flexpart_revision"] = target_revision()
    return document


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
        "pinned_revision": target_revision(),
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
    decoded = legacy.decode_outputs(raw, legacy.CANONICAL_VECTORS)
    return {
        "schema": ORACLE_SCHEMA,
        "pinned_implementation": ORACLE_IMPLEMENTATION,
        "pinned_revision": target_revision(),
        "harness": "oracle/settling_routine_11_2.f90",
        "harness_sha256": probe.text_sha256(HARNESS),
        "provenance": provenance,
        "raw_output": f"fixtures/settling/{NAMES['raw']}",
        "executable_sha256": provenance["executable_sha256"],
        "canonical_sha256": legacy.sha256_bytes(canonical_bytes()),
        "output_sha256": legacy.sha256_bytes(raw),
        "values": [{"id": v["id"], "settling_velocity_m_s": decoded[v["id"]]}
                   for v in legacy.CANONICAL_VECTORS],
    }


def execute(build: probe.QualifiedBuild, run: Path) -> dict:
    """Link and run both drivers on one build; return raw bytes and identities."""
    run.mkdir(parents=True)
    (run / "inputs.txt").write_bytes(input_bytes())
    probe.run_probe(build, run, RECIPE)
    objects = {}
    for line in (run / "linked-objects.txt").read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        objects[name] = digest
    probe.require(all(build.artifacts_sha256.get(name) == digest for name, digest in objects.items()),
                  "linked objects differ from the qualified build receipt")
    for name in ("settling_mod.o", "drydepo_mod.o", "par_mod.o", "erf_mod.o", "com_mod.o"):
        probe.require(name in objects, f"missing linked original object: {name}")
    return {
        "raw": (run / "outputs.txt").read_bytes(),
        "sampling": (run / "sampling.txt").read_bytes(),
        "executable_sha256": legacy.sha256_file(run / "settling_routine_11_2"),
        "sampling_executable_sha256": legacy.sha256_file(run / "settling_sampling_probe"),
        "compiler": (run / "compiler.txt").read_text().strip(),
        "linked_objects_sha256": objects,
    }


def provenance_record(build: probe.QualifiedBuild, result: dict) -> dict:
    record = build.provenance()
    record.pop("artifacts_sha256")
    record.update({
        "compiler": result["compiler"],
        "driver_flags": ["-O3", "-march=x86-64", "-fopenmp", "-mcmodel=large"],
        "linked_objects_sha256": result["linked_objects_sha256"],
        "executable_sha256": result["executable_sha256"],
        "sampling_executable_sha256": result["sampling_executable_sha256"],
        "input_sha256": legacy.sha256_bytes(input_bytes()),
        "recipe_sha256": legacy.sha256_bytes(RECIPE.encode()),
        "source_files_sha256": {name: probe.text_sha256(build.checkout / "src" / name)
                                for name in legacy.PINNED_SOURCE_FILES},
    })
    return record


def generate() -> int:
    for name in NAMES.values():
        probe.require(not (FIXTURE_DIR / name).exists(), f"v2 artifact already exists: {name}; use --audit")
    build = probe.qualified_build(PROJECT_ROOT)
    scratch = PROJECT_ROOT / "target" / "oracle-11.2" / "settling" / uuid.uuid4().hex[:12]
    first = execute(build, scratch / "cache-build")
    fresh = probe.fresh_build(build, scratch / "fresh-build")
    second = execute(fresh, scratch / "fresh-run")
    probe.require(first["raw"] == second["raw"] and first["sampling"] == second["sampling"],
                  "independent fresh build did not reproduce the raw outputs")
    probe.require(first["executable_sha256"] == second["executable_sha256"],
                  "independent fresh build linked another probe executable")
    paths = {key: FIXTURE_DIR / name for key, name in NAMES.items()}
    paths["canonical"].write_bytes(canonical_bytes())
    paths["raw"].write_bytes(first["raw"])
    paths["sampling_raw"].write_bytes(first["sampling"])
    oracle = oracle_document(first["raw"], provenance_record(build, first))
    paths["oracle"].write_bytes(json.dumps(oracle, indent=2, sort_keys=True).encode())
    paths["sampling"].write_bytes(json.dumps(decode_sampling(first["sampling"]), indent=2, sort_keys=True).encode())
    paths["reproducibility"].write_bytes(json.dumps({
        "schema": REPRODUCIBILITY_SCHEMA, "state": "PASS",
        "comparison": "exact raw bytes of both drivers; cache build versus independent fresh build",
        "raw_output_sha256": legacy.sha256_bytes(first["raw"]),
        "sampling_output_sha256": legacy.sha256_bytes(first["sampling"]),
        "runs": [{"build_origin": build.origin, "provenance": provenance_record(build, first)},
                 {"build_origin": fresh.origin, "provenance": provenance_record(fresh, second)}],
    }, indent=2, sort_keys=True).encode())
    probe.write_receipt(
        build, family=FAMILY, case_document=paths["canonical"],
        inputs={"inputs.txt": scratch / "cache-build/inputs.txt", "settling_routine_11_2.f90": HARNESS,
                "settling_sampling_probe.f90": SAMPLING_HARNESS,
                "generate_settling_oracle_v2.py": Path(__file__)},
        outputs={NAMES["raw"]: paths["raw"], NAMES["sampling_raw"]: paths["sampling_raw"],
                 NAMES["oracle"]: paths["oracle"], NAMES["sampling"]: paths["sampling"],
                 NAMES["reproducibility"]: paths["reproducibility"]},
        probe_executable=scratch / "cache-build/settling_routine_11_2", destination=paths["receipt"],
        notes=["Successor of fixtures/settling/oracle-v1.json (11.1, immutable)."])
    audit()
    print(json.dumps({"state": "GENERATED", "vectors": len(legacy.CANONICAL_VECTORS),
                      "scratch": str(scratch), "receipt": str(paths["receipt"])}))
    return 0


def audit() -> None:
    """Fail closed on stale vectors, drivers, raw output, decoding or receipt."""
    paths = {key: FIXTURE_DIR / name for key, name in NAMES.items()}
    probe.require(paths["canonical"].read_bytes() == canonical_bytes(), "canonical v2 vectors differ")
    oracle = json.loads(paths["oracle"].read_bytes())
    raw = paths["raw"].read_bytes()
    provenance = oracle["provenance"]
    probe.require(oracle == oracle_document(raw, provenance), "decoded v2 oracle differs from its raw output")
    probe.require(provenance["pinned_commit"] == target_revision(), "v2 oracle is not bound to the target")
    probe.require(provenance["input_sha256"] == legacy.sha256_bytes(input_bytes()), "stale v2 inputs")
    probe.require(provenance["recipe_sha256"] == legacy.sha256_bytes(RECIPE.encode()), "stale v2 recipe")
    probe.require(set(provenance["source_files_sha256"]) == set(legacy.PINNED_SOURCE_FILES),
                  "missing pinned source identities")
    probe.require(re.fullmatch(r"sha256:[0-9a-f]{64}", provenance["docker_image_id"]) is not None,
                  "missing image identity")
    semantics = json.loads(paths["sampling"].read_bytes())
    probe.require(semantics == decode_sampling(paths["sampling_raw"].read_bytes()),
                  "decoded sampling semantics differ from the raw probe")
    reproducibility = json.loads(paths["reproducibility"].read_bytes())
    probe.require(reproducibility["state"] == "PASS"
                  and reproducibility["raw_output_sha256"] == legacy.sha256_bytes(raw)
                  and [r["build_origin"] for r in reproducibility["runs"]] == ["cache", "fresh"],
                  "missing independent-build reproducibility record")
    probe.verify_receipt(paths["receipt"], family=FAMILY, files={
        "case.json": paths["canonical"], "settling_routine_11_2.f90": HARNESS,
        "settling_sampling_probe.f90": SAMPLING_HARNESS,
        **{NAMES[key]: paths[key] for key in ("raw", "sampling_raw", "oracle", "sampling", "reproducibility")},
    })


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--audit", action="store_true", help="audit committed v2 fixtures offline")
    args = parser.parse_args()
    try:
        if args.audit:
            audit()
            print(json.dumps({"state": "PASS", "audit": "settling oracle v2 (FLEXPART 11.2)"}))
            return 0
        return generate()
    except (probe.ProbeError, ValueError, KeyError, OSError) as error:
        print(json.dumps({"state": "FAIL", "error": str(error)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
