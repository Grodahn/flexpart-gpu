# Regional native weather of the revised PBL cases (#520, #151)

The original reads global synthetic GRIB files. The native candidate path takes regional grids only. This slice gives the
cases `PBL-STABLE-004-R2`, `PBL-NEUTRAL-005-R2` and `PBL-UNSTABLE-006-R2` regional weather with the same values and compares
what the production route makes from it with the stored columns of FLEXPART 11.2.

**Result:** the stored heights have the words of the original, and the density pair meets the rule of #760. The registered
criteria for equal words of the **surface fields and the wind fail** on both local adapters. The differences are rounding (below), but the
#52 gate accepted equal values only. Since 2026-12-31 it has [rules for this rounding](#smallest-missing-contract). The verdict of every case stays `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`.

Level of evidence: production loading, preparation and adoption with device readback. No step, no particle, no export of `corpus-run`.

## Decision

| Part | Choice | Reason |
| --- | --- | --- |
| Grid | 32 x 32 points of 0.1 degrees from 9.5 E, 8.5 N | It is the domain that the case declares, and `domain_grid` demands that grid. The particles of the original stay at least 0.5 (west), 1.36 (south), 1.59 (north) and 2.39 degrees (east) away from the edge |
| Levels | The 37 sigma levels | The hybrid coefficients are the numbers in the headers of the original files |
| Analyses | 0 and 10,800 s | Those of the original. They cover the hour of the run |
| Values | The one value of each record of the original files | [`generate_pbl_grib.py`](../../scripts/generate_pbl_grib.py) with the committed arguments of the case writes these files again. Their hashes must be those of the original run |
| Preparation | `calc_etadot` and `deacc_fluxes` of flex_extract 7.1.2 | The decoder admits only files of the qualified executable. So these programs really write them, with the checks of #466 and #623. The production contract does not change |

[The tool](../../scripts/corpus/pbl_regional_weather.py) owns the derivation,
[the registration](../../fixtures/corpus/regional-weather-520-v1/registration.json) the criteria. The registration was committed before the
datasets, and the datasets before the first device value. All 392 records of each case have the binary32 word of the original in every cell.

The weather is **not ERA5**. The records have ERA5 class headers, because the file class demands them. The manifest names the provider
as synthetic, and `era5_dataset.py verify` does not accept it.

## Remaining differences of the input

| Difference | Field of #52 | Relevant? |
| --- | --- | --- |
| Domain and spacing: global 11.25 x 5.81 degrees, regional 0.1 degrees | `domain_grid` | No, while every field is uniform and all particles stay in both grids. The positions of the candidate are not known yet |
| Periodic grid of the original | `domain_grid` | No. No particle comes near a seam. The native sampler refuses periodic grids, and that stays |
| Factor from metres to grid units (1/dx) | `domain_grid` | Not for the input. It rounds in another way in each step of the transport, which this slice does not run |
| Slope term of W, which has 1/dx | `vertical_coordinate` | No. The heights are uniform and the native motion is zero. The candidate stores -0 in some cells, which is the same number |
| Packing: IBM words in the original files, IEEE words in the regional ones | `meteorology.candidate_transformation` | No. All words are equal after decoding |
| Surface pressure as spectral logarithm, fluxes as hourly sums | `meteorology.candidate_transformation` | No. Both return the source word |
| Orography and precipitation as zero records | `vertical_coordinate` | No. The original has no orography record and takes zero |

## Comparison

`PreparedDatasetSource` → `WeatherStream` with PBL grids and air density → `CanonicalMeteorologyResources` of a standard forward driver, all unchanged.
MX150: Vulkan, driver 582.42. WARP: DX12, software WGSL. Numbers equal to the original, of 38 stored heights (stable / neutral / unstable):

| Criterion | MX150 | WARP | State |
| --- | --- | --- | --- |
| Grid, analysis times | equal | equal | met |
| Stored heights (words) | 38 / 38 / 38 | 38 / 38 / 38 | met |
| One number per height in all 2,048 cells | all | all | met |
| U | 32 / 35 / 36 | 38 / 38 / 38 | **failed** |
| V | 30 / 29 / 33 | 38 / 38 / 38 | **failed** |
| W | 38 / 38 / 38, but with the sign of zero | the same | **failed** |
| u\*, 1/L, w\*, mixing height | next table | next table | **failed** |
| Density, rule of #760 at all heights | met; 21 / 22 / 27 equal words | met; 38 / 37 / 38 | met |
| Density gradient, the same rule | met; 9 / 11 / 14 equal words | met; 38 / 36 / 38 | met |
| Sampled pair at the release point, the corners of the particle extent and 0, 1800, 3600 s | met | met | met |
| Pair at the release height | met | met | met |

