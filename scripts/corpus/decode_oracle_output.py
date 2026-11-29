#!/usr/bin/env python3
"""Decode raw FLEXPART 11.1 oracle outputs into machine-readable facts.

Reads one corpus oracle case directory produced by scripts/run-corpus.sh
(``header``, ``dates`` and ``grid_conc_*`` preserved from the pinned oracle
run) and writes ``oracle_summary.json`` consumed by
scripts/corpus/compare_corpus.py. This script reports facts only; budget
closure and calibration live in the comparator next to the versioned
thresholds. The corpus supports forward mass-mode RELEASES (kg).

FLEXPART 11.1 writes binary concentration output only (``grid_conc_*``);
per-particle ``partposit`` dumps are NetCDF-only in v11.1
(``output_mod.f90:output_particles``), so particle-level oracle data does
not exist for these runs. Each ``grid_conc`` time slice holds, per release
and age class, a 2-D wet-deposition block, a 2-D dry-deposition block and
the 3-D concentration block. The dry/wet blocks accumulate removed mass
since release start (``drydepo_mod.f90``/``wetdepo_mod.f90`` accumulate into
the ``drydeposit``/``wetdeposit`` grids dumped by ``output_mod.f90``).

Mass-proportional fields: oracle concentration grids hold mass per volume,
so raw grid sums are NOT mass-conserving across windows when the plume
redistributes vertically (measured 20% drift on WIND-UNI-002 between two
windows with zero removal; volume-weighted sums coincide to 4e-08). The
decoder therefore persists per-level concentration sums; the comparator
weights them by layer thickness and cos(latitude) into mass-proportional
quantities. Deposition grids hold mass per area and enter with cos(latitude)
weighting. No mass-unit conversion is inferred anywhere.

Only the Python standard library is used so the decoder runs on any host
without extra prerequisites. Fails (non-zero exit) when the header or any
``grid_conc_*`` file is missing or unparseable.

Usage:
    python3 scripts/corpus/decode_oracle_output.py \
        --raw-dir target/corpus/oracle/ADV-ANA-001/raw \
        --releases fixtures/corpus/fortran/ADV-ANA-001/RELEASES \
        --output target/corpus/oracle/ADV-ANA-001/oracle_summary.json
"""

import argparse
import hashlib
import json
import math
import re
import struct
import sys
from pathlib import Path


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_record(source, endian: str):
    raw = source.read(4)
    if len(raw) < 4:
        return None
    (length,) = struct.unpack(f"{endian}i", raw)
    if length < 0:
        raise ValueError(f"negative record length {length}")
    data = source.read(length)
    if len(data) < length:
        raise ValueError(f"truncated record: need {length}, got {len(data)}")
    (trailer,) = struct.unpack(f"{endian}i", source.read(4))
    if trailer != length:
        raise ValueError(f"record length mismatch {length} vs {trailer}")
    return data


def read_header(path: Path, endian: str) -> dict:
    with path.open("rb") as source:
        rec = read_record(source, endian)
        ibdate, ibtime = struct.unpack(f"{endian}2i", rec[:8])
        rec = read_record(source, endian)
        loutstep, loutaver, loutsample = struct.unpack(f"{endian}3i", rec[:12])
        rec = read_record(source, endian)
        outlon0, outlat0 = struct.unpack(f"{endian}2f", rec[:8])
        numxgrid, numygrid = struct.unpack(f"{endian}2i", rec[8:16])
        dxout, dyout = struct.unpack(f"{endian}2f", rec[16:24])
        rec = read_record(source, endian)
        (numzgrid,) = struct.unpack(f"{endian}i", rec[:4])
        outheights = list(struct.unpack(f"{endian}{numzgrid}f", rec[4:4 + 4 * numzgrid]))
        rec = read_record(source, endian)  # release date
        rec = read_record(source, endian)  # 3*nspec, maxpointspec_act
        n3spec, maxpointspec_act = struct.unpack(f"{endian}2i", rec[:8])
        for _ in range(n3spec):
            read_record(source, endian)  # species names
        rec = read_record(source, endian)
        (numpoint,) = struct.unpack(f"{endian}i", rec[:4])
        nspec = n3spec // 3
        release_masses_kg = []
        for _ in range(numpoint):
            read_record(source, endian)  # ireleasestart, ireleaseend, kindz
            read_record(source, endian)  # xp1, yp1, xp2, yp2, z1, z2
            read_record(source, endian)  # npart, 1
            read_record(source, endian)  # comment
            for _ in range(nspec):
                read_record(source, endian)  # xmass (wet)
                read_record(source, endian)  # xmass (dry)
                record = read_record(source, endian)  # xmass (conc)
                (mass_kg,) = struct.unpack(f"{endian}f", record)
                release_masses_kg.append(mass_kg)
        rec = read_record(source, endian)  # method, lsubgrid, ...
        rec = read_record(source, endian)  # nageclass, lage
        (nageclass,) = struct.unpack(f"{endian}i", rec[:4])
    return {
        "numxgrid": numxgrid,
        "numygrid": numygrid,
        "numzgrid": numzgrid,
        "outlon0": float(outlon0),
        "outlat0": float(outlat0),
        "dxout": float(dxout),
        "dyout": float(dyout),
        "outheights": [float(h) for h in outheights],
        "nspec": nspec,
        "release_mass_kg": math.fsum(release_masses_kg),
        "maxpointspec_act": maxpointspec_act,
        "nageclass": nageclass,
        "loutstep": loutstep,
        "loutaver": loutaver,
        "loutsample": loutsample,
        "endian": endian,
    }


