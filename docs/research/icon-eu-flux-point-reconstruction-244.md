# ICON-EU surface-flux point values from pinned `dapoly` (#244)

Issue: [#244](https://github.com/Grodahn/flexpart-gpu/issues/244)
(MET-INGEST-32-ICON-FLUXPT), parent [#32](https://github.com/Grodahn/flexpart-gpu/issues/32)
via the [#233 flux decision](icon-eu-surface-fluxes-233.md), tracking #12.

This is a research and oracle issue. It adds no decoder, adapter, GPU kernel,
PBL or deposition code, and no #120 change. Evidence levels:

- analytical derivation;
- direct pinned-routine execution of unmodified flex_extract 7.1.2 `dapoly` and
  `deacc_fluxes`;
- real-source decoding with two decoders.

No FLEXPART parity, production-path or GPU validation is claimed.

## Outcome

Applying pinned `dapoly` to #233 interval means reproduces the flex_extract
point-value operation exactly. The decision admits that output as canonical
`Instantaneous` at **uniform interior boundaries only**:

| Boundary class | Definition (published leads of one cycle) | `Instantaneous` | What remains |
| --- | --- | --- | --- |
| `interior_uniform` | Four consecutive published intervals of equal length Δ around `T`, all admitted by #233 | `ADMISSIBLE_AS_FLEX_EXTRACT_EQUIVALENT_POINT_VALUE` | the pinned `dapoly` value, with the point bound below |
| `run_start` | `T = 0` | `NOT_ADMISSIBLE_INTERVAL_MEAN_ONLY` | `IntervalMean` (0, Δ] |
| `first_boundary` | first published lead after 0 | `NOT_ADMISSIBLE_INTERVAL_MEAN_ONLY` | flex_extract uses a fabricated zero for (−Δ, 0] |
| `last_boundaries` | last two published leads | `NOT_ADMISSIBLE_INTERVAL_MEAN_ONLY` | flex_extract writes a mean and a shifted duplicate |
| `cadence_change` | stencil with unequal interval lengths (77, 78, 81 h) | `NOT_ADMISSIBLE_INTERVAL_MEAN_ONLY` | no original rule; exactness is lost |
| `unpublished_lead` | 79, 80, 82, 83 h … | `REJECT` | only the published `IntervalMean` (78, 81] etc. |
| `missing_or_rejected_interval` | a stencil interval missing or rejected by #233 | `REJECT` | no padding, no longer interval |
| `cross_cycle` | stencil drawn from two runs | `REJECT` | no pinned ICON stitching configuration |

The verdicts are the same for `sensible_heat_flux` (`ASHFL_S`),
`surface_solar_radiation` (`ASOB_S`), `surface_stress_eastward` (`AUMFL_S`) and
`surface_stress_northward` (`AVMFL_S`). For the 2026-12-15 00 UTC cycle, the
admitted boundaries are leads **2–76 h hourly** and **84–114 h three-hourly**.
The `IntervalMean` verdicts of #233 are unchanged.

An admitted value is the point value FLEXPART would receive from flex_extract
for the same interval means. It is **not** shown to be the ICON instantaneous
flux. DWD publishes no instantaneous counterpart, and a second implementation
of the same formula is no independent reference
([missing evidence](#6-decision-consumers-and-missing-evidence)).

Two side findings change the provider track:

- DWD Open Data no longer serves the regular lat-lon ICON-EU product that
  #230–#235 audited ([§7](#7-product-change-observed-on-2026-12-15), [#302](https://github.com/Grodahn/flexpart-gpu/issues/302)).
- The GPU reconstruction is handed to [#303](https://github.com/Grodahn/flexpart-gpu/issues/303).

Machine-readable artifacts (`fixtures/meteorology/icon-eu-flux-points-244-v1/`):

| Artifact | Role |
| --- | --- |
| `decision.json` | Versioned decision `flexpart-gpu.icon-eu-flux-points-decision` v1: verdict per field and boundary class, operation order, point bound, findings, consumer handoff, follow-ups |
| `evidence.json` | Oracle transcript `flexpart-gpu.icon-eu-flux-points-evidence` v1: synthetic cases, `deacc_fluxes` trace, every real message, statistics and full-grid output hashes for every boundary, and a frozen cell transcript |
| `sample-request.json`, `retrieval-manifest.json` | Flux request (v2, `dwd-v1` layout) and URL, `Last-Modified`, size and SHA-256 of all 408 files |
| `schedule-listings.json` | Frozen DWD step listings of neighbouring main and intermediate cycles |
| `coordinates-request.json`, `coordinates-manifest.json` | The same for `CLAT`/`CLON` |

The raw bytes stay in `FLEXPART_DATA_ROOT/ICON-EU/native-grid-62_*_issue-244`.

## 1. Three temporal quantities

All four fields are PDT 4.8 averages over [run start, valid time], as
established by #233:

1. **Run-start average** `Ā(t) = (1/t)∫₀ᵗ F dt`, decoded per message. `Ā(0) = 0`.
2. **Interval mean** `m(t₁,t₂) = (t₂Ā(t₂) − t₁Ā(t₁))/(t₂ − t₁)` over consecutive
   published leads (DWD manual §7.1.1). This is the exact mean of the model flux
   `F` over (t₁, t₂], so canonical `IntervalMean`. #233 owns the sign
   normalization (negate `ASHFL_S`) and its bound.
3. **Point value** `F(T)` at a meteorological time. Pinned FLEXPART reads it at
   `memtime` (`readwind_ecmwf`, `windfields_mod.f90:2351-2387`). `calcpar`
   evaluates nonlinear diagnostics from it.

A mean is never relabelled as a point value. In this cycle the `dapoly`
correction `p(T) − (m_b + m_c)/2` reaches 47.7 W m-2 for `ASHFL_S`,
77.2 W m-2 for `ASOB_S` and 0.24/0.26 N m-2 for stress. In the median boundary,
most cells' corrections exceed the propagated packing bound for `ASHFL_S` (64 %)
and `ASOB_S` (55 %). For stress, most stay within it (35 % and 30 % exceed it).

## 2. The pinned flex_extract procedure

### What `dapoly` computes

`dapoly([a, b, c, d]) = −a/12 + 7b/12 + 7c/12 − d/12`
(`disaggregation.py:62-103`, blob `12ec74a7`).

Let `a, b, c, d` be means over (T−2Δ, T−Δ], (T−Δ, T], (T, T+Δ] and (T+Δ, T+2Δ].
Write the cumulative integral `G(τ)` with `G(T−2Δ) = 0` and
`G(T+kΔ) − G(T+(k−1)Δ) = Δ·m_k`. The five-point central derivative of `G` at
`T` is

`G'(T) ≈ [G(T−2Δ) − 8G(T−Δ) + 8G(T+Δ) − G(T+2Δ)] / (12Δ) = (−a + 7b + 7c − d)/12`.

So the weights give the value at `T` of the unique cubic whose means over the
four intervals equal `a, b, c, d`. This matches the docstring's
integral-conserving cubic.

- **Exactness:** exact for fluxes that are polynomials of degree ≤ 3.
- **Truncation error:** `−(Δ⁴/30)·F⁗(ξ)`.
- **Sinusoids:** the response to a sinusoid of angular frequency ω is
  `G(x) = (8 sin x − sin 2x)/(6x) = 1 − x⁴/30 + …`, with `x = ωΔ`.
- **Diurnal cycle:** the gain is 0.99984 for Δ = 1 h, 0.988 for Δ = 3 h and
  0.849 for Δ = 6 h.
- **Equal intervals:** the derivation needs equal Δ. With intervals of 1, 1, 3
  and 3 h the output for a linear flux `F = t` is off by exactly 1/3
  (synthetic control).

### How `deacc_fluxes` maps data and time (`EcFlexpart.py:917-1271`)

- **De-accumulation:** ECMWF accumulations are divided by 3600 and by `dtime`.
  Each output is the difference of consecutive steps, or the value itself for
  the first step ≤ `dtime` (`:1123-1143`). These interval means are the same
  kind of quantity as the ICON means in §1. Both are exact integrals of the
  model flux over a step divided by its length.
- **Retrieval steps:** steps are always `0/to/accmaxstep/by/dtime` for pure
  forecasts (`:323-330`), so the routine never sees a cadence change. It
  assumes that every interval lasts `dtime` and does not check this.
- **Window:** after the fourth mean, `dapoly` runs on the sliding window and the
  result is labelled `t_m2dt`, the centre boundary (`:1180-1211`).
- **No sign change or clip:** the routine changes no sign and clips nothing.
  FLEXPART reads SSHF unscaled. It clips `ssr < 0` to 0 after reading the
  point value (`windfields_mod.f90:2367`). It forms `sqrt(ewss²+nsss²)` from
  the reconstructed components (`:2579`).

The unmodified routine was run in pure-forecast mode, the single-run analogue
of an ICON cycle, on synthetic GRIB1 SSHF/SSR/EWSS/NSSS accumulations. Every
written array was identified by exact equality with a recorded mean or
`dapoly` result:

| Written label | Content (hourly and three-hourly runs) |
| --- | --- |
| 0 (run start) | interval mean (0, Δ], the forward mean |
| Δ | `dapoly` whose first input is the fabricated zero `A(0)/dtime` for (−Δ, 0] |
| 2Δ … last−2Δ | `dapoly` centred at its label, with four genuine intervals |
| last−Δ | `dapoly` centred at last−2Δ: a duplicate shifted by Δ (weights are symmetric) |
| last | interval mean (last−Δ, last], the backward mean |

The non-pure-forecast branch also writes the first mean as a point and has the
same last-two handling. This corrects the
[#120 record](../temporal-interpolation.md#surface-flux-eligibility-120), which
describes both final records as a reused reconstruction. The last record is the
backward interval mean (`EcFlexpart.py:1222-1230`). The #120 verdict is
unchanged, and its text is left to its owner.

The out-of-domain control feeds steps 0–6, 9 and 12 with `dtime = 1`. There the
routine labels the `dapoly` results centred at 5 h and 6 h as 7 h and 10 h, and
treats each 3 h difference as a 1 h mean, three times too large.

### Order of operations for ICON

| Step | Original | ICON equivalent | Evidence |
| --- | --- | --- | --- |
| Sign | FLEXPART keeps SSHF positive downward | negate the `ASHFL_S` means (#233) | `dapoly(−x) == −dapoly(x)` bitwise in every cell at all 91 admitted boundaries |
| Reconstruction | `dapoly` on unclipped means | `dapoly` on the unclipped, sign-normalized means | — |
| SSR clip | after reconstruction, in the reader | `ASOB_S` point clip `p < 0 → 0` after `dapoly` | clipping the #233 within-bound negative means before `dapoly` changes points by up to 0.17 W m-2, so the order matters |
| Stress | `dapoly` per component, then `sqrt(ewss²+nsss²)` | per component; the consumer forms the magnitude | `dapoly` of interval-mean magnitudes differs by up to 0.61 N m-2 (p99 ≤ 0.02) |

The #233 interval-mean clip of `ASOB_S` stays a rule of the `IntervalMean`
representation only. The FLEXPART zero-pair stress fill (`:2543-2578`) stays a
per-snapshot step. Since [#649](zero-surface-stress-649.md) the PBL derivation owns it, not the adapter.
Whether it applies to ICON-EU is not qualified.

### Is the ICON input the input `dapoly` was made for?

**The input matches.** In both cases the input is a sequence of exact means of the model
flux over consecutive equal-length intervals ending at the output times. ECMWF
integrates over model steps into an accumulation. ICON divides the same kind of
integral by `t`, and the #233 formula undoes that exactly. The interval
endpoint convention (end = valid time) and the units (W m-2, N m-2) agree.

**Applicability is not accuracy.** That the formula applies does not show that
the output is the true instantaneous ICON flux. It shows that the output is the
value flex_extract would write for these means. Admission is therefore worded
as flex_extract equivalence.

## 3. Boundaries and changing cadence

These classes are computed from the published schedule, not from hard-coded
lead times:

- The request names the fetched leads, and the octets verify those messages.
- Leads are known to be absent only from DWD step listings. The sample cycle's
  own listing had expired before it could be captured.
- `schedule-listings.json` freezes the listings (URL, time, SHA-256) of main
  cycles 2026-12-15 06 and 12 UTC and 2026-12-16 00 UTC. For all four fields
  they list exactly 0–78 h hourly and 81–120 h three-hourly, the fetched set.
- The same file holds intermediate cycles 2026-12-15 09 UTC and 2026-12-16
  03 UTC, which list 0–51 h hourly.
- The 00 UTC sample schedule is **assumed** equal to its neighbours. #303 must
  derive classes from the listing or inventory of the cycle it consumes.

The classes:

- **Run start and first boundary:** no genuine mean exists before the run start.
  Step 0 is exactly zero for all four fields in both cycles. A point at Δ would
  need a mean over (−Δ, 0]. The original substitutes zero there, which no
  admission can accept.
- **Last two boundaries:** the original's records there are a mean and a
  duplicate. Without a later published lead there is no stencil.
- **78 h → 81 h (00/06/12/18 UTC):** the stencils at 77, 78 and 81 h mix 1 h and
  3 h intervals. Leads 79, 80, 82 and 83 h are not published.
  - Splitting (78, 81] or rebinning the hourly means into 3 h means would
    require rules that the original does not have.
  - #233 rule 2 also allows only consecutive published leads.
  - The first three-hourly point is 84 h, whose intervals (78, 81] … (87, 90]
    are all 3 h. The last is 114 h.
- **Intermediate cycles:**
  - #233 recorded hourly output to 30 h, then 6-hourly to 48 h, for 03/09/15/21 UTC.
    Under that schedule the hourly segment admits 2–28 h. The 6-hourly segment
    has three intervals, which is no stencil.
  - On 2026-12-15 the 03 UTC cycle was published hourly to 51 h. The octets of
    steps 28–36 are hourly, and the five boundaries 30–34 h are
    `interior_uniform`.
  - The rule is the same in both cases. It is driven by the schedule.
- **Missing neighbours:** a missing or #233-rejected interval removes every
  boundary whose stencil contains it. Each interval enters four boundaries:
  with weight −1/12 at t−Δ, 7/12 at t and t+Δ, and −1/12 at t+2Δ.
- **Run boundaries:** the original stitches consecutive ECMWF forecasts only
  through a configured retrieval (`acctime`, `accmaxstep`). ICON cycles overlap
  and have no pinned stitching configuration, so stencils never cross runs.

Consequence for a FLEXPART-ordered consumer: memory times must be admitted
boundaries of one cycle. With the 00 UTC cycle, a window must lie in
[2 h, 76 h] (hourly memory) or in [84 h, 114 h] (three-hourly memory). A window
that starts before lead 2 h, crosses 76–84 h or ends after 114 h is rejected
for `calcpar`-equivalent use. `IntervalMean` is not a substitute for such
consumers.

## 4. Quantization and errors

Write `p(T)` in terms of the five run-start averages of the stencil. With
`c = (1, −8, 0, 8, −1)/12`:

`p(T) = (1/Δ)·Σⱼ cⱼ·tⱼ·Āⱼ`.

The averages carry independent per-message packing errors `|εⱼ| ≤ eⱼ`. Here
`eⱼ` is the #233 rule: half a quantum plus half the float32 spacing of the
reference value. The message-level bound is therefore

`B_p(T) = (t₋₂e₋₂ + 8t₋₁e₋₁ + 8t₁e₁ + t₂e₂) / (12Δ)`

The centre average cancels. Treating the four interval means as independent,
`Σ|wₖ|·B(interval)`, double-counts the shared endpoints. That gives the
"4/3 amplification", which overestimates by a factor of 0.35–0.92 in this
cycle.

| Field | `B_p` at 13 h | 48 h | 76 h | 84 h (3 h) | 114 h | `B_p` / largest stencil interval bound |
| --- | --- | --- | --- | --- | --- | --- |
| `ASHFL_S` (W m-2) | 0.0765 | 0.282 | 0.446 | 0.164 | 0.223 | 0.43–0.74 |
| `ASOB_S` (W m-2) | 0.0762 | 0.141 | 0.223 | 0.082 | 0.111 | 0.27–0.74 |
| `AUMFL_S` (N m-2) | 5.96e-4 | 1.10e-3 | 1.74e-3 | 6.42e-4 | 8.71e-4 | 0.43–0.74 |
| `AVMFL_S` (N m-2) | 5.97e-4 | 2.20e-3 | 3.49e-3 | 1.28e-3 | 1.74e-3 | 0.43–0.74 |

**Bound check.** At every admitted boundary, `B_p` never exceeds the largest
of its four interval bounds. It can exceed the bound of the single preceding
interval (T−Δ, T]: the ratio reaches 2.08 for `ASOB_S` and 1.16 for `AUMFL_S`,
and stays within 0.75–1.0 for `ASHFL_S` and `AVMFL_S`. The bound is tested against real data where the
true point value is known to be zero: cells whose sun stays below −1° for the
whole stencil (#233 night margin). In the 91 `ASOB_S` boundaries (both
cycles), between 34 464 and 768 608 such cells per boundary all satisfy
`|p| ≤ B_p`. The largest ratio is **0.989** (20 h), so the bound is tight and
the rounding model holds after propagation.

**Overshoot and undershoot.**

- For means in [0, M], `dapoly` lies in [−M/6, 7M/6]. A step gives −M/12 on its
  shoulder, and an isolated mean gives 7M/12 at both adjacent boundaries
  (synthetic, exact).
- In the real cycle, `ASOB_S` points fall below −`B_p` in 8 731 150 of
  69 943 328 cell-boundaries. None of them is a night-stencil cell. The minimum
  is −24.38 W m-2 (111 h). These are the original's sunrise/sunset undershoots.
- FLEXPART's reader clip sets them to 0 (`windfields_mod.f90:2367`). That clip
  is the only bound the original defines. It is kept as the point clip and is
  not used to hide anything. Rejecting such points would depart from the
  original.
- The fraction of cell-boundaries outside [stencil min − `B_p`, stencil max +
  `B_p`] is 7.2 % for `ASHFL_S`, 14.5 % for `ASOB_S` and 4.2 %/3.5 % for stress.

**#233 eastern columns.** #233 found `ASOB_S` interval means beyond the bound,
up to 6.2 B, in the three easternmost regular lat-lon columns (62.375–62.5° E,
68–70° N) on 2026-11-03. Those bytes are lost, and the regular lat-lon product
is no longer published (§7). On the native grid:

- The ICON-EU domain extends to 64.0° E. The 40 native cells under the #233
  column box lie about 1.4° inside it.
- The 96 native cells within 0.5° of the eastern edge at 68–70° N are in polar
  night for all 92 intervals of 2026-12-15 00 UTC.
- In both the box and the edge band, every `ASOB_S` interval mean is exactly
  0 (`max |m|/B = 0`).
- No native interval fails #233 rule 5 anywhere in the domain (0 of 92 + 8).
- No admitted `ASOB_S` stencil contains a rejected interval.

The #233 violations included non-zero night values, while the native model
output is exactly zero there. This is consistent with an artefact of the
lat-lon export, but it is not established: the dates differ, and a polar-night
zero cannot test daytime behaviour. The decision therefore is:

- **Regular lat-lon product (if #302 reinstates it):** an `ASOB_S` point whose
  stencil contains a #233-rejected interval is `REJECT`. `ASHFL_S`, `AUMFL_S`
  and `AVMFL_S` points in the three easternmost columns are also `REJECT`
  until #302 explains the anomaly. Each bad interval enters four point values
  with weights up to 7/12, and the defect is undetectable without a physical
  bound. This is a fail-closed rejection, not a mask, clip, rescaling or wider
  tolerance.
- **Native grid:** no rejection follows from this evidence.

## 5. Direct pinned-routine oracle

`scripts/provider/icon_eu_flux_points_244.py` runs in the pinned flex-extract
oracle image (`ghcr.io/grodahn/flexpart-gpu-oracle-flex-extract@sha256:d2b165a9…`,
Python 3.10.12, NumPy 1.21.5, ecCodes 2.24.2):

- It checks the flex_extract pin `e0005c99`, archives its sources with the
  #202 blob checks, and executes `disaggregation.py` from its Git blob.
- **Synthetic (20 cases):** constant, linear, cubic and quartic for Δ = 1 and
  3 h; a diurnal cosine for Δ = 1, 3 and 6 h; steps, plateau, valley, spike,
  antisymmetric sign change, zeros, and the unequal-interval control.
  - The expectations come from polynomial exactness, the `−0.8Δ⁴` quartic term
    and the Fourier gain, not from the weights.
  - All pinned outputs agree within 64 ulp of scale. The control differs by
    1/3 as predicted.
- **`deacc_fluxes` trace:** the edge table in §2, for hourly, three-hourly and
  mixed steps × four parameters. It records every `dapoly` call and every
  written array.
- **Real data:**
  - 408 messages, each decoded by ecCodes 2.24.2 and by the independent octet
    reader plus libaec. The two agree exactly (maximum difference 0).
  - #233 identity checks pass for every message.
  - Interval means use the #233 formula. Pinned `dapoly` runs at every
    published boundary with a four-interval stencil, including the three
    `cadence_change` stencils as diagnostics.
  - The evidence keeps per-boundary statistics and the SHA-256 of every
    full-grid float64 output, plus a frozen cell transcript: averages, means
    and pinned points for 11 cells (land, sea, Alps, polar interior,
    eastern-edge band, #233 box) in both cycles.
- **Reproducibility:** four fresh runs gave byte-identical messages,
  synthetic outputs and full-grid point hashes.

The oracle reproduces the original routine, nothing more. The analytical
expectations check the routine's mathematics. The night-cell test checks the
error bound. Neither shows that `dapoly` recovers the ICON instantaneous flux.

## 6. Decision, consumers and missing evidence

Per field, the `calcpar`-equivalent verdict changes from #233's
`REQUIRES_NEW_TEMPORAL_ORACLE` to
`ADMISSIBLE_AT_INTERIOR_UNIFORM_BOUNDARIES` under these conditions:

1. One cycle, octet-verified schedule, and four consecutive equal-length
   published intervals around `T`, each admitted by #233.
2. The operation order of §2: sign normalization, pinned `dapoly` on unclipped
   means, `ASOB_S` point clip, component-wise stress.
3. Output labelled `Instantaneous` at `T` and carrying `B_p(T)`.
4. Every other class follows the outcome table. Nothing is padded, rebinned,
   spliced or extrapolated.

Consumers (#113, #114):

- FLEXPART consumes raw fluxes only at memory times through exact source
  timestamps (#120). Consumers may request only admitted boundaries.
- `ustar`, `oli`, `wstar`, `hmix` and `vdep` stay derived at those times.
- #114 sees `ssr` after the point clip, and #113 sees `|τ|` formed from the
  components.
- The derived #230 fields `friction_velocity`, `inverse_obukhov_length`,
  `convective_velocity_scale` and `mixing_height` move from #244 to #303
  (implementation) and #302 (product). The last three keep the #231 vertical
  dependency.

Missing independent evidence:

1. **No instantaneous ICON flux reference.** The DWD v1 tree has `ASHFL_S` but
   no `SHFL_S`, and likewise no instantaneous short-wave or momentum flux. The
   error of `dapoly` against ICON truth is therefore unmeasured. This is not
   needed for the flex_extract-equivalence claim, but any claim of ICON
   instantaneous fluxes needs it.
2. **Consumer sensitivity** (PBL, deposition) to the reconstruction and its
   bound. This belongs to #113/#114 and the #33 validation track.
3. **Cause of the lat-lon eastern-column anomaly**, in #302.

## 7. Product change observed on 2026-12-15

- The legacy tree `weather/nwp/icon-eu/grib/` returns HTTP 404, and
  `weather/nwp/` lists only `snow4/` and `v1/`.
- The new tree `v1/m/icon-eu/p/<VAR>/r/<cycle>/s/PT<HHH>H00M.grib2` serves plain
  GRIB2 on the **native** grid: template 3.101, 768 608 cells, grid number 62,
  UUID `832c1507…`.
- The #233 time identity and the 00 UTC cadence are unchanged. The 03 UTC
  cadence is now hourly to 51 h.
- The time semantics, `dapoly` and the bound are per cell and do not depend on
  the grid. The #233 bounds, the eastern-column finding and every geometry
  result of #230/#231 refer to the withdrawn product.
- [#302](https://github.com/Grodahn/flexpart-gpu/issues/302) owns the product
  decision and the carry-over matrix. The fetcher learned request version 2
  for the new layout. The grid template 3.101 identity was added to the octet
  reader.
- The retrieval request's `product` text still says "regular
  latitude/longitude". It was written before the octets were read and is kept
  byte-identical because the manifest binds its hash. The octets are
  authoritative.

## Handoff

[#303](https://github.com/Grodahn/flexpart-gpu/issues/303) implements the
admitted reconstruction as a GPU stage, after the #207 precedent. Its oracle
is `evidence.json`: the frozen cells, the synthetic cases and the full-grid
hashes. Its rejection matrix is the outcome table. It depends on #302 and on
the #233 interval-mean adapter.

## Reproduction

Data: run `icon_eu_fetch.py --request <request> --output <new dir> --expect
<manifest>` with `sample-request.json`/`retrieval-manifest.json` and
`coordinates-request.json`/`coordinates-manifest.json`. A version 2 fetch
writes the request into the output as `sample-request.json`, which the oracle
binds to the manifest. Request hashes are LF-canonical. DWD keeps a cycle for
about a day. After that, a byte-identical mirror must be passed with
`--base-url`. `icon_eu_listing_244.py` captures step listings like
`schedule-listings.json`. Then run the oracle from the repository root, with Docker
and a flex_extract clone:

```bash
img=sha256:d2b165a9351aa088fefcf306bc0b0d765d34e6e5b8267989c81a05f7abefdb32
docker run --rm -v "$PWD:/workspace/flexpart-gpu" -v "$FLEX_EXTRACT:/workspace/flex_extract:ro" \
  -v "$FLEXPART_DATA_ROOT/ICON-EU:/data:ro" -w /workspace/flexpart-gpu --entrypoint python3 "$img" -I \
  scripts/provider/icon_eu_flux_points_244.py --flex-extract-git /workspace/flex_extract \
  --flux-sample /data/native-grid-62_flux-averages_2026121500-2026121503_issue-244 \
  --coordinates /data/native-grid-62_coordinates_2026121506_issue-244 \
  --out target/issue-244/<new-dir> --image-id "$img"
```

A fresh `evidence.json` must equal the committed one byte for byte. The run
takes about 30 minutes on 12 cores.

- **Offline tests:** run `python -I scripts/provider/test_icon_eu_flux_points_244.py`.
  - It checks the hash bindings, the pinned identity and every message against
    the manifest.
  - It checks the schedule against the frozen DWD listings, re-derives every
    boundary class, requires complete rows per field and class, and recomputes
    `B_p` from the message bounds.
  - It checks the synthetic expectations and the `deacc_fluxes` edge records,
    and replays the frozen cells.
  - With `FLEX_EXTRACT_GIT` set, it re-executes pinned `dapoly` on the frozen
    cell means and requires bitwise equality. Without it, that test reports a
    skip.
- **Rust lock:** `cargo test --test icon_eu_flux_points_decision` pins the
  decision hash. It ties fields to `FIELD_SPECS` and #233, admits only
  `interior_uniform`, recomputes the admitted boundaries from the observed
  schedule, and requires every #230 derived field to be handed off.

The tooling is research-only and is not imported by production code.
