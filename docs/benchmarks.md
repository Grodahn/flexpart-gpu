# FLEXPART-GPU Benchmark Suite

> **Current-path warning (#199):** the Criterion timestep group, `fortran-validation`,
> `bench-timeloop` and `compare-fortran.sh` below execute **legacy-diagnostic**
> advection (`canonical: None`, `run_legacy_diagnostic_timestep`). They do not measure
> current canonical production and support no speedup claim. The canonical production
> binary is `bench-canonical`. The [11.2 diagnostic campaign](benchmarks/early-11.2-diagnostics-v1.md)
> records separate hardware and original timings. The [paired successor workload](benchmarks/early-11.2-paired-v1.md)
> and the real ERA5 workload of #466 are measured at 100,000 and 1,000,000 particles in the
> [integrated transport benchmark V2](benchmarks/integrated-transport-v2.md). The current GPU baseline on ERA5,
> also for a spread population, is [V3](benchmarks/integrated-transport-v3.md).

This project ships a Criterion benchmark suite in `benches/advection.rs` that covers:

- per-stage GPU kernels (advection, Hanna, Langevin, dry/wet deposition, concentration gridding),
- a legacy diagnostic forward time-loop benchmark (`ForwardTimeLoopDriver::run_legacy_diagnostic_timestep`),
- CPU reference baselines for the same stages and an end-to-end CPU step benchmark.

## Hardware campaign coordination

Ordinary local device verification is hardware-first as described in
[the GPU contract](GPU_CONTRACT.md#hardware-and-backend-policy). Formal
hardware qualification and benchmarks remain separate measured tasks. Reuse
the owning issue or a focused linked follow-up if extra proof is needed.
Bind implementation and evidence identities, exact workloads and commands,
adapter/backend/driver, criteria, stop limits and output artifacts. Do not
waive a required gate or treat pending evidence as a pass.

Use one hardware worker at a time on the shared host, including routine
functional tests across worktrees. Acquire the existing directory lock
`FLEXPART_DATA_ROOT/Target/gpu-measurement.lock` before launching a physical
device test and hold it through child-process completion. Identify the owner
(host, PID, task and revision); release only the directory acquired by that
worker, and never take over a live or unverified stale lock. Use explicit
physical Vulkan selection (on Windows, `WGPU_BACKEND=vulkan`,
`FLEXPART_GPU_SOFTWARE=0`, `WGPU_FORCE_FALLBACK_ADAPTER=0`), and verify the
actual adapter in the evidence. A busy or absent adapter is not permission
for a silent software retry.

Use one designated local worker to coordinate pending requests until the
small lock-aware queue wrapper of
[#725](https://github.com/Grodahn/flexpart-gpu/issues/725) is qualified.
Keep worktree/revision and exact test commands with each request; waiting
should be process-side rather than repeated agent/tool polling. Give the
declared Europe-scale campaigns and their exclusive preparation priority.
Do not run CPU-intensive builds, software-WGSL suites, oracle/preparation
jobs or other hardware tests concurrently with exclusive timing windows.
Light source and documentation work may continue. Build test executables
before the exclusive timing window.

The [historical Phase F campaign](benchmarks/m2-hardware-campaign.md) qualified the individual options.
The [integrated M2 qualification](benchmarks/m2-phase-f-integration-v1.md) checks the canonical runner.
The [21-day Europe run](benchmarks/europe-21d-50m-614-result.md) and the [M2 verdict](benchmarks/m2-acceptance-verdict.md) finish the campaign.

Batch compatible hardware checks where this avoids redundant setup, but bind
each result to the actually tested revision, shader, inputs, backend and
configuration. A relevant intervening change invalidates reusable evidence;
repeat affected checks. Retain failures, including device loss and allocation
failure; an unavailable adapter is not a pass. Never use software-WGSL wall
time as hardware throughput. For hardware discrepancies, file a focused
reproduction or correction with the first failing evidence.

The MX150 is a constrained reference device, not the optimization target.
Use declared device and host budgets, actual allocator behavior and adapter
limits. Compare like-for-like workloads and report active as well as
dispatched work, memory peaks and preparation versus transport time. Treat
larger-memory and integrated adapters as separate measured configurations;
unmeasured capacity or speed is a projection. Do not change frozen campaign
budgets after a failure to obtain a passing result.

## Scenarios

Three named scenarios are always present: `1M`, `10M`, `100M`.

Each scenario runs at `min(target_particles, FLEXPART_BENCH_MAX_PARTICLES)`. When clamped
below target, the label becomes `10M (scaled_250.00K)` etc. **A scaled run does NOT
represent the named scenario** — at low particle counts the GPU dispatch overhead dominates
and the results are meaningless for speedup analysis.

## Determinism

Benchmarks are deterministic by construction:

- fixed synthetic meteorology and surface fields,
- deterministic particle initialization (index-driven hash, no system RNG),
- fixed Philox key/counter for Langevin updates,
- fixed deterministic deposition/scavenging forcing vectors.

Given the same binary, backend, and environment variables, inputs are identical across runs.

---

## Methodology: how to produce usable GPU vs CPU numbers

### Common pitfalls

| Pitfall | Why it invalidates results |
|---------|--------------------------|
| **Running at 1K particles** | GPU dispatch latency (~50–200 µs) dominates; you measure overhead, not compute throughput. |
| **Comparing `base` vs `new` in Criterion** | They represent consecutive runs of the *same* benchmark, not GPU vs CPU. |
| **Mixing readback modes** | GPU with `SYNC_HOST=1` does a full buffer download each step; comparing that to GPU-no-readback conflates transfer cost with compute cost. |
| **Single sample** | Wall-clock variance (thermal throttling, OS scheduling) requires ≥10 samples. |
| **Not warming up the GPU** | First dispatch compiles shaders / allocates; warm-up of ≥2 s is needed. |

### What to measure

Three independent quantities give the full picture:

1. **GPU throughput (fire-and-forget)** — readbacks off, pure pipeline speed.
2. **GPU strict (readbacks on)** — realistic worst-case where host needs data each step.
3. **CPU reference (Rust)** — single-threaded CPU baseline for the same pipeline.

From these:

- **Speedup (fire-and-forget)** = CPU / GPU-no-readback
- **Speedup (strict)** = CPU / GPU-strict
- **Readback overhead** = GPU-strict − GPU-no-readback

### Minimum particle counts

GPU compute becomes dominant over dispatch overhead roughly above 100K particles.
Meaningful speedup numbers require **≥ 1M particles**. The canonical comparison
points are **1M** and **10M**.

### Recommended Criterion parameters

For stable estimates at large particle counts:

| Parameter | Value | Rationale |
|-----------|-------|-----------|
| `SAMPLE_SIZE` | 20 | Enough for CI/stddev estimates without excessive runtime |
| `WARMUP_SECS` | 3 | Shader compilation + thermal stabilization |
| `MEASUREMENT_SECS` | 10 | Enough iterations even at 10M particles |

---

## Concrete benchmark recipes

### Prerequisite: build in release mode

All commands below invoke `cargo bench`, which implies `--release`. Ensure
the build is up to date before comparing runs — a stale binary invalidates
everything.

### Run A — GPU fire-and-forget (no readback)

Measures legacy diagnostic driver throughput at 1M and 10M particles, including
host preparation, encoding and submission overhead.

```bash
FLEXPART_BENCH_MAX_PARTICLES=10000000 \
FLEXPART_BENCH_SAMPLE_SIZE=20 \
FLEXPART_BENCH_WARMUP_SECS=3 \
FLEXPART_BENCH_MEASUREMENT_SECS=10 \
FLEXPART_BENCH_TIMELOOP_SYNC_HOST=0 \
FLEXPART_BENCH_TIMELOOP_COLLECT_PROBABILITIES=0 \
  cargo bench --bench advection -- 'pipeline_end_to_end_timeloop/forward_step'
```

### Run B — GPU strict (full readbacks each step)

Measures GPU pipeline with host synchronization and probability collection enabled.

```bash
FLEXPART_BENCH_MAX_PARTICLES=10000000 \
FLEXPART_BENCH_SAMPLE_SIZE=20 \
FLEXPART_BENCH_WARMUP_SECS=3 \
FLEXPART_BENCH_MEASUREMENT_SECS=10 \
FLEXPART_BENCH_TIMELOOP_SYNC_HOST=1 \
FLEXPART_BENCH_TIMELOOP_COLLECT_PROBABILITIES=1 \
  cargo bench --bench advection -- 'pipeline_end_to_end_timeloop/forward_step'
```

> **Important**: Run B writes to the same Criterion directory as Run A.  
> Criterion will treat Run A's results as `base` and Run B as `new`, which is
> useful for seeing the delta but **not** a GPU-vs-CPU comparison. To preserve
> both, copy `target/criterion/pipeline_end_to_end_timeloop` after Run A:
>
> ```bash
> cp -r target/criterion/pipeline_end_to_end_timeloop{,_no_readback}
> ```

### Run C — CPU reference baseline

Measures the single-threaded Rust CPU pipeline at the same particle counts.

```bash
FLEXPART_BENCH_MAX_PARTICLES=10000000 \
FLEXPART_BENCH_SAMPLE_SIZE=20 \
FLEXPART_BENCH_WARMUP_SECS=3 \
FLEXPART_BENCH_MEASUREMENT_SECS=10 \
  cargo bench --bench advection -- 'pipeline_end_to_end_timeloop_cpu'
```

### Reading results

Criterion writes JSON estimates to:

```
target/criterion/<group>/<bench_id>/<scenario>/new/estimates.json
```

The `mean.point_estimate` field is in **nanoseconds**. To compare:

```
speedup = cpu_mean_ns / gpu_mean_ns
readback_cost_ns = gpu_strict_mean_ns - gpu_noreadback_mean_ns
readback_overhead_pct = readback_cost_ns / gpu_noreadback_mean_ns * 100
```

### Per-stage breakdown (optional)

To identify which kernel is the bottleneck, run the per-stage benchmarks at
the same particle count:

```bash
FLEXPART_BENCH_MAX_PARTICLES=10000000 \
FLEXPART_BENCH_SAMPLE_SIZE=20 \
FLEXPART_BENCH_WARMUP_SECS=3 \
FLEXPART_BENCH_MEASUREMENT_SECS=10 \
  cargo bench --bench advection -- 'pipeline_stage_'
```

This benches: advection, hanna, langevin, dry_deposition, wet_deposition,
concentration_gridding — each with GPU and CPU variants.

---

## Environment variable reference

| Variable | Default | Description |
|----------|---------|-------------|
| `FLEXPART_BENCH_MAX_PARTICLES` | `1000000` | Caps effective particle count per scenario. |
| `FLEXPART_BENCH_SAMPLE_SIZE` | `10` | Criterion sample size (minimum 10). |
| `FLEXPART_BENCH_WARMUP_SECS` | `1` | Criterion warm-up duration. |
| `FLEXPART_BENCH_MEASUREMENT_SECS` | `3` | Criterion measurement duration. |
| `FLEXPART_BENCH_TIMELOOP_SYNC_HOST` | `0` | `1` = sync host particle store each step (GPU readback). |
| `FLEXPART_BENCH_TIMELOOP_COLLECT_PROBABILITIES` | `0` | `1` = download dry/wet probability vectors each step. |
| `FLEXPART_BENCH_AUTOTUNE` | `0` | `1` = run workgroup auto-tuning before benchmarks. |
| `FLEXPART_BENCH_AUTOTUNE_PARTICLES` | min(MAX, 250k) | Particle count for auto-tuning harness. |
| `FLEXPART_BENCH_AUTOTUNE_CANDIDATES` | — | Comma-separated candidate workgroup sizes. |
| `FLEXPART_WG_AUTOTUNE_DETERMINISTIC` | `1` | Deterministic tie-breaking in auto-tune. |
| `FLEXPART_WG_AUTOTUNE_DISABLE_CACHE` | `0` | `1` = ignore saved autotune cache and use defaults/overrides only. |
| `FLEXPART_WG_AUTOTUNE_CACHE` | `~/.cache/flexpart-gpu/…` | Override auto-tune cache path. |
| `FLEXPART_WG_SIZE_DEFAULT` | — | Default workgroup size for all key kernels. |
| `FLEXPART_WG_SIZE_<KERNEL>` | — | Per-kernel override (`ADVECTION`, `LANGEVIN`, `HANNA_PARAMS`, `DRY_DEPOSITION`, `WET_DEPOSITION`, `CONCENTRATION_GRIDDING`, `PBL_DIAGNOSTICS`). |
| `FLEXPART_GPU_VALIDATION` | `0` | `1` = use separated Hanna → Langevin dispatches instead of fused production path. |

If no GPU adapter is available, GPU groups emit a placeholder entry; CPU baselines still run.

---

## Fortran comparison benchmarks

In addition to the Criterion micro-benchmarks above, the project includes a
**Fortran FLEXPART vs GPU end-to-end comparison** using the `fortran-validation`
binary and the `compare-fortran.sh` orchestration script. These legacy diagnostics
use synthetic scenarios; comparison scripts produce statistical metrics and
particle position comparisons. Their results require an input/revision audit and
do not establish canonical production or reference equivalence.

### Prerequisites

Docker with `docker compose`. `scripts/compare-fortran.sh compose setup` prepares or reuses
the locked FLEXPART 11.2 build ([reference environment](reference-environment.md)).

### Quick performance benchmark (GPU only)

Measures GPU end-to-end time at 1M particles, no Fortran needed:

```bash
# Legacy diagnostic deferred-readback mode
OUTPUT_PATH=/dev/null PARTICLES=1000000 SYNC_READBACK=0 \
  /usr/bin/time -f 'REAL_SECONDS=%e' \
  cargo run --release --bin fortran-validation

# Legacy diagnostic validation mode — includes GPU→CPU transfer at each step
OUTPUT_PATH=/dev/null PARTICLES=1000000 SYNC_READBACK=1 \
  /usr/bin/time -f 'REAL_SECONDS=%e' \
  cargo run --release --bin fortran-validation
```

### Quick kernel-level benchmark

Measures per-step GPU compute time with deposition, spatially-varying met:

```bash
PARTICLES=1000000 WARMUP_STEPS=5 MEASURE_STEPS=30 \
  cargo run --release --bin bench-timeloop
```

Optional forcing shape toggle for `bench-timeloop`:

```bash
# Default: per-particle forcing vectors
FORCING_MODE=per_particle cargo run --release --bin bench-timeloop

# Uniform forcing values (same scalar for all particle slots)
FORCING_MODE=uniform cargo run --release --bin bench-timeloop
```

Optional runtime workgroup override A/B:

```bash
# Use autotune cache/default runtime config
PARTICLES=10000000 WARMUP_STEPS=3 MEASURE_STEPS=20 \
  cargo run --release --bin bench-timeloop

# Force explicit kernel sizes (example candidate pair)
FLEXPART_WG_AUTOTUNE_DISABLE_CACHE=1 \
FLEXPART_WG_SIZE_ADVECTION=128 \
FLEXPART_WG_SIZE_LANGEVIN=256 \
PARTICLES=10000000 WARMUP_STEPS=3 MEASURE_STEPS=20 \
  cargo run --release --bin bench-timeloop
```

### Automated Fortran validation (all-in-one)

The `compare-fortran.sh` script automates the full workflow:

```bash
# Full setup + Fortran run + GPU tests
scripts/compare-fortran.sh compose all

# Scientific validation only (builds, runs, compares)
scripts/compare-fortran.sh compose validate
```

### Automated GPU performance profile (strict vs production)

The same wrapper now supports a GPU-only performance action:

```bash
# Default: 1M particles, strict + production + profiled timeloop
scripts/compare-fortran.sh compose perf

# Optional overrides for faster smoke runs
PERF_PARTICLES=100000 PERF_WARMUP_STEPS=1 PERF_MEASURE_STEPS=3 \
  scripts/compare-fortran.sh compose perf
```

### ETEX streaming met prefetch A/B

`etex-run` supports streaming meteorological snapshot prefetch with a runtime toggle:

```bash
# Prefetch enabled (default)
ETEX_STREAM_PREFETCH=1 \
  cargo run --release --bin etex-run

# Prefetch disabled (A/B reference)
ETEX_STREAM_PREFETCH=0 \
  cargo run --release --bin etex-run
```

Use the same `PARTICLES` and `OUTPUT_PATH` settings for fair ON/OFF comparison.
At the end of each run, `etex-run` reports:

- `met prefetch stats: hits=<N>, misses=<M>`
- `met load timing: init=<ms> prefetch_wait=<ms> sync_wait=<ms> total_wait=<ms>`

This helps verify that asynchronous loading is actually used during bracket transitions.

Recommended quick campaign (alternating OFF/ON):

```bash
for mode in 0 1 0 1 0 1; do
  ETEX_STREAM_PREFETCH=$mode PARTICLES=50000 \
  OUTPUT_PATH="target/etex/gpu_output_prefetch_${mode}.json" \
  /usr/bin/time -f 'REAL_SECONDS=%e' \
  cargo run --release --bin etex-run
done
```

### Environment variables for `fortran-validation`

| Variable | Default | Description |
|----------|---------|-------------|
| `PARTICLES` | `10000` | Number of particles to release |
| `OUTPUT_PATH` | `target/validation/gpu_concentration.json` | Output JSON path |
| `SYNC_READBACK` | `1` | Legacy diagnostic: `0` = deferred readback, `1` = full readback each step. |

### Environment variables for `bench-timeloop`

| Variable | Default | Description |
|----------|---------|-------------|
| `PARTICLES` | `1000000` | Number of particles |
| `WARMUP_STEPS` | `3` | Warm-up steps (not measured) |
| `MEASURE_STEPS` | `20` | Steps to measure |
| `TIMESTEP_SECONDS` | `1` | Simulation timestep |
| `FORCING_MODE` | `per_particle` | `per_particle` or `uniform` forcing fields for deposition inputs |
