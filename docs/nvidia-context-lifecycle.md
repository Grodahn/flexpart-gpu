# NVIDIA driver crash after a GPU context is released (#347, #409)

Result: the crash is a lifetime error in the NVIDIA Vulkan driver. Creating a
device starts a low-priority driver thread. If that thread first runs after the
device was destroyed, it reads memory that is already released, and the process
ends with `0xc0000005`.

The driver starts this thread only when no other device is alive in the process.
**One device that stays alive therefore limits a process to one such thread.**
The library tests now keep their first NVIDIA device until the process ends.

Evidence level: device and test execution on one Windows host, NVIDIA GeForce
MX150, Vulkan, driver 582.42, `wgpu` 24.0.5. It is not parity evidence. Other
driver versions and GPUs were not tested. Data:
[`evidence.json`](nvidia-context-lifecycle/evidence.json).

## Cause

1. `vkCreateDevice` starts five driver threads at `nvoglv64.dll+0xa0d170`. Each
   gets a start object of the driver and calls the function pointer in it.
2. The thread with the function `+0xf0bcf0` gets priority -1 (below normal). On a
   busy CPU it first ran up to 7.7 s after it was created. The other four have
   normal priority.
3. When the device was destroyed in the meantime, the start object was released.
   The thread then found zeros or unrelated data such as file paths in it.
4. The call through that data is the crash. It gives all the fault addresses seen
   before: address 0, an address outside every module, or `+0xa0d195`.

In the first recorded case the main thread was only loading `vulkan-1.dll` for the
next context. No Vulkan call of that context had been made. The crash therefore
belongs to the *previous* device, although it appears during `GpuContext::new`.

An invalid start object does not always end the process. The defect is more
frequent than its crashes.

**Whose defect.** The driver allocates and releases the start object, and no
application can see it or wait for the thread. If the thread was stopped at its
first instruction instead, the driver did wait for it, for up to 6 s. The gap is
only before the thread first runs.

## Comparison of context lifetimes

Each process shared one CPU core with one busy process, which delays the
low-priority thread. The plan was fixed before the first run and not extended.

| Lifetime | Processes | Devices | Low-priority threads | Invalid start objects | Crashed |
| --- | --- | --- | --- | --- | --- |
| Vulkan, new context each cycle | 8 | 45 | 45 | 9 | 7 |
| All backends, new context each cycle | 8 | 52 | 52 | 1 | 1 |
| All backends, one extra context held | 8 | 128 | 8 | 0 | 0 |
| Vulkan, one context per process | 24 | 24 | 24 | 0 | 0 |
| DX12, new context each cycle | 8 | 0 | 0 | 0 | 0 |

- The number of low-priority threads is the direct measure of the exposure. A
  missing crash alone would prove nothing.
- Vulkan alone is worse than all backends, because its contexts are shorter.
- DX12 alone does not load `nvoglv64.dll`. It is no practical default for the
  library tests: one test took more than 7 minutes there, and the run was stopped.

## Library tests (#347)

`GpuContext::with_options` keeps the first NVIDIA Vulkan device in a static
variable. This exists only in Windows builds of the library's own tests
(`cfg(all(test, windows))`). Every test still creates its own context, no test
was changed or skipped, and production builds are unchanged.

| Run | Result |
| --- | --- |
| 48 GPU tests on a shared CPU core, unchanged | 8 processes, 324 devices, 324 low-priority threads |
| The same, first device kept | 8 processes, 336 devices, 8 low-priority threads, all clean |
| Full serial library tests, first device kept | 5 of 5 clean, 569 of 569 tests each. In the run that counted threads: 291 devices, 1 low-priority thread |
| `test_transport_top_pinned_production_driver_matrix`, validation/compaction 0/0, 1/0 and 0/1 | 3 of 3 clean |

No unchanged process of this table crashed; five were stopped by the time limit of
240 s. The crash of the unchanged full run is recorded in
[#307](integration-crash-307.md#the-nvidia-driver-crash): 2 of 4 runs.

Supported command on this host: `cargo test --lib -- --test-threads=1`.

## What is not covered

- **Other processes that release a device and create a new one** still have the
  defect. These are the targets under `tests/`, which use the normal library
  build, and helpers that create a context for each call, such as
  `apply_decay_step_workflow`. [#307](https://github.com/Grodahn/flexpart-gpu/issues/307)
  keeps this finding open.
- A process with one context has one such thread. It is at risk only if it
  releases the context within seconds and then keeps running.
- The WARP crashes of #307 and #348 and the Linux crash of #307 are different
  defects. None of them involves this driver.

## Repeat the experiment

Copy [`lifecycle_probe.rs`](corpus-run-context-409/lifecycle_probe.rs) to
`examples/` and build it. [`start_probe.py`](nvidia-context-lifecycle/start_probe.py)
runs a program under the Windows debug API and checks the start object of every
driver thread. This usually crashes within a minute:

```bash
cargo build --release --example lifecycle_probe
python docs/nvidia-context-lifecycle/start_probe.py --exe target/release/examples/lifecycle_probe.exe \
  --out target/nvidia/vulkan --affinity 0x4 --spin 1 --env WGPU_BACKEND=vulkan --env FP_CYCLES=40 -- ctx 45
```

The addresses in the probe are those of driver 582.42.
