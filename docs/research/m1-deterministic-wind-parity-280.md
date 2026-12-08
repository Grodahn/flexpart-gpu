# Deterministic ERA5 wind and transport decision (#280)

**Decision C.** The frozen #277 original run and the controlled ground tests
succeeded. The paired scientific verdict remains **BLOCKED** with
`INPUT_EQUIVALENCE_NOT_DEMONSTRATED`. The current-stage PBL route is active
throughout the original run. Its wind interpolation shares the same operands
and linear weights as the general metre-coordinate sampler. A distinct GPU
PBL wind formula or full PBL migration has no demonstrated scientific
justification for this case. [#281][next] owns the next prerequisite: measure
the existing production GPU sampler at the original stage queries, on the
verified source and target grids, before deciding whether it needs a change.

## Frozen original execution

The [#277 declaration][case] and its [preflight receipt][preflight] are
unchanged. The regional, non-ETA original used the ERA5 Complete 65 × 41
`complete.grib` envelopes at 21, 00 and 03 UTC from [#266][envelopes],
including their original surface and forecast precipitation support.
Replay verified the three complete-envelope SHA-256 digests against #277.
The report binds the exact analysis UTCs, weather hashes, options, streams,
exit codes, source files and executable to the [#53 manifest][manifest].
The frozen release is 16 × 1 kg of inert `SPECIES_024` at Monterfil,
10 m AGL, 23 October 1994 23:30 UTC, followed by four 900 s steps. The
read-only original checkout was clean at
`c70586c2b7f5258850705325881c61f557ea9bd8` before and after the replay.
The archived build tree's source hashes also passed after compilation.
The [original blob IDs][blobs] and [source SHA-256 list][sources] specify
the exact files inspected and compiled. The GCC 11.4 `eta=no`, NetCDF,
single-thread executable was built with `O_LEV=0` for line observation.
The same executable ran once normally and once under GDB without changing
values. All 16 particles' native longitude, latitude, AGL and mass samples
matched between those executions at 00:00 and 00:30. Native inventory was
16 kg at both times and the original logged zero terminations. The
[decision receipt][decision] and [native decode][particles] bind the results.
The source pin and meteorology authority are recorded in the
[original reader decision][envelopes]. This is original-only evidence.

## Source and production crosswalk

| Stage | Original FLEXPART at the pin | Candidate and consequence |
| --- | --- | --- |
| Meteorology and mixing height | [`getfields_mod.f90:149–208,243–288`][getfields] rotates/reads the original pair, runs `calcpar` and remaps metre winds. `calcpar:974–1050` derives friction velocity from stress and moist surface density, Obukhov length from the surface heat flux and near-surface thermodynamics, and ECMWF `hmix` with `richardson:1550–1688`. The latter integrates height with hybrid pressure and virtual temperature, applies a stable first crossing of Ri > 0.25 using shear relative to level 2 and a friction-velocity term, scans 20 increments between levels and can iterate a heat-flux-dependent thermal excess. Subgrid excess is disabled. The resulting mixing height is bounded by the 100 m minimum and the pinned 4500 m maximum. | #30/#272/#188 prepare geometry and winds. The existing [CPU][cpu-pbl] and [GPU][gpu-pbl] PBL preparation support supplied heights or a single-profile Richardson estimate. They do not prove the multi-level ECMWF height diagnosis. Canonical stress, sensible heat flux and near-surface fields have identifiers, but the #270 handoff has no verified reader-equivalent PBL field or `calcpar` output. A general port would require verified member-matched stress and heat-flux reader policies (including the original missing-field estimation), pressure, T2m/Td2m, native U/V/T/q and hybrid coefficients, plus the two-member four-corner selection. |
| Branch and turbulence | [`com_mod.f90:544`][common] defaults `interpolhmix` to false. [`interpol_mod.f90:1119–1158`][interpol] takes the maximum of the eight corner/member heights in the regional grid. [`advance_mod.f90:190–234`][advance] enters `adv_in_pbl` at `z/h <= 1`. Lines 502–545 choose the fixed full sync step and build interpolated wind/density profiles. Lines 551–573 gate Hanna/Langevin and zero the turbulent components with `LTURBULENCE=0`; lines 250–277 and 385–392 gate other random motion. The called PBL interpolant still evaluates friction and convective velocity scales, inverse Obukhov length, density and density gradient. These do not feed U/V/W in this deterministic step. | [#273][mode] omits PBL preparation and stochastic stages. For the frozen scope, absence of the diagnostic and differing routine names do not establish a wind mismatch. If #281 finds that the existing path meets the component contract, no new PBL producer or parallel interpolator is needed for these queries. |
| Effects on U/V/W | [`verttransform_mod.f90:303–350,526–545,574–659`][vert] creates shared target heights, gives U/V their reader-defined surface slot, remaps U/V from model levels, remaps geometric W from its interfaces and applies the terrain-following slope terms in the interior. In `interpol_pbl:745–795` the original bilinearly interpolates the same `uu,vv,ww` at each height and time, interpolates in time at each height, then `interpol_pbl_short:904–918` interpolates in height. Ordinary `interpol_wind_meter:1651–1702` uses bilinear horizontal → vertical → temporal interpolation. Both use the same local `height` levels and linear bounds for this non-ETA profile (`find_vert_vars:315–430`, `log_interpol=.false.`). In exact arithmetic the two independent linear blends commute. Binary32 order, field remapping, query rounding and weights still require the same-point measurement. | #270 demonstrates the [production handoff][production] for its own release. [`resident.rs`][resident] composes the GPU samples with its shared-target sources. The known source-path reuse and the #270 passes do not resolve numerical differences at #277's lower queries. |
| Petterssen and placement | [`advance_mod.f90:279–334,664–774`][advance] predicts, rejects a horizontal stop, then corrects if the full sync step and same grid qualify and the predicted time is within the buffered pair, including equality at the right endpoint. The correction always calls ordinary `interpol_wind_short` at the placed predictor and adds half the wind difference over the step. The upper action in `pushpartdown:871–898` places to `height(nz)-100*(nxmax/3.e5)` on the ordinary route. Regional `update_xy:776–795,857–867` uses the latitude of the lane at each update for `dxconst/cos(latitude)`. | The [driver][forward] uses resident Petterssen. Ordinary upper placement belongs to #198. The GPU predictor and corrector use a run-owned planar conversion. Original latitude varies across these very steps, including between predictor and correction. The frozen production trajectory comparison must account for the difference and regional exit/ledger semantics. |

A route A implementation would be justified only for a specific demonstrated
mismatch in the common sampler or step semantics. Copying the original
PBL diagnostics simply because the original calls them would add new fields
and physics without addressing the known projection difference. Route B
would need a fresh #51 preregistration and original-only proof over every
stage, including endpoints and lower/upper bounds. No such envelope was
established here. Route C preserves the frozen experiment and narrows the
first unresolved comparison to [#281][next].

## Original numerical results

The [trace][trace] covers all 64 particle-steps and both wind calls.
Every particle has the same observed trajectory. Positions in the raw
trace are zero-based grid coordinates, with
`lon = -8 + 0.25*xlon` and `lat = 43 + 0.25*ylat`. Vertical quantities
are m AGL and winds are m/s. Times below are UTC. The predictor uses the
left bracket at 23:45 → 00:00. The next current query uses the rotated
bracket and a corrected position at that same UTC.

| Current → endpoint | Current hmix (m) | Current longitude, latitude, AGL | Current U, V, W | Predictor longitude, latitude, AGL | Endpoint U, V, W |
| --- | ---: | --- | --- | --- | --- |
| 23:30 → 23:45 | 704.85754 | −2.000000, 48.057999, 10.000000 | 4.3110733, 0.3314858, 3.414442e−5 | −1.947794, 48.060682, 10.030730 | 4.2643304, 0.3319627, 2.465532e−5 |
| 23:45 → 00:00 | 704.85754 | −1.948077, 48.060684, 10.026460 | 4.2647228, 0.3318749, 2.467901e−5 | −1.896430, 48.063370, 10.048671 | 4.2251511, 0.3284995, 1.525768e−5 |
| 00:00 → 00:15 | 468.63809 | −1.896669, 48.063356, 10.044431 | 4.2252979, 0.3284191, 1.527612e−5 | −1.845497, 48.066014, 10.058180 | 4.0590930, 0.4350657, 9.786988e−6 |
| 00:15 → 00:30 | 468.63809 | −1.846503, 48.066446, 10.055710 | 4.0581579, 0.4349442, 9.939838e−6 | −1.797352, 48.069966, 10.064656 | 3.8908074, 0.5360351, 3.447411e−6 |

The first sample used `ust=0.16134566 m/s`, `wst=0`,
`ol=28.61690 m`, `rho=1.21525586 kg/m³` and
`dρ/dz=-0.0001704533 kg/m⁴`. The receipt gives these values and all eight
individual `hmix` corners for every step. The first pair brackets 10 m
with 0 and 10.0469866 m shared targets. Later stages also use the next
31.1192093 m target. Native samples at 00:00 and 00:30 ended at 10.044432 m
and 10.061734 m. The 00:30 native coordinates are −1.798365° and
48.070374°. The [existing upper-boundary proof][top] remains relevant to
supported upper crossings independently of the low-altitude trace.

## Ground activation and controlled contrast

The minimum pre-reflection original predictor was **10.030730 m AGL** and
minimum pre-reflection corrector **10.026460 m AGL**. No lane activated the
lower transport boundary in the frozen original run. The GPU frozen
trajectory has yet to be paired.

The PBL predictor reflects before emitting the endpoint query
(`advance_mod.f90:624–653`). The ordinary above-PBL route has the same
negative-height rule at line 447. The original corrector starts from the
reflected predictor, adds the half-wind-difference displacement and can
reflect again at line 762. Both reflections take `min(h-1e-9, -z)` with
the initial point's effective `h`. The GPU [predictor][predictor] samples
at a height clamped to zero, retains the raw predictor height as the lower
correction base, and [clamps the corrected result][corrector]. That ordering
matters even when the second wind is equal to the first.

In the isolated original validation run, GDB substituted only the selected
first-step vertical wind at the sampler exit on three lanes. This tests the
two original boundary actions with fixed W inputs. It does not contribute to
the unmodified ERA5 trace. The GPU control used a test-only upload of constant
shared winds at two times, with the same initial AGL, step duration and
sampled W. It ran the normal deterministic driver on an NVIDIA GeForce
MX150 through Vulkan. [Original raw trace][ground] and
[device values][gpu] record the results.

| Control | W0 / W1 (m/s) | Original raw predictor → query → final (m) | GPU query → final (m) |
| --- | --- | --- | --- |
| No crossing | 0 / 0 | 10 → 10 → 10 | 10 → 10 |
| Predictor crossing | −0.03125 / −0.03125 | −18.125 → 18.125 → 18.125 | 0 → 0 |
| Corrector crossing only | 0 / −0.03125 | 10 → 10 → 4.0625 (raw −4.0625) | 10 → 0 |

The crossing controls demonstrate a distinct lower-transport mismatch. A
crossing-enabled common envelope would need its own deterministic boundary
contract and device replay, including the `h` cap. These controls do not
establish a need for that change in the frozen release. The deterministic
boundary is independent of #62's stochastic PBL-boundary physics and dry
deposition.

## Replay and remaining #263 gates

Use the pinned original checkout and the retained #266 analysis directories
whose `complete.grib` hashes match #277. From the project root on a Docker
host with Bash, use unused output directories. Install the same `netCDF4`
Python dependency used by #259 for the final native decode.

```bash
export CHECKOUT=/path/to/pristine-flexpart
export READER=/path/to/reader-replay
mkdir -p target/issue-280
docker build -t flexpart-280-debugger - <<'DOCKERFILE'
FROM ghcr.io/grodahn/flexpart-gpu-oracle-fortran@sha256:a0bdff46c58e0b957935ef4b13f444b3759f49dc3d84241d8f4f81f1c78e4bee
RUN apt-get update && apt-get install -y --no-install-recommends gdb=12.1-0ubuntu1~22.04.2
DOCKERFILE
docker run --rm --entrypoint bash -v "$PWD:/repo:ro" \
  -v "$PWD/target/issue-280:/out" -v "$CHECKOUT:/upstream:ro" -v "$READER:/meteo:ro" \
  flexpart-280-debugger /repo/scripts/corpus/replay_m1_wind_decision.sh /out/replay
python scripts/corpus/report_m1_wind_decision.py \
  target/issue-280/replay "$READER" target/issue-280/receipt
cargo test --lib test_m1_deterministic_ground_control -- --nocapture --test-threads=1
python scripts/corpus/test_m1_oracle_preflight.py
python scripts/corpus/test_m1_wind_decision.py
```

The replay records each build's executable hash and the streams and hashes
of native artifacts. Executable debug paths and NetCDF history metadata can
vary by replay location/time. The auditor checks numerical records,
stage coverage, bracket identity and the native snapshots. The retained
#53 manifest is partial because the frozen run is original-only. The
separate GPU ground control is scoped to the proof of boundary behavior.
The 4e-6 degree/metre internal trace-to-native transcription check covers
only NetCDF binary32 output rounding. It is not a GPU science tolerance.

[#263][m1] still needs the independent #281 sampled-wind check, a #52
equivalence verdict for concrete resolved inputs, the predeclared #59/#263
trajectory and termination limits, the latitude-dependent conversion
assessment, a paired production run with #53 provenance, normalized
trajectory/exit evidence and per-species/total mass closure with the 1e-4
relative gate and its scaled absolute checks. #270's existing component
comparison limits, short-step position limits and proof are unchanged.

[case]: ../../fixtures/corpus/cases/M1-ERA5-DET-277.json
[preflight]: ../../fixtures/etex/m1-oracle-preflight-v1.json
[manifest]: ../../fixtures/etex/m1-wind-decision-v1/run-manifest.json
[blobs]: ../../fixtures/etex/m1-wind-decision-v1/source-blobs.txt
[sources]: ../../fixtures/etex/m1-wind-decision-v1/source.sha256
[decision]: ../../fixtures/etex/m1-wind-decision-v1/decision.json
[particles]: ../../fixtures/etex/m1-wind-decision-v1/native-particles.json
[trace]: ../../fixtures/etex/m1-wind-decision-v1/frozen-trace.txt
[ground]: ../../fixtures/etex/m1-wind-decision-v1/ground-trace.txt
[gpu]: ../../fixtures/etex/m1-wind-decision-v1/gpu-ground.json
[envelopes]: era5-reader-envelope-266.md
[production]: era5-petterssen-270.md
[mode]: ../resident-advection.md#deterministic-forward-mode-v1-273
[top]: ../transport-top.md
[advance]: https://gitlab.phaidra.org/flexpart/flexpart/-/blob/c70586c2b7f5258850705325881c61f557ea9bd8/src/advance_mod.f90
[getfields]: https://gitlab.phaidra.org/flexpart/flexpart/-/blob/c70586c2b7f5258850705325881c61f557ea9bd8/src/getfields_mod.f90
[interpol]: https://gitlab.phaidra.org/flexpart/flexpart/-/blob/c70586c2b7f5258850705325881c61f557ea9bd8/src/interpol_mod.f90
[vert]: https://gitlab.phaidra.org/flexpart/flexpart/-/blob/c70586c2b7f5258850705325881c61f557ea9bd8/src/verttransform_mod.f90
[common]: https://gitlab.phaidra.org/flexpart/flexpart/-/blob/c70586c2b7f5258850705325881c61f557ea9bd8/src/com_mod.f90
[cpu-pbl]: ../../src/io/pbl_params.rs
[gpu-pbl]: ../../src/shaders/pbl_diagnostics.wgsl
[resident]: ../../src/gpu/meteorology/resident.rs
[forward]: ../../src/simulation/timeloop/forward/timestep.rs
[predictor]: ../../src/shaders/advection_predictor_query.wgsl
[corrector]: ../../src/shaders/advection_corrector.wgsl
[next]: https://github.com/Grodahn/flexpart-gpu/issues/281
[m1]: https://github.com/Grodahn/flexpart-gpu/issues/263
