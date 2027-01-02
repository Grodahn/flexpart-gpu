# Simulation Flow

This document describes the execution sequence of a typical forward simulation,
from launch to output. It maps FLEXPART concepts to the actual Rust/WGSL
modules and shows what runs on CPU vs GPU.

Two execution paths exist (see [architecture.md](../architecture.md) for
rationale): the **fused Hanna+Langevin** path (production default) and the **separated**
path (diagnostic validation, enabled with `FLEXPART_GPU_VALIDATION=1`). Both use
the same canonical resident Petterssen sequence described in
[the production inventory](../resident-advection.md). Backward retains its
existing separated turbulence operators and signed negative advection timestep.

## High-Level Pipeline — Production (Fused Hanna+Langevin)

```
┌─────────────────────────────────────────────────────────────────────┐
│                          INITIALISATION                             │
│  Load config ─▶ Build GPU context ─▶ Load meteorology ─▶ Init      │
│  (COMMAND,       (wgpu adapter,       (ERA5 GRIB/binary,  release   │
│   RELEASES,       device, queue)        time brackets)    manager,  │
│   OUTGRID,                                                particle  │
│   SPECIES)                                                store     │
└─────────────────────────┬───────────────────────────────────────────┘
                          │
                          ▼
┌─────────────────────────────────────────────────────────────────────┐
│                      TIME LOOP  (per timestep dt)                   │
│                                                                     │
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │ 1. RELEASE            CPU   release/mod.rs                   │   │
│  │    Inject new particles at scheduled source times            │   │
│  └──────────────────────────────┬───────────────────────────────┘   │
│  ┌──────────────────────────────▼───────────────────────────────┐   │
│  │ 2. CANONICAL WIND     CPU→GPU  (once per source change)      │   │
│  │    Prepare #173 U/V/center-W + exact #30 runtime geometry    │   │
│  │    Resolve separate current/predicted #89 time selections   │   │
│  └──────────────────────────────┬───────────────────────────────┘   │
│  ┌──────────────────────────────▼───────────────────────────────┐   │
│  │ 3. BOUNDARY LAYER     GPU   u*, w*, 1/L, h of each grid cell │   │
│  │    Canonical: pbl_derivation.wgsl, once for each analysis    │   │
│  │    Host fields: pbl_diagnostics.wgsl, in each step (#117)    │   │
│  └──────────────────────────────┬───────────────────────────────┘   │
│  ┌──────────────────────────────▼───────────────────────────────┐   │
│  │ 4. VALUES AT THE PARTICLES  GPU  pbl_particle_sample.wgsl    │   │
│  │    Start position and time; gate: pbl_sample_gate.wgsl       │   │
│  └──────────────────────────────┬───────────────────────────────┘   │
│  ┌──────────────────────────────▼───────────────────────────────┐   │
│  │ 5. GPU PHYSICS (ordered passes, single command encoder)     │   │
│  │    5a. Resident Petterssen into private timestep state       │   │
│  │    5b. Fused Hanna+Langevin (turbulence + PBL reflection)    │   │
│  │    5c. Dry deposition                                        │   │
│  │    5d. Wet deposition                                        │   │
│  │                                                              │   │
│  │    queue.submit(encoder)                                     │   │
│  └──────────────────────────────┬───────────────────────────────┘   │
│  ┌──────────────────────────────▼───────────────────────────────┐   │
│  │ 6. READBACK (optional) GPU→CPU                               │   │
│  │    Download particle buffer (at output times or if sync on)  │   │
│  └──────────────────────────────┬───────────────────────────────┘   │
│  ┌──────────────────────────────▼───────────────────────────────┐   │
│  │ 7. OUTPUT GRIDDING    GPU   shaders/concentration_gridding   │   │
│  │    (at output intervals)                                     │   │
│  │    Atomic-add particle masses to concentration grid          │   │
│  └──────────────────────────────────────────────────────────────┘   │
│                                                                     │
│  Advance time:  t ← t + dt                                          │
│  Loop until t ≥ t_end                                               │
└─────────────────────────────────────────────────────────────────────┘
```

## High-Level Pipeline — Validation (Separated Dispatches)

When `FLEXPART_GPU_VALIDATION=1` is set, step 5 above uses the following
separate stages (same scoped equations, separate shaders for easier debugging
and comparison against Fortran):

