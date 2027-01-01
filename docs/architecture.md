# Architecture

## Design Decision: Standalone Rust Binary

`flexpart-gpu` is a **standalone Rust binary**, not an FFI plugin into the
Fortran code. Rationale:

- Avoids Fortran build complexity and mixed-language debugging.
- Full control over memory layout and GPU buffer management.
- Easier to distribute (single binary for crisis operations).
- The Fortran source serves as the **reference specification**, not as runtime
  code. Same inputs → compare outputs.

## High-Level Structure

| Layer | Work | Owner |
| --- | --- | --- |
| Host | Configuration, release scheduling, meteorological input, orchestration and output files | `src/config/`, `src/release/`, `src/meteorology/`, `src/io/`, `src/output/`, `src/simulation/` |
| GPU host layer | Buffers, pipelines and `encode_*` functions that write passes into the encoder of the caller | `src/gpu/` |
| Device | One WGSL kernel per process | `src/shaders/` |

One step of the canonical production route writes all its passes into one command encoder with one
submission:

```
release payload → boundary-layer values of the particles → resident Petterssen advection
  → fused Hanna + Langevin → deposition and decay when active
  → mass ledger audit → compaction when enabled → ledger publication
```

With canonical input the forward driver rejects active deposition and decay, because the mass ledger
does not cover them yet (#34, #37, #39).

The passes after the release work on private particle state. Particles become visible only when the
final publication accepts the whole step. The order is defined in
[`forward/operators.rs`](../src/simulation/timeloop/forward/operators.rs). See
[resident advection](resident-advection.md) for the transport stages and
[simulation flow](science/simulation-flow.md) for each step.

## Source Layout

The [repository map](agent/repo-map.md) lists the files of each task with their contracts and tests.
It is the only list of single files. This table names the directories.

| Directory | Contents |
| --- | --- |
| `src/simulation/` | Forward and backward time loop |
| `src/gpu/` | GPU context, resources and dispatch; `src/gpu/meteorology/` holds the prepared meteorology and its queries |
| `src/shaders/` | WGSL kernels and shared WGSL sources without an entry point |
| `src/meteorology/` | Canonical snapshot, runtime geometry and time contracts, independent of the provider |
| `src/io/` | Provider input, surface-field preparation and NetCDF output |
| `src/output/` | Output contracts |
| `src/physics/` | CPU references for device tests; step parameters and random-number addresses shared with the GPU layer |
| `src/particles/`, `src/release/`, `src/coords/` | Particle layout, release and coordinates |
| `src/pbl/`, `src/wind/`, `src/config/` | PBL state, wind containers and synthetic fields, configuration |
| `src/validation/`, `src/reference/` | Comparison metrics, the mass ledger contract and the reference selection |
| `src/bin/` | Runners, benchmarks, preflight and evidence tools |
| `tests/`, `benches/` | Integration tests and Criterion benchmarks |
| `fixtures/` | Registered inputs, original FLEXPART 11.2 evidence and receipts |
| `scripts/`, `docker/` | Oracle, comparison and CI tools; container definitions |

## Execution Paths

The forward driver has two turbulence modes, selected by an environment variable:

| Mode | Activation | Purpose |
|------|-----------|---------|
| **Fused** (default) | No variable needed | Production. Hanna and Langevin run in one dispatch. |
| **Separated** | `FLEXPART_GPU_VALIDATION=1` | Diagnosis. Hanna and Langevin run in two dispatches with a parameter buffer between them. |

Both modes use the same resident advection. The backward driver always uses the separated stages.

`run_legacy_diagnostic_timestep` is a different route. It uploads two wind brackets and advects with
one interpolation factor. It takes no canonical meteorology and is not evidence for the production
route. `fortran-validation`, `bench-timeloop`, one benchmark and the cases of `corpus-run` without native weather still use it
until their inputs provide a canonical bracket (#520, #682). The revised PBL cases take the [canonical route](canonical-corpus-route.md). `run_timestep` never falls back to it: input without a
canonical bracket is an error.

## CPU / GPU Boundary

- **CPU**: configuration, meteorological input, preparation of the surface fields for the step time,
  release scheduling, output files and orchestration.
- **GPU**: wind interpolation in space and time, PBL diagnostics, all physics for each particle, the
  mass ledger, particle compaction and concentration gridding.

Canonical wind and geometry are uploaded when the source bracket changes. Particle state is read back
only at an explicit boundary.

## GPU Backend (wgpu / WebGPU)

The project uses [wgpu](https://wgpu.rs/) which provides a portable abstraction
over Vulkan, Metal, DX12, and OpenGL. Compute shaders are written in WGSL.

| Host GPU | Backend | `WGPU_BACKEND` |
|----------|---------|-----------------|
| NVIDIA (Linux) | Vulkan | `vulkan` |
| AMD (Linux) | Vulkan (RADV) | `vulkan` |
| Intel (Linux) | Vulkan (ANV) | `vulkan` |
| Windows | Vulkan or DX12 | `vulkan` or `dx12` |
| Apple Silicon | Metal | `metal` |
| No GPU (CI) | Vulkan (Lavapipe) | `vulkan` |
| No hardware GPU (dev) | Software WGSL fallback (Lavapipe/WARP) | `vulkan` (Lavapipe) or `dx12` (WARP) + `FLEXPART_GPU_SOFTWARE=1` (real WGSL path; timings are not GPU performance values) |

Unset or `auto` leaves the choice to `wgpu`. An explicit value opens only the named
backends and fails when none of them has a suitable adapter.

## Docker Environment

All development and execution can happen inside Docker containers for
reproducible builds and portable GPU access.

The two main images:

| Image | Location | Purpose |
|-------|----------|---------|
| `flexpart-gpu` | `docker/Dockerfile.gpu` | Ubuntu 22.04 + Vulkan + Rust + eccodes + netcdf |
| `flexpart-gpu-oracle-fortran` | `docker/Dockerfile.fortran-resolute` | FLEXPART 11.2 for oracle comparison |

Named volumes (`cargo-home`, `cargo-target`) persist the Rust build cache
between container restarts. Compose files are under `docker/`. See
[development.md](development.md) for usage.

## Relationship to Fortran FLEXPART

The Fortran FLEXPART codebase (in `../flexpart/`) is the **validation oracle**,
not a runtime dependency. The relationship:

- Same physics equations, same algorithms (Petterssen, Hanna, Langevin, Thomson).
- Independent implementations (Fortran vs Rust+WGSL).
- Validation by comparing outputs on identical inputs.
- Known architectural differences are documented in
  [evaluation.md](evaluation.md).
