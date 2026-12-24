#!/usr/bin/env python3
"""Generate and audit the #40 one-cell produced-output contract fixtures.

The fixtures are analytical: every value follows from the declared metadata and
the half-weighted sample quadrature of FLEXPART 11.2 `output_mod.f90:508-514`.
They are the numerical contract #41 must reproduce on the production GPU
accumulation path. This script is a reproducibility auditor, not an oracle: it
runs no model and reads no FLEXPART output.

    python -I scripts/output/one_cell_fixtures.py verify
    python -I scripts/output/one_cell_fixtures.py generate
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "fixtures/output"
EARTH_RADIUS_M = 6.371e6
SCHEMA = "flexpart-gpu.scientific-output"
SCHEMA_VERSION = 1


def digest(byte: int) -> str:
    """A placeholder content hash with the shape the contract requires."""
    return f"{byte:02x}" * 32


def cell_area_m2(lat_south_deg, lat_north_deg, dlon_deg, radius_m=EARTH_RADIUS_M):
    """Horizontal cell area, FLEXPART `outgrid_mod.f90:186-214`."""
    if lat_south_deg < 0.0 < lat_north_deg:
        extent = math.radians(lat_north_deg - lat_south_deg) * radius_m
    else:
        sine_north = abs(math.sin(math.radians(lat_north_deg)))
        sine_south = abs(math.sin(math.radians(lat_south_deg)))
        extent = abs(sine_north - sine_south) * radius_m
    return 2.0 * math.pi * radius_m * extent * dlon_deg / 360.0


def provenance(case_id):
    """Complete attribution with placeholder content hashes."""
    return {
        "case_id": case_id,
        "case_manifest_sha256": digest(0x11),
        "run_id": digest(0x22),
        "execution_id": digest(0x33),
        "candidate_revision": "0" * 40,
        "candidate_input_sha256": digest(0x44),
        "shader_sha256": digest(0x55),
        "meteorology": {
            "source_id": "ERA5",
            "product": "analytic-uniform",
            "retrieval_sha256": digest(0x66),
        },
        "stochastic": {"candidate_identity": "philox-candidate-v1", "candidate_seed": 1},
        "adapter": {
            "name": "analytic",
            "backend": "vulkan",
            "device_type": "discrete_gpu",
            "vendor_id": 0,
            "device_id": 0,
            "driver": "analytic",
            "driver_info": "analytic",
            "adapter_class": "hardware_gpu",
            "software_fallback_requested": False,
        },
        "calculation_path": "wgsl_device",
        "release_allocation_sha256": digest(0x77),
        "mass_ledger_sha256": digest(0x88),
    }


def grid(nx, ny, nz, lon0, lat0, dlon, dlat, levels):
    """Output geometry with stored area and volume for audit."""
    areas = []
    volumes = []
    for row in range(ny):
        south = lat0 + row * dlat
        area = cell_area_m2(south, south + dlat, dlon)
        areas.append(area)
        lower = 0.0
        for upper in levels:
            volumes.append(area * (upper - lower))
            lower = upper
    return {
        "nx": nx,
        "ny": ny,
        "nz": nz,
        "lon0_deg": lon0,
        "lat0_deg": lat0,
        "dlon_deg": dlon,
        "dlat_deg": dlat,
        "longitude_convention": "minus_one_eighty_to_one_eighty",
        "horizontal_reference": "spherical_regular_lat_lon",
        "earth_radius_m": EARTH_RADIUS_M,
        "level_upper_bounds_m": list(levels),
        "vertical_reference": "agl",
        "cell_area_m2": areas,
        "cell_volume_m3": volumes,
    }


def species(species_id, mass_slot):
    """A stable species lane with no radioactive decay."""
    return {
        "species_id": species_id,
        "mass_slot": mass_slot,
        "decay_constant_per_s": 0.0,
        "deposited_field_time_reference": "undecayed_v1",
    }


def window(index, center_s, averaging_s, deposition_start_s, samples):
    """One averaging window centered on its output instant."""
    return {
        "index": index,
        "center_s": center_s,
        "start_s": center_s - averaging_s // 2,
        "end_s": center_s + averaging_s // 2,
        "sample_weight_total": float(samples),
        "deposition_accumulation_start_s": deposition_start_s,
    }


def variable(name, quantity, unit, species_id, window_index, dimensions, values):
    """One produced field in its declared unit and layout."""
    return {
        "name": name,
        "quantity": quantity,
        "unit": unit,
        "species_id": species_id,
        "window_index": window_index,
        "dimensions": [{"axis": axis, "length": length} for axis, length in dimensions],
        "values": values,
    }


def balance(window_index, species_id, airborne, wet, dry):
    """Complete-coverage reconciliation against the #38 ledger."""
    return {
        "window_index": window_index,
        "species_id": species_id,
        "domain_coverage": "complete",
        "ledger_airborne_window_mean_kg": airborne,
        "ledger_wet_deposited_kg": wet,
        "ledger_dry_deposited_kg": dry,
        "relative_tolerance": 1e-4,
    }


