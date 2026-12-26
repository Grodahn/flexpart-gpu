# Migration from wgpu 24.0.5 to 31.0.1 (#599)

The migration changes the GPU library, not the model. Shaders, layouts, precision, features, dispatch
order and thresholds are the same. `main` stays on `wgpu` 24 until the hardware acceptance (#600).

## Versions

| Item | Before | After |
| --- | --- | --- |
| `wgpu` (normal and test dependency) | 24.0.5 | 31.0.1 |
| `windows` (test dependency, must match `wgpu-hal`) | 0.58 | 0.62 |
| `ash` (test dependency, must match `wgpu-hal`) | 0.38 | 0.38 |
| Vulkan allocator inside `wgpu` | `gpu-alloc` | `gpu-allocator` 0.28 |
| Rust for the library | not declared | 1.87 builds it, not declared |

`wgpu` 31 needs Rust 1.87. Some probe programs already used `as_chunks`, which 1.87 does not have. CI and
local builds use the stable toolchain, so no toolchain or workflow file changed.

`gpu-allocator` accepts several `windows` versions. The lockfile must give it the version of `wgpu-hal`.
Otherwise the Windows build fails, and a Linux build does not show it.

## What changed

- **Submission.** `Queue::submit` can return no index. `GpuContext::submit` turns this into
  `GpuBufferError::SubmissionFailed`, and a driver then refuses every later call. A source test keeps
  production code on this method.
- **Waiting.** A wait names its own submission and has a limit of 59 s, the longest wait that counted as
  confirmed before. The result of the wait decides. The old check of the elapsed time is gone, because
  `wgpu` 24 reported a timeout as success and 31 does not.
- **Release after a timeout.** `wgpu` 31 waits without a limit when a queue is released. After a timeout
  the library therefore keeps the queue until the process ends. Otherwise the process would hang.
- **Error scopes.** They are now guards of one thread. `DeviceErrorScopes` opens and closes the three kinds in
  the right order, also on an early return. The cohort run now also catches internal errors.
- **DX12 shader compiler.** It is fixed to FXC, the default of `wgpu` 24. The new default prefers DXC if
  the host has it, so results could depend on the host.
- **Memory.** The planner and its limit of 2,000,000,000 bytes are the same. Device limits still come from the
  opened device. The device test of the planner now expects exact buffer sizes instead of powers of two.

## Evidence

Software WGSL on Lavapipe (Mesa 25.2.8, LLVM 20.1.2), Linux x86_64. Baseline: `main` at `8bac6bc`.
The branch also contains `main` up to `d61864a`. That adds decoder work (#602) and no change to GPU code.

| Check | wgpu 24 | wgpu 31 |
| --- | --- | --- |
| Tests without the ignored ones | 1151 passed | 1160 passed |
| Raw output of the nine corpus cases that `corpus-run` supports, one seed | reference | equal except for the recorded commit |
| Stalled queue with the production limit: one readback, one kernel and the time loops | not repeated | passed |
| All targets with `eccodes`, `netcdf` and `era5-petterssen-replay` | not repeated | compiles |
| All targets for `x86_64-pc-windows-gnu` | not repeated | compiles, not run |

The changes of the shader translator between the versions were compared with the shaders: loop limits, zeroed
variables in loops, signed remainder, order of compound assignments, logical operators and atomic reads. None
changes a result here, and the equal outputs agree with that.

No hardware GPU and no DX12 device ran for this table. Their results, and the open DX12 memory check, are in the
[hardware qualification](benchmarks/wgpu-31-hardware-600.md).

## Risks for the hardware acceptance

- **Time.** Software WGSL is slower. The CI step for the production advection took 1055 s instead of 379 s, and
  the library tests 429 s instead of 249 s (one run each, Ubuntu 22.04). Locally one driver test took 86 s
  instead of 67 s. With the loop limits of the new shader translator switched off for diagnosis, it took 70 s.
  So these limits are the main cause there. `wgpu` 24 has none. The hardware qualification has the times on a GPU. Switching
  them off needs `create_shader_module_trusted`, an unsafe function without that protection, so they stay on.
- **Memory.** Device memory now comes in blocks of 128 and 256 MiB. On a card with 2 GB the unused rest of a
  block matters ([reserve](cohort-planning.md#what-the-reserve-must-cover)).
- **Buffer limit.** On Windows with NVIDIA, `wgpu` 31 derives the largest buffer in a new way. Record it.
- **Release after a timeout** was proven on Lavapipe only when the candidate was handed over.

## Source bindings

The M1 registration of #292 binds 55 source files. Eleven of them changed. Their hashes and reasons are in
`CHANGED_AFTER_EXECUTION` in `scripts/corpus/test_m1_registration.py`. The registration itself is unchanged, and
its recorded runs stay evidence for `wgpu` 24 only.

## Local run for #600

Use the head commit of the pull request and, as the baseline, `d61864a`. Build both in separate folders with
`cargo build --release --locked --all-targets`.

1. `cargo run --release --locked --bin gpu-preflight -- --json-output target/w2-preflight.json`. Compare the device
   limits of both versions.
2. `cargo test --locked -- --test-threads=1`, for Vulkan and again for DX12 (`WGPU_BACKEND=vulkan`, `dx12`).
3. For both backends, the stalled queue. Each command takes about 60 s:
   - `cargo test --locked --lib gpu::buffers::tests -- --nocapture --test-threads=1`
   - `cargo test --locked --test readback_timeout -- --ignored --nocapture --test-threads=1`
   - `cargo test --locked --test device_wait_timeout -- --ignored --nocapture --test-threads=1`
4. `cargo test --locked --test cohort_plan_gpu -- --nocapture`. It prints the planned and the allocated bytes.
5. `corpus-run --all --seeds 2` with both versions on the same card, then compare the output files.
   Only `candidate_revision` may differ on the same card.
6. The runs and the timing that #600 names.

A process that does not end in step 3 is a failure of the release after a timeout.
