# Early 11.1 benchmark `early-11.1-v2` — 15 December 2026 (#225)

Hardware/reference campaign of the [v2 series](early-11.1.md). The two regimes
are **NON_COMPARABLE**; `speedup = null`. These timings measure benchmark
infrastructure on one laptop GPU; they do not claim FLEXPART parity, production
readiness or a speedup, and they close no M1 acceptance criterion.

Frozen receipts: [`early-11.1-v2-20261215.json`](../../fixtures/benchmarks/results/early-11.1-v2-20261215.json). Full report, raw logs,
inputs and particle bytes were retained locally under `target/early-benchmark/v2-20261215`.

## Identity

| Item | Value |
|---|---|
| Campaign state / hardware evidence | PASS / PASS |
| Candidate revision / tree | `d4e28c497841bbc1c4739e5f81dc1c1e8c9b541c` / `3cf7b712928dd5011975cf9a8efd670a8050d77e` |
| Manifest SHA-256 (frozen `scenario.json`) | `6405a9d816c25aa62bccb30946115cef18f1c5874c2e129ed815a49b363ee40a` |
| Production paths SHA-256 (candidate = baseline `c434d7a`) | `10d0dae7b2b2a5c39255d7fd8e91b862fba65d27041c77b075a2a0b596bb495a` |
| `bench-canonical` binary SHA-256 | `47d02c06c7bf1bf5f22b4eb4bfd7e4c20c5e8fc71c796beffeda2f51981fdb19` |
| rustc | `rustc 1.98.1 (48a229cea 2026-09-01)` |
| Adapter | NVIDIA GeForce MX150 (discrete_gpu, `hardware_gpu`), backend `vulkan`, driver NVIDIA 582.42 |
| Host | Windows-11-10.0.26300-SP0, Intel64 Family 6 Model 158 Stepping 13, GenuineIntel, 12 logical CPUs |
| Pinned reference | `c70586c2b7f5258850705325881c61f557ea9bd8`, executable `4b79cdf8dbcd1d7ac5362e27cc00dac1aa7717b88f6d8cbe0b79580d41e242cf`, image `sha256:25c11f1644c6b90ac93ed403198f97da9c3be794e8f7f690e67ae1c06b461eff` |
| Reference manifest SHA-256 | `f74dc7136bbf507d2585d91dbb6a180dadf0b8fb5b6f38bd07f4cee83d14b5d7` |
| #52 benchmark pair | `INPUT_EQUIVALENCE_NOT_DEMONSTRATED` |
| Full `report.json` SHA-256 | `7522b32043e9ad22944db7f5d34d314ba70f38053075233454fc039221e3e857` |

## Workload

- Candidate: `ForwardTimeLoopDriver::run_timestep` in `DeterministicAdvectionOnly` with
  `StageLocalLatitude`, #190 prepared shared-height U/V/W vector; operators `release`, `resident-petterssen`, `ledger-audit`, `ledger-publish`.
- 12 measured steps of 300 s (one simulated hour) after a warm-up of
  at least 3 wall seconds and 2 steps; strict per-step particle D2H and invariant audit.
- Shared AGL target: selected column 0, status 2, heights 0.00, 904.05, 3011.30, 5723.69 m AGL,
  transport top 5723.6904 m AGL (margin 0.024000 m).
- Pinned 11.1: full executable with generated `ADV-ANA-001` options and synthetic global GRIB;
  model wall time measured inside the container (ingestion, integration, output).

## Aggregates (five repetitions each)

| Regime | Particles | Passed | Measured wall s (mean ± stddev) | Particle-steps/s (mean) |
|---|---:|---:|---|---:|
| canonical-production | 100,000 | 5/5 | 1.003 ± 0.036 (min 0.955, max 1.055) | 1,197,811 |
| pinned-11.1-fortran | 100,000 | 5/5 | 5.774 ± 0.099 (min 5.642, max 5.893) | null |
| canonical-production | 1,000,000 | 5/5 | 35.696 ± 10.794 (min 22.893, max 47.785) | 364,514 |
| pinned-11.1-fortran | 1,000,000 | 5/5 | 54.331 ± 0.611 (min 53.651, max 55.074) | null |

