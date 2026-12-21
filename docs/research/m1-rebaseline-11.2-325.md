# M1 production GPU rebaseline against FLEXPART 11.2 (#325)

Evidence level: paired FLEXPART-11.2 oracle field checks and a production-path
diagnostic trajectory, all on a real hardware adapter. This report is not a
scientific M1 acceptance. No tolerance is introduced or changed, and #292 keeps
the trajectory acceptance contract. Historical 11.1 evidence is quoted only as
context and is never attributed to 11.2.

- Fixture, summary and handoff: [m1-rebaseline-11.2-v1](../../fixtures/etex/m1-rebaseline-11.2-v1/handoff.json)
  ([summary](../../fixtures/etex/m1-rebaseline-11.2-v1/summary.json))
- Driver (`stage`, `execute`, `compare`, `verify`): [rebaseline_m1_11_2.py](../../scripts/corpus/rebaseline_m1_11_2.py);
  11.2 comparisons: [m1_rebaseline_11_2_compare.py](../../scripts/corpus/m1_rebaseline_11_2_compare.py);
  controls: [test_rebaseline_m1_11_2.py](../../scripts/corpus/test_rebaseline_m1_11_2.py)

## Reference, case and execution

The binding reference is the #320 handoff for case
[`M1-ERA5-DET-320`](../../fixtures/corpus/cases/M1-ERA5-DET-320.json),
FLEXPART 11.2 at `d511c8cf8877a7fd1e57c48308706d0930687a62`, profile
`flexpart-11.2-single-thread` v1. `stage` admits it through
`m1_reference_11_2.verify_handoff` with a data-root rehash
(`ADMITTED_WITH_DATA_ROOT_REHASH`). It then exposes the existing
`$FLEXPART_DATA_ROOT/Target/issue-320/run-4` outputs as hard links and junctions in
the layout the harnesses read. No FLEXPART run, build or meteorology download
was repeated.

`execute` ran the nine existing harnesses unchanged from a clean detached
checkout of candidate revision `d656a5ee…ff85`. All passed on the NVIDIA
GeForce MX150 with the Vulkan backend and driver 582.42 (`hardware_gpu`).
Software adapters, wgpu validation and particle compaction were disabled:

| Harness | Surface | Runs |
| --- | --- | --- |
| `tests/shared_height_era5_gpu.rs` | #272 shared-height initializer (`FLEXPART_272_REFERENCE=11.2`) | 1 |
| `m1_native_geometry.rs` | #293 native pressure/height geometry | 1 |
| `m1_prepared_wind.rs` | #294 prepared U/V, geometric W, slope controls | 2 |
| `era5_frozen_wind_tests.rs` | #281 same-point wind sampling | 1 |
| `petterssen_x_hardware.rs` | #286 stage-local X | 1 |
| `era5_forward_tests.rs` | #270 forward replay (`FLEXPART_270_REFERENCE=11.2`) | 1 |
| `m1_paired_production.rs` | #288 uninterrupted production trajectory | 2 |

Only the #272 and #270 harnesses gained an explicit opt-in reference
selection: their reports carry the oracle identity. The default remains 11.1, so
historical replays are unchanged. The other harnesses keep their compile-time
#277/#280 input locks. Those locks only admit original inputs.
[`lock-identity-325.json`](../../fixtures/etex/m1-rebaseline-11.2-v1/comparison/lock-identity-325.json)
proves that each locked byte string, or each consumed value, equals its #320
11.2 artifact. This holds for the frozen stage trace, the native particles, the
update-xy records, the initializer output lock, the Petterssen heights and U/V,
the #264 handoff cases, the #266 reader lineage, the staged options, the
observation support cells and the physical case declaration. Every verdict
below is recomputed from the 11.2 bytes. Rebinding the harnesses themselves to
the 11.2 fixtures is the #327 handoff (`planned_consumers` in the inventory).

## Field comparisons against 11.2

All policies are the existing owning ones.

