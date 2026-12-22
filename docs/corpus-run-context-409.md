# Access violation in multi-realization `corpus-run` processes (#409)

Result: **cause unresolved**. The recorded `corpus-run` crash did not recur.
A program that only creates, uses and releases `GpuContext` crashed once with
an access violation, while it created a context after releasing the previous
one. No code fix is supported by this evidence, so this note defines the
supported process layout.

Evidence level: device and tooling execution on one Windows host. It is not
parity evidence. Data: [`evidence.json`](corpus-run-context-409/evidence.json).

## Supported process layout

- Run one `corpus-run` process per case.
  [`scripts/run-corpus.sh candidate`](../scripts/run-corpus.sh) does this
  and stops at the first process that fails.
- The exit code is part of the result. After a non-zero exit, discard that
  case's output directory and run the whole case again. Member files that were
  already written do not make the case complete.
- Do not collect evidence with several `--case` arguments or `--all` in one
  process. `corpus-run` still accepts them.

This layout limits a crash to one case. It does not prevent one: the recorded
crash came in the second realization of the first case, which a per-case
process also reaches.

## Reproduction

Host: Windows 11, NVIDIA GeForce MX150, Vulkan, driver 582.42, `wgpu` 24.0.5,
base `9634d1b`.

| Run | Processes | Result |
| --- | --- | --- |
| Recorded command: eight cases in one process | 4 | All exit 0 with 72 members |
| One case per process | 8 | All exit 0, 72 members |
| `run-corpus.sh candidate` with this change | 9 | All exit 0, 72 members and ADV-ANA-001 |

The 72 member files are byte-identical in all six series.

## What a realization does

`corpus-run` creates one context to record the adapter and releases it. The
driver then creates its own and releases it at the end. In these measurements
`GpuContext` opened the Vulkan, DX12 and OpenGL backends each time, whatever
`WGPU_BACKEND` said (corrected later by
[#427](https://github.com/Grodahn/flexpart-gpu/issues/427)). Releasing the
last context unloads `vulkan-1.dll`, `igvk64.dll`, `d3d12.dll` and
`d3d12core.dll`; the next one loads them again.

## Comparison of context lifetimes

| Lifetime | `corpus-run` members | Probe cycles | Crashes |
| --- | --- | --- | --- |
| New context each time (current) | 200 | 4,664 | 1, in the probe |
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

## Follow-up

A shared context removes every later creation and is byte-identical in this
experiment. It needs a new constructor in the production forward driver, so
it is a separate issue:
[#426](https://github.com/Grodahn/flexpart-gpu/issues/426).

## Repeat the experiment

Copy [`lifecycle_probe.rs`](corpus-run-context-409/lifecycle_probe.rs) to
`examples/`, then run `ctx`, `anchored`, `shared`, `V`, `D`, `G` or `VDGi` for
a number of seconds:

```bash
cargo run --release --example lifecycle_probe -- ctx 60
```

For the `corpus-run` arms, apply
[`comparison-arms.patch`](corpus-run-context-409/comparison-arms.patch) with
`git apply --unidiff-zero` and set `FP_KEEP=1` or `FP_SHARED=1`. Both files
are diagnostics and are not part of the build.
