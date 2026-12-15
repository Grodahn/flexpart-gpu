# Petterssen trajectory precision decision (#204)

**Decision. Retain the current split-cell X/Y and binary32 AGL height for
the verified deterministic, non-crossing Scenario 8 envelope.** Use the
finite, conditional placement comparison below for its predictor and
corrector. General ERA5 trajectory acceptance requires independent case
registration and validation under [#292][292]. The evidence gives no
reason to change the particle ABI for this envelope.

## Fresh paired evidence

The authority is the unmodified FLEXPART 11.1
`c70586c2b7f5258850705325881c61f557ea9bd8`,
`advance_mod.f90::advance`, its Petterssen correction and
`pushpartdown`, compiled with the [#180 profile][180]. Two fresh builds
reproduced all 24 private boundary and 72 public advance rows byte for
byte. Read-only debugger observations of the first executable retained
the original binary64 positions and binary32 winds. Its complete raw
output still matched both fresh executions. The [machine record][receipt]
binds the oracle and both candidate executable, source, shader, case input
and raw device hashes and records their hardware/software identities.

The same predictor and corrector coordinates were obtained on
NVIDIA GeForce MX150 (Vulkan, NVIDIA 582.42,
`hardware_gpu`) and Lavapipe (Vulkan, llvmpipe LLVM 15.0.6, Mesa 22.3.6,
`software_wgsl`) for all 130 active lanes per row. The query coordinates
agree across adapters. Some sampled wind bits differ. The ordinary and
flagged boundary and lifecycle audits passed on both adapters.
The hardware build used Rust 1.98.1 for `x86_64-pc-windows-msvc`.
The software build used Rust 1.100.0 for `x86_64-unknown-linux-gnu`
in the Rust Bookworm image
`sha256:75d26c23c24cc6ea1cdabf0714a6bff8fd7bf3248716043fd7ae86dac7f41b94`.
This comparison uses the pre-turbulence device advection state from the
normal regional forward and backward drivers. The test directly assigns
controlled already shared-grid winds as #180 does. It proves placement
and ordering in that control, with real device sampling, independently of
real-provider field preparation. Later device turbulence in the test
affects the published particles and is outside this comparison.

| Original row | Geometry | Direction | Start (s) | Original final Z (m AGL) | Device final Z (m AGL), both adapters | Device minus original (mm) |
| ---: | --- | --- | ---: | ---: | ---: | ---: |
| 8 | Equal | Backward | 0 | 8532.04375052452 | 8532.04296875 | −0.781775 |
| 17 | Equal | Backward | −1200 | 8532.043750047684 | 8532.04296875 | −0.781298 |
| 26 | Equal | Forward | 0 | 8532.04375052452 | 8532.04296875 | −0.781775 |
| 35 | Equal | Forward | 1200 | 8532.043750047684 | 8532.04296875 | −0.781298 |
| 44 | Unequal | Backward | 0 | 8532.04375052452 | 8532.04296875 | −0.781775 |
| 53 | Unequal | Backward | −1200 | 8532.043750047684 | 8532.04296875 | −0.781298 |
| 62 | Unequal | Forward | 0 | 8532.04375052452 | 8532.04296875 | −0.781775 |
| 71 | Unequal | Forward | 1200 | 8532.043750047684 | 8532.04296875 | −0.781298 |

The original raw predictor Z is `8528.443749904633 m`
(`40c0a838cccc0000`, f64) in all eight rows. The device raw predictor and
endpoint Z are `8528.443359375 m` (`460541c6`, f32). The final device height
is one representable binary32 step below the nearest binary32 projection of
the original (`4605502c` versus `4605502d`). Both adapters give final X
`0.75` grid intervals. The signed error is `−5.960464477539063e−8` or
`+2.0582897164445058e−8` grid intervals, about −6.63 mm or +2.29 mm in
the synthetic 111200 m grid. Y stays exactly zero. The top margin is
over 989 m in every final state. The original stop flag is false and all
device stop words are zero. The [record][receipt] preserves decimal and
bit representations for the original current, raw predictor, placed
endpoint, raw correction and returned state, and the actual GPU query
operands, winds and corrected split state. The original query projections
are derived from its observed internal coordinates at the explicit
`real(...)` conversions.

## Where the error enters

| Quantity | Pinned regional AGL path | Resident GPU path |
| --- | --- | --- |
| Internal state | `particle_mod.f90:43–57,801–831` stores X/Y/Z in binary64. The single-precision update overload promotes its supplied increment for the add. | [Particle][particle] stores integer X/Y cell indices, binary32 fractions and binary32 AGL Z in a 96-byte lane. Host comparison reconstructs grid X/Y in binary64. |
| Sampler query | `advance_mod.f90:362–372,512–520,682–706` projects full X/Y and Z to binary32 before the wind interpolation. Current and endpoint interpolation can order the blends differently. | The [predictor][predictor] passes cells, fractions and AGL Z separately to the resident sampler. #286 deliberately reconstructs binary32 grid Y for the regional X factor, independently of the split wind query. |
| Predictor | `advance_mod.f90:279–284,382–446,776–795` forms default-real wind increments and the regional factor and adds the increments to binary64 state. It applies the inclusive top action before the advanced query. | It adds the displacement to each local fraction, clamps on the admitted route, floors to find the carry and subtracts it to store a new fraction. Z adds a binary32 product to a binary32 state. The top action uses the device-owned AGL endpoint. |
| Corrector | `advance_mod.f90:751–772` adds a binary32 half-difference correction from the placed predictor, before the second upper action. | The [corrector][corrector] adds the Z correction from the raw or top-adjusted predictor. Fixed-scale X and Y use mean winds from the original start state. With #286 stage-local X selected, it adds an X half-difference from the placed predictor, using that lane's predictor latitude. |

Split X/Y avoids rounding every update at the magnitude of the whole
grid index. Near a fraction of 0.75, one binary32 spacing is `2^-24`
grid intervals. A single binary32 coordinate near grid index 1024 has
spacing `2^-13`, coarser by 2048. The local sum still loses displacements
smaller than its spacing, and large multi-cell shifts enlarge the sum
before the carry. A negative local displacement across a cell can put the
stored fraction near 1, where a different spacing applies. Also, the
input encoding and sampler each have their own precision. Keeping more
state bits does not remove FLEXPART's query casts, GPU sampler arithmetic
or the binary32 latitude operand used by #286.

Binary32 unit roundoff for nearest rounding is `2^-24` and binary64 unit
roundoff is `2^-53` for normal finite results. WGSL runtime arithmetic can
choose adjacent representable results, contract expressions or flush
subnormals under its specified rules. Use the full enclosing spacing for
the elementary additions/multiplications below and bound both separated
and contracted forms. Division and transcendental approximations need
their own bounds. For example, #286 uses a bounded-domain cosine
polynomial because the WGSL built-in guarantee is too wide for that
issue's increment budget. Agreement on two Vulkan adapters does not
cover all WGSL backends. [WGSL floating-point evaluation][wgsl]

## Finite comparison for the controlled one-step case

Admit only the #180 Scenario 8 common start `(0.25, 0, 8521.84375)`,
600 s signed steps, the two documented source epochs and geometries,
the fixed horizontal scale `s = f32(1/111200)` grid intervals per metre,
and the #198 ordinary, non-settling shared-grid replay on the real
drivers. Check the original and candidate source identities, time
selection, sample values and device status with the existing #180/#198
audits before invoking the placement comparison. Use original binary64
internal values and exact binary64 decoding of split device positions.
Require matching row IDs, all 130 active lanes, finite components, active
queries, exact unchanged Y, no boundary actions and exact unchanged
scientific fate. Different flags, dispositions, predicate decisions or
missing stages fail regardless of coordinate error. In this case the
predictor and corrector Z are in `[8192,9000]` m, 0 < X < 1 on the sampler
and placement stages, V is zero, and the observed and admitted stage
operands have `|U| <= 94 m/s` and `|W| <= 0.08 m/s`. The stage-pair
velocity policy stays with #80/#190.

Let `h = |dt|` and let `D0` and `D1` be the per-component absolute
differences of the **actual supplied** winds at the two stages in m/s.
Use these four inequalities on the signed position differences
`e = GPU − original`, and require `eY = 0` exactly.

| Stage | X in grid intervals | Z in metres AGL |
| --- | --- | --- |
| Predictor | `abs(eX) <= 2^-20 + h s D0_U` | `abs(eZ) <= P + h D0_W` |
| Corrector | `abs(eX) <= 2^-20 + h s (D0_U + D1_U)/2` | `abs(eZ) <= C + h (D0_W + D1_W)/2` |

`P = 2^-10 + 2 × 2^-18 + 2^-39 m` and
`C = 2^-9 + 4 × 2^-18 + 600 × 2^-26 + 2 × 2^-39 m`.
The executable check imposes the stronger signed residual condition.
For each coordinate subtract the signed wind contribution from `e`,
using signed `dt`, signed GPU-minus-original wind differences, and
the corresponding predictor or corrector weights in the table. The
residual must lie within the rounding term alone. The result implies
the four tabulated inequalities by the triangle inequality. These
conditional checks pass on both adapters, after the independent
sample and fate checks. Every measured term is retained. The
historical #198, #288 and M1 verdicts retain their original scope.

The derivation uses absolute errors at each elementary operation.

- Heights near 8.5 km have binary32 spacing `2^-10 m` (0.9765625 mm).
  Each binary64 state add in that bin costs at most `2^-39 m`.
  Each supplied normal wind increment has magnitude at most 48 m, so a
  multiplication producing it costs at most `2^-18 m`. For correction
  the difference has magnitude at most 0.16 m/s, giving a
  `2^-26 m/s` term for its subtraction per implementation. The factor
  0.5 is exact for these operands. Multiply each subtraction error by
  300 s and sum over two implementations. The predictor uses one state
  add per implementation and the final height uses two. Summing
  separate-operation errors also covers the corresponding contracted
  multiply-add because it avoids a rounding step and keeps the same bin.
- For X, both placements use the same binary32 regional scale on this
  zero-latitude control. The original adds separately rounded products
  for the predictor and correction. The GPU fixed-scale corrector
  multiplies the averaged wind and adds to the start. In exact
  arithmetic the increment sums are equal for the same operands.
  With `|U| <= 94`, a pairwise sum or difference costs at most
  `2^-16 m/s` before halving, and a 600 s multiply before scaling costs
  at most `2^-8 m` per stage. The alternative scale-first product
  costs at most `2^-34` grid intervals per second before multiplying
  by 600. Each grid increment and each binary32 local-coordinate sum
  costs at most `2^-24` grid intervals. Carries are zero in these
  interior X rows and the exact binary64 adds have negligible rounding
  covered by the same budget. Summing the applicable terms for both
  operation orders stays under `2^-20` grid intervals. Y increments
  are signed zeros and remain exactly zero.
- For fixed-scale interior motion the exact corrected displacement
  depends on the average of the two supplied winds. This gives the
  factor of one half on each wind error even when the code explicitly
  advances and then corrects the predictor. Using existing sampled
  wind tolerances directly as spatial tolerances would omit both the
  multiplication by time and separate placement error. Extending this
  algebra across upper placement, reflection, regional exit or
  stage-local X scaling would require its own derivation.

## Accumulation, physical scales and discrete events

Use absolute signed component errors in native units and absolute
physical errors. For close positions in regional longitude/latitude use
the local metric at the reference latitude `φ`, with angular cell
widths in radians. East and north errors are respectively
`R cos(φ) Δλ ΔX` and `R Δφ ΔY`. Use the scenario's own declared metric
for this synthetic control. Report the horizontal Euclidean norm and
`|ΔZ|` separately, plus the 3-D norm if needed. A horizontal error
budget must resolve the intended physical feature at the local grid
spacing. A vertical budget must also resolve the intended AGL layer or
event. Smaller grid intervals at finer spacing and one f32 spacing at
10 m versus 8.5 km have different physical meanings. For example the
binary32 height spacing in the bin containing 10 m is about 0.954 µm.

Relative error against the absolute geographic coordinate depends on
where the grid origin lies and is uninformative near zero. Relative
error against an independently declared travel length can be reported
as a supplemental statistic with a nonzero floor. ULP counts against the
nearest reference projection help identify rounding patterns. They can
hide the difference from the original unprojected state and change
abruptly at bin edges. An absolute per-axis gate works at zero and across
origins. Decode and report transport errors separately from output
errors. In #288 the original `partposit` writer stores binary32 physical
longitude, latitude and height. Project the original internal trace
using the writer's actual operation order and output format before
attributing any native-output difference. Never replace the internal
trajectory gate with a rounded native-output comparison. [#288][288]

For a coupled trajectory, let `F_n` be a common ideal real-arithmetic
step map in a fixed local physical metric, `K_n` a Lipschitz bound in
a tube containing both routes, and `B_n` a certified bound on the sum
of candidate and original local defects relative to this map. Then
`E_(n+1) <= K_n E_n + B_n` with `E_0` measured from normalized
initial states. Evaluate the finite recurrence over every registered
step. For fixed-scale, smooth Heun motion with both signed-time stage
rate fields Lipschitz with constant `L` in inverse seconds, one may
take `K_n = 1 + h L + (h L)^2/2`. This follows from the predictor
factor `1+hL` and averaging the two velocity perturbations.
Stage-local X uses different metric factors on the two stages and
requires bounding their derivatives and the actual correction map.
The same Heun coefficient cannot be assumed there.

Build `B_n` from operation intervals, input and geometry differences
and **independently bounded** same-point sampling errors. For each
stage separate a same-point sampler defect from `L_v q`, where
`q` is the query quantization bound in physical coordinates and
`L_v` bounds local wind gradients in reciprocal seconds. Propagate
the predictor perturbation to the endpoint query using the stage map.
Velocity magnitude and step duration set the displacement and its
arithmetic spacing. Include bracket changes and the actual admissible
cell or level gradients. A displacement can disappear when repeatedly
added to a large Z in binary32. Bias and gradient amplification make
random-walk or linear growth unsafe assumptions without independent
proof. A time-integration truncation term is needed for an
absolute physical-accuracy claim against the underlying ODE,
whereas this comparison targets the original discrete trajectory.

An ordinary cell-index carry can straddle a continuous interpolation
cell face while leaving the position comparison meaningful. Record the
two cells and prove continuity or bound both stencils with the same
source, status and field semantics. A physical exit, stop, reflection,
placement, changed meteorological route or changed sample status is a
separate discrete assertion. For an interior-only proof require clearance
greater than the incoming error envelope at each event surface or
direct evidence for the same admitted action. A point within an
unproved predicate band has no interior verdict. In particular the
#180 `top−0.0001 m` binary64 probe rounds to the top in binary32 and can
take the opposite branch. Same representable input, exact inclusive
predicate, exact ordinary placement and exact stage order remain
separate obligations in the supported [#198/#214 routes][top].

## Representation choice and M1 handoff

| Option | Expected benefit | Engineering cost and limitations |
| --- | --- | --- |
| Current split X/Y plus binary32 Z | Keeps local horizontal precision and works on baseline WGSL. The controlled one-step envelope is demonstrated. | Z loses fine increments at high AGL. Large shifts or long biased runs can accumulate error. |
| Compensated increments in resident state | Can retain small increments between updates. A Z-only compensation targets height accumulation first. | One extra f32 word per compensated axis before ABI alignment, plus operations and memory traffic. Query and branch precision only improve if they consume the residual. Error-free transforms require a controlled rounding/contraction profile and cross-adapter proof. |
| Split Z or high/low coordinates | A height band plus local fraction reduces the scale of each Z sum. A high/low pair can preserve small residuals through additions and guards. | Typically one extra 32-bit word per modified coordinate before padding. Carry normalization, comparisons and sampler projection must be specified. Two-word arithmetic increases instruction count and pressure. Scientific benefit depends on which consumers use the low word. |
| Integer fixed point or native binary64 | Fixed point gives a chosen absolute resolution and exact in-range accumulation. Binary64 accumulation most directly matches original state arithmetic on supported targets. | Fixed point needs a declared scale, signed extent, rounding and overflow guard. Wider integers require extra words or optional features. Portable core WGSL offers no binary64 type. Native binary64, where separately supported, adds device constraints and may reduce throughput. |

Memory and performance statements are estimates. No alternate layout
or kernel was benchmarked. Retain the current representation while
bounded validation can cover the intended route. Propose a separate
implementation contract if independent cases show that storage
quantization, drift or a disputed precision-limited predicate exceeds
a preregistered scientific requirement even after equivalent inputs,
stage wind and operation order have been verified. A sampler or
boundary semantic failure calls for its owning proof first. Changing
accumulation alone cannot fix those failures.

[#270][270] establishes bounded real-input delivery to the canonical
GPU Petterssen path. [#281][281] supplies a frozen same-query wind
control, and [#286][286] supplies stage-local X increment evidence.
#289 independently owns attribution for those eight increments.
[#288][288] observed 1.748369 mm horizontal error after the four 900 s
steps, with blocked input equivalence and trajectory verdicts. This
number diagnoses the frozen run. It supplies neither an acceptance
limit nor a 48-hour envelope. [#291][291] owns resolved input equivalence.
[#292][292] owns preregistration of independent ERA5 locations, release
heights, gradients, steps and durations, including cells and explicit
fate controls. Freeze the case manifest, normalized inputs, pinned
executables, device requirements, per-stage and cumulative metrics,
scientific ceilings, raw artifacts and exact gates before prospective
execution. Apply the smaller of an independently justified physical
ceiling and a certified numerical limit. If evidence cannot establish
a limit or an event's semantics, the corresponding verdict is blocked.
#277 and #263 retain their own gates.

## Replay

Run the following from the repository root. The [record][receipt]
identifies the executed candidate revision. Replays on this decision
branch can compile the same production sources at the branch's own
revision. For re-auditing the archived runs from this branch, set
`FLEXPART_GPU_CANDIDATE_REVISION` to the recorded revision. Use a fresh artifact
root `A` under `target/`, a clean original checkout and the image from
[#180][180]. Preserve both original build directories, complete adapter
report directories, debugger output, logs, and the extracted JSON.

```bash
A=target/issue-204
python scripts/transport/run_top_boundary_oracle.py --checkout "$PINNED_CHECKOUT" --output-dir "$A/oracle-first"
python scripts/transport/run_top_boundary_oracle.py --checkout "$PINNED_CHECKOUT" --output-dir "$A/oracle-second"
python scripts/transport/compare_top_boundary_builds.py --first "$A/oracle-first" --second "$A/oracle-second" --output "$A/oracle-pair.json"
python scripts/transport/test_top_boundary_oracle.py
```

Open the first `build/w-production-oracle` from an environment with
GDB and the oracle's shared libraries. The [debugger image][receipt]
was used locally. Set the same single-thread OpenMP environment as
`top_boundary_oracle.sh`, record the immutable debugger image ID in
`$A/debugger-image.txt` and run the [read-only trace][trace]:

```bash
gdb -nx -batch -x scripts/transport/trace_top_trajectory.gdb.py --args \
  "$A/oracle-first/build/w-production-oracle" "$A/oracle-first/input.txt" \
  "$A/debugger-output.txt" > "$A/debugger.log" 2>&1
```

Run the device test twice, once on the physical Vulkan adapter with
`FLEXPART_GPU_SOFTWARE=0` and once on the software Vulkan adapter with
`FLEXPART_GPU_SOFTWARE=1` and the Lavapipe ICD selected. Choose a
different `DEVICE_EVIDENCE` directory for each run. Set `HARDWARE`
and `SOFTWARE` to the corresponding `report.json` paths.

```bash
export FLEXPART_GPU_BACKEND=vulkan FLEXPART_GPU_VALIDATION=0 FLEXPART_GPU_COMPACTION=0
FLEXPART_GPU_TRANSPORT_TOP_EVIDENCE="$DEVICE_EVIDENCE" \
  cargo test --lib gpu::meteorology::advection_production_tests::transport_top_tests -- --nocapture --test-threads=1
```

```bash
python scripts/transport/check_transport_top.py --report "$SOFTWARE" --software \
  --hardware-report "$HARDWARE" --oracle-run "$A/oracle-first"
FLEXPART_GPU_TRANSPORT_TOP_EVIDENCE="$(dirname "$HARDWARE")" python scripts/transport/test_check_transport_top.py
python scripts/transport/extract_top_trajectory.py --oracle "$A/oracle-first" \
  --oracle-second "$A/oracle-second" --oracle-pair "$A/oracle-pair.json" \
  --debugger-log "$A/debugger.log" --debugger-output "$A/debugger-output.txt" \
  --debugger-image "$A/debugger-image.txt" --hardware "$HARDWARE" \
  --software "$SOFTWARE" --output "$A/scenario-8.json"
```

The extraction reruns the two-build audit and both device audits.
It rejects missing or mismatched rows, invalid evidence, differing
advection lanes, unexpected fate and conditional placement
violations. Exact hashes of newly built executables may differ from
the retained receipt because build environments and paths are inputs
to those binaries.

[180]: transport-top-180.md
[270]: era5-petterssen-270.md
[281]: m1-frozen-gpu-wind-281.md
[286]: m1-petterssen-x-286.md
[288]: m1-paired-production-288.md
[291]: https://github.com/Grodahn/flexpart-gpu/issues/291
[292]: https://github.com/Grodahn/flexpart-gpu/issues/292
[top]: ../transport-top.md
[particle]: ../../src/particles/mod.rs
[predictor]: ../../src/shaders/advection_predictor_query.wgsl
[corrector]: ../../src/shaders/advection_corrector.wgsl
[receipt]: transport-precision-204/scenario-8.json
[trace]: ../../scripts/transport/trace_top_trajectory.gdb.py
[wgsl]: https://www.w3.org/TR/2026/CRD-WGSL-20260714/#floating-point-evaluation
