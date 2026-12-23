# Access violation in multi-realization `corpus-run` processes (#409)

Result: **cause found, and the context reuse of #426 is the supported
solution for `corpus-run`**. The former `corpus-run` created and released
several contexts per process. That exposes a
[lifetime error in the NVIDIA driver](nvidia-context-lifecycle.md). With one
context per process, several cases in one process are supported. See
[Qualification](#qualification-of-the-context-reuse).

The sections from [Reproduction](#reproduction) to
[One context per process](#one-context-per-process-426) are the earlier record.
They were written before the cause was known.

Evidence level: device and tooling execution on one Windows host. It is not
parity evidence. Data: [`evidence.json`](corpus-run-context-409/evidence.json).

## Supported process layout

- One `corpus-run` process may run one case or several (`--case` repeated).
- [`scripts/run-corpus.sh candidate`](../scripts/run-corpus.sh) still starts one
  process per case and stops at the first one that fails. This limits any
  failure to one case.
- The exit code is part of the result. After a non-zero exit, discard that
  case's output directory and run the whole case again. Member files that were
  already written do not make the case complete.
- A process must keep its one context. A change that creates a context per
  realization brings the defect back; the test
  `corpus_run_uses_one_context_for_every_realization_of_a_process` rejects it.

This was shown on one host with driver 582.42. It avoids the driver defect and
does not repair it.

## Qualification of the context reuse

Data: [`evidence-qualification.json`](corpus-run-context-409/evidence-qualification.json).
"Starved" processes shared one CPU core with a busy process, which provokes the
driver defect. All counts were fixed before the first run.

| `corpus-run` | Work per process | Processes | Contexts per process | Clean |
| --- | --- | --- | --- | --- |
| Before #426 | `WIND-UNI-002`, 10 realizations, starved | 6 | 20 | 5 |
| **Now** | The same | 8 | 1 | 8 |
| **Now** | Eight cases, 72 members | 10 | 1 | 10 |
| **Now** | Eight cases, 72 members, starved | 6 | 1 | 6 |
| **Now** | `REPEAT-009`, 1 realization, starved | 44 | 1 | 44 |

- **Cause of the crash.** The former `corpus-run.rs`, built against the current
  library, crashed after 2 members, in the driver
  thread described in [the cause](nvidia-context-lifecycle.md#cause) and with a
  released start object. It created an extra context for each realization only to
  record the adapter, and released it at once. The first recorded crash of this
  issue left no fault address, so it can only be matched by its symptom.
- **Why reuse helps.** The driver starts the vulnerable thread once per device
  when no other device is alive. The former build started 20 in a process with 10
  realizations, the current build starts one.
- **Unchanged results.** The 72 members of all 16 eight-case processes are
  byte-identical to a series with one process per case.
- **Release at the end.** The context is released just before the process exits.
  In the 20 hardest runs, with three busy processes on the core, the thread had
  always started before that. A variant that never releases the context showed no
  difference and was not adopted.

## Reproduction

Host: Windows 11, NVIDIA GeForce MX150, Vulkan, driver 582.42, `wgpu` 24.0.5,
base `9634d1b`.

| Run | Processes | Result |
| --- | --- | --- |
| Recorded command: eight cases in one process | 4 | All exit 0 with 72 members |
| One case per process | 8 | All exit 0, 72 members |
| `run-corpus.sh candidate` with this change | 9 | All exit 0, 72 members and ADV-ANA-001 |

The 72 member files are byte-identical in all six series.

## What a realization did before #426

`corpus-run` created one context to record the adapter and released it. The
driver then created its own and released it at the end. In these measurements
`GpuContext` opened the Vulkan, DX12 and OpenGL backends each time, whatever
`WGPU_BACKEND` said (corrected later by
[#427](https://github.com/Grodahn/flexpart-gpu/issues/427)). Releasing the
last context unloads `vulkan-1.dll`, `igvk64.dll`, `d3d12.dll` and
`d3d12core.dll`; the next one loads them again.

## Comparison of context lifetimes

| Lifetime | `corpus-run` members | Probe cycles | Crashes |
| --- | --- | --- | --- |
| New context each time (before #426) | 200 | 4,664 | 1, in the probe |
| Same, with one extra context held open | 180 | 4,061 | 0 |
| One shared context | 1,380 | 144 | 0 |

Member files are byte-identical in all three `corpus-run` arms. At one crash
in 4,664 cycles, about 0.9 crashes would be expected in the second row, so
its zero does not show that holding a context helps. That change was drafted
and dropped for this reason.

## First failing boundary

The captured crash was a jump to address 0 on a thread other than the main
thread. The main thread was inside `GpuContext::new` for cycle 47, and all
earlier contexts were released. No driver, particle buffer or physics stage
of `corpus-run` is needed to reach it.

Not known:

- which module owned the thread. The first probe version did not record it,
  and the extended version did not crash again;
- whether the recorded `corpus-run` crash is the same defect. Its log has no
  fault address, and Windows kept no crash report for it;
- whether unloading the driver libraries is involved. No thread was left in an
  unloaded module in the cycles that were checked.

Nothing here attributes #307, #347 or #348.

## One context per process (#426)

[#426](https://github.com/Grodahn/flexpart-gpu/issues/426) added
`ForwardTimeLoopDriver::new_on_context`. `corpus-run` creates one `GpuContext`
and passes it to every realization. Data:
[`evidence-426.json`](corpus-run-context-409/evidence-426.json), same host and
driver, base `a88fdf7`.

**Output.** All 72 members are byte-identical to a per-case series of the base,
both with one process per case and with eight cases in one process. For two
realizations the base creates four contexts, the new build one.

**Wall time**, one process at a time. Other load on the host was not
controlled:

| Work | Base, median | One context, median |
| --- | --- | --- |
| `WIND-UNI-002`, 10 members, 8 alternating pairs | 18.8 s | 2.0 s (8.4 to 10.4 times faster per pair) |
| Eight cases in one process, 5 and 30 processes | 107.2 s | 3.3 s |

The gain is saved context creation. It says nothing about the speed of the
kernels or of one long simulation.

**Crashes** (access violation `0xC0000005`):

| Run | Amount | Crashes |
| --- | --- | --- |
| Base `corpus-run` | 723 members, 25 processes | 1, after member 65 of 72 |
| `corpus-run` with one context | 2,530 members, 50 processes | 0 |
| Probe `ctx` | 725 cycles, 5 processes | 1 |
| Probe `shared` | 264,911 cycles, 5 processes | 0 |

The base crash left no fault address. The 65 files written before it are
correct, so only the exit code shows the failure.

The probe crash names a module this time. The failing thread started in
`nvoglv64.dll`, the NVIDIA driver, at `+0xa0d170` and failed at `+0xa0d195`,
while the main thread was inside `GpuContext::new` after 112 completed cycles.
This places that one failure in a driver thread. It does not show what caused
it, or that the other crashes are the same defect.

One context per process avoids the repeated creation in which the probe
crashed. The backward driver still creates its own context.

## Repeat the experiment

Copy [`lifecycle_probe.rs`](corpus-run-context-409/lifecycle_probe.rs) to
`examples/`, then run `ctx`, `anchored`, `shared`, `V`, `D`, `G` or `VDGi` for
a number of seconds:

```bash
cargo run --release --example lifecycle_probe -- ctx 60
```

For the #409 `corpus-run` arms, check out `9634d1b`, then apply
[`comparison-arms.patch`](corpus-run-context-409/comparison-arms.patch) with
`git apply --unidiff-zero` and set `FP_KEEP=1` or `FP_SHARED=1`. Both files
are diagnostics and are not part of the build.
