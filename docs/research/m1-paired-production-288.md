# Frozen Monterfil production GPU replay (#288)

The NVIDIA GeForce MX150 (Vulkan, NVIDIA 582.42) completed 64 particle-steps
in one run and repeated them with identical observations after excluding wall
times and process-local GPU resource handles. The input-equivalence and trajectory verdicts remain **BLOCKED**.
The frozen case has no preregistered trajectory tolerance. The #270 short-run
position bounds and #281/#286 isolated wind and X bounds were never applied
to this trajectory.

## Results

The table compares the committed device position with the original internal
`final` stage. Every lane had the same error at each boundary. Horizontal
distance is the local tangent-plane norm using the reference latitude and
the FLEXPART Earth radius. Signed vertical differences are GPU minus original
in metres above ground.

| Boundary UTC | Horizontal error (mm) | Vertical error (µm) |
| --- | ---: | ---: |
| 1994-10-23 23:45 | 0.374876 | +1.716428 |
| 1994-10-24 00:00 | 1.138953 | +2.199318 |
| 1994-10-24 00:15 | 1.645837 | +1.953682 |
| 1994-10-24 00:30 | 1.748369 | +2.052635 |

Over all 64 lane-steps, the maximum and mean 3-D errors were 1.748370 mm
and 1.227011 mm. The maximum absolute vertical error was 2.199318 µm.
Across the 16 terminal particles, both the maximum and mean 3-D error
were 1.748370 mm.

At both native output timestamps, the original coordinates and mass are
paired by the original particle index. The GPU-to-native horizontal deltas
are 0.178893 m at 00:00 and 0.205507 m at 00:30. The original native
coordinates themselves differ from the original internal trace by 0.179302 m
and 0.205554 m respectively. The native AGL difference is 1.907349 µm
at both timestamps. The evidence records native binary32 rounding separately
from internal transport. Compaction is disabled, so the 16 deterministic
release slots keep their identity throughout.

## First observed difference

