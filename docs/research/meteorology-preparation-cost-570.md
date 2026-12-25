# Cost of the canonical meteorology preparation (#570)

**Status: the host part is measured, the hardware part is open.** The [local job](#open-local-job) needs the MX150 laptop. #570 stays open until then.

1. **SHA-256 is the largest cost.** Its digests take an estimated 3.1 to 3.5 s of the 5.46 s on the laptop. At least two thirds of the item "upload" are digests (estimate), not transfer.
2. **The GPU is not the limit.** The host waits 0.12 s for nine analyses, 2 % of the preparation.
3. **Much of the remaining host work is avoidable without new results:** 91 complete validations where 9 are enough, and loops that run across the storage order.
4. **No further research on GPU geometry now.** The columns are independent, and four CPU threads give identical bits about three times as fast.

## Evidence and its limits

| Source | What it is | Used for |
| --- | --- | --- |
| **V3** | [#580](https://github.com/Grodahn/flexpart-gpu/pull/580) (#574), stage B of #466, 24 h, 1,000,000 particles, ledger only, MX150, i7-9850H, median of 3 processes, library `b734c513` | groups on the real machine |
| **Cloud** | probe of this issue, 3 processes for each arm, Xeon 2.30 GHz with 4 logical CPUs, `llvmpipe`, synthetic analyses with the size of stage B | split of the groups |
| **Laptop rates** | [#547](../benchmarks/snapshot-identity-547-v1.md) and [#553](../benchmarks/meteorology-identity-553-v1.md) | estimates below |

- The cloud CPU has SHA instructions, the i7-9850H has none. The arm **software SHA** switches them off and is the one that resembles the laptop.
- Cloud seconds are no laptop seconds. `llvmpipe` times are no GPU evidence.
- Everything marked *estimate* is calculated, not measured.

## Cost breakdown

Seconds for all nine analyses. The cloud rows do not overlap and add up to the production calls of the same process. Range: minimum to maximum of the three processes.

| # | Part | Cloud, software SHA | Cloud, SHA instructions | Laptop |
| --- | --- | ---: | ---: | ---: |
| 1 | File read, cached | 0.041 (0.040-0.045) | 0.043 (0.038-0.047) | in 2 |
| 2 | File digest | 0.700 (0.697-0.740) | 0.204 (0.200-0.209) | 1.11 for 1 to 3; digest 0.86-1.02 *estimate* |
| 3 | Endian decode and field copies | 0.107 | 0.137 | in 2 |
| 4 | Three validations for each load | 0.219 (0.216-0.267) | 0.264 (0.235-0.280) | 0.13-0.18 *estimate* |
| 5 | Snapshot identity | 0.729 (0.729-0.751) | 0.316 (0.314-0.327) | **1.01** |
| 6 | Motion identity | 0.193 (0.188-0.198) | 0.082 (0.078-0.083) | 0.24 (host benchmark) |
| 7 | Geometry arithmetic | 1.076 (1.062-1.119) | 1.140 (1.075-1.203) | 0.93-0.97 *estimate* |
| 8a | Lane packing | 0.583 (0.555-0.591) | 0.593 (0.559-0.667) | 0.29-0.49 for 8a, 8c, 9, 10 *estimate* |
| 8b | Lane digests | 0.865 (0.820-0.920) | 0.243 (0.230-0.245) | 1.03-1.22 *estimate* |
| 8c | Copy into mapped memory | 0.041 (0.041-0.043) | 0.043 (0.041-0.046) | in 8a |
| 9 | GPU buffer allocation | 0.031 (0.031-0.033) | 0.034 (0.032-0.035) | in 8a |
| 10 | Command encoding and submission | 0.004 | 0.004 | in 8a |
| 11 | GPU preparation, device time | none | none | **open**, inside 12a |
| 12a | Wait and status | 0.547, software adapter | 0.567, software adapter | **0.12** |
| | Two remainders (reading, upload) | 0.003 | -0.020 | |
| | **Sum of the preparation** | **5.14** | **3.65** | **5.09** |
| 12b | Bracket adoption, 8 times | 0.574, without driver | 0.687, without driver | **0.36** |

- V3 groups: reading and check without identity 1.11 s, identity 1.01 s, geometry with motion identity 1.29 s, upload to submission 1.57 s, wait 0.12 s, adoption 0.36 s. Total 5.46 s, against 2.39 s transport.
- **No double counting.** Motion identity and two validations are taken out of the geometry, the third validation out of the upload. The device time of row 11 lies inside the wait and is never added.
- **Estimates.** SHA-256 runs at 240 to 283 MB/s on the laptop (#547), applied to 244 MB of files and 292 MB of lanes. One validation takes 4.7 to 6.7 ms. The other estimates are the V3 group minus these values.
- **Row 11.** GPU work starts at the submission. Row 12a therefore bounds the GPU time after the submission call: 13 ms for each analysis.
- **Cold file cache.** An uncached read takes 0.091 s instead of 0.041 s on the cloud disk. The cache state of the V3 runs was warm: a warm-up process read the same files. The laptop disk is not measured.
- Geometry arithmetic in the cloud (software SHA): pressure 0.153 s, heights 0.694 s, motion conversion 0.303 s.

### Data and allocations for each analysis

| | MB | |
| --- | ---: | --- |
| File read | 27.1 | one buffer, then a second one with all samples, then the fields: 81.4 MB requested in total |
| Hashed: file, snapshot, motion, U/V lanes, W lanes | 27.1 + 21.7 + 5.4 + 21.6 + 10.8 | **86.7 MB**, about 780 MB for each run |
| Geometry | 64.9 requested, 37.9 peak | 49,072 allocations, several for each column |
| U/V upload on the host | 43.1 requested, 21.7 peak | 39,268 allocations, 4 for each column |
| W upload on the host | 10.8 | 31 allocations |
| GPU upload buffers | 21.6 + 10.8 | released after the preparation |
| GPU results | 3 x 5.4 | U, V and W for the bracket |

## Redundant work

| What | Amount | Verdict |
| --- | --- | --- |
| Validation of the same immutable snapshot | 3 for each load, 8 for each adoption: **91 complete scans** | 9 are necessary. About 85 % of the adoption in the cloud is this scan |
| Vector with all samples between file and fields | 27.1 MB for each analysis | avoidable, direct decode of the fields |
| Per-column vectors for the lanes | 39,204 allocations | avoidable, packing in storage order |
| File bytes and snapshot plus motion encoding | the same fields hashed twice | both are contracts: the first proves the file, the second names the content |
| Lane digests | 32.5 MB for each analysis | the lanes follow from snapshot and geometry. They serve `require_reuse` and the target identity. Dropping them **changes an identity contract** |
| Host geometry and GPU lanes | the same heights in two layouts | a different layout, needed once |

## Potential savings

Experiments in the cloud with production inputs. The first three rows reproduce the production bits. Laptop values are estimates.

| Change | Cloud, before to after | Laptop | Uncertainty |
| --- | --- | ---: | --- |
| U/V lanes in storage order | 0.462 to 0.060 s | 0.2-0.35 s | the split of 8a, 8c, 9 and 10 on the laptop is open |
| Direct decode | 0.107 to 0.042 s | below 0.1 s | small; the gain is 27 MB of memory |
| Geometry in bands of rows, 1 / 2 / 4 threads | 0.984 / 0.542 / 0.315 s | about 0.6 s | thread scaling of the laptop |
| Validate once | not implemented | 0.35-0.45 s | needs a type that carries the proof |
| Five digests at the same time | 2.49 to 1.23 s | up to 1.7 s | upper bound: the lanes exist only after the geometry |
| Faster SHA-256 code, same digest | 349 to 519 MB/s (OpenSSL) | about 1.0 s | ratio of the cloud CPU |
| No lane digests | removes 0.865 s | 1.0-1.2 s | contract decision |

- **Do not add all rows.** The last three compete for the same seconds.
- The rows without a contract change (storage order, decode, geometry threads, one validation, faster SHA-256) give together 2 to 2.5 s of 5.46 s on the laptop. This is an estimate.
- Geometry in storage order is a further candidate. The loops go up each column, so neighbouring reads are 39 KB apart. Only the interface pressure was tried: 0.007 s. For heights and motion the gain is a **hypothesis**.

## Recommendations

### #571, first: remove work

1. Validate once, and carry the proof in the type, as `IdentifiedSnapshot` does for the identity.
2. Pack the lanes in storage order without per-column vectors.
3. Decode the fields directly from the verified bytes.
4. Test a faster SHA-256 implementation with the same digest. This helps every digest and changes no contract.
5. Decide separately whether the lane digests are still needed. That is a contract question.

Points 1 and 2 touch files that the M1 registration binds (`shared_height*.rs`, `gpu/meteorology.rs`). They need its repetition procedure.

### #572: the boundary after the geometry

| Boundary | Still to pay for each run | Saves on the laptop (*estimate*) |
| --- | --- | ---: |
| Snapshot and motion on disk | read, one digest, geometry, upload | 1.2 s, if the entry stores the canonical encoding, so that one digest proves file **and** identity |
| **Lanes or prepared fields on disk** | read and one digest: 32.5 MB of lanes, or 16.2 MB of U, V and W. The adoption also needs the snapshot, 21.7 MB more | 2.5-3.4 s |
| **Prepared analyses in memory of one process** | nothing but the adoption | 5.1 s for every repeated pass |

- **Start with the last row** for the sequential cohort batches of #163. The immutable members already exist as shared objects. Nine analyses need about 146 MB for U, V and W plus 195 MB for the snapshots.
- A disk entry after the geometry must bind the target heights and the analysis that defines them, the algorithm version and the producer.
- **No key contains the cohort.** V3 shows the same preparation time for a point and a spread population. Cohorts in memory share one bracket, which counts once. Without reuse, *n* sequential batches pay the 5.1 s *n* times.
- The first cache level of the issue saves little here, because these files are already decoded. For GRIB input it is worth more; that is not measured.

### #573: after #571

- **All host work can overlap with the transport:** read, digests, validation, geometry and packing. The preparation passes cannot, because they use the same queue. They are at most 13 ms for each analysis.
- **Bound.** One bracket takes 0.57 s of preparation and 0.34 s of transport with adoption. The first two analyses are always waited for. Seven can overlap:

| V3 workload | Today | Look-ahead of one, ideal | With half the preparation, no overlap | Both |
| --- | ---: | ---: | ---: | ---: |
| Point | 7.8 s | 5.4 s | 5.3 s | 3.3 s |
| Spread | 15.4 s | 11.4 s | 12.8 s | 10.8 s |

- These are calculated bounds without competition for the CPU. For the spread population the transport is so long that seven of nine preparations disappear completely, so the look-ahead is worth an experiment.
- One look-ahead analysis needs the host memory of one more analysis and its transient buffers, and 16.2 MB of GPU results if it is uploaded early. The number of cohorts does not change this.
- Do #571 first. It helps every workload, needs no concurrency and shortens the part that must still be waited for.

## Decision on GPU geometry: no further research now

- **Independent parts.** All of the geometry is independent for each column: 1, 2, 4 and 6 bands of rows give identical bits. Inside a column, pressure and motion conversion are independent for each level. The height is a sum from the surface upwards.
- **Upper bound.** The arithmetic is 0.93 to 0.97 s on the laptop, about 17 % of the preparation. Four threads leave about 0.3 s. A perfect GPU port could save only this rest, and #573 can hide it.
- **FP64.** On this path only `pinned_logf` uses it, for the logarithms of the height sum. WGSL has no 64-bit floats, and the native `wgpu` extension is not portable. The few operations are no speed problem, but an FP32 replacement needs its own proof. The conversion of raw eta-dot also uses FP64 in a recursion over the levels; stage B does not run it, other providers can.
- **Bit identity.** WGSL division may differ from the correctly rounded result, so other operations would also need a proof.
- **Identity.** The lane digests need the bytes on the host. A GPU geometry would force a readback or a change of the contract.
- **Look again** if a much larger grid makes the geometry dominant after #571 and #573, or if a decided contract keeps the geometry on the device. The [GPU contract](../GPU_CONTRACT.md) makes production calculations GPU-by-default. This report changes no rule and no owner; it only gives the cost.

All parts grow linearly with cells times levels, so a larger grid keeps these shares. This follows from the loops and was not measured.

## Open local job

It needs the i7-9850H laptop with the MX150, mains power and no other GPU program. V3 already gives the uninstrumented runs, so no new 24 h run is needed. Git Bash, with `REPO` as a checkout of this revision, `DATA` as `FLEXPART_DATA_ROOT`, `WORK` as a new folder on the data drive:

```bash
cd "$REPO" && git archive --prefix=source/ HEAD | tar -x -C "$WORK"
cp -r ~/.cargo/registry/src/*/wgpu-24.0.5 "$WORK/wgpu-probe" && cd "$WORK/wgpu-probe"
sed -i 's/\r$//' src/api/*.rs src/lib.rs
patch -p1 --binary < "$REPO/docs/benchmarks/m1-step-cost-472-v1/wgpu-step-probe.patch"

mkdir "$WORK/bin" && cd "$WORK/source"
CARGO_TARGET_DIR="$WORK/plain" cargo test --release --locked --no-run --bin m1-scale-run
cp "$WORK"/plain/release/deps/m1_scale_run-*.exe "$WORK/bin/plain.exe"
CARGO_TARGET_DIR="$WORK/probe" cargo test --release --no-run --bin m1-scale-run --config "patch.crates-io.wgpu.path='$(cygpath -m "$WORK/wgpu-probe")'"
cp "$WORK"/probe/release/deps/m1_scale_run-*.exe "$WORK/bin/probe.exe"

mkdir "$DATA/Target/gpu-measurement.lock"   # stop here if it exists
cd "$REPO"
T=scripts/scale/meteorology_preparation_cost.py
python $T run "$DATA/Target/issue-466/prepared-b" "$WORK/plain-runs" "$WORK/bin/plain.exe"
python $T run "$DATA/Target/issue-466/prepared-b" "$WORK/probe-runs" "$WORK/bin/probe.exe" --processes 1 --timestamps
rmdir "$DATA/Target/gpu-measurement.lock"
python $T report "$WORK/laptop.json" --arm plain "$WORK"/plain-runs/?-plain.json --arm timestamps "$WORK"/probe-runs/?-probe.json \
  --runner "$DATA"/Target/issue-574/campaign-1/0[2-7]-*/result/report.json --revision "$(git rev-parse HEAD)" --machine "i7-9850H, MX150"
```

`run` fails on a software adapter, on a missing raw file and without device timestamps. The result closes these gaps:

1. rows 1 to 10 on the laptop instead of the estimates, with warm and uncached reads;
2. row 11: `device_uv_pass` and `device_w_passes` in the arm `timestamps`;
3. instrumented against uninstrumented: `production_s` against `runner_s`.

## Method, receipt and reproduction

- [Probe](../../src/bin/m1-scale-run/preparation_cost.rs), in test builds only. It times the calls of `Loader::load` and rebuilds their parts through public functions. Equal digests or equal values prove that a part does the production work. No production code was changed.
- [Runner](../../scripts/scale/meteorology_preparation_cost.py) and [receipt](../../fixtures/scale/meteorology-preparation-cost-570-v1/receipt.json). Three repetitions in each process, arms in alternating order, no discarded run.
- The timestamps were tried on `llvmpipe` with the patched `wgpu`. The path works; the values are not reported.
- Not done: the comparison with the native decoder of #540, because ecCodes was not available.

The cloud measurement, with `FLEXPART_GPU_SOFTWARE=1`. The arm without SHA instructions is a second build with `--features sha2/force-soft`:

```bash
cargo test --release --no-run --bin m1-scale-run
FLEXPART_GPU_570_PREPARED=<new folder> <test program> --ignored --exact preparation_cost::write_synthetic_stage_b
python scripts/scale/meteorology_preparation_cost.py run <new folder> <output> <test program> <second program> --software
python scripts/scale/test_meteorology_preparation_cost.py
```
