# Known Limitations and Open Questions

This document tracks deliberate simplifications, inherited choices, and
not-yet-implemented features in `flexpart-gpu`. Each item includes its
scientific impact, affected files, and — where applicable — what would be
needed to resolve it.

## 1. Neutral σ\_v = σ\_w in the Hanna Parameterisation

**Status:** resolved, same as the original

FLEXPART 11.2 sets σ\_v = σ\_w in neutral conditions on purpose and cites Hanna (1982), Eq. 7.26
(`turbulence_mod.f90:311-318`). The candidate does the same. An earlier version of this page
questioned the choice.

## 2. Additive σ Floor Values

**Status:** resolved, same as the original

FLEXPART 11.2 also adds 10⁻² m/s to each σ (`turbulence_mod.f90:309,317`). The differences that do
exist are listed in [`hanna_profiles.wgsl`](../../src/shaders/hanna_profiles.wgsl) and
[`langevin_update.wgsl`](../../src/shaders/langevin_update.wgsl).

## 3. Convection (Emanuel Scheme) Not Yet Implemented

**Severity:** medium for tropical/deep-convective scenarios ·
**Status:** not yet implemented

The Fortran FLEXPART `convmix` routine (Emanuel convective scheme) is not
yet ported. Particles in deep-convection environments will not be
redistributed vertically by convective mass fluxes.

**Impact:** for the primary use case (European industrial accidents, Seveso
sites), deep convection is rare and the effect on surface concentrations is
small. For tropical or summertime thunderstorm scenarios, vertical mixing
will be underestimated.

**Files:** `src/physics/convection.rs` (stub/simplified version exists)

**To resolve:** port the full Emanuel scheme from `convect.f90` /
`convmix.f90`.

## 4. Nested Output Grids Not Yet Implemented

**Severity:** low · **Status:** not yet implemented

Fortran FLEXPART supports nested grids for higher-resolution output near
the source. `flexpart-gpu` currently supports a single output grid.

**Impact:** users needing high-resolution output near the source must run
with a uniformly fine grid, which increases memory and compute cost.

**To resolve:** extend `concentration_gridding.wgsl` and
`gpu/gridding.rs` to support multiple output grids with different
resolutions and domains.

## 5. Single Deposition Velocity / Scavenging Coefficient per Particle

**Severity:** low · **Status:** design choice

The dry and wet deposition GPU kernels apply a single deposition velocity
(v\_d) and scavenging coefficient (λ) per particle. All four species mass
slots on each particle receive the same survival factor.

This is correct when all species share the same deposition properties, but
will need extension for multi-species simulations where species have
different v\_d or λ values.

**Files:** `src/shaders/dry_deposition.wgsl`, `src/shaders/wet_deposition.wgsl`

**To resolve:** pass per-species v\_d / λ arrays and compute per-slot
survival factors in the shader.

## 6. No Pole or Date Line Handling in Coordinates

**Severity:** low · **Status:** out of scope for current use case

The coordinate system (`src/coords/mod.rs`) uses a regular lat–lon grid
without wrapping at the date line (180°) or special handling at the poles.
`dx_meters_at_latitude(90°)` correctly returns 0, but particles reaching
the pole or crossing the date line are not handled.

**Impact:** none for the target domain (European Seveso sites). Would need
attention for global or polar simulations.

**Files:** `src/coords/mod.rs`

## 7. f32 Precision Throughout

**Severity:** low · **Status:** deliberate

All GPU computation uses `f32`. This is justified in `AGENTS.md`:
Monte Carlo convergence (1/√N) dominates over floating-point precision for
particle counts typical of emergency-response scenarios (10⁴–10⁶ particles).

CPU/GPU parity tests enforce max relative error < 10⁻⁴ between the `f32`
GPU path and the `f32` CPU reference.

For very long simulations (weeks) or very high particle counts, accumulated
rounding in position updates could become significant, but this has not been
observed in ETEX-scale validation.

## 8. Hanna Physics Duplicated Across Shaders

**Status:** reduced

The production and validation kernels compile the same `hanna_profiles.wgsl` and
`langevin_update.wgsl`. These copies remain:

- `src/physics/hanna.rs` and `src/physics/langevin.rs`, the CPU counterparts used by device tests.
- The vertical substep loop, written in `langevin_fused.wgsl` and `langevin.wgsl`.
- `src/shaders/particle_step.wgsl`, abandoned and unused (#132).

## Summary

| # | Item | Severity | Status |
|---|------|----------|--------|
| 1 | Neutral σ\_v = σ\_w | None | Resolved, same as the original |
| 2 | Additive σ floors | None | Resolved, same as the original |
| 3 | No convection (Emanuel) | Medium | Not yet implemented |
| 4 | No nested grids | Low | Not yet implemented |
| 5 | Single v\_d / λ per particle | Low | Design choice |
| 6 | No pole / date line | Low | Out of scope |
| 7 | f32 precision | Low | Deliberate |
| 8 | Hanna physics duplicated across shaders | Low | Reduced |
