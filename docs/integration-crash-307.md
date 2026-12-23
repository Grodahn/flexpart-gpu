# Process crash of the `integration` tests on Windows (#307)

Result: the intermittent `0xc0000005` of `cargo test --test integration` is a
crash inside `d3d10warp.dll`, the Windows software adapter (WARP). It needs two
WARP devices that work at the same time in one process. The target now keeps
such tests apart and still runs every test.

A second, rarer crash exists in the NVIDIA driver. It is the one behind
[#347](https://github.com/Grodahn/flexpart-gpu/issues/347), it can also hit this
target, and the guard below does not address it. Its cause is now known, and all
test targets avoid it: [NVIDIA driver crash](nvidia-context-lifecycle.md#test-targets-under-tests-307).

Evidence level: device and test execution on one Windows host. It is not parity
evidence. Data: [`evidence.json`](integration-crash-307/evidence.json).

## Why a hardware run uses WARP

`software_advection` and `horizontal_dispersion` always request the software
adapter. On Windows that is WARP, so both tests hold a WARP device in every run,
also on a machine with a GPU. With `FLEXPART_GPU_SOFTWARE=1` every GPU test does.

## Evidence for the WARP crash

Host: Windows 11, NVIDIA GeForce MX150 (Vulkan, 582.42), WARP 10.0.26100.10248
(DX12), `wgpu` 24.0.5. "Unchanged" is `2ad8f16`. The guard was built on
`a88fdf7`, which also contains #433, so the last row repeats the comparison
there with only the lock disabled.

| Test code | Selection | Clean | Crashed in WARP |
| --- | --- | --- | --- |
| Unchanged | Full target, hardware, default threads | 8 of 11 | 3 |
| Unchanged | Only the two WARP tests, together | 2 of 15 | 4 (9 stopped by the probe's time limit) |
| Unchanged | Each of the two alone | 3 of 4 | 0 (1 stopped by the time limit) |
| Unchanged | Hardware GPU tests with neither or one of the two | 20 of 20 | 0 |
| Unchanged | 11 deposition, invariant and species tests, all on WARP | 0 of 6 | 6 |
| Unchanged | The same 11, `--test-threads=1` | 6 of 6 | 0 |
| **With the guard** | Full target, hardware, default threads | 12 of 12 | 0 |
| **With the guard** | The same 11 on WARP, default threads | 6 of 6 | 0 |
| **With the guard** | Full target, all on WARP, default threads | 2 of 2 | 0 |
| **With the guard**, `main` at `a91023c` merged | Full target, hardware, default threads | 12 of 12 | 0 |
| **With the guard**, `main` at `a91023c` merged | The same 11 on WARP, default threads | 6 of 6 | 0 |
| **With the guard**, `main` at `a91023c` merged | Full target, all on WARP, default threads | 2 of 2 | 0 |
| Guard present, lock disabled | The same 11 on WARP, default threads | 0 of 6 | 6 |

- **Failing operation.** A WARP worker thread reads an invalid address, mostly at
  `d3d10warp.dll+0xc8c13` or `+0xc869b`. In the
  [retained stack](integration-crash-307/stacks/warp-two-devices.txt) one test is
  in `ExecuteCommandLists` on its device while the other waits for its own.
- **Same crash as before.** The Windows event log holds 25 earlier crashes of this
  test binary. All 25 are in `d3d10warp.dll`, 22 at `+0xc8c13`.
- **Whose defect.** The tests share no device, queue or buffer. The state they
  collide on is therefore process-wide and below this repository. The runs do not
  separate a WARP defect from a wrong use of it by `wgpu`.
- Two test threads on WARP gave 4 clean runs of 4. The two-test row shows that
  this is luck, not a supported setting.

## The guard

[`tests/integration/gpu_lock.rs`](../tests/integration/gpu_lock.rs) holds one
lock. The two tests that force WARP always take it. The other GPU tests take it
only when the environment requests the software adapter. A new GPU test in this
target must do the same before it creates its context.

No test is skipped, and no test content, tolerance or production code changed.
The full hardware run takes as long as before.

## The NVIDIA driver crash

This section records what was known when the WARP crash was attributed. The
[later investigation](nvidia-context-lifecycle.md) found the cause: the thread
belongs to a device that was already destroyed.

| Run | Clean | Crashed |
| --- | --- | --- |
| Library tests, `--test-threads=1` (#347) | 2 of 4 | 2 |
| `integration` with a first guard that serialized every GPU test | 47 of 50 | 3 |
| `integration` with the committed guard, hardware | 24 of 24 | 0 |

- **Failing operation.** The driver starts a worker thread at
  `nvoglv64.dll+0xa0d170` while `GpuContext::new` lists the adapters. The thread
  fails at once: it calls a function pointer that is 0 or invalid. Stacks:
  [integration](integration-crash-307/stacks/nvidia-integration.txt),
  [library](integration-crash-307/stacks/nvidia-library-347.txt).
- Three of the five crashes have this thread start recorded. The first two were
  taken before the probe recorded it; they show the same jump to address 0.
- A probe that only cycles `GpuContext` crashed at the same place, `+0xa0d195` in
  a thread started at `+0xa0d170`
  ([#426](corpus-run-context-409.md#one-context-per-process-426)). The tests are
  therefore not needed for it. The former `corpus-run` of #409 crashes in the
  same thread ([qualification](corpus-run-context-409.md#qualification-of-the-context-reuse)).
- All five came from runs that create contexts strictly one after another. The
  guard therefore leaves hardware tests parallel. A comparison under equal load
  did not confirm the link: 24 of 24 runs were clean with and without
  serialization, and also on Vulkan only and on DX12 only.

## Relation to the other issues

| Issue | Same cause? |
| --- | --- |
| #347, serial library tests | No. NVIDIA driver thread, see above. |
| #348, deposition test on WARP | No. One device and one test crash every time (2 of 2) at another place, `d3d10warp.dll+0x3aba7d`, [stack](integration-crash-307/stacks/warp-deposition-348.txt). |
| #307, library tests on Linux with llvmpipe | Not examined: `SIGSEGV` in CI, no backtrace. WARP does not exist there, so neither the cause nor the guard above applies to it. |

## Repeat the experiment

[`crash_probe.py`](integration-crash-307/crash_probe.py) runs a test binary
repeatedly under the Windows debug API and writes exit codes and all thread
stacks. It needs no installed debugger. This reproduces the crash within a minute
when used on a revision without the guard:

```bash
python docs/integration-crash-307/crash_probe.py --exe target/debug/deps/integration-<hash>.exe \
  --out target/crash-307 --label warp --runs 6 --jobs 2 --debug --env FLEXPART_GPU_SOFTWARE=1 \
  -- deposition_decay:: scientific_invariants:: species_nuclide::
```

`summarize.py` in the same directory collects the run records.