```
│  ┌──────────────────────────────────────────────────────────────┐   │
│  │               GPU COMMAND ENCODER  (single submit)           │   │
│  │                                                              │   │
│  │  5a. ADVECTION       GPU   canonical resident Petterssen     │   │
│  │  5b. HANNA PARAMS    GPU   shaders/hanna_params.wgsl        │   │
│  │  5c. LANGEVIN        GPU   shaders/langevin.wgsl            │   │
│  │  5d. DRY DEPOSITION  GPU   shaders/dry_deposition.wgsl      │   │
│  │  5e. WET DEPOSITION  GPU   shaders/wet_deposition.wgsl      │   │
│  │                                                              │   │
│  │  queue.submit(encoder)                                       │   │
│  └──────────────────────────────────────────────────────────────┘   │
```

All other steps (release, wind upload, PBL, readback, gridding) are identical.

## Step-by-Step Detail

### 1. Release (`release/mod.rs`)

The `ReleaseManager` checks whether the current simulation time falls within
any active release window defined in `RELEASES`. If so, new particles are
initialised (position, mass, species) and uploaded to the GPU particle buffer.

**FLEXPART 11.2:** `releaseparticles` (`initialise_mod.f90`).

### 2. Canonical Wind Preparation (`simulation/timeloop/meteorology.rs`)

Both production drivers require a validated `CanonicalMeteorologyBracket` and
matching #30 runtime geometry. `prepare_canonical_meteorology` and the retained
`CanonicalMeteorologySlot` prepare persistent scalar U, V and normalized
model-center W GPU owners. No canonical metadata is inferred from legacy wind
fields. Operational legacy-only inputs fail closed pending #32.

Current and signed advanced times are resolved independently through #89.
A step outside source coverage rejects, including when a legacy surface-field
bounds policy permits clamping. The GPU samples each time with the #87/#88/#89 expressions in one kernel (#471);
no sampled particle query or velocity is returned to the host between stages.
The previous dual-wind/one-alpha path is retained only by explicitly named
legacy diagnostic APIs.

### 3. Boundary-layer values — GPU

u\*, w\*, 1/L and the mixing height of each grid cell have two sources. The header of each shader has the equations, the
FLEXPART 11.2 routines and the differences.