The first production query used the exact original grid position
`[24, 20.23199462890625, 10]` and the same two analysis times and local
AGL levels (0 and 10.0469866 m). The first different operation visible in
the paired trace was the current wind evaluation at 23:30. U matched
exactly. V differed by +2.9802322e-8 m/s and W by +3.3214747e-9 m/s.
The [#281 same-point control][281] reproduced all three values bit for bit
and passed its component budget. Within that evaluation the available
evidence does not distinguish individual remap and arithmetic roundings.
The original current and endpoint operators evaluate their linear blends
in different orders. Their effective PBL branch supplies no separate
deterministic wind formula within this frozen scope. [#280][280]

At the first predictor, X matched exactly. Y was lower by
4.656613e-9 grid intervals and the raw Z was higher by 3.129244 µm.
The observed W difference over 900 s accounts for 2.989327 µm of that
vertical difference before rounding the stored height. The first corrected
X differed by +1.885928e-8 grid intervals. The [#286 control][286] checks
stage-local X in isolation and records that placement uses binary32 split
coordinates while FLEXPART accumulates the positions in binary64.
Y uses the existing mean-wind operation from the start state on the GPU
and a half-wind-difference correction from the predictor in the original.
The frozen evidence shows wind and placement differences at unequal
coordinates from the first predicted query onward. It cannot attribute
subsequent wind deltas to interpolation alone. The accumulated-position
question remains with [#204][204].

The 00:00 endpoint in step 2 is the last endpoint of the 21:00/00:00
pair with weights based on 10800/0 s offsets. The 00:00 current in step 3
is the first endpoint of the 00:00/03:00 pair with 0/10800 s offsets.
Their locations differ because the GPU committed the step 2 correction
before rotating the meteorology. The observation readbacks were used
only as evidence.

No particle reached the lower or upper action, stopped, or exited. The
lower-boundary reflection/clamp discrepancy established by #280 remains
conditional. The output shows 16 kg injected, 16 kg airborne and 0 kg
in each explicit exit channel at every audited closing boundary. The
existing stable-species mass-ledger auditor checks the startup, release,
airborne sample, each transfer and the terminal boundary per species and
in total under the #38/#263 policy, including isolated small transfers.
No inventory rescaling occurs.

| Gate | Verdict | Scope |
| --- | --- | --- |
| Input equivalence | BLOCKED | #52 retains `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`. See the exact unresolved fields in the receipt. |
| Hardware GPU execution | PASS | Four device-resident production Petterssen steps, then a terminal ledger sample. |
| Meteorological sampling | PASS | Authentic source and preparation identities, resident queries, ordered brackets, and device status. Numerical differences at unequal locations remain diagnostic. |
| Trajectory comparison | BLOCKED | All 64 internal stages and both native checkpoints compared without a preregistered scientific acceptance bound. |
| Boundary and termination | PASS | No crossing or termination on either path in the frozen run. |
| Mass conservation | PASS | All four closing inventories and terminal checkpoint reconcile exactly. |
| Provenance | PASS | #53 manifest binds the candidate build and observations to both retained original executions. |
| Reproducibility | PASS | Two executions of the same candidate build on the same adapter reproduced the observations bit for bit, excluding wall times and process-local resource handles. |

The overall scientific verdict is **BLOCKED**. The first measured
difference reproduces the existing #281 control. Neither the measured
differences nor the inactive boundary actions establish a new transport
implementation defect. [#277][277] and [#263][263] retain their
input-equivalence and quantitative scientific acceptance gates.

## Replay

Run from the project root on a Vulkan hardware host with retained #264,
#266, #270 and #280 directories. Select a fresh output directory. Set
`FLEXPART_DATA_ROOT` to the existing shared store. The replay verifies the
input bytes and uses existing prepared members. It never downloads or stages
another copy of ERA5.

```bash
python scripts/corpus/replay_m1_paired_production.py \
  --handoff "$HANDOFF" \
  --members "$RUN_270/members" --reader-probe "$RUN_270/oracle" \
  --reader "$FLEXPART_DATA_ROOT/Target/issue-266/reader-review-4" \
  --vertical-replay "$FLEXPART_DATA_ROOT/Target/issue-266/vertical-replay" \
  --rain "$FLEXPART_DATA_ROOT/Target/issue-266/rain-review-4" \
  --original-run "$RUN_280" --output target/issue-288/replay
```

`HANDOFF` contains the verified #264 `snapshot.json` and `motion.json`
per member. `RUN_270` is the [#270 replay root][270]. `RUN_280` is the
original #280 run root whose `build/FLEXPART`, `frozen` and `trace`
files match the committed original receipt. Use the archived run when
available. The versioned [comparison][comparison], [device
observations][device], [repeat][repeat], [input audit][audit] and [run
manifest][manifest] include their trace, executable, source and shader
hashes. The raw candidate logs are written beside fresh output receipts.
Check the recorded `execution_state` and the scientific `state` separately.
The original model and its inputs and outputs are unchanged.

```bash
python scripts/corpus/test_m1_paired_production.py
```

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.

[204]: https://github.com/Grodahn/flexpart-gpu/issues/204
[263]: https://github.com/Grodahn/flexpart-gpu/issues/263
[270]: era5-petterssen-270.md#replay
[277]: https://github.com/Grodahn/flexpart-gpu/issues/277
[280]: m1-deterministic-wind-parity-280.md
[281]: m1-frozen-gpu-wind-281.md
[286]: m1-petterssen-x-286.md
[comparison]: ../../fixtures/etex/m1-paired-production-v1/comparison.json
[device]: ../../fixtures/etex/m1-paired-production-v1/device.json
[repeat]: ../../fixtures/etex/m1-paired-production-v1/device-repeat.json
[audit]: ../../fixtures/etex/m1-paired-production-v1/input-equivalence.json
[manifest]: ../../fixtures/etex/m1-paired-production-v1/run-manifest.json