def decode_sparse_block(records, idx: int, endian: str):
    (count_i,) = struct.unpack(f"{endian}i", records[idx][:4])
    idx += 1
    if count_i > 0:
        indices = list(struct.unpack(f"{endian}{count_i}i", records[idx][: 4 * count_i]))
    else:
        indices = []
    idx += 1
    (count_r,) = struct.unpack(f"{endian}i", records[idx][:4])
    idx += 1
    if count_r > 0:
        values = list(struct.unpack(f"{endian}{count_r}f", records[idx][: 4 * count_r]))
    else:
        values = []
    idx += 1
    return indices, values, idx


def reconstruct_cells(indices, values, total_cells: int):
    """Reconstruct per-cell magnitudes from sparse sign-run encoding."""
    cells = [0.0] * total_cells
    if not indices or not values:
        return cells
    offset = 0
    for run, start in enumerate(indices):
        end = indices[run + 1] if run + 1 < len(indices) else total_cells
        if offset >= len(values):
            break
        sign = 1.0 if values[offset] >= 0 else -1.0
        cell = start
        while offset < len(values) and cell < end:
            if (values[offset] >= 0) != (sign >= 0):
                break
            cells[cell] = abs(values[offset])
            offset += 1
            cell += 1
    return cells


def read_slice(path: Path, header: dict, endian: str) -> dict:
    """Decode one grid_conc time slice into reservoir sums and level sums."""
    nx, ny, nz = header["numxgrid"], header["numygrid"], header["numzgrid"]
    nkp, nage = header["maxpointspec_act"], header["nageclass"]
    with path.open("rb") as source:
        records = []
        while True:
            rec = read_record(source, endian)
            if rec is None:
                break
            records.append(rec)
    idx = 1  # skip itime record
    # Fortran flat layouts: 3-D index ix + jy*nx + kz*nx*ny with kz in 1..nz;
    # 2-D deposition index ix + jy*nx.
    conc_cells = [0.0] * ((nz + 1) * nx * ny)
    dry_cells = [0.0] * (nx * ny)
    wet_cells = [0.0] * (nx * ny)
    for _ in range(nkp):
        for _ in range(nage):
            w_idx, w_val, idx = decode_sparse_block(records, idx, endian)
            d_idx, d_val, idx = decode_sparse_block(records, idx, endian)
            c_idx, c_val, idx = decode_sparse_block(records, idx, endian)
            wet_part = reconstruct_cells(w_idx, w_val, nx * ny)
            dry_part = reconstruct_cells(d_idx, d_val, nx * ny)
            conc_part = reconstruct_cells(c_idx, c_val, (nz + 1) * nx * ny)
            for k, v in enumerate(wet_part):
                wet_cells[k] += v
            for k, v in enumerate(dry_part):
                dry_cells[k] += v
            for k, v in enumerate(conc_part):
                conc_cells[k] += v
    level_sums = []
    for kz in range(1, nz + 1):
        level_sums.append(
            sum(conc_cells[ix + jy * nx + kz * nx * ny] for jy in range(ny) for ix in range(nx))
        )
    return {
        "level_sums_native": level_sums,
        "dry_cells": dry_cells,
        "wet_cells": wet_cells,
        "conc_cells": conc_cells,
    }


