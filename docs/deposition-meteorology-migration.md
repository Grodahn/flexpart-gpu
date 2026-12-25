# Deposition meteorology consumer migration (#114)

Provenance marker: **Opus 5.5**.

Authority: FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`,
flex_extract 7.1.2 `e0005c99ac81d12faa45a8ff799debbd592b0dc0`. Tracker: #77.
The per-field matrix is the [machine-checked inventory](../fixtures/deposition/meteorology-consumer-inventory-v2.json),
locked by [its test](../tests/deposition_meteorology_inventory.rs).

## Result

**No current production deposition kernel samples meteorology, so there is
nothing to migrate.** The [dry kernel](../src/shaders/dry_deposition.wgsl) and
the [wet kernel](../src/shaders/wet_deposition.wgsl) read only:

| Kernel | Binding | Class | Owner of its derivation |
| --- | --- | --- | --- |
| dry | `particles` (`pos_z` m AGL against `2*href`, `mass[s]`) | particle state | existing particle ABI |
| dry | `deposition_velocity_m_s` (`vdep`, m/s per species) | external process coefficient | #36 (resistances), #37 (integration) |
| dry | `params` (`dt`, `href=15 m`) | run configuration | existing config |
| wet | `particles` (`mass[s]`) | particle state | existing particle ABI |
| wet | `scavenging_coefficient_s_inv` (`wetscav`, 1/s per species) | external process coefficient | #33 (rates), #34 (integration) |
| wet | `precipitating_fraction` (`grfraction`, 1) | external process coefficient | #33 |

The coefficients come from `ForwardStepForcing`. The host materializes them
and uploads them explicitly; corpus cases use constants. No interpolation or
sampling of meteorology happens on this path. So there is no competing legacy
deposition meteorology path to retire. The CPU modules
[`physics::deposition`](../src/physics/deposition.rs) and
[`physics::wet_scavenging`](../src/physics/wet_scavenging.rs) are
diagnostic only and are not reachable from either production driver.

The backward driver runs both kernels inside the canonical #76/#171
production step. Its transaction publishes particle
changes when the shared transport status is valid. The forward #38 ledger rejects
active wet or dry forcing before release until #34 and #37 supply mass
credits at their required operator boundaries. The explicit forward
diagnostic route still exercises the existing coefficient consumers.

Deriving `vdep`, `wetscav` or `grfraction` from canonical meteorology would
mean implementing `getvdep`/`get_wetscav` on the GPU. That is new deposition
physics, explicitly outside #114.

## Inventory summary

FLEXPART field order and timing matter for the future owners:

- **Dry (`getvdep`)**: computed **on the grid at each source time**
  (`getfields_mod.f90:1052-1073`, `drydepo_mod.f90:867-1051`). Inputs: `ustar`,
  `tt2`, `ps`, `1/oli`, `ssr`, surface `rh` derived from `td2`, the source-memory
  `lsprec+convprec` member sum, snow depth, land-use fractions and a season
  derived from `bdate+wftime(n)` and latitude. The derived `vdep` is then
  interpolated bilinearly and linearly in time to the particle
  (`drydepo_mod.f90:827-865`). Raw meteorology is never sampled at the particle.
  The precipitation input is the source-time member, not the #119 particle-time
  rate. Every input row is `BLOCKED` on #36; `DRY-SEASON` also lacks a
  canonical representation.
- **Wet (`get_wetscav` via `interpol_rain`)**: per particle at `itime`
  (`wetdepo_mod.f90:204-433`, `interpol_mod.f90:1209-1582`). Inputs: LSP and CP
  through the `dt/3` path, total cloud cover, cloud water and temperature at
  level `kz` through ordinary `/dt` blends, and `icmv`-masked cloud
  bottom/top. LSP/CP are `BLOCKED` on #227 (particle scale) and #33 (consumer).
  Cloud fields, the level-index temperature and cloud bounds are `BLOCKED` on
  #33. `numpf=3`/`RRINT=1` are `BLOCKED` and rejected fail-closed:
  #212 decided [`MISALIGNED`](research/rrint1-numpf3-timing-11.2-212.md), and #32
  owns the input admission.
- **`NOT_APPLICABLE`**: 10 m winds and model-level humidity/pressure are not
  consumed by pinned deposition. Species parameters are not meteorology
  (#33/#35/#36).

No row is `MIGRATED`. The lock test rejects a `MIGRATED` row, a meteorology
kernel binding, an unlinked `BLOCKED` row and unknown canonical field names.
Anyone who adds a real consumer must replace that guard with production evidence.

## #119 particle-scale assessment

`prepare_precipitation_time_samples` is a bounded validation API:

- Per query it allocates four full-grid #87 planes plus query, uniform and
  parameter buffers, and encodes 4 copies, 4 #87 dispatches and 1 #119 dispatch.
- Memory is `queries x 4 x cell_count x 4 B`. For 10^6 particles on a
  720x360 grid that is about 4.1 TB.
- `precipitation_temporal.wgsl` is `@workgroup_size(1)`, reads element `[0]`
  of four one-sample buffers and takes its time weights and `output_pair` from a
  per-query uniform. One dispatch cannot evaluate N lanes.
- #87 query buffers are built from host `(x, y)` pairs. #171 resident sampling
  rejects accumulated fields and cannot address #207 member planes.

A pair-shared, resident, lane-parallel path is feasible in principle: all
forward lanes share one `itime`, so one memory pair per step. But it needs a
new WGSL kernel and a resident #207 adapter. Under the #114 stop rule that is
split out as [#227](https://github.com/Grodahn/flexpart-gpu/issues/227),
with measurable memory/dispatch bounds, bitwise identity to the existing
batch API, and dual-adapter acceptance. The validated #119 batch API is
unchanged. #227 is [implemented](precipitation-resident-sampling.md); no
deposition consumer uses it yet (#33/#34).

## Production evidence

`cargo test --lib deposition_production_tests -- --nocapture --test-threads=1`
runs the [production regression](../src/gpu/meteorology/deposition_production_tests.rs)
on the real canonical drivers. The backward case uses a capacity of 130,
an active prefix of 67 particles at 5 m AGL, per-slot `vdep`, uniform
`wetscav=0.1 s-1` and `grfraction=0.5`. It checks the capacity validation,
the existing kernel formulas at relative tolerance `1e-6`, inactive-tail
preservation and atomic rejection on an independent query failure. The
forward case checks that both missing mass-credit handoffs are rejected before
the submission, with unchanged particle bytes and a successful stable retry. Both drivers reject missing canonical
meteorology.

Run it once per adapter (set `FLEXPART_GPU_SOFTWARE=1` for software WGSL).
Required software CI (`gpu-transport-physics`, step *Prove canonical deposition
consumer boundary (#114)*) runs the inventory lock and this regression with
`FLEXPART_GPU_VALIDATION`/`FLEXPART_GPU_COMPACTION` set to `0/0`, `1/0` and `0/1`.
Each run writes `target/ci-gate/deposition-meteorology/report-<adapter_class>.json`
with the revision, adapter, shader SHA-256, source snapshot hashes and sampled
backward lanes. The evidence covers coefficient consumption and admission.
Deposition parity and meteorology migration have their own proof obligations.

## Status

#114 stays open. Its claim is met vacuously for the current kernels. But #119
assigned the pair-shared particle-scale precipitation query to #114, and that
is now blocked on #227. Process physics remains with #33/#34 (wet) and
#35/#36/#37 (settling/dry).
