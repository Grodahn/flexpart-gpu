#!/usr/bin/env python3
"""Freeze a #332 (321-A) FLEXPART 11.2 run into new versioned fixtures.

Input is a run directory written by ``regenerate_met_a_11_2.sh``. Outputs are
new files only; the 11.1 ``*-v1`` evidence is never touched. Each probe
executable gets its own recipe and #53 run manifest (one manifest covers one
oracle executable):

- ``fixtures/interpolation/contract-v2.json`` (+ provenance) and
  ``fixtures/interpolation/contract-v2/`` with raw #71 outputs and the #30
  vertical routine evidence in ``vertical-column/``;
- ``fixtures/interpolation/w-production-oracle-v2.json`` and its raw run;
- ``fixtures/meteorology/era5-etex-native-omega-v2.decision.json`` and the
  executed 11.2 GRIB2 dispatch observations it cites.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_routine_probe as probe  # noqa: E402

INTERP_CASES = (
    "horizontal-interior", "horizontal-geographic-interior", "horizontal-periodic-wrap",
    "vertical-model-levels", "vertical-interface-wzlev", "temporal-bilinear",
    "rain-layer-fields", "real-era5-etex-temperature-column",
)
NOT_CLAIMED = [
    "GPU execution or candidate parity",
    "FLEXPART model-executable behaviour beyond the linked routines",
    "11.2 behaviour on inputs outside the unchanged v1 case set",
]
SOURCE_11_2 = "src/windfields_mod.f90"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_new(path: Path, document: dict) -> None:
    probe.require(not path.exists(), f"refusing to overwrite {path}")
    probe.write_json(path, document, sort_keys=False)


def freeze_contract(view: Path, out: Path) -> None:
    fixtures = ROOT / "fixtures/interpolation"
    for name in ("contract-v2.json", "contract-v2.provenance.json"):
        probe.require(not (fixtures / name).exists(), f"refusing to overwrite {name}")
        shutil.copyfile(out / "interpolation" / name, fixtures / name)
    raw = {f"interpolation/oracle-output/{case}.out": f"oracle-output/{case}.out"
           for case in INTERP_CASES}
    raw.update({f"interpolation/oracle-input/{case}/{case}.txt": f"oracle-input/{case}.txt"
                for case in INTERP_CASES})
    raw.update({f"interpolation/oracle-build/interpolation-oracle.{name}": f"build/{name}"
                for name in ("compiler-version.txt", "linked-objects.txt")})
    probe.freeze_family(
        view, out, fixtures / "contract-v2",
        {"probe_id": "MET-INTERP-071-V2/interpolation", "family": "MET-INTERP-071-V2",
         "producer": "scripts/interpolation/regenerate_met_a_11_2.sh",
         "invocation": "prepare_interpolation_fixtures.py --emit-inputs-only; direct_oracle.sh per "
                       "case; prepare_interpolation_fixtures.py --offline repack; "
                       "relabel_met_a_11_2.py",
         "routines": ["point_mod::coordtrafo", "interpol_mod::find_grid_indices",
                      "interpol_mod::find_grid_distances", "interpol_mod::find_time_vars",
                      "interpol_mod::find_z_level_meters", "interpol_mod::find_vert_vars",
                      "interpol_mod::hor_interpol_4d", "interpol_mod::hor_interpol_2d",
                      "interpol_mod::temporal_interpolation", "interpol_mod::vert_interpol",
                      "interpol_mod::interpol_rain"],
         "sources": ["scripts/interpolation/direct_interpolation_oracle.f90",
                     "scripts/interpolation/direct_oracle.sh",
                     "scripts/interpolation/prepare_interpolation_fixtures.py",
                     "scripts/interpolation/relabel_met_a_11_2.py",
                     "scripts/interpolation/regenerate_met_a_11_2.sh"],
         "inputs": ["fixtures/vertical/synthetic-column-v1.json",
                    "fixtures/vertical/synthetic-omega-interface-v1.json",
                    "fixtures/meteorology/era5-etex-native-v1.json"],
         "derived_successors": {
             "producer": "scripts/interpolation/derive_met_a_11_2.py",
             "fixtures/temporal/oracle-temporal-bilinear-v2-scenario.json":
                 "oracle values and dts are the temporal-bilinear goldens",
             "fixtures/accumulation/contract-v2.json":
                 "rate golden sample is the rain-layer-fields golden"},
         "evidence_level": "original-routine", "not_claimed": NOT_CLAIMED},
        raw, "interpolation/oracle-build/interpolation-oracle",
        [fixtures / "contract-v2.json", fixtures / "contract-v2.provenance.json"])
    # The #30 vertical executable is a separate oracle build: own manifest.
    vertical = {f"vertical-column/{name}": name for name in (
        "oracle-input.txt", "real-oracle-input.txt", "routine-oracle-output.txt",
        "real-routine-oracle-output.txt", "routine-oracle-provenance.json",
        "real-column-snapshot.json", "real-column-fixture-provenance.json",
        "oracle-build/verttransform_mod.o.sha256", "oracle-build/windfields_mod.o.sha256")}
    vertical = {src: dst.replace("oracle-build/", "build/") for src, dst in vertical.items()}
    probe.freeze_family(
        view, out, fixtures / "contract-v2/vertical-column",
        {"probe_id": "MET-INTERP-071-V2/vertical-column", "family": "MET-INTERP-071-V2",
         "producer": "scripts/interpolation/regenerate_met_a_11_2.sh",
         "invocation": "build_direct_oracle.sh, then flexpart-vertical-routine-oracle on the "
                       "synthetic #30 column and the real ERA5/ETEX column",
         "routines": ["verttransform_mod::verttransform_ecmwf_heights"],
         "sources": ["scripts/vertical/direct_oracle_driver.f90",
                     "scripts/vertical/build_direct_oracle.sh",
                     "scripts/vertical/prepare_oracle_column.py",
                     "scripts/vertical/extract_real_etex_column.py",
                     "scripts/vertical/write_direct_oracle_provenance.py",
                     "scripts/interpolation/regenerate_met_a_11_2.sh"],
         "inputs": ["fixtures/vertical/synthetic-column-v1.json",
                    "fixtures/vertical/synthetic-omega-interface-v1.json",
                    "fixtures/meteorology/era5-etex-native-v1.json",
                    "fixtures/meteorology/era5-etex-native-v1.provenance.json",
                    "fixtures/etex/native-mini/era5-surface-19941023-24.npz"],
         "evidence_level": "original-routine", "not_claimed": NOT_CLAIMED},
        vertical, "vertical-column/oracle-build/flexpart-vertical-routine-oracle", [])


def freeze_w_production(view: Path, out: Path) -> None:
    fixtures = ROOT / "fixtures/interpolation"
    report = fixtures / "w-production-oracle-v2.json"
    probe.require(not report.exists(), "refusing to overwrite w-production-oracle-v2.json")
    shutil.copyfile(out / "w-production-oracle/w-production-oracle-v2.json", report)
    files = {"w-production-oracle/oracle-input.txt": "oracle-input.txt",
             "w-production-oracle/oracle-output.txt": "oracle-output.txt"}
    files.update({f"w-production-oracle/oracle-build/{name}": f"build/{name}" for name in (
        "linked-objects.txt", "compiler-identity.txt")})
    probe.freeze_family(
        view, out, fixtures / "w-production-oracle-v2",
        {"probe_id": "MET-WPROD-080-V2", "family": "MET-WPROD-080-V2",
         "producer": "scripts/interpolation/regenerate_met_a_11_2.sh",
         "invocation": "prepare_w_production_oracle.py --emit-input-only; w_production_oracle.sh; "
                       "prepare_w_production_oracle.py report",
         "routines": ["verttransform_mod::verttransform_ecmwf_heights",
                      "verttransform_mod::verttransform_ecmwf_windfields",
                      "interpol_mod::interpol_wind", "interpol_mod::interpol_wind_meter"],
         "sources": ["scripts/interpolation/w_production_oracle.f90",
                     "scripts/interpolation/w_production_oracle.sh",
                     "scripts/interpolation/prepare_w_production_oracle.py",
                     "scripts/interpolation/regenerate_met_a_11_2.sh"],
         "inputs": ["fixtures/vertical/synthetic-column-v1.json",
                    "fixtures/vertical/synthetic-omega-interface-nonlinear-v1.json",
                    "fixtures/meteorology/era5-etex-native-v1.json"],
         "evidence_level": "original-routine", "not_claimed": NOT_CLAIMED},
        files, "w-production-oracle/oracle-build/w-production-oracle", [report])


def parse_dispatch(path: Path) -> dict:
    lines = path.read_text(encoding="utf-8").splitlines()
    probe.require(lines[0] == "FLEXPART_GRIB2_PARAM_DISPATCH_V1", "bad dispatch header")
    rows = {}
    for line in lines[2:]:
        label, *numbers = line.split()
        rows[label] = [int(v) for v in numbers]
    probe.require(len(rows) == int(lines[1]), "dispatch row count mismatch")
    return rows


# Line anchors of the cited 11.2 source ranges; checked against the view
# checkout at freeze time so that a cited range cannot silently drift.
ANCHORS = {
    "src/windfields_mod.f90": {
        1952: "if (gribVer.eq.1) then", 1962: "if (is6.eq.77) is6=135",
        1986: "call grib2_to_grib1_param(discipl,parCat,parNum,typSfc,parId,is6)",
        2048: "kz1=nlev_ec-k+1", 2094: "case(135)", 2097: "wwh(i,j,kz1) = zsec4",
        2298: "if(iwmax .eq. nwz-1) then", 2300: "wwh(:,:,iwmax)=0.",
        693: "nwz =nuvz+1", 4302: "subroutine grib2_to_grib1_param",
        4363: "parCat .eq. 2 .and. parNum .eq. 32", 4365: "parCat .eq. 128 .and. parNum .eq. 77",
        4401: "end subroutine grib2_to_grib1_param",
    },
    "src/verttransform_mod.f90": {
        544: "ww(0:nxlim,0:nylim,1,n)=wwh(0:nxlim,0:nylim,1)*pinmconv",
        613: "Levels, where w is given",
    },
}


def source_identity(checkout: Path, path: str) -> dict:
    """Blob id, SHA-256 and verified line anchors of one 11.2 source file."""
    lines = (checkout / path).read_text(encoding="utf-8").splitlines()
    for number, anchor in ANCHORS[path].items():
        probe.require(anchor in lines[number - 1], f"{path}:{number} lacks anchor {anchor!r}")
    return {"path": path, "git_blob": probe._git(checkout, "rev-parse", f"HEAD:{path}"),
            "sha256": sha256(checkout / path),
            "verified_anchors": {str(k): v for k, v in ANCHORS[path].items()}}


def omega_decision(view_record: dict, dispatch: dict, checkout: Path) -> dict:
    v1 = json.loads((ROOT / "fixtures/meteorology/era5-etex-native-omega-v1.decision.json")
                    .read_text(encoding="utf-8"))
    native = dispatch["era5_native_omega"]
    probe.require(native[-1] == -1, "11.2 dispatch admits ERA5 0/2/8 omega; decision must be redone")
    probe.require(dispatch["etadot_wmo_0_2_32"][-1] == 135
                  and dispatch["etadot_local_128_77"][-1] == 135, "11.2 W dispatch changed")
    return {
        "profile": "era5-etex-native-omega-v2",
        "issue": 257,
        "regenerated_by": 332,
        "supersedes_for_reference": "fixtures/meteorology/era5-etex-native-omega-v1.decision.json",
        "status": v1["status"],
        "status_change": "NONE",
        "native_source": v1["native_source"],
        "reference_crosswalk": {
            "flexpart": {
                "version": view_record["reference"]["version"],
                "revision": view_record["reference"]["pinned_commit"],
                "reader": {
                    **source_identity(checkout, SOURCE_11_2),
                    "grib1_dispatch_lines": [1952, 1962],
                    "grib2_dispatch_call_line": 1986,
                    "grib2_dispatch_routine_lines": [4302, 4401],
                    "grib2_w_branch_lines": [4363, 4366],
                    "grib2_w_category_number": v1["reference_crosswalk"]["flexpart"]["reader"][
                        "grib2_w_category_number"],
                    "w_slot_assignment_lines": [2047, 2102],
                    "top_half_level_lines": [2296, 2301],
                    "half_level_count_lines": [690, 693],
                },
                "transform": {
                    **source_identity(checkout, "src/verttransform_mod.f90"),
                    "surface_and_interface_geometry_lines": [2018, 2063],
                    "geometric_velocity_endpoint_lines": [544, 545],
                    "interior_w_interpolation_lines": [613, 621],
                },
            },
            "flex_extract": v1["reference_crosswalk"]["flex_extract"],
            "line_crosswalk_from_v1": {
                "grib1_dispatch": "11.1 2069-2081 -> 11.2 1952-1962; same is6=77->135 mapping, "
                                  "conversion_factor reset removed (W was never scaled)",
                "grib2_dispatch": "11.1 inline 2096-2127 -> 11.2 grib2_to_grib1_param 4302-4401; "
                                  "W still only 0/2/32 and 0/128/77",
                "w_slot_assignment": "11.1 2230-2285 -> 11.2 2047-2102, text identical",
                "full_column_top_boundary": "11.1 2470-2473 -> 11.2 2296-2301; for a full "
                                            "column (nuvz=nlev_ec) both set the top half level "
                                            "to zero; for top-clipped input 11.2 sets nwz=nuvz+1 "
                                            "(690-693) and zeroes its top half level (upstream "
                                            "#83), 11.1 used nwz=iwmax",
                "transform": "verttransform_mod blocks are text-identical; geometry block moved "
                             "1997-2042 -> 2018-2063",
            },
        },
        "executed_dispatch": {
            "driver": "scripts/meteorology/grib2_param_dispatch_oracle.f90",
            "routine": "windfields_mod::grib2_to_grib1_param",
            "observations": {label: {"keys": row[:5], "is6": row[5]}
                             for label, row in sorted(dispatch.items())},
            "evidence": "fixtures/meteorology/era5-etex-native-omega-v2/run_manifest.json",
        },
        "blockers": v1["blockers"],
        "new_semantics_not_exercised": [
            "11.2 half-level count and top W for top-clipped model-level input (#83); the "
            "checked-in ERA5/ETEX native fixture is a full 137-level column, so its "
            "REQUIRES_PREPROCESSING status is unaffected. M1 top-clipped consumers belong to #320."
        ],
        "provider_output": v1["provider_output"],
        "issue_30_native_motion_published": v1["issue_30_native_motion_published"],
        "canonical_geometric_w_published": v1["canonical_geometric_w_published"],
        "advection_requirements_met": v1["advection_requirements_met"],
        "independent_dependencies": {
            "MET-ERA5-NATIVE-237": "ecCodes value decodes unchanged; 11.2 still does not consume "
                                   "native 0/2/8 omega, so their oracle_reference field is "
                                   "rebound only by the decoder issue.",
            "VERT-CALC-ETADOT": "11.2 consumes etadot through the unchanged 0/2/32 and 0/128/77 "
                                "dispatch into ww with the same kz1 staggering; calc_etadot "
                                "output semantics stay valid.",
        },
        "downstream": v1["downstream"],
    }


def freeze_omega(view: Path, out: Path) -> None:
    record = json.loads((view / "view.json").read_text(encoding="utf-8"))
    dispatch = parse_dispatch(out / "grib2-dispatch/dispatch-output.txt")
    decision = ROOT / "fixtures/meteorology/era5-etex-native-omega-v2.decision.json"
    write_new(decision, omega_decision(record, dispatch, view / "flexpart"))
    files = {f"grib2-dispatch/{name}": name for name in (
        "dispatch-input.txt", "dispatch-output.txt", "dispatch-stdout.txt")}
    files.update({f"grib2-dispatch/{name}": f"build/{name}" for name in (
        "linked-objects.txt", "compiler-identity.txt")})
    probe.freeze_family(
        view, out, ROOT / "fixtures/meteorology/era5-etex-native-omega-v2",
        {"probe_id": "MET-ERA5-OMEGA-257-V2", "family": "MET-ERA5-OMEGA-257-V2",
         "producer": "scripts/interpolation/regenerate_met_a_11_2.sh",
         "invocation": "grib2-param-dispatch-oracle dispatch-input.txt dispatch-output.txt",
         "routines": ["windfields_mod::grib2_to_grib1_param"],
         "sources": ["scripts/meteorology/grib2_param_dispatch_oracle.f90",
                     "scripts/interpolation/regenerate_met_a_11_2.sh"],
         "inputs": ["scripts/meteorology/omega-dispatch-input-v1.txt"],
         "evidence_level": "original-routine dispatch plus source crosswalk",
         "not_claimed": NOT_CLAIMED},
        files, "grib2-dispatch/grib2-param-dispatch-oracle", [decision])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="run directory of regenerate_met_a_11_2.sh")
    args = parser.parse_args()
    view, out = args.run / "view", args.run / "probe"
    try:
        freeze_contract(view, out)
        freeze_w_production(view, out)
        freeze_omega(view, out)
    except (probe.ProbeError, ValueError, OSError) as exc:
        print(f"freeze failed: {exc}", file=sys.stderr)
        return 1
    print("321-A 11.2 fixtures frozen")
    return 0


if __name__ == "__main__":
    sys.exit(main())