def weighted_sums(slice_data: dict, header: dict) -> dict:
    """Mass-proportional reservoir scalars for one decoded slice.

    Concentration cells (mass per volume) are weighted by layer thickness
    and cos(latitude); deposition cells (mass per area) by cos(latitude).
    The uniform horizontal grid spacing cancels in same-grid ratios; the
    per-row cos(latitude) factor does not and is applied exactly. All three
    scalars share one proportionality constant per run, so their sum closes
    against a calibrated scale (see compare_corpus.py).
    """
    nx, ny, nz = header["numxgrid"], header["numygrid"], header["numzgrid"]
    heights = header["outheights"]
    thick = [heights[0]] + [heights[i] - heights[i - 1] for i in range(1, nz)]
    cos_rows = [
        math.cos(math.radians(header["outlat0"] + (jy + 0.5) * header["dyout"]))
        for jy in range(ny)
    ]
    air = dry = wet = 0.0
    for ix in range(nx):
        for jy in range(ny):
            cos_lat = cos_rows[jy]
            dry += slice_data["dry_cells"][ix + jy * nx] * cos_lat
            wet += slice_data["wet_cells"][ix + jy * nx] * cos_lat
            for iz in range(nz):
                air += (
                    slice_data["conc_cells"][ix + jy * nx + (iz + 1) * nx * ny]
                    * thick[iz]
                    * cos_lat
                )
    return {"airborne": air, "dry_deposited": dry, "wet_deposited": wet}


def requested_release_mass_kg(releases_path: Path) -> float:
    text = re.sub(r"!.*", "", releases_path.read_text(encoding="utf-8"))
    values = re.findall(r"\bMASS\s*=\s*([^,/\n]+)", text, re.IGNORECASE)
    if len(values) != 1:
        raise ValueError(f"expected one MASS in {releases_path}, found {len(values)}")
    return float(values[0].strip().upper().replace("D", "E"))


def verify_release_inventory(oracle_dir: Path, releases_path: Path, summary: dict) -> None:
    """Bind a decoded inventory to the native header and current RELEASES."""
    header_path = oracle_dir / "raw" / "header"
    endian = summary["header"]["endian"]
    if endian not in ("<", ">") or sha256(header_path) != summary["raw_sha256"]["header"]:
        raise ValueError("native oracle header identity differs from the decoded summary")
    native_kg = read_header(header_path, endian)["release_mass_kg"]
    requested_kg = requested_release_mass_kg(releases_path)
    if not (0 < native_kg < math.inf and math.isclose(native_kg, requested_kg, rel_tol=1e-7)):
        raise ValueError(f"oracle header {native_kg:.12g} kg vs fixture {requested_kg:.12g} kg")
    reported_kg = summary.get("release_mass_kg")
    if type(reported_kg) not in (int, float) or native_kg != reported_kg:
        raise ValueError(f"oracle summary inventory {reported_kg!r} kg "
                         f"differs from native header {native_kg:.12g} kg")


def center_of_mass(cells, header: dict):
    """Calculate mass-weighted center of mass for concentration grid.

    Weights each cell by mass: concentration * layer_thickness * cos(latitude) * cell_area.
    Horizontal coordinates use cell center. Vertical coordinate uses layer midpoint.
    """
    nx, ny, nz = header["numxgrid"], header["numygrid"], header["numzgrid"]
    heights = header["outheights"]
    # Layer thickness: first layer uses its upper boundary as thickness (from surface)
    # Subsequent layers use difference between upper boundaries
    thick = [heights[0]] + [heights[i] - heights[i - 1] for i in range(1, nz)]
    cos_rows = [
        math.cos(math.radians(header["outlat0"] + (jy + 0.5) * header["dyout"]))
        for jy in range(ny)
    ]
    total_mass = 0.0
    com_lon = com_lat = com_z = 0.0
    for kz in range(nz):  # 0-based layer index
        iz = kz + 1  # 1-based for Fortran indexing in cells
        layer_mid = (heights[kz - 1] + heights[kz]) / 2.0 if kz > 0 else heights[0] / 2.0
        thick_kz = thick[kz]
        for jy in range(ny):
            cos_lat = math.cos(math.radians(header["outlat0"] + (jy + 0.5) * header["dyout"]))
            for ix in range(nx):
                w = cells[ix + jy * nx + (kz + 1) * nx * ny]
                if w > 0:
                    # Mass weight: concentration * layer_thickness * cos(lat)
                    mass = w * thick_kz * cos_lat
                    total_mass += mass
                    com_lon += mass * (header["outlon0"] + (ix + 0.5) * header["dxout"])
                    com_lat += mass * (header["outlat0"] + (jy + 0.5) * header["dyout"])
                    com_z += mass * layer_mid
    if total_mass <= 0:
        return None
    return {
        "lon_deg": com_lon / total_mass,
        "lat_deg": com_lat / total_mass,
        "z_m": com_z / total_mass,
    }