def document(dataset):
    """Wrap a dataset body in its versioned schema envelope."""
    return {"schema": SCHEMA, "schema_version": SCHEMA_VERSION, "dataset": dataset}


def airborne_fixture():
    """One cell, one species, one level, constant airborne mass of 1 kg.

    All five samples of the 3600 s window observe 1 kg in the single cell, so
    the half-weighted quadrature gives `outnum = 4` and a residence-time
    integral of `1 kg * 3600 s`. The averaged concentration is therefore
    `1 kg / V` and the closing snapshot is 1 kg.
    """
    averaging_s = 3600
    sampling_s = 900
    levels = [100.0]
    geometry = grid(1, 1, 1, 0.0, 0.0, 1.0, 1.0, levels)
    volume = geometry["cell_volume_m3"][0]
    residence = 1.0 * averaging_s
    concentration = residence / (averaging_s * volume)
    dims_3d = [("longitude", 1), ("latitude", 1), ("height", 1)]
    return document(
        {
            "mode": "forward_concentration_deposition_v1",
            "representation": "physical_binary64_v1",
            "provenance": provenance("OUT-ANA-001"),
            "requested_output": {
                "case_id": "OUT-ANA-001",
                "output_grid_sha256": digest(0x99),
                "interval_s": averaging_s,
                "averaging_window_s": averaging_s,
                "sampling_interval_s": sampling_s,
                "requested_quantity": "time_averaged_mass_concentration_kg_m3",
            },
            "grid": geometry,
            "species": [species("tracer", 0)],
            "windows": [window(0, averaging_s // 2, averaging_s, 0, averaging_s // sampling_s)],
            "variables": [
                variable(
                    "tracer_airborne_mass_residence_time",
                    "airborne_mass_residence_time",
                    "kilogram_second",
                    "tracer",
                    0,
                    dims_3d,
                    [residence],
                ),
                variable(
                    "tracer_airborne_mass_concentration",
                    "airborne_mass_concentration",
                    "kilogram_per_cubic_meter",
                    "tracer",
                    0,
                    dims_3d,
                    [concentration],
                ),
                variable(
                    "tracer_airborne_mass_instant",
                    "airborne_mass_instant",
                    "kilogram",
                    "tracer",
                    0,
                    dims_3d,
                    [1.0],
                ),
            ],
            "mass_balance": [balance(0, "tracer", 1.0, 0.0, 0.0)],
        }
    )


def deposition_fixture():
    """One cell, two species, two levels, wet and dry removal.

    Species `tracer-a` releases 1 kg. The five samples of the window observe
    1.0, 0.8, 0.7, 0.7 and 0.7 kg: 0.2 kg leaves by wet scavenging after the
    first sample and 0.1 kg by dry deposition after the second. The first two
    samples sit in the lower output level and the last three in the upper one.
    Species `tracer-b` releases 2.5 kg and follows the same history scaled by
    2.5, which keeps the two lanes independently attributable. Both species
    close as `injected = airborne + wet + dry`.
    """
    averaging_s = 3600
    sampling_s = 900
    levels = [100.0, 500.0]
    geometry = grid(1, 1, 2, 10.0, 50.0, 0.5, 0.5, levels)
    area = geometry["cell_area_m2"][0]
    lower_volume, upper_volume = geometry["cell_volume_m3"]
    dims_3d = [("longitude", 1), ("latitude", 1), ("height", 2)]
    dims_2d = [("longitude", 1), ("latitude", 1)]
    # Half-weighted sample quadrature per level, in sample units.
    lower_weight = 0.5 * 1.0 + 1.0 * 0.8
    upper_weight = 1.0 * 0.7 + 1.0 * 0.7 + 0.5 * 0.7
    variables = []
    balances = []
    for species_id, slot, scale, wet, dry, remaining in (
        ("tracer-a", 0, 1.0, 0.2, 0.1, 0.7),
        ("tracer-b", 1, 2.5, 0.5, 0.25, 1.75),
    ):
        lower_residence = lower_weight * scale * sampling_s
        upper_residence = upper_weight * scale * sampling_s
        total_residence = lower_residence + upper_residence
        variables.extend(
            [
                variable(
                    f"{species_id}_airborne_mass_residence_time",
                    "airborne_mass_residence_time",
                    "kilogram_second",
                    species_id,
                    0,
                    dims_3d,
                    [lower_residence, upper_residence],
                ),
                variable(
                    f"{species_id}_airborne_mass_concentration",
                    "airborne_mass_concentration",
                    "kilogram_per_cubic_meter",
                    species_id,
                    0,
                    dims_3d,
                    [
                        lower_residence / (averaging_s * lower_volume),
                        upper_residence / (averaging_s * upper_volume),
                    ],
                ),
                variable(
                    f"{species_id}_airborne_mass_instant",
                    "airborne_mass_instant",
                    "kilogram",
                    species_id,
                    0,
                    dims_3d,
                    [0.0, remaining],
                ),
                variable(
                    f"{species_id}_wet_deposition_mass",
                    "wet_deposition_mass",
                    "kilogram",
                    species_id,
                    0,
                    dims_2d,
                    [wet],
                ),
                variable(
                    f"{species_id}_wet_deposition_area_density",
                    "wet_deposition_area_density",
                    "kilogram_per_square_meter",
                    species_id,
                    0,
                    dims_2d,
                    [wet / area],
                ),
                variable(
                    f"{species_id}_dry_deposition_mass",
                    "dry_deposition_mass",
                    "kilogram",
                    species_id,
                    0,
                    dims_2d,
                    [dry],
                ),
                variable(
                    f"{species_id}_dry_deposition_area_density",
                    "dry_deposition_area_density",
                    "kilogram_per_square_meter",
                    species_id,
                    0,
                    dims_2d,
                    [dry / area],
                ),
            ]
        )
        balances.append(
            balance(0, species_id, total_residence / averaging_s, wet, dry)
        )
    return document(
        {
            "mode": "forward_concentration_deposition_v1",
            "representation": "physical_binary64_v1",
            "provenance": provenance("OUT-ANA-002"),
            "requested_output": {
                "case_id": "OUT-ANA-002",
                "output_grid_sha256": digest(0x9A),
                "interval_s": averaging_s,
                "averaging_window_s": averaging_s,
                "sampling_interval_s": sampling_s,
                "requested_quantity": "time_averaged_mass_concentration_kg_m3",
            },
            "grid": geometry,
            "species": [species("tracer-a", 0), species("tracer-b", 1)],
            "windows": [window(0, averaging_s // 2, averaging_s, 0, averaging_s // sampling_s)],
            "variables": variables,
            "mass_balance": balances,
        }
    )


LANE_RANGE_QUANTA = 2**64 - 2048  # The largest lane content a binary64 can name.
MAX_SCALE_EXPONENT_BITS = 63


def cell_quanta_bound(bound, contributions, bits):
    """`floor(bound * 2^bits + contributions / 2)` for an integer bound."""
    return (2 * bound * 2**bits + contributions) // 2


def lane(unit, bound, contributions):
    """One declared accumulator lane with its scale and per-cell bound.

    Mirrors `AccumulationEnvelope::maximum_scale_exponent_bits`: the finest
    binary scale whose worst case, including half a quantum of rounding for each
    contribution, still fits one lane. Range failures are detected and fail
    closed, while a quantum that is too coarse loses mass silently, so the
    contract spends the spare bits on resolution. Contract version 1 (#170) had
    no rounding reserve, which is the case of zero contributions.
    """
    bits = max(
        exponent
        for exponent in range(MAX_SCALE_EXPONENT_BITS + 1)
        if cell_quanta_bound(bound, contributions, exponent) <= LANE_RANGE_QUANTA
    )
    return {
        "unit": unit,
        "scale_exponent_bits": bits,
        "max_cell_quanta": cell_quanta_bound(bound, contributions, bits),
    }


def cohort_fixed_point_fixture(case_id, contract_version, residence_contributions, mass_contributions):
    """One cell assembled from three cohorts of one logical population (#170).

    Eight logical particles carry 0.125 kg each, so the released inventory is
    1 kg. The population is executed as cohorts of three, three and two
    particles; nothing else differs from a monolithic run. The five samples of
    the 3600 s window observe 1.0, 1.0, 0.75, 0.625 and 0.625 kg in the cell:
    0.25 kg leaves by wet scavenging between the second and third sample and
    0.125 kg by dry deposition between the third and fourth. With the
    half-weighted quadrature of `output_mod.f90:508-514` the residence-time
    integral is `(0.5 + 1 + 0.75 + 0.625 + 0.3125) * 900 s * kg = 2868.75 kg s`.

    Every stored additive value is a dyadic rational, hence an exact multiple of
    the declared quantum, and the assembled totals are therefore identical for
    any partition of the population and any completion order.

    The contribution counts are those of the complete population. They change
    only the declared per-cell bound, never a stored value.
    """
    averaging_s = 3600
    sampling_s = 900
    inventory_kg = 1.0
    levels = [100.0]
    geometry = grid(1, 1, 1, 10.0, 50.0, 0.5, 0.5, levels)
    area = geometry["cell_area_m2"][0]
    volume = geometry["cell_volume_m3"][0]
    weighted_samples = 0.5 * 1.0 + 1.0 * 1.0 + 1.0 * 0.75 + 1.0 * 0.625 + 0.5 * 0.625
    residence = weighted_samples * sampling_s
    airborne_end = 0.625
    wet, dry = 0.25, 0.125
    dims_3d = [("longitude", 1), ("latitude", 1), ("height", 1)]
    dims_2d = [("longitude", 1), ("latitude", 1)]
    return document(
        {
            "mode": "forward_concentration_deposition_v1",
            "representation": {
                "device_fixed_point_q64_v1": {
                    "contract_version": contract_version,
                    "width_bits": 64,
                    "lane_words": 2,
                    "device_atomic_width_bits": 32,
                    "signed": False,
                    "merged_cohort_count": 3,
                    "lanes": [
                        lane(
                            "kilogram_second",
                            int(inventory_kg * averaging_s),
                            residence_contributions,
                        ),
                        lane("kilogram", int(inventory_kg), mass_contributions),
                    ],
                }
            },
            "provenance": provenance(case_id),
            "requested_output": {
                "case_id": case_id,
                "output_grid_sha256": digest(0x9B),
                "interval_s": averaging_s,
                "averaging_window_s": averaging_s,
                "sampling_interval_s": sampling_s,
                "requested_quantity": "time_averaged_mass_concentration_kg_m3",
            },
            "grid": geometry,
            "species": [species("tracer", 0)],
            "windows": [window(0, averaging_s // 2, averaging_s, 0, averaging_s // sampling_s)],
            "variables": [
                variable(
                    "tracer_airborne_mass_residence_time",
                    "airborne_mass_residence_time",
                    "kilogram_second",
                    "tracer",
                    0,
                    dims_3d,
                    [residence],
                ),
                variable(
                    "tracer_airborne_mass_concentration",
                    "airborne_mass_concentration",
                    "kilogram_per_cubic_meter",
                    "tracer",
                    0,
                    dims_3d,
                    [residence / (averaging_s * volume)],
                ),
                variable(
                    "tracer_airborne_mass_instant",
                    "airborne_mass_instant",
                    "kilogram",
                    "tracer",
                    0,
                    dims_3d,
                    [airborne_end],
                ),
                variable(
                    "tracer_wet_deposition_mass",
                    "wet_deposition_mass",
                    "kilogram",
                    "tracer",
                    0,
                    dims_2d,
                    [wet],
                ),
                variable(
                    "tracer_wet_deposition_area_density",
                    "wet_deposition_area_density",
                    "kilogram_per_square_meter",
                    "tracer",
                    0,
                    dims_2d,
                    [wet / area],
                ),
                variable(
                    "tracer_dry_deposition_mass",
                    "dry_deposition_mass",
                    "kilogram",
                    "tracer",
                    0,
                    dims_2d,
                    [dry],
                ),
                variable(
                    "tracer_dry_deposition_area_density",
                    "dry_deposition_area_density",
                    "kilogram_per_square_meter",
                    "tracer",
                    0,
                    dims_2d,
                    [dry / area],
                ),
            ],
            "mass_balance": [
                balance(0, "tracer", residence / averaging_s, wet, dry)
            ],
        }
    )


def cohort_contract_v1_fixture():
    """The historical #170 dataset, whose bounds carry no rounding reserve."""
    return cohort_fixed_point_fixture("OUT-ANA-003", 1, 0, 0)


def cohort_contract_v2_fixture():
    """The same analytic case under the hardened contract of #484.

    Each of the eight particles is sampled five times, and it deposits at most
    once by each path in each of the four 900 s steps of the interval.
    """
    particles = 8
    samples = 5
    deposition_steps = 4
    return cohort_fixed_point_fixture(
        "OUT-ANA-004", 2, particles * samples, particles * deposition_steps
    )


FIXTURE_FILES = {
    "one-cell-airborne-v1.json": airborne_fixture,
    "one-cell-deposition-v1.json": deposition_fixture,
    "one-cell-cohort-fixed-point-v1.json": cohort_contract_v1_fixture,
    "one-cell-cohort-fixed-point-v2.json": cohort_contract_v2_fixture,
}


def render(builder):
    """Canonical bytes of one fixture."""
    return json.dumps(builder(), indent=2, allow_nan=False).encode() + b"\n"


def main():
    """Write or audit the committed fixtures; any difference is a nonzero exit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("generate", "verify"))
    arguments = parser.parse_args()
    failures = []
    for name, builder in FIXTURE_FILES.items():
        path = FIXTURES / name
        expected = render(builder)
        if arguments.action == "generate":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(expected)
        elif not path.is_file():
            failures.append(f"missing {path.relative_to(ROOT).as_posix()}")
        elif path.read_bytes() != expected:
            failures.append(f"stale {path.relative_to(ROOT).as_posix()}")
    print(json.dumps({"state": "FAIL" if failures else "PASS", "failures": failures}))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