| Surface fields | Derivation | Time |
| --- | --- | --- |
| [Canonical bracket](../canonical-timeloop-meteorology.md#surface-input-of-the-pbl-diagnosis-113), on request | `shaders/pbl_derivation.wgsl`, once for each analysis | derive at the analyses, then interpolate, as in 11.2 |
| Host fields, until #117 | `shaders/pbl_diagnostics.wgsl` (`gpu/pbl.rs`), in each step | interpolate the fields, then derive |

The turbulence kernels do not read these grids. Before the transport, `shaders/pbl_particle_sample.wgsl` samples them at the start
position and time of each particle. With canonical weather `shaders/shared_height_density_sample.wgsl` samples the density pair and
`shaders/shared_height_wind_sample.wgsl` the wind there. `shaders/pbl_sample_gate.wgsl` ends the run if a value is missing or invalid,
and turns the horizontal turbulent velocity from along and across the wind into (x, y) for the transport of this step.
For a particle above the mixing height it calculates the turbulent velocities of that place (#643)
([contract](../canonical-timeloop-meteorology.md#boundary-layer-values-at-the-particles-113)).

`io/pbl_params.rs` is a CPU counterpart for tests.

### 4. Advection — GPU

Each particle is advected by the mean wind using the Petterssen
predictor–corrector scheme:

1. Canonical sample at current position and time → (u₀, v₀, w₀)
2. Predict: x\_pred = x + dt · v₀
3. Canonical sample at predicted position and signed advanced time → (u₁, v₁, w₁)
4. Correct: x\_final = x + dt · 0.5·(v₀ + v₁)

Horizontal, vertical and temporal interpolation exclusively reuse #87/#88/#89
through #76/#171. Predictor queries use the existing split signed-cell/fraction
ABI and AGL metres without mutating scientific particles. Corrected state and
all downstream particle physics remain private until whole-step guarded
publication. A fatal U/V/W status in either stage preserves every scientific
particle byte and prevents downstream eligibility.

Velocities [m/s] are converted to grid displacement via `VelocityToGridScale`;
AGL height requires unit vertical scale. Existing turbulent U/V coupling and
boundary clamps remain; changing physical model tops fail closed pending #180.

**Consumer shaders:** `advection_predictor_query.wgsl`, `advection_corrector.wgsl`,
`advection_step_guard.wgsl`, `advection_step_commit.wgsl`.

**Sampling shader:** `shared_height_wind_sample.wgsl` (`interpol_mod.f90:1656-1708`).
`shared_height_wind_qualification.wgsl` checks the prepared winds once per bracket.

**Orchestration:** `gpu/advection_resident.rs`. The #87/#88/#89 kernels keep their
scientific contracts and pinned oracle evidence; the sampler must repeat their bits.

**Fortran reference:** pinned `advance_mod.f90:664-779` (`petterssen_corr`).
This scoped adoption does not establish full FLEXPART boundary/stochastic parity.

### 5. Hanna Turbulence Parameters + Langevin — GPU

In **production mode**, these two stages are fused into a single dispatch
(`langevin_fused.wgsl`). For each particle, the kernel:

1. Reads the sampled values (u\*, w\*, 1/L, h and, with canonical weather, the density pair) of its particle
2. Computes σ\_u, σ\_v, σ\_w, T\_Lu, T\_Lv, T\_Lw, dσ\_w/dz inline
   (Hanna 1982)
3. Updates turb\_u, turb\_v (horizontal Langevin, full dt)
4. Sub-steps turb\_w, which is w/σ\_w, with PBL reflection (Thomson 1987)

This eliminates the intermediate HannaParams buffer (~64 MB for 1M particles)
and one dispatch barrier.

In **validation mode**, these are two separate dispatches:
- `hanna_params.wgsl` writes HannaParams to a per-particle buffer
- `langevin.wgsl` reads HannaParams and applies the Langevin update

**Shaders:**
- `shaders/langevin_fused.wgsl` (production)
- `shaders/hanna_params.wgsl` + `shaders/langevin.wgsl` (validation)

**Dispatch:**
- `gpu/langevin_fused.rs` (production)
- `gpu/hanna.rs` + `gpu/langevin.rs` (validation)

**Shared sources of both modes:** `shaders/hanna_profiles.wgsl` and
`shaders/langevin_update.wgsl`. They name the FLEXPART 11.2 routines and the differences.

**Model top:** `shaders/turbulence_model_top.wgsl`, dispatched by `gpu/turbulence_top.rs`, applies the
model top to the displacement of the turbulence in both modes.

### 6. Dry Deposition — GPU

Particles below `2 · h_ref` (30 m) lose mass with the deposition velocity given by the forcing.
Formula, FLEXPART 11.2 routines and differences: `shaders/dry_deposition.wgsl`.

**Dispatch:** `gpu/deposition.rs`

### 7. Wet Deposition — GPU

Particles lose mass with the scavenging coefficient and the precipitating fraction given by the
forcing. Formula, FLEXPART 11.2 routine and differences: `shaders/wet_deposition.wgsl`.

**Dispatch:** `gpu/wet_deposition.rs`

### 8. Host Readback (optional)

If `sync_particle_store_each_step` is enabled, the full particle buffer is
downloaded from GPU to CPU after each step. In production mode readback is
deferred (fire-and-forget) for maximum throughput.

### 9. Concentration Gridding — GPU (`shaders/concentration_gridding.wgsl`)

On request of the caller, particle masses are added to the cells of the meteorological grid with
atomic integer additions, and the grid is downloaded. The shader header lists the differences from
FLEXPART 11.2 `output_conc` and `conccalc`.

**Dispatch:** `gpu/gridding.rs`

## GPU Command Encoding

### Production (fused Hanna+Langevin)

Dependency-ordered resident advection and physics passes share one caller-owned
encoder and submission. Downstream particle stages operate on private state:

```
encoder = device.create_command_encoder()
encoder.dispatch(pbl_diagnostics)        // per grid cell, host surface fields only
encoder.dispatch(samplers, gate)         // boundary-layer values, density pair and start wind of each particle
advection = ResidentAdvectionStep::encode(...) // two U/V/W samples, predictor/corrector, eligibility
encoder.dispatch(langevin_fused)         // inline Hanna + Langevin + PBL reflection
encoder.dispatch(turbulence_model_top)   // placement or stop at height(nz)
encoder.dispatch(dry_deposition)         // mass survival
encoder.dispatch(wet_deposition)         // mass survival
advection.encode_commit(...)            // all required samples must pass
queue.submit(encoder)
```

### Validation (separated dispatches)

The same resident advection stages feed separated turbulence passes within one
command encoder:

```
encoder = device.create_command_encoder()
encoder.dispatch(pbl_diagnostics)        // host surface fields only
encoder.dispatch(samplers, gate)
advection = ResidentAdvectionStep::encode(...)
encoder.dispatch(hanna)
encoder.dispatch(langevin)
encoder.dispatch(turbulence_model_top)
encoder.dispatch(dry_deposition)
encoder.dispatch(wet_deposition)
advection.encode_commit(...)
queue.submit(encoder)
```

## Comparison with FLEXPART 11.2

The operator order of both models is in the module documentation of
[`simulation/timeloop.rs`](../../src/simulation/timeloop.rs).

| Aspect | FLEXPART 11.2 | GPU |
|--------|---------------|-----|
| Met I/O | `getfields` reads new fields when needed | Canonical wind and geometry upload on source change; operational decoding pending #32 |
| Wind interpolation | CPU, for each particle | GPU #87/#88/#89 at current and predicted positions and times |
| PBL | `calcpar` at the source times, then interpolation | Canonical weather: the same order. Host surface fields: for each step, from interpolated fields (until #117) |
| Convection | Emanuel scheme (`convmix`) | Not in the time loop |
| Advection and turbulence | `advance`, one particle at a time | One dispatch after the other for all particles |
| Deposition | `wetdepo`, `drydepo_probability`, `drydepo_massloss` | Separate dry and wet dispatches |
| Output | `output_conc` | GPU gridding and download on request |
| Nested grids | Supported | Not implemented |

## Source Files

| Module | Path | CPU/GPU |
|--------|------|---------|
| Time loop orchestration | `src/simulation/timeloop.rs` | CPU (async) |
| Release manager | `src/release/mod.rs` | CPU |
| Canonical wind bracket | `src/simulation/timeloop/meteorology.rs` | CPU→GPU on source change |
| Surface fields at the step time | `src/io/temporal.rs` | CPU |
| PBL parameters (CPU ref.) | `src/io/pbl_params.rs` | CPU |
| **Fused Hanna+Langevin (production)** | `src/shaders/langevin_fused.wgsl` | **GPU** |
| **Fused H+L dispatch** | `src/gpu/langevin_fused.rs` | **CPU→GPU** |
| PBL derivation, canonical weather | `src/shaders/pbl_derivation.wgsl` | GPU |
| Values at the particles and their gate | `src/shaders/pbl_particle_sample.wgsl`, `shared_height_density_sample.wgsl`, `shared_height_wind_sample.wgsl`, `pbl_sample_gate.wgsl` | GPU |
| PBL diagnostics, host surface fields | `src/shaders/pbl_diagnostics.wgsl` | GPU |
| GPU PBL dispatch | `src/gpu/pbl.rs` | CPU→GPU |
| Advection consumers | `src/shaders/advection_predictor_query.wgsl`, `advection_corrector.wgsl`, `advection_step_guard.wgsl`, `advection_step_commit.wgsl` | GPU |
| Advection orchestration | `src/gpu/advection_resident.rs` | CPU encode, GPU-resident intermediates |
| Hanna kernel (validation) | `src/shaders/hanna_params.wgsl` | GPU |
| Hanna dispatch (validation) | `src/gpu/hanna.rs` | CPU→GPU |
| Langevin kernel (validation) | `src/shaders/langevin.wgsl` | GPU |
| Langevin dispatch (validation) | `src/gpu/langevin.rs` | CPU→GPU |
| Model top after the turbulence | `src/shaders/turbulence_model_top.wgsl` | GPU |
| Model top dispatch | `src/gpu/turbulence_top.rs` | CPU→GPU |
| Dry deposition | `src/shaders/dry_deposition.wgsl` | GPU |
| Dry deposition dispatch | `src/gpu/deposition.rs` | CPU→GPU |
| Wet deposition | `src/shaders/wet_deposition.wgsl` | GPU |
| Wet deposition dispatch | `src/gpu/wet_deposition.rs` | CPU→GPU |
| Active particle compaction | `src/shaders/compaction.wgsl` | GPU |
| Compaction dispatch | `src/gpu/compaction.rs` | CPU→GPU |
| Concentration gridding | `src/shaders/concentration_gridding.wgsl` | GPU |
| Gridding dispatch | `src/gpu/gridding.rs` | CPU→GPU |
| Particle buffer | `src/gpu/buffers.rs` | GPU memory |
| Coordinate transforms | `src/coords/mod.rs` | CPU + GPU |
| ETEX real-file driver (blocked pending #32 canonical inputs) | `src/bin/etex-run.rs` | CPU (main) |