| Surface | Compared | Outside policy | Maximum absolute error |
| --- | ---: | ---: | --- |
| #272 initializer AGL target (column [44, 0]) | 138 | 0 | 1.22e-4 m (9 differing words; 137/137 full-level pressure words equal the 11.2 #311 probe) |
| #293 native geometry (8 quantities, 3 analyses) | 30,599 | 0 | pressure exact; AGL/ASL 3.9e-3 m centers, 7.8e-3 m interfaces |
| #294 native U/V, U10/V10, omega (source, exact) | 4,968 | 0 | 0 |
| #294 geometric W (no slope correction) | 1,656 | 0 | 8.20e-8 m/s |
| #294 prepared shared U | 1,656 | 0 | 2.29e-5 m/s |
| #294 prepared shared V | 1,656 | **2** | 2.62e-5 m/s |
| #294 W zero-slope control | 1,656 | 0 | 3.73e-7 m/s |
| #294 W X-slope contribution | 1,632 | **90** | 7.26e-6 m/s |
| #294 W Y-slope contribution | 1,632 | **54** | 1.82e-6 m/s |
| #294 full W | 1,656 | **100** | 7.26e-6 m/s |
| #281 same-point wind (8 queries) | 24 | 0 | 1.43e-6 m/s (limit about 4.4e-5) |
| #286 stage-local X increments | 8 | 0 | 2.65e-8 grid intervals (bound 3e-6) |
| #270 forward replay winds and final positions | 18 | 0 | 1.51e-6 m AGL; 4.8e-7 m/s |

