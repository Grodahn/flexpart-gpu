# Petterssen placement precision on FLEXPART 11.2 (#375)

Decision: **`RETAINED`**. Split-cell X/Y and binary32 AGL height remain
sufficient for the deterministic, non-crossing Scenario 8 envelope under the
unchanged conditional placement comparison of [#204](transport-precision-204.md).
This is `PHYS-PREC-204-V2`, the 11.2 successor of `PHYS-PREC-204`. The 11.1
decision and its bytes stay valid for 11.1.

Artifact: [`scenario-8.json`](transport-precision-11.2-375/scenario-8.json).
Lock: `python scripts/transport/decide_placement_precision_11_2.py --audit`.

The decision adds no tolerance and changes no production code. It is not a
trajectory acceptance (#292) and not an M1 acceptance. FLEXPART was not built
or run.

## Rule

The rule is executed, not restated: the tool calls `differences` from
[`extract_top_trajectory.py`](../../scripts/transport/extract_top_trajectory.py),
the check that produced the #204 record. The SHA-256 of that file and of the
#204 note are locked, so the limits, the admitted envelope and the fate
assertions cannot change without a new decision.

The limits rest on three properties of the original. Each was checked on 11.2:

| Property | 11.2 evidence |
| --- | --- |
| Placement code | `advance_mod.f90` is the same blob in both releases (`8c18451026b8660db887b304d3ba23b06b6c9e55`). |
| Scenario 8 operands | `top-boundary-v3` gives the same binary64 stage positions and binary32 W as the 11.1 debugger trace in all eight rows. |
| Binary32 increments added to a binary64 state | All 64 predictor and 64 corrector heights of the original 11.2 trajectory in `M1-TRAJ-280-V2` are reproduced bit for bit. No final height is representable in binary32. |

## Original operands

The committed 11.2 observations hold the ordinary Scenario 8 rows
(`PHYS-TOP-180-V3`) and the stage positions and W of the flagged link
(`PHYS-TOP-213-V3`). The flagged link has zero settling, takes no boundary
action in these rows and returns the ordinary states bit for bit.

They do not hold U, which #204 read with a debugger on 11.1. Repeating that
trace would be a new original run, and an 11.1 value must not stand in for an
11.2 operand. The tool instead inverts the binary32 displacement of
`advance_mod.f90:431,751,792-793` and collects every U pair that reproduces
the observed binary64 X positions. The qualified build targets plain x86-64,
which has no fused multiply-add, so each operation rounds separately. The
displacement is monotone in U, so the set is complete. Each row has exactly two pairs, one binary32 step apart, and
the rule must hold for both. The 11.1 pair lies in the set in all eight rows;
the record keeps this comparison as a diagnostic only.

## Candidate result

The existing #198/#214 production matrix ran on NVIDIA GeForce MX150 (Vulkan,
driver 582.42) at `d3dccb0ec813b2a1a8cb078f579c37e165549c49` and passed its
auditor against the 11.2 fixtures. All 130 active lanes of each row are
identical.

| Rows | Direction | Start (s) | Original final Z (m AGL) | Device final Z (m AGL) | Device minus original (mm) |
| --- | --- | ---: | ---: | ---: | ---: |
| 8, 44 | Backward | 0 | 8532.04375052452 | 8532.04296875 | −0.781775 |
| 17, 53 | Backward | −1200 | 8532.043750047684 | 8532.04296875 | −0.781298 |
| 26, 62 | Forward | 0 | 8532.04375052452 | 8532.04296875 | −0.781775 |
| 35, 71 | Forward | 1200 | 8532.043750047684 | 8532.04296875 | −0.781298 |

All 16 evaluations (eight rows, two operand pairs) pass. The largest signed
residuals after removing the wind contribution are:

| Stage | X residual (grid intervals) | X limit | Z residual (mm) | Z limit (mm) |
| --- | ---: | ---: | ---: | ---: |
| Predictor | 4.12e−8 | 9.54e−7 | 0.38997 | 0.98419 |
| Corrector | 4.12e−8 | 9.54e−7 | 0.78094 | 1.97732 |

Y is exactly zero and no particle stops. The device stage states equal the
#204 hardware record bit for bit.

## Limits

- **One adapter.** The decision covers the recorded hardware adapter. #204 also
  had a Lavapipe record; it was not renewed. The Windows WARP adapter crashed
  before writing any row (`0xc0000005`, the #348 class).
- **Incomplete repeats.** Three further hardware runs from a second checkout of
  the same revision ended with the access violation tracked in #347 and wrote no
  report. They are not evidence of a pass. The 87 device files they did write,
  ten of them for Scenario 8, equal the complete run in every scientific value.
- **Envelope.** Everything outside the #204 envelope, including several steps,
  boundary actions, stage-local X scaling and real meteorology, still needs its
  own derivation and case registration (#292).

## Replay

Run the matrix on a hardware adapter, then decide into a new file. The auditor
requires a report of the current revision, or of the one named in
`FLEXPART_GPU_CANDIDATE_REVISION`.

```bash
A=target/issue-375
FLEXPART_GPU_BACKEND=vulkan WGPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0 \
FLEXPART_GPU_VALIDATION=0 FLEXPART_GPU_COMPACTION=0 \
FLEXPART_GPU_TRANSPORT_TOP_REFERENCE=11.2 \
FLEXPART_GPU_TRANSPORT_TOP_EVIDENCE="$PWD/$A/hardware" \
  cargo test --locked --lib gpu::meteorology::advection_production_tests::transport_top_tests -- --nocapture --test-threads=1
python scripts/transport/check_transport_top.py --report "$A/hardware/report.json" --hardware
python scripts/transport/decide_placement_precision_11_2.py --hardware "$A/hardware/report.json" --output "$A/scenario-8.json"
python scripts/transport/test_decide_placement_precision_11_2.py
```

`--software <report.json>` adds a software WGSL adapter to the same decision.
The audit rebuilds the original side from the fixtures and applies the rule
again to every recorded device state. Raw device reports and logs are retained
under `$FLEXPART_DATA_ROOT/Target/issue-375/`; the
[ledger evidence](../regression-326/evidence-373/runs.json) holds their hashes.