def mass_proportional_fractions(conc_cells, header: dict):
    """Normalized mass-proportional field in the shared comparison layout.

    Weights each concentration cell by layer thickness and cos(latitude);
    uniform horizontal spacing cancels in the normalization. Layout is
    (ix * ny + iy) * nz + iz with iz = 0..nz-1 for kz = 1..nz, matching the
    candidate binning in compare_corpus.py.
    """
    nx, ny, nz = header["numxgrid"], header["numygrid"], header["numzgrid"]
    heights = header["outheights"]
    thick = [heights[0]] + [heights[i] - heights[i - 1] for i in range(1, nz)]
    weighted = []
    for ix in range(nx):
        for jy in range(ny):
            lat = header["outlat0"] + (jy + 0.5) * header["dyout"]
            cos_lat = math.cos(math.radians(lat))
            for iz in range(nz):
                weighted.append(
                    conc_cells[ix + jy * nx + (iz + 1) * nx * ny] * thick[iz] * cos_lat
                )
    total = sum(weighted) or 1.0
    return [v / total for v in weighted]


def test_center_of_mass_unequal_layers():
    """Test center_of_mass with unequal layer thicknesses and known expected result.
    
    Tests a 2x2x3 grid with unequal layer thicknesses (100, 400, 1500).
    Places nonzero concentration in two layers (kz=0 and kz=1) with known masses.
    Verifies the mass-weighted COM height and cell-center coordinates.
    Fails if layer-thickness weighting is removed.
    """
    # 2x2x3 grid with unequal layer thicknesses: 100, 400, 1500
    header = {
        "numxgrid": 2,
        "numygrid": 2,
        "numzgrid": 3,
        "outlon0": 0.0,
        "outlat0": 0.0,
        "dxout": 1.0,
        "dyout": 1.0,
        "outheights": [100.0, 500.0, 2000.0],  # thicknesses: 100, 400, 1500
    }
    nx, ny, nz = 2, 2, 3
    
    # Put mass in TWO layers at cell (0,0):
    # - Layer 0 (kz=0): thickness=100, midpoint=50, concentration=1.0
    # - Layer 1 (kz=1): thickness=400, midpoint=300, concentration=2.0
    # Layer 2 (kz=2) has zero concentration
    cells = [0.0] * ((3 + 1) * 2 * 2)
    # Layer 0 (kz=0): index (0+1)*2*2 = 4, cell (0,0) -> index 4
    cells[4] = 1.0
    # Layer 1 (kz=1): index (1+1)*2*2 = 8, cell (0,0) -> index 8
    cells[8] = 2.0
    # Layer 2 (kz=2): index (2+1)*2*2 = 12, cell (0,0) -> index 12 (stays 0)
    
    header = {
        "numxgrid": 2,
        "numygrid": 2,
        "numzgrid": 3,
        "outlon0": 0.0,
        "outlat0": 0.0,
        "dxout": 1.0,
        "dyout": 1.0,
        "outheights": [100.0, 500.0, 2000.0],  # thicknesses: 100, 400, 1500
    }
    
    com = center_of_mass(cells, header)
    assert com is not None, "center_of_mass should not return None"
    
    # Cell center coordinates: (0.5, 0.5) degrees
    assert abs(com["lon_deg"] - 0.5) < 1e-10, f"lon: {com['lon_deg']}"
    assert abs(com["lat_deg"] - 0.5) < 1e-10, f"lat: {com['lat_deg']}"
    
    # Expected z_m = (mass1 * z1 + mass2 * z2) / (mass1 + mass2)
    # mass1 = conc1 * thick0 * cos(lat) = 1.0 * 100 * cos(0) = 100
    # mass2 = conc2 * thick1 * cos(lat) = 2.0 * 400 * cos(0) = 800
    # z1 = 100/2 = 50, z2 = (100 + 500)/2 = 300
    # z_m = (100*50 + 800*300) / (100 + 800) = (5000 + 240000) / 900 = 245000/900 = 272.222...
    expected_z = (100.0 * 50.0 + 800.0 * 300.0) / 900.0
    assert abs(com["z_m"] - expected_z) < 1e-6, f"z_m: {com['z_m']}, expected: {expected_z}"
    assert abs(com["lon_deg"] - 0.5) < 1e-10, f"lon: {com['lon_deg']}"
    assert abs(com["lat_deg"] - 0.5) < 1e-10, f"lat: {com['lat_deg']}"
    
    # Verify test would fail without layer-thickness weighting
    # If we used uniform weighting, z would be (50 + 300) / 2 = 175, not 272.22...
    uniform_z = (50.0 + 300.0) / 2.0
    assert abs(com["z_m"] - uniform_z) > 10.0, "Test should fail without layer-thickness weighting"
    
    print("center_of_mass test passed!")