The first identifiable prepared-wind exceedance is full W at member
1994102321, cell (24, 20), Fortran slot 40: +1.29e-6 m/s against a limit of
1.25e-6 m/s. The zero-slope control at the same point is inside its limit. The
excess therefore enters through the interior W slope correction (#313), and the
V points come from the U/V remap (#312). None of the exceedances falls on a
slot that the production trajectory samples (slots 0–2 of each member). The
full table is
[`exceedances.csv`](../../fixtures/etex/m1-rebaseline-11.2-v1/comparison/prepared-wind/exceedances.csv).
The prepared-wind originals and their #320 repeat are byte-identical, and so
are the candidate run and its repeat.

## Effect of the merged #314 fix

[`impact-314-325.json`](../../fixtures/etex/m1-rebaseline-11.2-v1/comparison/impact-314-325.json)
compares three sets of results: pre-#314 against 11.1, post-#314 against 11.1,
and this post-#314 run against 11.2. The 11.2 originals are byte-identical to
the 11.1 ones on every consumed surface. The field results therefore equal the
post-#314 11.1 results exactly:

| Quantity outside policy | pre-#314 (11.1) | post-#314 (11.1) | post-#314 (11.2) |
| --- | ---: | ---: | ---: |
| shared U | 10 | 0 | 0 |
| shared V | 115 | 2 | 2 |
| full W | 641 | 100 | 100 |
| W X-slope | 624 | 90 | 90 |
| W Y-slope | 261 | 54 | 54 |

#314 removed all U exceedances and about 98 % of the V and 84 % of the W
exceedances. The trajectory effect is new information, because #288 ran before
#314. The vertical deviation dropped from 2.20 µm to 1.76 µm overall, and at
the first boundary from 1.72 µm to 0.19 µm. Horizontal maxima at the 900 s
boundaries changed as follows:

| Step end (UTC) | pre-#314 (11.1) | post-#314 (11.2) |
| --- | ---: | ---: |
| 1994-10-23 23:45 | 0.375 mm | 0.375 mm |
| 1994-10-24 00:00 | 1.139 mm | 0.687 mm |
| 1994-10-24 00:15 | 1.646 mm | 1.646 mm |
| 1994-10-24 00:30 | 1.748 mm | 0.641 mm |

## Paired production trajectory (diagnostic)

16 particles of 1 kg each ran four uninterrupted 900 s production submissions.
Each step records predictor and corrector positions and both wind queries per
lane (64 particle-steps), compared with the 11.2 stage trace and native export:

- Maximum 3-D deviation 1.646 mm. Mean horizontal 0.84 mm, maximum vertical 1.76 µm.
- Maximum different-position wind delta 9.5e-7 m/s at the current query and 4.8e-7 m/s at the endpoint.
- First observed difference: step 1, lane 0, the current-PBL wind sample at the
  same binary32 query position (U +4.8e-7, V +3.0e-8, W −3.6e-12 m/s). It equals
  the fresh #281 control.
- Status words, boundaries and termination PASS: all lanes are active and no
  ground or top action fires.
- Mass ledger PASS: 16 kg injected and 16 kg airborne at 1994-10-24 00:30 UTC.
- Repeat PASS: the second submission is bit-identical after excluding
  process-local handles.
- The native export differs from the original's internal positions by at most
  0.206 m on the same lanes. The GPU-to-native difference is 0.206 m, so this
  is export rounding and not transport.

No trajectory tolerance exists; #292 owns the scoring contract.

## Input equivalence (#52/#291) and provenance (#53)

[`input-equivalence.json`](../../fixtures/etex/m1-rebaseline-11.2-v1/input-equivalence.json)
gives the verdict **`INPUT_MISMATCH`** for `M1-ERA5-DET-320`. The static audit
of the 11.2 staged options finds every release, species, physics, time-step,
window, output and conversion field equivalent. The canonical #291 checks then
resolve the remaining fields:

- **Equivalent:** meteorology identity, meteorology coverage, domain grid and
  vertical coordinate (from the fresh #293 geometry and #272 initializer).
- **Mismatch:** candidate and oracle transformation, because of the #294
  exceedances above.
- **Not demonstrated:** representation differences, covering the #280
  boundary branch, #204/#289 placement precision and the missing #292 tolerance.

[`run-manifest.json`](../../fixtures/etex/m1-rebaseline-11.2-v1/run-manifest.json)
is a #53 v1 manifest (attribution `VERIFIED`, 25 executions). It binds the
following:

- **Candidate executions:** the eight library harness runs (one test
  executable, `b3d7bedd…`). The #272 run uses a separate test binary and is
  recorded as a validation execution with its own build identity. All carry the
  case 320 identity, candidate revision, shader hashes, meteorology envelopes,
  admission receipts and harness log hashes.
- **Compare step:** a `rebaseline/compare` validation execution that hashes the
  comparison scripts, inputs and outputs.
- **11.2 records:** the unchanged #320 oracle executions (pristine run and
  repeat) and the validation executions (observation trace, update-xy and
  probes).

`require_run_reference` passes for the 11.2 selection.
[`gpu-evidence-325.json`](../../fixtures/etex/m1-rebaseline-11.2-v1/comparison/gpu-evidence-325.json)
gives one GPU_CONTRACT record per field surface in the #281 error-in-limit-units
encoding. Each record carries the 11.2 oracle execution, executable and output
identity, and the prepared-wind record reports `failed`.

## Triage

| Item | Status after #314 and this rebaseline |
| --- | --- |
| #312 U/V remapping | Still relevant for V only: 2 points at most 2.6e-5 m/s over the combined limit; U is clean. Re-scope to the residual V points. |
| #313 W slope correction | Still the main input mismatch: full W 100 and X/Y slope 90/54, while zero-slope and geometric W pass. Re-scope to the slope-term arithmetic. |
| #289 Petterssen X residuals | Isolated X passes at 2.65e-8 grid intervals. The horizontal trajectory residual (largest at the 00:15 boundary, 1.64 mm eastward) persists unchanged by #314 and remains the #289/#204 placement-precision question. |
| #292 trajectory contract | Unchanged prerequisite: no tolerance exists, so the trajectory stays diagnostic. |
| #327 consumer rebinding | The harnesses still admit originals through 11.1 fixture locks (proven identical here); the inventory plans every consumer. |

## Reproduce

```text
python scripts/corpus/rebaseline_m1_11_2.py verify                     # offline fixture check
python -m unittest discover -s scripts/corpus -p test_rebaseline_m1_11_2.py
python scripts/corpus/rebaseline_m1_11_2.py stage   --output $FLEXPART_DATA_ROOT/Target/issue-325/run-N --handoff … --members … --reader …
python scripts/corpus/rebaseline_m1_11_2.py execute --output …          # hardware, clean checkout
python scripts/corpus/rebaseline_m1_11_2.py compare --output … --fixture <fresh dir>
```
