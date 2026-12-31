# Review: PR 831, regional native weather of the three R2 PBL cases (#520, #151)

Reviewed: `620542941acdb6f2bef555f5a06c9c886204cf1e` against `origin/main` 94955812. Reviewer model: claude-opus-5-6. Read-only.
Scratch, scripts, logs: `logs/520-weather-review/`.

**Verdict: MERGE AFTER FIXES** (F1; F2 and F3 are text corrections in the same push). The science of the slice is right.

## Findings

### F1, HIGH: with `--open surface wind`, CI cannot see any wind error
`scripts/corpus/pbl_regional_weather.py`, `main` (`failed = any(...)`), and the new step in `.github/workflows/era5-etex-decoder.yml`.
An open surface failure is still limited by the #667 diagnosis (`accepted` must be true). An open wind failure has no limit, and
the sampled wind is only reported. Mutated copies of the MX150 readback of the stable case, called as CI does:

| Mutation | Exit |
| --- | --- |
| u + 1 m/s; u and v exchanged; sign of v; w = 1 m/s; u + 1e-3 m/s, at all heights | **0** |
| all sampled u = 50 m/s, w = 1 m/s | **0** |
| mixing height + 1 m; next sublevel (479.79 m); u* + 1 %; w* = 0.1 m/s | 1 |
| mixing height + 0.05 m (inside the #667 bound) | 0, correct |

The Rust test asserts no wind value either. So this gate stays green with a new, larger wind failure.
Report and exit text are honest (state FAIL, criterion named), but the gate is not fail-closed for the wind.
Smallest correction: a wind diagnosis like the surface one, with an existing rule and no new number, demanded for exit 0. The policy of #80,
`abs(a-b) <= 1e-6 + 1e-5*max(abs(a),abs(b))` m/s, already holds for the prepared and sampled U/V (#184, #188). It accepts the present
values (largest share 0.02) and refuses all wrong rows above. Apply it to the stored levels and to the samples, and call it a diagnosis after the failure.
Regression test: these mutations in `test_pbl_regional_weather.py`, through `main` with `--open`.

### F2, MEDIUM: the report does not say that the original itself fails the wind check of #52
`docs/research/regional-weather-520.md`, "Remaining differences"/"Smallest missing contract"; `scripts/corpus/field_evidence.py:288, 352-353`.
The registered criterion compares with the word of the original. The gate compares the candidate with the wind of the **case**, in equal
values, but allows the original a relative 1e-4 (`inputs.equal`). Own count in `original-resolved-151-v1`: the original has another
number than the case at 1 stored level (neutral, V = -3.0000002 at 149.6 m) and in 1 of 23, 11 of 45 and 4 of 51 samples. So
- "38/38 equal" on WARP does not pass the gate in the neutral case: WARP has -3.0000002 there, too, as the original;
- equal values cannot be reached by a perfect port. This is the main fact for the decision.
Correction: add it to the report. No gate change in this PR.

### F3, MEDIUM: wrong reason for the "equal bits" of the earlier report
`docs/research/regional-weather-520.md`, "Earlier record". It says only "older diagnosis kernel". That kernel (`pbl_diagnostics.wgsl:276-303`) **takes** the
provided u*, 1/L and mixing height, and `tests/corpus_pbl_inputs_151.rs` provides the values of the original. The equality was a copy, no derivation.
`pbl-input-equivalence-151.md` ("What the candidate resolves") has the same gap. Correction: one sentence in both.

### F4, LOW: "The level that a column selects is not compared"
Indirectly it is. The diagnosis accepts only if both sides lie in the bounds of the **same** path (level, sublevel, passes). Neighbour sublevels are
4.3 / 9.7 / 10.3 m apart, the bounds are 0.09 / 0.19 / 0.45 m. State this instead.

### F5, LOW: limits of the cases that the report does not name
- Both analyses have equal values in every record. No value can show a wrong time; only the time key of the decoder does.
- U and V have one value at all levels and at 10 m, the same in all three cases. The wind shows no wrong level, height, cell or case. Heights and density do.

### F6, LOW: `check` skips a record of the original without a word
The original files have parameter 152 (logarithm of surface pressure, 11.526088). `check` refuses unknown regional records, but not unknown original
ones. Harmless here: parameter 134 has equal words, and the heights are equal. Name 152 explicitly and refuse any other rest.

### F7, LOW: criterion `uniform` is not in the registration
The table lists it as met. The registration has uniformity inside `surface`, `wind` and `density_levels`, as words. After the first
values it became a separate criterion on numbers, because W has both signs of zero. No verdict changes (`wind` fails anyway). Say it in the report.

## Answers

**1. Rounding, and where.** Yes, every difference.
- Source: equal binary32 words in every cell, checked with an own decoder. Packing, projection, `calc_etadot` and units are excluded as a cause.
- Heights: 38/38 equal words. So layer thickness, pressure and virtual temperature of the vertical preparation agree.
- Mixing height and w*: `native_column.wgsl` takes ln(a/b) from a series, the original from a rounded quotient near 1. The binary64 evaluation
  of the same path shows that the **original** carries the larger error:

  | Distance to binary64 | Original | MX150 | WARP |
  | --- | --- | --- | --- |
  | h stable [m] | 3.6e-4 | 2.1e-5 | 2.1e-5 |
  | h neutral [m] | 3.1e-3 | 2.0e-4 | 2.0e-4 |
  | h unstable [m] | 1.5e-3 | 1.3e-5 | 2.6e-4 |
  | w* unstable [m/s] | 6.7e-7 | 5e-8 | 5e-8 |

- u* (WARP, neutral) and 1/L (MX150): 1 to 2 steps of binary32 from power, root and quotient.
- U, V: one distance is zero, so the value is `u*dz/dz`. All stored differences are at most 1 step of binary32. The MX150 division causes
  them; #312 found the same operation. W: zero on both sides. -0 at the ground, the top and in the boundary cells, +0 after the slope term inside.
- No hidden defect of the regional representation found. F5 names what these cases cannot show.

**2. #667 rule.** Recomputed: accepted in all six local readbacks and in the three of Lavapipe, largest share 0.0418 (u*, neutral, WARP). It applies unchanged: upward and
downward flux, no orography excess, ground half level checked by the tool. Path of both sides: stable level 9 sublevel 4, neutral 18/3, unstable 20/17 with 3 passes.
- **Stable case:** rounding also admits sublevel 3 (Ri is 0.4 of its bound away from 0.25), 479.79 m instead of 484.12 m. A rule must keep "same path on both
  sides", as the diagnosis does. Without it 4.3 m would pass. An adapter that takes sublevel 3 then fails, correctly.
- Wrong rules on these columns: refused are wrong flux sign, no friction in the shear, dew point = T2m, dry profile, ps + 1 Pa, T2m + 0.01 K; in the
  unstable case also no excess temperature and w* with density. Not separated here: `layer_may_be_unstable`, `wstar_from_limited_height` (the columns do not use
  these branches; the #63 fixture does), stress + 8 steps.

Wind: no new number is needed. #625 registered 7.5 (device) + 3.5 (original) = 11 epsilon for the same vertical remap, with equal heights: 6.6e-6 m/s for
U and 3.9e-6 for V. The transport sampler has the operations of the density sampler, so 18 / 10 epsilon against the own stored levels
(#625 C, #760) carry over. Found: at most 0.8 epsilon at the levels, 1.6 epsilon for a sample against its own levels. W: zero as a number.
#80 also exists, but is about 8 times wider at the levels. Both refuse exchanged components, a wrong sign, a scale error above 1e-5 and W not zero.
Neither shows a wrong level, time or cell (F5); equal words would not either.

**3. Heights and density.** Confirmed from the raw files with own code: 38/38 words on both adapters in all cases, one density and gradient in 2,048 cells,
largest share 0.044 (density) and 0.045 (gradient). WARP has equal words in the stable and the unstable case.

**4. Order.** Registration 09:10 (one commit, never changed), first preparation 09:14, datasets 09:22, first device run 09:31. The comparison code changed
after the first values (F7, the #667 diagnosis, `--open`, control `wrong_flux_sign` judged by the diagnosis). No registered number or text changed, and the
two failed criteria stay failed. Disclosed except for F7.

**5. CI.** Honest text, not fail-closed for the wind: F1. A failure in any other criterion, in a control or in the surface bound gives exit 1.

**6. One source.** Own run in the locked image: the files of the original have the registered hashes, which are also in `field-evidence-673-v1` (run of the
original). A new preparation gives the committed files and `dataset_sha256` in all three cases. Own decoder: 196 records per analysis equal, `pv` equal. The raw
fields have no u*, 1/L, w* or mixing height; the arguments of the generator have none either. Nothing is copied from results of the original.

**7. Export.** Reading the buffer of #830 (5bea60c6) after a step does not work: `pbl_sample_gate.wgsl` replaces U and V by the turbulent pair, only W stays. The copy
before the gate (`TEST_KEEP_SAMPLED`) exists in tests only. #830 shows equal bits with the first transport sample. Also, the gate needs the wind at fixed
heights (levels, midpoints, release), where particles are only by chance. The original's observer also samples at chosen points before the particle loop.
So the better export is one more pass of the same sampler (`StartWindLanes::encode` after #830, `pub(crate)`) at prescribed query lanes, for wind and
density. It needs no change in `advection_resident.rs`. It needs an owner in the observer, its memory and a neutrality test. The corrector sample is
missing in the buffer, but `resolved-inputs-v1` has no field for it.

## Third adapter

The CI step ran on Lavapipe (llvmpipe, merge ref a6a17ac7, job `offline-decoder`, passed; log `ci-decoder.log`): 5 Python and 2 Rust tests, all controls refused.
The reports have state FAIL for `surface` and `wind`, as on the other adapters. Largest share of the #667 bound 0.042, h within 0.003 m, U/V equal to the original
at all levels, samples within 9.6e-7 m/s, density pair met.

## Recommendation for the maintainer

| Option | Consequence | What it could hide |
| --- | --- | --- |
| Surface A: #667 per column, **both sides on the same path** (recommended) | Existing numbers. h to 0.09-0.45 m, u* to 7e-7 m/s | Errors below these bounds, for example a stress error of 8 steps. No other sublevel |
| Surface B: #667 without the same path | Also accepts 479.79 m in the stable case | 4.3 m of mixing height |
| Surface C: equal values | Never met, on any adapter tested | Nothing, but the case can never be demonstrated |
| Wind A: 11 epsilon at the levels, 18/10 epsilon for samples against the own levels, W = 0 as a number (recommended) | Numbers of #625/#760, no new one. The registration must show that the operations are the same | Relative errors below 1.3e-6 (levels), about 10 cm of path in one hour at most with the samples |
| Wind B: policy of #80 | Simplest, older | Relative errors to 1e-5, about 20 cm of path in one hour |
| Wind C: equal to the case | The original fails it, too (F2) | Nothing, but cannot be met |

For both: compare with the original's stored value, not with the case, and register the rule before the export exists. These cases never prove the vertical or
temporal wind interpolation (F5); that proof stays with #118, #184, #188 and #471.

## Own checks and limits

- MX150 (Vulkan), head 62054294, through `gpu.sh`: 2 tests passed, 0 filtered. All 12 readbacks have the values of the implementer's run (`mx150.log`, `readback-mx150/`).
- Locked image: new preparation, own decoder (`docker.log`). Raw readbacks with own code (`independent.py`). #667 paths and wrong inputs (`surface.py`, `margin.py`). Mutations (`mutate.py`).
- Not run: WARP again (only the stored readbacks evaluated), clippy, the offline suites. Not checked: the bit equality claimed by #830, beyond reading its test.
- The wrong rules of the surface were evaluated with the binary32 replay on the host, not as changed shaders. Level and sublevel follow from the height, they were not read from the device.
- `software-wgpu` of CI was still pending at the end; all other jobs had passed.

# Re-review: `62054294..61d28354`

Reviewed: `61d28354bde9a9d5a0cc9d1543aff9e49c1b32d5`, only the difference (two documents, the comparison tool, its test). Reviewer model: claude-opus-5-6.

**Verdict: MERGE**, when CI is green on this head. F1 to F7 are closed. One LOW remark, R1.

## F1, closed
Arguments of the CI step (`python -I ... compare <files> --open surface wind`) on changed copies of the stored readbacks: `mutate2.py`, `mutate2.log`.
- Exit 0 for the unchanged readbacks of the MX150 (run 5 and my own) and WARP. The state stays FAIL with `surface` and `wind` as failed criteria.
- All mutations of the first review now give exit 1. h + 0.05 m is inside the #667 bound and gives exit 0, as before.
- New, exit 1: one wrong sample, one wrong level, only the maximum of a level, W of 2e-6 m/s in one sample, infinity, NaN, null and text in a level or a sample, missing field, level, cell,
  station, case or control, extra height or station, duplicate point with another value, mixed revisions, other adapter, other dataset, a control that is not refused.
- `--open` with one name only gives exit 1; with `heights`, `uniform` or an unknown name exit 2. A criterion that was not evaluated (wind, surface, density_samples, heights left out) gives exit 1.
- Every lane of all six readbacks (`lanes.py`): one wrong u or an infinite w is refused in each. Removing a lane is refused in each, except where the same point exists twice
  (stable 69, neutral 135 points, corners at the release point). There the second copy with equal numbers remains, so no point is lost.
- Accepted by design: W up to 1e-6 m/s (absolute part of #80), a repeated sample with equal numbers.

The policy of #80 is used unchanged and called a diagnosis after the failure. The registration is unchanged (one commit, 39318186; hash as in the manifests). Workflow, fixtures, `src` and `tests` have no change.

## F2 to F7, closed
F2 (original fails the wind check, numbers), F3 (copied inputs, both documents), F4 (same path, distances and bounds), F5 (section "What these cases cannot show"), F6 (152 named, any other
rest is an error on both sides, tested) and F7 are correct. The export table now asks for one more pass of the samplers at prescribed lanes. `shared_wind.rs` is not in the M1 binding, and no accessor in
`advection_resident.rs` is requested. The statement about the gate of #830 is right.

## R1, LOW: a complete set of files from another revision is accepted
If all 12 readbacks name another revision than the checkout, the exit code is 0. The revision is in the report, but nothing compares it. No problem in CI: the step writes all 12 files directly before, and a failed test ends it.
The implementer uses it on purpose for the readbacks of `af30fcbd`. Optional: say it in the report under "Reproduce".

## Limits
Local test file: 11 tests, 9 passed, 2 skipped (other ecCodes version); the implementer's log of the locked image has 11 passed. No new device run: no device code changed since my MX150 run.
At the end CI of this head was pending, except `navigation` and `windows-eccodes-decoder` (passed). The stricter rule has not been seen on Lavapipe yet; the values of the earlier Lavapipe run lie inside of it.