def main() -> None:
    # Handle test mode before argparse to avoid required argument errors
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        test_center_of_mass_unequal_layers()
        return

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", required=True)
    parser.add_argument("--releases", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    raw_dir = Path(args.raw_dir)
    header_path = raw_dir / "header"
    if not header_path.is_file():
        raise SystemExit(f"oracle header missing: {header_path}")
    conc_files = sorted(raw_dir.glob("grid_conc_*"))
    if not conc_files:
        raise SystemExit(f"no grid_conc_* files in {raw_dir}")

    header = None
    for endian in ("<", ">"):
        try:
            header = read_header(header_path, endian)
            break
        except (ValueError, struct.error):
            continue
    if header is None:
        raise SystemExit(f"could not parse oracle header: {header_path}")

    first = read_slice(conc_files[0], header, header["endian"])
    last = read_slice(conc_files[-1], header, header["endian"])
    first_weighted = weighted_sums(first, header)
    last_weighted = weighted_sums(last, header)
    requested_kg = requested_release_mass_kg(Path(args.releases))
    mass_kg = header["release_mass_kg"]
    if not (0 < mass_kg < math.inf and math.isclose(mass_kg, requested_kg, rel_tol=1e-7)):
        raise SystemExit(f"oracle header release inventory {mass_kg:.12g} kg differs from RELEASES {requested_kg:.12g} kg")

    summary = {
        "status": "ORACLE_DECODED_NO_PARITY_VERDICT",
        "header": header,
        "raw_files": sorted(p.name for p in raw_dir.iterdir() if p.is_file()),
        "raw_sha256": {p.name: sha256(p) for p in sorted(raw_dir.iterdir()) if p.is_file()},
        "first_file": conc_files[0].name,
        "last_file": conc_files[-1].name,
        "file_count": len(conc_files),
        "release_mass_kg": mass_kg,
        "first_slice": {
            "level_sums_native": first["level_sums_native"],
            "dry_sum_native": sum(first["dry_cells"]),
            "wet_sum_native": sum(first["wet_cells"]),
            "weighted": first_weighted,
        },
        "last_slice": {
            "level_sums_native": last["level_sums_native"],
            "dry_sum_native": sum(last["dry_cells"]),
            "wet_sum_native": sum(last["wet_cells"]),
            "weighted": last_weighted,
        },
        "weighted_note": "Mass-proportional reservoir scalars: concentration "
        "weighted by layer thickness and cos(latitude), deposition by "
        "cos(latitude). Shared proportionality per run; same-grid ratios "
        "cancel the grid spacing.",
        "mass_proportional_fractions": mass_proportional_fractions(
            last["conc_cells"], header
        ),
        "mass_proportional_layout": "(ix * ny + iy) * nz + iz",
        "mass_proportional_note": "Last-slice concentration weighted by layer "
        "thickness and cos(latitude), normalized to sum 1. Raw grid sums are "
        "not mass-conserving across windows when the plume redistributes "
        "vertically; always use these weighted fractions.",
        "vertical_profile_native": last["level_sums_native"],
        "center_of_mass": center_of_mass(last["conc_cells"], header),
        "units_note": "Native FLEXPART grid sums (f32 sparse packing). "
        "Deposition cells hold mass per area, concentration cells mass per "
        "volume; the comparator weights both by cos(latitude) (plus layer "
        "thickness for concentration) into mass-proportional quantities.",
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"Oracle summary: {output}")


if __name__ == "__main__":
    main()