Candidate wall time covers the 12 measured steps of a warm driver, including
each step's strict particle readback, the host invariant audit and the final
driver finalization. Fortran
wall time covers a full release-to-end process run including meteorology decode
and output. The intervals measure different work and must not be divided.

## Candidate preparation and per-step phases (means over repetitions)

| Particles | Warm-up steps | Source s | Driver init s | Shared-height encode/submit s | Status readback s | Adoption s | Cold first step s | encode_submit ms | submit_to_poll ms | post_submit_sync ms |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 100,000 | 36.0 | 0.0094 | 0.7870 | 0.0122 | 0.0093 | 0.0147 | 0.0990 | 19.42 | 51.47 | 8.37 |
| 1,000,000 | 2.0 | 0.0097 | 0.8897 | 0.0145 | 0.0338 | 0.0168 | 4.3726 | 343.94 | 2543.64 | 74.41 |

At 1,000,000 particles the per-step wall time varies strongly on this laptop
GPU. Measured steps range from 1.5 to 5.5 s, mostly clustered near 1.5–2.6 s or
4.6–5.5 s with a few steps near 3 s, and the clusters mix within single
processes (measured 12-step totals 22.9–47.8 s). This variance is
recorded, not diagnosed; no profiling was added. The 1M mean is therefore not a
stable throughput figure for this adapter.

Step phases are host wall intervals, not GPU timestamps; `post_submit_sync_ms`
contains the strict per-step particle readback. GPU timestamps and peak memory
are not exposed and stay null.

## Pinned 11.1 timers (means over repetitions)

| Particles | Model wall s | Host Docker wall s | Peak RSS | `Timemanager` s | `first timestep` s |
|---:|---:|---:|---:|---:|---:|
| 100,000 | 5.774 | 6.649 | 111 MiB | 5.520 | 0.355 |
| 1,000,000 | 54.331 | 55.237 | 399 MiB | 54.077 | 2.595 |

`SYSTEM_CLOCK` timers overlap and are not a disjoint phase sum. Fortran
particle-steps/s is null: the actual adaptive integration count is not exposed.

## Invariants and repeatability

- 100,000 particles: all samples active, finite, mass exactly conserved, no boundary contact; height range 100.000–100.000 m. Warm-up lengths were 35, 36 and 37 steps; every sample with the same warm-up length produced the same particle-output SHA-256 (3 hashes for 3 lengths).
- 1,000,000 particles: all samples active, finite, mass exactly conserved, no boundary contact; height range 100.000–100.000 m. All five samples warmed up for 2 steps and produced one identical particle-output SHA-256.
- Pinned 11.1: `grid_conc_*` raw output bytes are identical across the five repetitions at each count (repeatability only, not candidate parity). Decoded-summary hashes differ per run because they include run-specific metadata.
- Heights stay at the 100 m release height because native omega is zero; this is an execution diagnostic, not a trajectory tolerance.

## Blockers to any paired comparison

- #52 has no rule binding the bench-canonical candidate inputs to the ADV-ANA-001 oracle inputs; the pair stays INPUT_EQUIVALENCE_NOT_DEMONSTRATED.
- Candidate regional 72x32 three-level hybrid column and oracle regular_ll_global 32x32x12 hybrid meteorology differ; the shared-height initializer supports RegionalMother only.
- Both disable turbulence, convection, deposition and decay, but the candidate integrates one Petterssen step per 300 s while Fortran uses CTL=5/IFINE=4 internal steps.
- Instantaneous candidate particle state and time-averaged Fortran concentration output have no accepted paired comparison here.

## Limitations

- No paired scientific comparison or full FLEXPART parity verdict.
- GPU strict per-step readback/profile timings include synchronization and auditing.
- GPU warm measurement follows >=3 s same-driver warmup and continues its trajectories; Fortran repetitions restart from release.
- Cold refers to fresh process/device, not flushed OS/disk/driver caches.
- Fortran model wall includes ingestion/output; Docker wrapper and decoder separate.
- No isolated transport timer, GPU timestamp, measured VRAM peak or Fortran particle-step counter.
