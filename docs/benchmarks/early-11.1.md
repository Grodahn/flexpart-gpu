# Early pinned 11.1 benchmark (#199, #225)

The current series is **`early-11.1-v2`** (#225), defined by the versioned
[v2 manifest](../../fixtures/benchmarks/early-11.1-v2.json). It measures the
normal production GPU transport path of the #190 prepared shared-height vector
next to the pinned FLEXPART 11.1 executable. The two workloads are
**non-comparable**: every report carries `scientific_verdict = NON_COMPARABLE`
and `speedup = null`. The series migrates benchmark infrastructure only; it does
not change transport algorithms, shaders, meteorological transformations,
particle representations or scientific tolerances.

The [15 December 2026 v2 report](early-11.1-v2-20261215.md) and its
[frozen per-run receipts](../../fixtures/benchmarks/results/early-11.1-v2-20261215.json)
retain the first v2 hardware/reference campaign.

The historical Stage A series `stage-a-pre-197-pre-198`
([v1 manifest](../../fixtures/benchmarks/early-11.1-v1.json),
[21 October 2026 report](early-11.1-stage-a-20261021.md),
[receipts](../../fixtures/benchmarks/results/stage-a-20261021.json)) is immutable
and no longer runnable; see [Historical Stage A (v1)](#historical-stage-a-v1).
The launcher verifies the git blob identity of those three files before and after
every campaign, and both the launcher and `bench-canonical` reject the v1 series,
schema and manifest.

## Path audit (v2)

| Regime | Executed path | Scope |
|---|---|---|
| `canonical-production` | `bench-canonical`: `ForwardTimeLoopDriver::new_with_mode(DeterministicAdvectionOnly)` with `ForwardXDisplacementScaling::StageLocalLatitude`; meteorology prepared on the driver's own `meteorology_context()` by `SharedHeightSource::upload` + `SharedHeightPreparer::initialize(RegionalMother)` / `prepare` (U/V) and `SharedHeightWSource::upload` + `SharedHeightWPreparer::prepare` (W) for both bracket members; adopted through `CanonicalMeteorologyBracket::from_shared_height_vector` and `prepare_canonical_meteorology` into a retained `CanonicalMeteorologySlot`; every step is `ForwardTimeLoopDriver::run_timestep` | #273 deterministic advection: release, resident Petterssen, mass-ledger audit/publish. No PBL, Hanna, Langevin, PBL reflection, convection, deposition, decay, settling or compaction. Strict per-step particle synchronization and profiling enabled. |
| `pinned-11.1-fortran` | Clean manifest-pinned upstream `FLEXPART` executable, existing frozen Docker build/runtime profile, generated `ADV-ANA-001` options | Advection-only with `LTURBULENCE=0`, `LCONVECTION=0`, inert `SPECIES_024`; full ingestion, adaptive internal integration (CTL=5, IFINE=4) and concentration output. |

The binary's GPU regression test checks the routes the v2 series must not use.
A legacy #173 `CanonicalMeteorologyBracket::new` cannot be built from the v2
inputs: they carry no center-W field, so construction fails at input validation
before any driver or transport-boundary check is reached. (On `c434d7a` the v1
binary's legacy bracket failed later, at the transport-boundary identity check.)
The same test checks that `run_legacy_diagnostic_timestep` is refused in the
deterministic mode, that a bracket without native W is refused, and that the old
WIP geometric center-W choice is refused before a valid `run_timestep`. That the
binary itself never takes a legacy route is enforced by the launcher. It rejects
binary sources that name a legacy route, and run receipts whose
`transport_path`, `physics_operators`, shared-height or native-W evidence
deviate from the declared route. There is no
CPU fallback: `FLEXPART_GPU_SOFTWARE`, `FLEXPART_GPU_PBL_CPU`,
`FLEXPART_GPU_VALIDATION` and `FLEXPART_GPU_COMPACTION` are pinned, and a
software WGSL adapter exits with `performance requires hardware GPU`.

### Deterministic mode

`DeterministicAdvectionOnly` (#273) is an existing driver mode, not a new
production option. It removes the stochastic operators the v1 issue listed as a
blocker, and its `ForwardStepMeteorology::CanonicalOnly` input means the legacy
wind/PBL surface fields are not consumed at all. Its admission rules hold for this
workload: one release, one passive gas (inline `AIRTRACER` carrier with
`SPECIES_024` `pdensity = -0.9E+9`), transport carrier present, no spatial sort
or deposition-probability output. Each step's Philox counter must stay unchanged
(no stochastic draw); the binary checks this after every step.
`StageLocalLatitude` (#286) is the x-displacement scaling admitted only in this
mode and replaces v1's fixed release-latitude scale. The candidate therefore
integrates one Petterssen step per 300 s synchronization interval; Fortran uses
its own internal CTL/IFINE substeps. Matching switch names do not establish
operator equivalence.

### Outdated #225 assumptions

Rechecked on `main` at `c434d7a`:

- The v1 binary still fails, now at the transport boundary: `incompatible
  canonical composition: transport boundary vector/source/target/context
  identity`. `CanonicalMeteorologyBracket::new` cannot produce a run-owned
  prepared vector.
- The turbulence blocker is obsolete: #273 provides the deterministic mode above.
- Shared-height initialization is no longer a fixed `(0, 0)` column: the
  `RegionalMother` initializer selects, on the device, the first y-then-x column
  with `ps > 100000 Pa`.
- Native W must be the #30 normalized interface omega
  (`omega_interface_flexpart11_pinmconv_v1`, Pa/s, positive pressure increasing);
  the unverified WIP branch's geometric level-center W is rejected by
  `SharedHeightWSource::upload` and by the binary's regression test.
- The mass ledger requires `(end - start) % dt == 0`; v1's `235900` end time is
  not aligned, so v2 ends at `20240102000000`.
- The Stage A report received the #259 erratum (`36429e6`) after `27d9229`; the
  launcher pins its current blob.

## Input provenance (v2)

Each candidate value in the manifest's `provenance` table names its manifest
pointer, unit, source files (SHA-256 after CRLF-to-LF normalization, plus a JSON
pointer or a whitespace-collapsed anchor), consumer and reason, and one relation
to the pinned oracle input. The launcher re-derives every value from those
sources before any run and fails closed on a stale hash, a missing anchor, a
changed value or a missing quantity. Oracle-side citations are hash-bound to
pinned file identities in the launcher. The cited `SPECIES_024` fixture must
equal the pristine checkout's `examples/Tracer/SPECIES/SPECIES_024`, which the
Fortran run consumes. Relations: `same_value`, `different`, `not_comparable`,
`not_demonstrated` and `not_consumed`. None of them is a #52 equivalence rule.

A `same_value` relation is value-checked only where its oracle citation is a
JSON pointer (for example surface pressure in the reference profile). Where it
is a text anchor, the launcher checks only that the cited code or option line
exists in the hashed file. This applies to the generator lines that write the
case wind/omega into model-level U/V, 10 m U/V and GRIB 135, and to
`LSYNCTIME`, `RELEASES` and `PDENSITY`. For the wind and omega entries, the case
value itself is pointer-checked against the candidate value in `sources`. The
claim is therefore that the generator writes the case value, as cited, not an
independent decode of the generated GRIB.

| Quantity | Candidate (unit) | Relation | Resolution |
|---|---|---|---|
| Surface pressure | 101325 Pa | same_value | Oracle generator and reference profile use 101325 Pa. v1's 100000 Pa was the #30 column fixture's own reference pressure (`replaces` records it), and v1's separate 100000 Pa PBL surface block has no v2 consumer (`not_consumed`). |
| Model-level wind U/V | 10 / 0 m/s | same_value | `ADV-ANA-001` case wind; generator writes it unsheared on every level. |
| 10 m wind U10/V10 | 10 / 0 m/s | same_value | Generator writes 10U/10V equal to the case wind; v1 had none, and #184 requires them. |
| Native vertical motion | 0 Pa/s interface omega | same_value | Case `w = 0` written as GRIB 135 omega. Zero is unit-invariant; the binary rejects nonzero omega because #52 defines no m/s-to-Pa/s rule. |
| Vertical coordinate, T, q, T2m, Td2m | #30 three-level hybrid column | different | Existing #30 column; the oracle uses its 12-level global profile. Listed, not aligned. |
| Orography | 250 m | not_comparable | AGL transport is terrain-relative; the generator writes no orography to compare. |
| Horizontal grid | regional 72x32, 0.25 deg from 6 E / 47 N | different | v1 origin/spacing; widened from 32 to 72 columns so the full 24 h window at 10 m/s stays inside the grid for any warm-up length. Oracle: `regular_ll_global` 32x32. `RegionalMother` supports regional grids only. |
| Shared AGL target | `regional_mother` | not_comparable | Device-selected column and heights recorded per run (`/shared_height/...`). |
| Transport top | derived | not_comparable | Device-derived from the shared target; recorded per run with the `100 * nxmax / 3e5` margin (`advance_mod.f90:879,893`). |
| Physics operators | `deterministic_advection_only` | not_demonstrated | Same disabled switches by name; Fortran substeps differ. |
| x-displacement scaling | `stage_local_latitude` | not_demonstrated | Admitted deterministic-route option. |
| Synchronization interval | 300 s | same_value | Case `lsynctime_s`. |
| Release point | 10 E, 50 N, 100 m AGL | same_value | Case and `RELEASES` geometry. |
| Species carrier | `-0.9E+9` | same_value | Explicit `SPECIES_024`/`AIRTRACER`. |

The launcher also writes each count's #52 oracle input-equivalence report
(`input-equivalence-<count>.json`, the existing `ADV-ANA-001` case-vs-Fortran
rules) and records the benchmark pair as `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`,
because no #52 rule binds the `bench-canonical` inputs.

Every synchronized particle state is inspected: finite coordinates, all particles
active, exactly unchanged 1 kg species mass, strict interior horizontal location
and `0 < z < top`. These are execution diagnostics, not a scientific trajectory
tolerance.

## Reproduce (v2)

Use Python 3.11+, Cargo, Docker Desktop/Linux, a hardware GPU adapter and a
pristine pinned reference checkout with LF source bytes; read
[reference setup](../reference-environment.md). The candidate checkout must be
clean and committed, a descendant of the manifest's `baseline_commit`, with no
production-path change since it. A pristine checkout can be created inside
`target/`:

```text
git clone --no-checkout https://gitlab.phaidra.org/flexpart/flexpart.git target/flexpart-reference
git -C target/flexpart-reference config core.autocrlf false
git -C target/flexpart-reference checkout c70586c2b7f5258850705325881c61f557ea9bd8
python scripts/test_benchmark_early.py
cargo test --release --bin bench-canonical
python scripts/benchmark_early.py --checkout target/flexpart-reference --output target/early-benchmark/<new-v2-run>
```

The output directory must be new and under this checkout's `target/`. The launcher
builds the release binary once, delegates the Fortran build to
`oracle_build_cache.py`, freezes the manifest in `scenario.json`, regenerates the
Fortran options and synthetic GRIB per count, and runs five independent processes
per engine and count in alternating order. A software-only or missing hardware
adapter marks `hardware_evidence = BLOCKED` and fails the campaign.

The series identity is pinned. The launcher accepts only the tracked
`early-11.1-v2.json` and requires its git blob, the `bench-canonical.rs` blob,
the production-path listing (against `baseline_commit`) and the normalized
start/end snapshot hashes to equal the measured campaign's values. Any change
to the manifest, the binary or a production path therefore needs a new
versioned series, not another `early-11.1-v2` run.

Known limitation: warm-up runs for at least 3 wall seconds within the declared
travel budget of 270 steps (the 24 h meteorology window minus the measured
hour). An adapter faster than about 11 ms per 100k-particle step exhausts that
budget and fails closed with `warm-up exceeds the declared travel budget`.
Measuring such hardware needs a new series with a longer window. The MX150 used
here needed about 80 ms per step (35–37 warm-up steps).

## Timing and artifacts

`report.json` and `report.md` contain aggregate distributions, successful and
requested sample counts, per-run errors, provenance, hardware evidence, #52
records, scientific blockers and a null speedup. Each candidate receipt contains
adapter/backend/driver, particle count, warm-up and measured epochs and steps,
simulated seconds, preparation timings (`meteorology_source_seconds`,
`driver_init_seconds`, `shared_height_encode_submit_seconds`,
`status_readback_seconds`, `canonical_adoption_seconds`,
`cold_first_step_seconds`), the per-step phases, the full particle-byte SHA-256,
the shared-height target identity, selected column, device heights and top,
native-W statuses, input hashes and the echoed configuration.

Candidate measured wall time covers 12 steps (one simulated hour) after a warm-up
of at least three wall seconds and two steps, and includes encoding/submission,
profiling waits, strict per-step particle D2H and the invariant audit. With
compaction disabled, `post_submit_sync_ms` is the driver window that contains the
strict particle readback. Step timers are host wall intervals, not GPU
timestamps; `submit_to_poll_ms` is a blocking poll duration, not device time.
Unexposed GPU timestamps and peak memory are null. Fortran timing, peak RSS and
`SYSTEM_CLOCK` diagnostics follow the Stage A rules below; Fortran
particle-steps/s stays null.

These measurements do not close #46/#116/#263, do not claim production readiness,
FLEXPART parity or a speedup.

## Historical Stage A (v1)

Provenance marker of the Stage A campaign: **GPT6.1 Sol**. The text below
describes the immutable `stage-a-pre-197-pre-198` series as it was measured.

After #197, production drivers require the complete prepared shared-height U/V/W
handoff. The Stage A fixture still supplies the historical #173 native center-W
handoff and therefore fails closed on the migrated drivers. Its retained
measurements describe their recorded candidate revisions.

| Regime | Executed path | Scientific scope |
|---|---|---|
| `legacy-diagnostic` | `fortran-validation`, `bench-timeloop`, Criterion timestep group and `compare-fortran.sh`: `canonical: None`, `run_legacy_diagnostic_timestep` | Historical synthetic diagnostic; old March reports are not current production performance. The scientific validation report used 10.4, not pinned 11.1. |
| `canonical-production` | `bench-canonical`: #173 `prepare_canonical_meteorology`, retained `CanonicalMeteorologySlot` / resource Arc, actual `ForwardTimeLoopDriver::run_timestep`, #76/#171 resident queries | #112 native equal-column U/V/center-W path, GPU PBL, fused Hanna/Langevin, zero deposition/decay forcing; no convection. Strict per-step particle synchronization and profiling enabled. |
| `pinned-11.1-fortran` | Clean manifest-pinned upstream full `FLEXPART` executable, existing frozen Docker build/runtime profile, generated `ADV-ANA-001` options | Advection-only with `LTURBULENCE=0`, `LCONVECTION=0`, inert `SPECIES_024`; full ingestion, integration and concentration output. |

At Stage A, `forward/operators.rs` always encoded Hanna/Langevin and
`ForwardTimeLoopConfig` exposed no turbulence switch, so the acceptance case could
not become a canonical advection-only workload (superseded by #273). Other finite
mismatches: regional 32x32x3 native canonical inputs versus the 32x32x12 global
synthetic Fortran GRIB profile; fixed release-latitude canonical horizontal
velocity conversion; instantaneous particle state versus time-averaged
concentration. Stage A used invariant native tops and zero mean W.

Stage A reproduction (no longer runnable on current drivers):

```text
python scripts/benchmark_early.py --checkout <pristine-flexpart> --output target/early-benchmark/stage-a-first
```

Common rules that v2 keeps: the launcher builds the release binary once and
selects it from Cargo's machine-readable artifact receipt; no upstream source or
particle cap is patched; immutable Docker image, compiler/packages, build flags,
binary and object hashes are retained; the pristine checkout and binary are
verified again after actual Fortran execution; prepared inputs must match their
generation hashes before each reference run and remain unchanged during it.
Fortran repetition one is the process-cold sample; later processes reuse OS/image
caches. No best-sample speedup is reported.

Fortran model wall time is measured inside the container around the genuine full
executable, including meteorology decode and output; host Docker invocation wall
is separate. Linux child peak RSS is available, and the pinned executable's
`SYSTEM_CLOCK` diagnostic timers for wind reading, time manager, first timestep
and particle-file writing are retained. Those scopes overlap and are not a
disjoint phase sum; particle-file time excludes other concentration
serialization. The actual particle integration-call count is not available, so
Fortran particle-steps/s is null. No transport-only, transfer-only or
serialization-only Fortran timer is claimed.
