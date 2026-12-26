# Cost of the canonical meteorology preparation (#570)

The remaining preparation of stage B takes 5.46 s on the MX150 laptop. All host parts are now measured there.

1. **SHA-256 is the largest cost:** 3.20 s, 59 %. Two thirds of the item "upload" are digests, not transfer.
2. **The GPU is not the limit.** The runner waits 0.12 s for nine analyses, 2 % of the preparation.
3. **Much of the remaining host work is avoidable without new results:** 91 complete validations where 9 are enough, and loops that run across the storage order.
4. **No further research on GPU geometry now.** The columns are independent, and four CPU threads give identical bits 3.5 times as fast.

## Evidence and its limits

| Source | What it is | Used for |
| --- | --- | --- |
| **Laptop** | probe of this issue, i7-9850H with MX150, Vulkan, the real analyses of stage B, 3 processes, and 1 with device timestamps, revision `54c207b4` | all parts |
| **Runner** | [V3](../benchmarks/integrated-transport-v3.md) (#574): stage B of #466, 24 h, 1,000,000 particles, ledger only, same laptop, library `b734c513` | uninstrumented groups, transport |
| **Cloud** | the same probe, 3 processes for each arm, Xeon 2.30 GHz, `llvmpipe`, synthetic analyses with the size of stage B | effect of SHA instructions |

- The i7-9850H has no SHA instructions. The cloud CPU has them; the arm **software SHA** switches them off.
- `llvmpipe` times are no GPU evidence.
- *Estimate* marks everything that is calculated, not measured.
- **Loader of #579.** The measured revisions are older than the weather stream of #579. The stream calls the same functions in the same order for `member.f32`, so the parts still apply. It was not timed again. The native GRIB reader is not part of this report.

## Cost breakdown

Seconds for all nine analyses, median of three processes, laptop with minimum and maximum. The rows do not overlap and add up to the production calls of the same process.

| # | Part | Laptop | Cloud, software SHA | Cloud, SHA instructions |
| --- | --- | ---: | ---: | ---: |
| 1 | File read, cached | 0.070 (0.068-0.071) | 0.041 | 0.043 |
| 2 | File digest | **0.903 (0.887-0.904)** | 0.700 | 0.204 |
| 3 | Endian decode and field copies | 0.084 | 0.107 | 0.137 |
| 4 | Three validations for each load | 0.169 (0.168-0.169) | 0.219 | 0.264 |
| 5 | Snapshot identity | **0.984 (0.968-0.985)** | 0.729 | 0.316 |
| 6 | Motion identity | 0.241 (0.239-0.243) | 0.193 | 0.082 |
| 7 | Geometry arithmetic | **0.957 (0.939-0.969)** | 1.076 | 1.140 |
| 8a | Lane packing | 0.389 (0.383-0.392) | 0.583 | 0.593 |
| 8b | Lane digests | **1.074 (1.052-1.083)** | 0.865 | 0.243 |
| 8c | Copy into mapped memory | 0.021 (0.021-0.022) | 0.041 | 0.043 |
| 9 | GPU buffer allocation | 0.008 (0.008-0.008) | 0.031 | 0.034 |
| 10 | Command encoding and submission | 0.004 (0.004-0.004) | 0.004 | 0.004 |
| 12a | Wait and status | 0.451 (0.432-0.467), **runner 0.12** | software | software |
| | Two remainders (reading, upload) | 0.064 | 0.003 | -0.020 |
| | **Sum of the preparation** | **5.42** | **5.14** | **3.65** |
| 11 | GPU preparation, inside 12a | 0.092 U/V, 0.194 W, one process | none | none |
| 12b | Bracket adoption, 8 times | **runner 0.36** | | |

- **Probe against runner.** Without the wait, the probe has 4.97 s and the runner 4.98 s. The probe does not distort the host parts.
- **The wait differs: 0.45 against 0.12 s.** So the passes also ran slower in the probe than in a real run. A low GPU clock is the likely cause: samples between the probe runs show 240 to 607 MHz, V3 ran at 1,700 MHz. The clock during the probe runs was not recorded.
- **Therefore the runner gives the bound for row 11.** GPU work starts at the submission, so in a real run it takes at most the 0.12 s of the wait, 13 ms for each analysis, plus the time of the submission call.
- **No double counting.** Motion identity and two validations are taken out of the geometry, the third validation out of the upload. Row 11 lies inside row 12a and is never added.
- Runner groups: reading, check and identity 2.12 s, geometry with motion identity 1.28 s, upload to submission 1.57 s, wait 0.12 s, adoption 0.36 s. Total 5.46 s, against 2.39 s transport for the point release.
- **Cold file cache.** An uncached read takes 0.499 s instead of 0.070 s. A run with a cold cache therefore pays about 0.43 s more. V3 ran with a warm cache.
- Geometry arithmetic on the laptop: heights 0.550 s, motion conversion 0.229 s, pressure 0.167 s.
- **Validation.** One scan takes 6.2 ms in the plain build and 4.4 ms in the build with timestamps. The cause is not known. The adoption in the probe is also slower than in the runner, 0.46 s without the driver.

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
| Validation of the same immutable snapshot | 3 for each load, 8 for each adoption: **91 complete scans** | 9 are necessary. More than 80 % of the adoption in the probe is this scan |
| Vector with all samples between file and fields | 27.1 MB for each analysis | avoidable, direct decode of the fields |
| Per-column vectors for the lanes | 39,204 allocations | avoidable, packing in storage order |
| File bytes and snapshot plus motion encoding | the same fields hashed twice | both are contracts: the first proves the file, the second names the content |
| Lane digests | 32.5 MB for each analysis | the lanes follow from snapshot and geometry. They serve `require_reuse` and the target identity. Dropping them **changes an identity contract** |
| Host geometry and GPU lanes | the same heights in two layouts | a different layout, needed once |

## Potential savings

Experiments on the laptop with production inputs. The first three rows reproduce the production bits.

| Change | Before to after | Saves | Uncertainty |
| --- | --- | ---: | --- |
| U/V lanes in storage order | 0.282 to 0.074 s | 0.21 s | small. W was not tried (0.106 s) |
| Direct decode | 0.084 to 0.049 s | 0.04 s | small; the main gain is 27 MB of memory |
| Geometry in bands of rows, 1 / 2 / 4 / 6 threads | 0.834 / 0.408 / 0.237 / 0.192 s | 0.60 s with 4 threads | small |
| Validate once | not implemented | 0.35-0.45 s *estimate* | needs a type that carries the proof |
| Five digests at the same time | 3.20 to 1.07 s | up to 2.1 s | upper bound: the lanes exist only after the geometry |
| Faster SHA-256 code, same digest | 349 to 519 MB/s (OpenSSL, cloud) | about 1.0 s *estimate* | ratio of the cloud CPU |
| No lane digests | removes 1.074 s | 1.07 s | contract decision |

- **Do not add all rows.** The last three compete for the same seconds.
- The rows without a contract change (storage order, decode, four geometry threads, one validation, faster SHA-256) give together about 2.3 s of 5.46 s. About 0.85 s of this is measured, the rest is an estimate.
- Geometry in storage order is a further candidate. The loops go up each column, so neighbouring reads are 39 KB apart. Only the interface pressure was tried: 0.008 s. For heights and motion the gain is a **hypothesis**.

## Recommendations

### #571, first: remove work

1. Validate once, and carry the proof in the type, as `IdentifiedSnapshot` does for the identity.
2. Pack the lanes in storage order without per-column vectors.
3. Decode the fields directly from the verified bytes.
4. Test a faster SHA-256 implementation with the same digest. This helps every digest and changes no contract.
5. Decide separately whether the lane digests are still needed. That is a contract question.

Points 1 and 2 touch files that the M1 registration binds (`shared_height*.rs`, `gpu/meteorology.rs`). They need its repetition procedure.

Point 3 concerns `member.f32` only. The native GRIB reader of #579 replaces rows 1 to 3 by its own work; the rows from the snapshot on stay the same.

### #572: the boundary after the geometry

| Boundary | Still to pay for each run | Saves (*estimate*) |
| --- | --- | ---: |
| Snapshot and motion on disk | read, one digest, geometry, upload | 1.2 s, if the entry stores the canonical encoding, so that one digest proves file **and** identity |
| **Lanes or prepared fields on disk** | read and one digest: 32.5 MB of lanes, or 16.2 MB of U, V and W. The adoption also needs the snapshot, 21.7 MB more | 2.5-3.4 s |
| **Prepared analyses in memory of one process** | nothing but the adoption | 5.1 s for every repeated pass |

- **Start with the last row** for the sequential cohort batches of #163. The analyses already exist as shared, immutable `PreparedWeather`, but the stream allows only two at a time. Nine analyses need about 146 MB for U, V and W plus 195 MB for the snapshots.
- A disk entry after the geometry must bind the target heights and the analysis that defines them, the algorithm version and the producer.
- **No key contains the cohort.** V3 shows the same preparation time for a point and a spread population. Cohorts in memory share one bracket, which counts once. `WeatherStream::restart` reads and prepares everything again today, so *n* sequential batches pay the 5.1 s *n* times.
- The first cache level of the issue saves little here, because these files are already decoded. For the native GRIB reader it is worth more; that is not measured here.

### #573: after #571

- **All host work can overlap with the transport:** read, digests, validation, geometry and packing. The preparation passes cannot, because they use the same queue. They are at most 13 ms for each analysis.
- **Bound.** One bracket takes 0.57 s of preparation and 0.34 s of transport with adoption. The first two analyses are always waited for. Seven can overlap:

| V3 workload, seconds | Today | Look-ahead of one, ideal | With half the preparation, no overlap | Both |
| --- | ---: | ---: | ---: | ---: |
| Point | 7.8 s | 5.4 s | 5.3 s | 3.3 s |
| Spread | 15.4 s | 11.4 s | 12.8 s | 10.8 s |

- These are calculated bounds without competition for the CPU. For the spread population the transport is so long that seven of nine preparations disappear completely, so the look-ahead is worth an experiment.
- One look-ahead analysis needs the host memory of one more analysis and its transient buffers, and 16.2 MB of GPU results if it is uploaded early. The number of cohorts does not change this.
- Do #571 first. It helps every workload, needs no concurrency and shortens the part that must still be waited for.

## Decision on GPU geometry: no further research now

- **Independent parts.** All of the geometry is independent for each column: 1, 2, 4 and 6 bands of rows give identical bits. Inside a column, pressure and motion conversion are independent for each level. The height is a sum from the surface upwards.
- **Upper bound.** The arithmetic takes 0.96 s, 18 % of the preparation. Four threads leave about 0.36 s. A perfect GPU port could save only this rest, and #573 can hide it.
- **FP64.** On this path only `pinned_logf` uses it, for the logarithms of the height sum. WGSL has no 64-bit floats, and the native `wgpu` extension is not portable. The few operations are no speed problem, but an FP32 replacement needs its own proof. The conversion of raw eta-dot also uses FP64 in a recursion over the levels; stage B does not run it, other providers can.
- **Bit identity.** WGSL division may differ from the correctly rounded result, so other operations would also need a proof.
- **Identity.** The lane digests need the bytes on the host. A GPU geometry would force a readback or a change of the contract.
- **Look again** if a much larger grid makes the geometry dominant after #571 and #573, or if a decided contract keeps the geometry on the device. The [GPU contract](../GPU_CONTRACT.md) makes production calculations GPU-by-default. This report changes no rule and no owner; it only gives the cost.

All parts grow linearly with cells times levels, so a larger grid keeps these shares. This follows from the loops and was not measured.

## Reproduction on the laptop

The numbers above belong to the revisions named there. Since [#571](../benchmarks/meteorology-packing-571-v1.md) the
probe rebuilds the new packing and decoder, and their two experiments are gone.

i7-9850H with the MX150, mains power and no other GPU program. Git Bash, with `REPO` as a checkout, `DATA` as `FLEXPART_DATA_ROOT` and `WORK` as a new folder on the data drive:

```bash
cd "$REPO" && git archive --prefix=source/ HEAD | tar -x -C "$WORK"
cp -r ~/.cargo/registry/src/*/wgpu-24.0.5 "$WORK/wgpu-probe" && cd "$WORK/wgpu-probe"
sed -i 's/\r$//' src/api/*.rs src/lib.rs
patch -p1 --binary < "$REPO/docs/benchmarks/m1-step-cost-472-v1/wgpu-step-probe.patch"

mkdir "$WORK/bin" && cd "$WORK/source"
CARGO_TARGET_DIR="$WORK/plain" cargo test --release --locked --no-run --bin m1-scale-run
cp "$(find "$WORK/plain/release" -name 'm1_scale_run-*.exe' | head -1)" "$WORK/bin/plain.exe"
CARGO_TARGET_DIR="$WORK/probe" cargo test --release --no-run --bin m1-scale-run --config "patch.crates-io.wgpu.path='$(cygpath -m "$WORK/wgpu-probe")'"
cp "$(find "$WORK/probe/release" -name 'm1_scale_run-*.exe' | head -1)" "$WORK/bin/probe.exe"

mkdir "$DATA/Target/gpu-measurement.lock"   # stop here if it exists
cd "$REPO"
T=scripts/scale/meteorology_preparation_cost.py
python $T run "$DATA/Target/issue-466/prepared-b" "$WORK/plain-runs" "$WORK/bin/plain.exe"
python $T run "$DATA/Target/issue-466/prepared-b" "$WORK/probe-runs" "$WORK/bin/probe.exe" --processes 1 --timestamps
rmdir "$DATA/Target/gpu-measurement.lock"
python $T report "$WORK/laptop.json" --arm plain "$WORK"/plain-runs/?-plain.json --arm timestamps "$WORK"/probe-runs/?-probe.json \
  --runner "$DATA"/Target/issue-574/campaign-1/0[2-7]-*/result/report.json --revision "$(git rev-parse HEAD)" --machine "i7-9850H, MX150"
```

`run` fails on a software adapter, on a missing raw file and without device timestamps. `--runner` combines the three point and three spread runs of V3. The preparation is the same in both, but `model_wall_ms` of this group mixes two workloads and has no meaning.

## Method and receipts

- [Probe](../../src/bin/m1-scale-run/preparation_cost.rs), in test builds only. It times the calls of the loader (`Loader::load` when measured, `WeatherStream::load` since #579) and rebuilds their parts through public functions. Equal digests or equal values prove that a part does the production work. No production code was changed.
- [Runner](../../scripts/scale/meteorology_preparation_cost.py) and receipts of the [laptop](../../fixtures/scale/meteorology-preparation-cost-570-v1/laptop.json) and the [cloud](../../fixtures/scale/meteorology-preparation-cost-570-v1/cloud.json). Three repetitions in each process, no discarded run.
- Laptop conditions: mains power, no build and no other measurement, `gpu-measurement.lock` held. The desktop with a browser was open. Raw data are in `Target/issue-570` under `FLEXPART_DATA_ROOT`.
- Not done: the cost of the native decoder of #540, the clock during the probe runs, and a repetition on the loader of #579.

The cloud measurement, with `FLEXPART_GPU_SOFTWARE=1`. The arm without SHA instructions is a second build with `--features sha2/force-soft`:

```bash
cargo test --release --no-run --bin m1-scale-run
FLEXPART_GPU_570_PREPARED=<new folder> <test program> --ignored --exact preparation_cost::write_synthetic_stage_b
python scripts/scale/meteorology_preparation_cost.py run <new folder> <output> <test program> <second program> --software
python scripts/scale/test_meteorology_preparation_cost.py
```
