#!/usr/bin/env python3
"""Run every offline Python suite once; a new suite is picked up without registration.

A suite that cannot run on a bare Python is listed in ``ELSEWHERE`` with the place
that runs it. A stale entry is an error, so no suite can drop out unnoticed.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SOFTWARE_WGPU = "needs fresh device evidence; software-wgpu.yml runs it"
GATE = "needs fresh device evidence; validation-gate.yml runs it"
LOCAL = "needs numpy or ecCodes; run it locally with the owning tool"
ELSEWHERE = {
    "scripts/provider/test_icon_eu_interface_pressure_242.py":
        "compares exact floats with evidence made on Windows, where libm rounds differently; run it there",
    "scripts/test_check_corpus_stochastic_11_2.py": "needs the raw outputs in FLEXPART_DATA_ROOT; run it locally",
    "scripts/interpolation/test_check_shared_height_gpu.py": SOFTWARE_WGPU,
    "scripts/interpolation/test_check_shared_height_query.py": SOFTWARE_WGPU,
    "scripts/interpolation/test_check_shared_height_vector.py": SOFTWARE_WGPU,
    "scripts/interpolation/test_check_shared_height_w_gpu.py": SOFTWARE_WGPU,
    "scripts/interpolation/test_check_surface_flux_temporal_gpu.py": SOFTWARE_WGPU,
    "scripts/precipitation/test_check_genuine_production_replay.py": SOFTWARE_WGPU,
    "scripts/precipitation/test_check_precipitation_resident.py": GATE,
    "scripts/precipitation/test_check_precipitation_temporal.py": GATE,
    "scripts/test_check_resident_advection_evidence.py": SOFTWARE_WGPU,
    "scripts/transport/test_check_transport_top.py": SOFTWARE_WGPU,
    "scripts/transport/test_shared_advection_evidence.py": SOFTWARE_WGPU,
    "scripts/fixtures/test_era5_etex_native_values.py": "era5-etex-decoder.yml runs it",
    "scripts/etex/test_retrieve_etex_lnsp.py": "era5-etex-decoder.yml runs it",
    "scripts/scale/test_prepare_era5_dataset.py": "era5-etex-decoder.yml runs it",
    "scripts/benchmarks/test_early_paired.py": LOCAL,
    "scripts/benchmarks/test_integrated_transport.py": LOCAL,
    "scripts/benchmarks/test_wind_sampling_order.py": LOCAL,
    "scripts/corpus/test_m1_native_geometry.py": LOCAL,
    "scripts/corpus/test_m1_prepared_wind.py": LOCAL,
    "scripts/etex/test_oracle_comparison.py": LOCAL,
    "scripts/etex/test_reader_envelope_provenance.py": LOCAL,
    "scripts/etex/test_shared_data_root.py": LOCAL,
    "scripts/etex/v_remap_312/test_attribute.py": LOCAL,
    "scripts/provider/test_icon_eu_precipitation_time.py": LOCAL,
    "scripts/provider/test_icon_eu_vertical_231.py": LOCAL,
    "scripts/provider/test_ifs_open_audit.py": LOCAL,
    "scripts/scale/test_geometry_workers.py": LOCAL,
    "scripts/scale/test_m1_scale_cohorts.py": LOCAL,
    "scripts/scale/test_m1_scale_edge_stress.py": LOCAL,
    "scripts/scale/test_m1_scale_readback.py": LOCAL,
    "scripts/scale/test_m1_step_cost.py": LOCAL,
    "scripts/test_compare_concentrations.py": LOCAL,
    "scripts/turbulence/test_release_device_650.py": "era5-etex-decoder.yml runs it",
}


def suites(root=ROOT):
    """Return the suites to run; every excluded one must still exist."""
    found = {path.relative_to(root).as_posix() for path in (root / "scripts").rglob("test_*.py")}
    stale = sorted(set(ELSEWHERE) - found)
    if stale:
        raise ValueError(f"excluded suites do not exist: {stale}")
    return sorted(found - set(ELSEWHERE))


def run(suite):
    """Run one suite in its own process."""
    result = subprocess.run([sys.executable, str(ROOT / suite)], cwd=ROOT, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    # unittest exits 5 (or prints no count) when a file defines no test.
    empty = "Ran 0 tests" in result.stdout or "Ran " not in result.stdout
    return suite, result.returncode != 0 or empty, result.stdout


def main():
    """Print the tail of each failing suite; any failure is a nonzero exit."""
    selected = suites()
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run, selected))
    failed = [(suite, output) for suite, bad, output in results if bad]
    for suite, output in failed:
        print(f"FAIL {suite}\n{output[-3000:]}")
    print(f"{len(selected) - len(failed)}/{len(selected)} offline suites passed; {len(ELSEWHERE)} run elsewhere")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
