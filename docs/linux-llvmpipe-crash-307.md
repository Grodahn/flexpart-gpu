# Process crash of the library tests on Linux with llvmpipe (#307)

`cargo test --lib` sometimes ended with `SIGSEGV` on llvmpipe in CI. The fault is a data
race in the Vulkan loader of Ubuntu 22.04 (`libvulkan1` 1.3.204.1-2). It is not in
llvmpipe, wgpu, a shader or this repository. CI now runs its tests on llvmpipe with one
test thread, which removes the overlap that the race needs.

Data: [`evidence.json`](linux-llvmpipe-crash-307/evidence.json).

## Cause

- A debug build enables `VK_EXT_debug_utils` (`wgpu::InstanceFlags::default()`). wgpu then
  names every object and labels every compute pass.
- For each such call the loader looks up the device in `loader_get_icd_and_device`
  (`loader/loader.c:1152`). It walks the devices of **all** instances of the process,
  takes no lock, and dereferences `dev->icd_device`.
- `vkDestroyDevice` of any other device sets `dev->icd_device = NULL` (`loader.c:4712`),
  and only then unlinks and frees the entry.
- A lookup in that moment reads address 0.

The loader of Ubuntu 24.04 (1.3.275.0-1build1) takes `loader_global_instance_list_lock`
in the same function.

## Evidence

**Native stacks.** Two uninstrumented runs left a core dump. Both fault in a test thread
in `libvulkan.so.1` at `mov (%rdx),%rdx` with `rdx = 0`:
[`vkCmdBeginDebugUtilsLabelEXT`](linux-llvmpipe-crash-307/stack-begin-label.txt), offset
`0xc17` from `.text`, and
[`vkSetDebugUtilsObjectNameEXT`](linux-llvmpipe-crash-307/stack-object-name.txt), offset
`0x73d7`. The two tests are unrelated.

**Isolated reproduction.** [`loader_race.c`](linux-llvmpipe-crash-307/loader_race.c) uses
plain Vulkan only. One thread makes debug-utils calls on its own device; four threads
create and destroy others. It faults at the same two instructions.

| Mode, 5 runs of 8 s each | Loader 1.3.204.1-2 | Loader 1.3.275.0-1build1 |
| --- | --- | --- |
| Object names | 5 crashed | 0 |
| Pass labels | 5 crashed | 0 |
| Same device churn, no debug-utils call | 0 | 0 |
| Object names, churn excluded by a mutex | 0 | 0 |

The second column also has another Mesa (25.2.8) and LLVM (20.1.2).

**Exposure of the library tests.**
[`count_overlaps.c`](linux-llvmpipe-crash-307/count_overlaps.c) counts the debug-utils
calls during which another thread was inside `vkDestroyDevice`.

| Complete library tests, 4 CPUs | Runs | Devices | Debug-utils calls | Overlaps per run | Time |
| --- | --- | --- | --- | --- | --- |
| 4 test threads | 4 | 291 | about 385,000 | 1,327 to 1,833 | 64 to 81 s |
| 1 test thread | 1 | 291 | 384,964 | 0 | 136 s |

An overlap is an exposure, not a crash: all five runs passed. Counts of clean runs prove
little here. Without instruments, 2 of 11 concurrent runs crashed (the complete tests
1 of 6, the `gpu::` tests 1 of 5) and 0 of 3 serial runs.

## Measure

The software-adapter jobs set `RUST_TEST_THREADS: "1"`. `scripts/check_ci_test_coverage.py`
rejects a workflow command without it, or with another `--test-threads` value. Production
code, test selection and hardware tests are unchanged.

On such a Linux system, run several GPU tests locally with `-- --test-threads=1`, or use a
newer loader. A release build does not enable `VK_EXT_debug_utils`.

## Limits

- The CI crash itself left no stack. Runner, Mesa, LLVM and loader packages match the
  container, and the signal and test phase agree. That it is this race is an inference.
- The cores do not show the destroying thread: it can leave the short window before the
  process stops. The source and the isolated reproduction show its part.
- A test that itself opens several contexts on several threads is still exposed. The
  serial library run shows none; the targets under `tests/` were not measured.
- This is neither the [WARP crash](integration-crash-307.md) nor the
  [NVIDIA crash](nvidia-context-lifecycle.md). Those are in other libraries and need no
  debug-utils call.

## Repeat the experiment

In an `ubuntu:22.04` container with `mesa-vulkan-drivers libvulkan-dev gcc`:

```bash
cc -O1 -g -pthread loader_race.c -lvulkan -o loader_race
./loader_race name 8 4      # exit 139
./loader_race control 8 4   # exit 0

cc -shared -fPIC -O1 count_overlaps.c -ldl -o count_overlaps.so
LD_PRELOAD=./count_overlaps.so OVERLAPS_OUT=overlaps.txt FLEXPART_GPU_SOFTWARE=1 \
  WGPU_BACKEND=vulkan target/debug/deps/flexpart_gpu-<hash> --test-threads=4
```

Under WSL 2 each crash leaves a dump of 0.5 to 1.2 GB in `%TEMP%\wsl-crashes`, which keeps
only the newest ten. Copy older dumps that you need before you start.