| Case | Value | Original | MX150 | WARP |
| --- | --- | --- | --- | --- |
| Stable | u\* | 0.25327408 | equal | equal |
| | 1/L | 0.013723579 | 0.013723581 | equal |
| | Mixing height | 484.11661 | 484.11694 | 484.11694 |
| Neutral | u\* | 0.40563303 | equal | 0.40563306 |
| | 1/L | 0.00010001 | equal | equal |
| | Mixing height | 1476.4421 | 1476.4392 | 1476.4392 |
| Unstable | u\* | 0.31767586 | equal | equal |
| | 1/L | -0.052296452 | -0.052296460 | equal |
| | w\* | 2.1639946 | 2.1639938 | 2.1639938 |
| | Mixing height | 2054.8499 | 2054.8484 | 2054.8481 |

w\* is 0 in the stable and the neutral case on both sides.

- **Surface fields.** `pbl_derivation.wgsl` has the formulas of `calcpar`, but logarithm, power and quotient of a device round in another way than the
  Fortran runtime. Diagnosis, not a criterion: the [rule of #667](convective-pbl-63.md#device-result-667), with its own unchanged numbers per
  operation, applied to the column of each case. Every value lies inside of it, with at most 4.2 % of the bound. The wrong flux sign lies outside. Both programs must be on the same path (level, sublevel,
  iterations). The device does not give its level, but the height shows it: the next sublevels are 4.3, 9.7 and 10.3 m away, the bounds are 0.09, 0.19
  and 0.45 m. In the stable case rounding also admits the sublevel at 479.79 m, which is not accepted against 484.12 m of the original. This rule
  was applied **after** the registered criterion had failed, so it cannot replace it.
- **Wind.** The heights are those of this column, so one distance in `(lower*dz2 + upper*dz1)/(dz1+dz2)` is zero and the value is `u*dz/dz`. WGSL
  allows an error of 2.5 units for a quotient. The MX150 is one step away from 5 or -3 at some heights. WARP has no difference.
- **Sampled wind**, without a criterion: the scalar query route returns another number than the case in 60 to 270 of 345 to 765 lanes on the MX150 and
  in 15 to 156 on WARP, by at most 9.6e-7 m/s. So WARP does not give equal values between the heights either.
  Diagnosis for levels and samples, also chosen after the failure and not a criterion: the [policy of #80](../shared-height-query.md),
  `abs(a-b) <= 1e-6 + 1e-5*max(abs(a),abs(b))` m/s, against the values of the original. The differences reach at most 1.9 % of it.
- **Uniform fields.** The registration demands one *word* in all cells, as a part of the surface, wind and density criteria. After the first values this
  became a criterion of its own for *numbers*, because W has both signs of zero. No result changed: the wind fails by its words anyway.
- **Earlier record.** [#151](pbl-input-equivalence-151.md#what-the-candidate-resolves) reported equal bits of u\*, 1/L and mixing height. That kernel takes these
  three as inputs, and its test gives it the values of the original. So they were copied, not derived. The route here derives them.

Refused, as registered: the three controls that change the decoded weather (flux sign, column of another case, one changed cell) in every case, the
comparison with the other two cases, exchanged analyses, a changed file and the global periodic grid.

## What these cases cannot show

- Both analyses have the same values in every record. Only the time keys of the decoder show exchanged analyses, no value does.
- U and V have one value at all heights and at 10 m, and the same in all three cases. The wind cannot show a wrong level, time, cell or case, neither with the
  diagnosis nor with equal words. Heights and density do show the level and the case. The proof of the vertical and temporal interpolation of the wind stays with #118, #184, #188 and #471.
- The original files also have the logarithm of the surface pressure (152). The check names it and does not compare it, because the regional files have no such
  record; the pressure itself (134) has equal words. Any other record without a partner is an error.

## Smallest missing contract

`meteorology.candidate_transformation` and `vertical_coordinate` demand equal values of the surface fields and the wind. No tested adapter gives them,
and this has no cure in the input.

**The original does not pass the wind check either.** The gate compares the candidate with the wind of the *case* in equal numbers, but allows the original
a relative 1e-4. In the [stored exports](../../fixtures/corpus/original-resolved-151-v1/registration.json) the original has another number than the case at one stored height
(neutral, V = -3.0000002 at 149.6 m) and in 1 of 23, 11 of 45 and 4 of 51 samples (stable, neutral, unstable). So a candidate with every word of
the original would fail, and WARP, which has -3.0000002 there, too, does.

#760 solved the same question for the density pair. A decision of the maintainer was needed for:

1. **Surface fields:** the rule of #667 for the column of the case instead of equal values, with both programs on the same path.
2. **Wind:** a bound against the value of the original, not of the case. It can follow from the operation counts of the vertical preparation and of the sampler, as in
   #625 and #760, or be the policy of #80. W = 0 as a number.

**Decided on 2026-12-31** (#151): the way that is closest to FLEXPART 11.2. That is 1. as written, and for 2. the operation counts. The
[registered rules](../input-field-evidence.md#surface-values-and-wind-of-the-candidate-151) replace no result here: the criteria `surface` and `wind` of this
registration failed and stay failed. Both fields still need the export below. `domain_grid` needs neither rule.

## Next slice: export of the candidate

Done: [candidate-export-520.md](candidate-export-520.md). The table is the plan of that time.

| Field of `resolved-inputs-v1` | Source in the run |
| --- | --- |
| `grid`, `analysis_times_s` | `CanonicalMeteorologyResources::bracket()`: `horizontal_grid()`, `identity()` |
| `model_heights_m` | `ForwardInputObservation::wind_model_heights_agl_m`, or `WeatherStream::heights()` |
| `surface` | `WeatherBracket::analyses()[i].pbl_surface()` → `read_grids`: `ustar`, `oli`, `wstar`, `hmix` |
| `levels` | `uv().read_winds`, `w().read_wind`, `density().read_fields`, each with `read_status` equal to 2. x runs fastest, one plane per height |
| `samples`: U, V, W | One more pass of the transport sampler at prescribed query lanes, with its own status and output: `SharedWindKernels::encode_sample` with a `SharedWindStep` (`shared_wind.rs`, not bound), or `StartWindLanes::encode` (#830, merged) |
| `samples`: density and gradient | `SharedDensitySampler::encode` at the same lanes |
| `particles`, `release_state` | Lanes of the observer in all steps; release state after #650 |

The gate needs samples at fixed heights, where particles are only by chance. So the buffers of a step do not serve, and no accessor in the bound
`advection_resident.rs` is needed. The start wind of #830 cannot be read after a step either, because its gate replaces U and V. The extra pass needs an
owner in the observer, its memory in the plan, and a test that the particles are equal with and without it.

The required heights are the union of the stored heights, the release, the highest particle and all midpoints. The heights are equal now, and the original [has samples at all of them](pbl-input-equivalence-151.md#further-sample-heights).
Only a higher particle of the candidate needs a new observation.

## Reproduce

In the locked flex_extract image, with the qualified `calc_etadot` ([local acceptance](../era5-datasets.md#local-acceptance)):

```bash
python3 scripts/corpus/pbl_regional_weather.py prepare <calc_etadot_fast.out> <flex_extract checkout> <new folder>
```

Two preparations gave the same files and identities. With ecCodes 2.34.1 and an adapter:

```bash
python scripts/corpus/test_pbl_regional_weather.py
python scripts/corpus/pbl_regional_weather.py check fixtures/corpus/regional-weather-520-v1 <new folder>
cargo test --locked --features eccodes --test corpus_regional_weather_520 -- --nocapture --test-threads=1
python scripts/corpus/pbl_regional_weather.py compare target/ci-gate/corpus-regional-weather-520/*.json --open surface wind
```

`--open` only changes the exit code. It takes only `surface` and `wind`, and exit 0 needs all cases and controls, no other failure, and that both diagnoses accept
the differences. A wrong or incomplete wind therefore still ends with exit 1. The report keeps the state `FAIL` and the failed criteria. The exit code does not compare the revision in the
readbacks with the checkout; the report only names it. CI runs these commands on Lavapipe.
