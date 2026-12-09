# Frozen ERA5 wind queries on the canonical GPU sampler (#281)

All eight original wind queries pass on the NVIDIA GeForce MX150 (Vulkan,
NVIDIA 582.42). The [hardware report][report] records the 24 component
comparisons. Each component uses the preregistered limit
`1e-6 m/s + 1e-5 × max(|GPU|, |original|)`. Maximum absolute differences
are 9.5367431640625e-7 m/s for U, 2.9802322387695312e-8 m/s for V, and
3.321474650874734e-9 m/s for W.

| Query UTC | Original routine | Buffered analyses UTC | Result |
| --- | --- | --- | --- |
| Oct 23 23:30 | `adv_in_pbl` | 21:00 / 00:00 | PASS |
| Oct 23 23:45 | `interpol_wind_short` | 21:00 / 00:00 | PASS |
| Oct 23 23:45 | `adv_in_pbl` | 21:00 / 00:00 | PASS |
| Oct 24 00:00 | `interpol_wind_short` | 21:00 / 00:00 | PASS |
| Oct 24 00:00 | `adv_in_pbl` | 00:00 / 03:00 | PASS |
| Oct 24 00:15 | `interpol_wind_short` | 00:00 / 03:00 | PASS |
| Oct 24 00:15 | `adv_in_pbl` | 00:00 / 03:00 | PASS |
| Oct 24 00:30 | `interpol_wind_short` | 00:00 / 03:00 | PASS |

At midnight the old endpoint uses the right-hand 00:00 analysis with
`(dt1, dt2) = (10800, 0) s`. The next current query uses that same
analysis as the left-hand member with `(0, 10800) s` and a different
position. The GPU results retain the two ordered source/geometry pairs
and share one 138-level AGL target. The target starts at the #272 column
(44,0) and passes the #30 height policy. Its maximum difference from the
original transform is 0.00244140625 m.

## Reference and scope

The [#280 trace][trace] supplies the first particle's grid position,
AGL height, relative time, ordered buffered times, bracketing heights
and actually applied U/V/W. All 16 particles in that run followed the
same path. The current calls use horizontal → temporal → vertical
evaluation. The endpoint calls use horizontal → vertical → temporal
evaluation. Both original callers convert the particle coordinates to
binary32 before interpolation (pinned `advance_mod.f90:518–520,684–687`).
The GPU lane splits those same evaluated X/Y coordinates into cells and
fractions and uses the evaluated AGL height. The report retains the
original particle position and the observed device lane.

The test checks the #51 case digest and #53 trace and decision outputs
against the original-only #280 execution record. It hashes the three
original `complete.grib` envelopes and checks the #264/#266 handoff and
the #270 independently reader-confirmed U/V streams. Pressure parameter
134 and interface parameter 77 come from the same prepared `fort.15`.
The normal #30/#188 path supplies upward-positive geometric W.
The normal #184/#272 preparation and #190/#76/#171 sampler execute on
the device, with explicit final validation readbacks.

The report keeps shader and executable hashes, resource identities, query
and component status words, dispatch counts, exact raw wind bits and
decoded values. The shared GPU evidence record expresses absolute
component error in units of its admissible limit. Its bound is 1.0,
and its samples are ordered U/V/W for each query in the table.
A missing or invalid required input, dispatch result, or provenance
record prevents a passing validation. Negative controls cover a changed
source digest, foreign geometry, missing motion, missing or stale
prepared W, wrong midnight pair, extrapolation, missing output, a NaN
value, and an invalid GPU status.

## Reproduction

Use the [#270 replay recipe][270] to produce and verify the `HANDOFF`,
`RUN/members` and `RUN/oracle` directories. The `READER_REPLAY` directory
contains the original `complete.grib` files under `1994102321`,
`1994102400` and `1994102403`. Use an unused report path on a hardware GPU.
The feature opt-in keeps historical ERA5 data access out of default CI.

```bash
set -euo pipefail
export FLEXPART_GPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0
export FLEXPART_GPU_VALIDATION=0 FLEXPART_GPU_COMPACTION=0
export FLEXPART_270_HANDOFF="$HANDOFF" FLEXPART_270_MEMBERS="$RUN/members"
export FLEXPART_270_ORACLE="$RUN/oracle" FLEXPART_281_READER="$READER_REPLAY"
export FLEXPART_281_REPORT="$RUN/frozen-wind-281.json"
export FLEXPART_270_REPORT="$RUN/petterssen-regression-270.json"
cargo test --features era5-petterssen-replay --lib era5_forward_tests:: \
  -- --nocapture --test-threads=1
python scripts/corpus/test_m1_oracle_preflight.py
python scripts/corpus/test_m1_wind_decision.py
python scripts/corpus/test_audit_corpus_inputs.py
```

The same device also passed the existing #270 forward replay, including
its original-routine wind and trajectory checks, bracket rotation and
terminal mass checkpoint. The committed #281 report's
`candidate_revision` identifies the tested code.

## Decision for #263

The shared wind sampler supplies compatible U/V/W for the frozen
deterministic queries. A separate deterministic PBL wind interpolant
has no demonstrated need in this envelope. The #52 result for the full
transport experiment remains `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`.
Petterssen execution order, latitude-dependent horizontal scale,
vertical boundary actions, trajectories, regional exits, and mass
closure remain separate evidence requirements.

The next small step is a deterministic coordinate-conversion check for
the regional Petterssen predictor and corrector. Hold wind and duration
fixed, use the frozen current and predictor latitudes, and compare the
production GPU X increments with the pinned `update_xy` calculation
(`advance_mod.f90:776–805,857–867`). The original evaluates
`dxconst/cos(latitude)` at each placement. Quantify the resulting
difference against a predeclared displacement budget before attempting
the paired trajectory run.

[report]: ../../fixtures/etex/m1-frozen-wind-281-v1/hardware-report.json
[trace]: ../../fixtures/etex/m1-wind-decision-v1/frozen-trace.txt
[270]: era5-petterssen-270.md#replay
