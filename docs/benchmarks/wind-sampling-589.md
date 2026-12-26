# Stage B wind-sampling locality (#589)

**GO for a bounded, opt-in integration experiment.** Rebuilding a GPU cell
index order every step reduced median spread transport time from **9.614
to 7.952 s (17.3%)**. It lost time in the final two weather brackets. The
sort requested 4.04 MB of scratch and coincided with a **256 MiB increase
in Vulkan allocator reservation**. The production integration and its
resource gate belong to [#618](https://github.com/Grodahn/flexpart-gpu/issues/618).
The first Europe-scale campaign [#613](https://github.com/Grodahn/flexpart-gpu/issues/613)
has no C6 dependency.

## Workload and baseline

The [V3 point and seed-3 spread workloads](integrated-transport-v3.md) use the
same prepared Stage B weather, one million slots, 96 × 900 s, deterministic
forward transport and a ledger for every step. The [wgpu 31 qualification
archive](wgpu-31-hardware-600.md) supplies the retained matched-runtime
anchor. The [#601 audit](../research/wgpu-31-capabilities-601.md) qualified
portable 32-bit atomics for this prototype. The MX150 used Vulkan and
NVIDIA 582.42 throughout the hardware campaign.

| Retained wgpu 31 benchmark | Point | Spread |
| --- | ---: | ---: |
| Predictor / corrector sampling, s | 0.187 / 0.187 | 3.788 / 3.749 |
| Active particle-steps at step start | 96,000,000 | 65,787,120 |
| Both samples, ns per dispatched particle-step | 3.89 | 78.52 |
| Both samples, ns per active particle-step at start | 3.89 | 114.58 |
| Plain transport with ledger, s | 2.511 | 9.583 |

Both populations dispatch 96 million particle-steps. The spread run costs
115.7 ns per active particle-step even in its first 3 h, when 98.0% of
slots are active. It costs 111.3 ns at 41.9% in its last 3 h. Inactive slots
alone cannot explain the roughly 30-fold early gap. This activity
denominator is a proxy for the two samples because the predictor can
retire a particle before the corrector samples it.

## Controlled order

Freeze the queries at steps 2 and 85 for both Petterssen samples. Each arm
uses the same queries and capacity, and publishes to the original slot.
Identity adds the index load. Spatial order groups by horizontal cell,
then by bracketing level. The permutation uses PCG64 seed 589. Cell-only
and active-first keep original relative order within their groups.
Three processes per arm run in rotated order. The first attempt stopped
when the process guard found another build. The rerun supplies the table.

| Spread order | Step 2 predictor / corrector, ms | Step 85 predictor / corrector, ms |
| --- | ---: | ---: |
| Direct | 57.04 / 57.20 | 25.12 / 24.69 |
| Indexed identity | 57.14 / 57.61 | 25.14 / 24.73 |
| Cell then level | 27.32 / 27.34 | 22.55 / 14.23 |
| Fixed permutation | 78.53 / 78.52 | 46.43 / 46.19 |
| Active first | 57.38 / 57.38 | 27.67 / 27.12 |
| Cell only | 30.07 / 30.06 | 15.29 / 15.13 |

Values are per-pass device medians. Offline ordering and upload are
outside these times. The receipt includes the ranges and paired sums.
The address model counts 32-byte sectors per load across 32-lane groups,
before cache reuse. It estimates addresses and branch grouping, with
no device cache, DRAM or divergence counters.

- **Working set and horizontal locality.** Both releases bind the same
  six wind arrays (121 × 81 × 138 binary32 values, 30.96 MiB). Each valid
  query reads 48 wind values before cache reuse. The spread predictor's
  estimated distinct footprint falls from 11.43 MiB across 9,115 cells
  at step 2 to 7.03 MiB across 6,530 cells at step 85. Within each
  snapshot the footprint is invariant under permutation. Early
  cell ordering cuts estimated sector requests from 48.0 to 33.3 million
  and paired sampling from 114.9 to 60.1 ms against identity.
- **Vertical distribution.** The spread predictor touches 55 early and
  62 late level pairs. Adding level order cuts the early sector-request
  proxy to 17.9 million and saves a further 5.45 ms. It costs 6.34 ms
  against cell-only order in the late snapshot, mostly in the predictor.
- **Active lanes and branching.** Active-first reduces late mixed
  active groups from 31,250 to one. The mixed bisection-decision proxy
  drops from 197,499 to 94,124, yet paired sampling rises about 5 ms.
  Active grouping changes query and result address order as well.
  The time-endpoint branches are uniform within a dispatch.
- **Indirection and address order.** The point samples all use one cell,
  one level pair and 24 distinct wind sectors (768 B). All lanes remain
  active and the estimated wind-sector request count is invariant.
  Early/late paired medians are 3.95/3.91 ms direct, 4.11/4.11 ms indexed
  identity, 4.13/4.08 ms spatial and 40.92/40.91 ms permuted. Irregular
  query reads and result writes can therefore be costly even with a
  fixed wind footprint and branch choices. The spread permutation also
  raises sampling time with nearly the same wind-sector request proxy.

## GPU-resident sort and net timing

Histogram, exclusive prefix and scatter use 32-bit atomics and ordinary
workgroup barriers. The predictor builds one permutation over all slots
and the corrector reuses it. Striped buckets group inactive slots after the
spatial bins. The sampler reads and publishes by original slot. Release,
retirement, predictor/corrector ownership and ledger operations keep their
existing mappings. Stochastic operators stay disabled for this workload.
The sort and both samples share the step encoder.

| Spread arm | Transport wall, s (median and range) | Net change | Dispatched / active particle-steps per second, millions | Device predictor / corrector sampling, s | Histogram / prefix / scatter, ms per day |
| --- | ---: | ---: | ---: | ---: | ---: |
| Direct | 9.614 (9.589–9.682) | baseline | 9.99 / 6.84 | 3.774 / 3.738 | — |
| Cell, every step | **7.952 (7.920–7.955)** | **−17.3%** | **12.07 / 8.27** | 2.640 / 2.900 | 70.96 / 6.85 / 201.15 |
| 4 × 4 tile, every step | 8.192 (8.174–8.200) | −14.8% | 11.72 / 8.03 | 2.907 / 2.986 | 70.28 / 0.98 / 101.85 |
| 4 × 4 tile, every fourth step | 8.128 (8.109–8.146) | −15.5% | 11.81 / 8.09 | 2.981 / 3.001 | 17.57 / 0.25 / 25.39 |

Wall times include encoding, submission and ledger readback in three
plain, rotated processes per arm. The graphics-clock medians were
1,695 MHz and the sampled peaks 68–69 °C. One separate instrumented
process per arm supplies device timings. Probe submissions were 223 in
every arm. Cell-order device transport was 7.652 s versus 9.341 s direct.
Its sorter took 279.0 ms in kernels and 2.4 ms in intervals before those
kernels. The full device-step total charges the remaining synchronization
and resource transitions. Scatter dominates the sort cost. Four-step
reuse saves 130 ms of tile-sort kernels and adds 88 ms to sampling.

For a rebuild every `k` steps, average `direct sampling minus indexed
sampling` must exceed `rebuild cost / k` plus the change in other step work.
The sampling difference already charges indirection. For per-step cell
ordering, the day averages were 20.54 ms of gross sampling savings and
2.93 ms for the sorter and its input intervals. The device-step benefit
fell from 44.59 ms at 98.0% active in bracket one to 4.79 ms at 55.6%
in bracket six. At 48.5% and 41.9% in the final brackets it cost 1.15
and 6.94 ms extra. The cutoff is specific to these snapshots because
activity, geography and the vertical distribution change together.

| Memory, MiB unless specified | Direct | Cell every step | Tile every step | Tile every fourth step |
| --- | ---: | ---: | ---: | ---: |
| Added buffer requests, bytes | 0 | 4,040,260 | 4,003,660 | 4,003,660 |
| Allocator bytes used | 360,696,304 | 364,737,008 | 364,700,400 | 364,700,400 |
| Allocator reservation | 480 | 736 | 736 | 736 |
| Sampled dedicated / shared GPU peak | 426 / 79 | 683 / 79 | 683 / 79 | 683 / 79 |
| Peak host working set / commit | 588.27 / 1,334.65 | 588.59 / 1,362.00 | 588.54 / 1,362.30 | 588.54 / 1,363.54 |

The requests are 4,000,000 B of indices, one histogram reused as scatter
cursors, and 32 B of control data. Allocator records come from the probes.
OS peaks come from separate memory-observation processes. Dedicated and
shared GPU peaks are sampled. Resource admission needs headroom for
allocator blocks as well as requested scratch. A full record gather at
the same capacity would require 96 MB of destination storage and at
least 192 MB of logical reads and writes per rebuild. This experiment
measures the index approach and estimates the full-record cost.

## Exact results and reproduction

All observed predictor and corrector queries, wind bits and lane statuses
matched per original slot. Each captured GPU permutation held every slot
once, had nondecreasing bucket keys on rebuild boundaries, and was
identical across the two samples of its step. The three sort arms and
five offline spread controls matched the recorded ledger through 97
boundaries and the V3-format final position, life and mass at every slot
(`d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3`).
The four point controls matched the frozen point state. WARP DX12
repeated the sort, sample and state checks at 1,000 slots. Validation
captures were separate from timing, with a final-only particle checkpoint
and no change in scientific tolerances.

Apply the [runner patch](wind-sampling-589/runner.patch) to
`3c698127c3f8748672d3a9f887f9149bbdde03e7` in a disposable worktree.
Use the retained wgpu 31 probe source from [#600](wgpu-31-hardware-600.md#raw-evidence)
at `Target/issue-600/w2-paired-20261226-112520/probe-wgpu-31.0.1`.
The timestamp features apply to diagnostic processes. Plain runs use
the regular feature request. Build outside other performance windows.

```powershell
git apply <report-worktree>/docs/benchmarks/wind-sampling-589/runner.patch
$env:CARGO_PROFILE_RELEASE_LTO = 'off'
$patch = 'patch.crates-io.wgpu.path="' + $probeSource + '"'
cargo build --offline --release --jobs 3 --bin m1-scale-run --config $patch
```

Set `$probeSource` to that absolute probe directory. Run from the report
worktree with the existing `FLEXPART_DATA_ROOT` and V3 stage directories
under `Target/issue-574`. The harness acquires `Target/gpu-measurement.lock`
and checks for competing processes around hardware timings.

```text
python scripts/benchmarks/wind_sampling_baseline.py <W2-raw-directory> fixtures/benchmarks/integrated-transport-v3/v3.json <new-baseline.json>
python scripts/benchmarks/wind_sampling_campaign.py <runner> <stage-spread> spread <new-output> --software --device-sort
python scripts/benchmarks/wind_sampling_campaign.py <runner> <stage-spread> spread <new-output> --device-sort
python scripts/benchmarks/wind_sampling_campaign.py <runner> <stage-spread> spread <new-output>
python scripts/benchmarks/wind_sampling_campaign.py <runner> <stage-point> point <new-output>
python scripts/benchmarks/test_wind_sampling_order.py
```

Campaigns `software-sort-01`, `mx150-sort-01`, `mx150-order-spread` and
`mx150-order-point` are retained under `target/issue-589/` in the
measurement worktree. Their raw reports, traces and captures are
indexed by the compact [evidence receipt](../../fixtures/benchmarks/wind-sampling-589-v1/receipt.json).
The interrupted `spread-01` series is retained separately.
