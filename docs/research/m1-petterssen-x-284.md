# Frozen regional Petterssen X displacements (#284)

The isolated X-displacement comparison is **FAIL** at the preregistered
absolute bound of 3e-6 grid intervals per increment. Three of the four
predictor increments exceed the bound. All four corrector increments
pass. The production WGSL ran on an NVIDIA GeForce MX150 with Vulkan and
NVIDIA driver 582.42. See the [versioned hardware result][hardware].

| Step start UTC | Stage | Original ΔX | Device ΔX | Absolute error | Verdict |
| --- | --- | ---: | ---: | ---: | --- |
| 23:30 | Predictor | 0.208824172616 | 0.208824187517 | 1.4901e-8 | PASS |
| 23:30 | Corrector | −0.001132149482 | −0.001132100821 | 4.8662e-8 | PASS |
| 23:45 | Predictor | 0.206589773297 | 0.206579029560 | 1.0744e-5 | FAIL |
| 23:45 | Corrector | −0.000958508637 | −0.000958442688 | 6.5949e-8 | PASS |
| 00:00 | Predictor | 0.204690575600 | 0.204669296741 | 2.1279e-5 | FAIL |
| 00:00 | Corrector | −0.004026028793 | −0.004025399685 | 6.2911e-7 | PASS |
| 00:15 | Predictor | 0.196605458856 | 0.196573197842 | 3.2261e-5 | FAIL |
| 00:15 | Corrector | −0.004054090474 | −0.004053115845 | 9.7463e-7 | PASS |

All quantities in the table are grid intervals. The maximum predictor
error is about 0.60 m eastward distance on the frozen grid. The maximum
corrector error is about 1.8 cm.

## Attribution

The first out-of-tolerance stage is the 23:45 UTC predictor. At this
position the original uses a binary32 latitude operand of
0.838817179203 rad and an X scale of 5.382394374465e-5 grid intervals/m.
The GPU still uses its run-owned release-latitude scale of
5.382113886299e-5 grid intervals/m. Multiplying the scale difference
by the captured original X change in metres accounts for a signed
−1.07658e-5 grid intervals of the measured −1.07437e-5 error.

Across all stages, subtracting this first-order scale effect leaves at
most 3.39e-8 grid intervals. That residual includes arithmetic and split
coordinate placement. The device predictor latitudes differ from the
frozen originals by at most 8.32e-9 Y grid intervals. The current GPU
corrector uses the same fixed X scale as its predictor. Its effective
half-difference increment is the readback difference between the
committed and predicted X. The original applies the half-difference
at the placed-predictor latitude. The pass on these four small
corrections establishes the bounded numerical result.

## Reference and replay

The [#280 trace][trace] supplies particle 1's four starting states, the
placed predictors, and the two applied wind vectors per step. The
instrumented validation run observes the unmodified `eta=no` original at
`c70586c2b7f5258850705325881c61f557ea9bd8`. The pinned
`advance_mod.f90:279,768,776–794` path calls `update_xy` once per stage.
GDB captures the actual binary32 argument in the x86-64 cosine call
register and the resulting `cosfact`, then reads the binary64 X before
and after `update_xlon`. The rows match the frozen trace and the release
and time hashes in the [#53 replay manifest][manifest]. The
[observation receipt][observation] binds the [raw rows][raw] to that
pristine executable and its staged inputs.

The GPU replay resets each independent step with the corresponding
original starting point on the 65 × 41 regional grid. A validation-only
copy at the resident sampling handoff supplies the exact current and
endpoint binary32 U/V/W through the normal forward advection composition.
The GPU runs the production predictor, corrector, guard and commit.
The report retains the consumed wind bits, query lanes, committed split
coordinates, status words, dispatch counts, source hashes and separate
device-execution and comparison verdicts. The #52 full-case verdict
remains `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`.

### Reproduce the original

Use the [#280 Docker recipe][280] with the same pinned checkout and
three original-reader ERA5 envelopes. In the same image and mounts, after
creating `/out/replay` with `replay_m1_wind_decision.sh`, run the following
command with a fresh observation directory.

```bash
bash /repo/scripts/corpus/replay_m1_petterssen_x.sh /out/replay /out/observe
```

Run the #280 `report_m1_wind_decision.py` audit on the fresh replay to
produce its #53 manifest, supplying the original reader directory. Check
that the fresh audit has the stored case and frozen-trace hashes and
that its executable hash matches the fresh observation receipt. Compare
`observe/update-xy.txt` byte-for-byte against the bundled raw rows.
Executable build hashes can vary when absolute debug paths change.

### Reproduce the hardware comparison

#286 changed this replay. It now selects the stage-local regional X scale
for its gate and keeps this fixed-scale result as a control. It writes to
`FLEXPART_286_REPORT`. See the
[#286 replay](m1-petterssen-x-286.md#replay). The commands below describe
the replay at the #284 revision.

Use an unused report path. The default Rust suite runs the frozen-input
controls. The explicit device command reports `FAIL` and exits nonzero
when the measured increments exceed the preregistered limit.

```bash
export FLEXPART_GPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0
export FLEXPART_GPU_VALIDATION=0 FLEXPART_GPU_COMPACTION=0
mkdir -p target/issue-284
export FLEXPART_284_REPORT=target/issue-284/hardware.json
cargo test --lib test_m1_x_frozen_input_controls -- --nocapture
cargo test --features era5-petterssen-replay --lib test_m1_frozen_petterssen_x_displacement -- \
  --nocapture --test-threads=1
```

## Follow-up contract for #263

Make the deterministic forward regional X conversion use each lane's
current latitude for its predictor, then use its placed-predictor latitude
for the half-wind-difference correction. Compose both increments on the
existing device path. Validate the four frozen steps with the same fixed
winds, original observations, and 3e-6 per-increment budget. Retain the
existing production checks for the other supported modes. This change
needs its own implementation issue. #204 owns the separate accumulated
trajectory precision contract. Regional exit, boundary actions and full
input equivalence remain separate proof obligations.

[280]: m1-deterministic-wind-parity-280.md#replay-and-remaining-263-gates
[trace]: ../../fixtures/etex/m1-wind-decision-v1/frozen-trace.txt
[manifest]: ../../fixtures/etex/m1-petterssen-x-v1/run-manifest.json
[observation]: ../../fixtures/etex/m1-petterssen-x-v1/observation-provenance.json
[raw]: ../../fixtures/etex/m1-petterssen-x-v1/update-xy.txt
[hardware]: ../../fixtures/etex/m1-petterssen-x-v1/hardware-report.json
