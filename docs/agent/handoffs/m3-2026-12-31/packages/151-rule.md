# #151 slice: rounding rules for surface values and wind of the R2 cases
Model: claude-opus-5-6. Branch feat/151-surface-wind-rule, head af4b8b2c, PR https://github.com/Grodahn/flexpart-gpu/pull/834 (main 936e9702 with #757 is merged in).
Commits: 17157ebb (both registrations, before any code), a81a7dc4 (receipt check), 9341b3ac (rules, gate, tests, documents), eadf6b7f (one sentence), 817df069 (merge of main),
53ef76c8 (registration for the limit of L, before its code), af4b8b2c (fixes of the review).
Merge without squash or rebase: the registration commits have to stay before the code. The two first registration files are unchanged.

## Files
fixtures/corpus/surface-wind-rules-151-v1/ (3 registrations, original-wind-samples.json, readbacks-831.json); scripts/corpus/surface_wind_rule.py and test (new);
field_evidence.py, density_pair.py (one default argument), schema, original_resolved_heights.py and tests;
docs: input-field-evidence (#surface-values-and-wind-of-the-candidate-151), regional-weather-520, pbl-input-equivalence-151, convective-pbl-63 (logarithm), maps, inventory.
input_equivalence.py, pbl_regional_weather.py, Rust, WGSL, scripts/transport: unchanged.

## Review of PR 834 (reviews/151-rule.md)
1. Limit of L: confirmed. Closed by `surface_limit_rule`, which `surface_rule` requires. L before the limit 597,980 m +- 5.7 m; then 2.5/0.5 epsilon of 1/9999.
   Refused: 9994, 9998, 9999.01, 10000, 10004 m, other sign. Not certain (constructed flux, L = 9998 to 9999.05 m): bound of #667 stays.
2. All samples of both documents are judged by the wind rule, in both fields. 3. Not-binary32 values are refused (surface, wind, sample heights).
4. Text of shared_height_wind_sample.wgsl and shared_height_uv.wgsl bound by hash; four mutations are seen. Three wind samples share that shader (#757).
5., 6. Lines 1601-1605 and range 0.0025 to 0.025 corrected.
7. OPEN, older than this PR: `candidate_transformation` and `vertical_coordinate` do not read `cells`; `domain_grid` refuses a wrong count.
   Also older: header of native_column.wgsl:10 names lines 1570-1578 instead of 1601-1605 (WGSL, not touched).
A copy of the original's values cannot be detected. The review of the export (#520) has to show device readbacks. Documented.
Attack script of the reviewer again: logs/151-rule/attack-after-fix.log. Still accepted: copy of the original, cells=1, -0, 13 words in a level.

## Proven (offline, stored values; no device run, no original run)
- Registered path table follows from the weather of the original by the unchanged replay of #667 (`test_surface_wind_rule.py paths`).
- Original against itself: one path in each case; 1905 wind samples. MX150 and WARP readbacks of #831 pass (KNOWN before the registration; density in the full-gate test is a copy of the original).
- Every control behaves as registered. Real device readbacks with wrong flux sign, other column, changed cell are refused in all cases.
- Without the named rules: 63 gate results byte-equal to main except the folder name (gate-before.txt, gate-after.txt, gate-bytes.py).
- Verdicts: 3 x INPUT_EQUIVALENCE_NOT_DEMONSTRATED (real-verdicts.log).
Logs: D:/Dev/FLEXPART-GPU/Target/m3-qualification/logs/151-rule/

## Failed or not run
- After the fixes: offline-suites-fix.log (af4b8b2c): 103 of 104, only test_decoder_checks.py fails (line-end trap); it passes alone with autocrlf=false (decoder-checks-fix.log).
- Before the fixes: offline-suites.log (autocrlf=false): 103 of 104, test_check_original_fixtures.py fails. offline-suites-final.log (autocrlf=true, eadf6b7f): 103 of 104, test_decoder_checks.py fails; it passes with false (decoder-checks.log). Both are the known line-end trap.
- regional-weather-tests.log: 2 skipped (other ecCodes). regional-weather-tests-pinned.log with 2.34.1: 11 of 11.
- Cargo tests, clippy, device: not run, no Rust or WGSL change. CI not awaited.

## Look at
- The wind part is not named by the maintainer. It is a separate file and artifact (`wind_rule`) and can be withdrawn alone.
- The path is inferred from the height. The original has no output of level and sublevel. Number of passes follows from the flux sign only.
- "Same operations" on the device is a comparison of shader text (test) and reading of the source, no new device proof. Any code change in the wind sampler or the remap makes this test fail; then the count has to be checked again.
- The original replay differs from the stored height by one word in two cases (last digit of logf).
- Receipt 9eccda09: `check` changed later. The receipt has no hash of this tool, so its statement stays true. The new check tests the form of the digits only.
- The wind is constant in all cases: wind of another case, height, time or cell passes.

## Open
Candidate export from corpus-run: min and max of the four surface values over all cells and both analyses, wind levels, samples at 21/39/43 heights. It has to name the wind sample that it reads.
Other #52 fields as before.

## Draft of an issue (not created; low priority, decision of the maintainer)
Title: PBL/GPU: Use the correctly rounded pressure and temperature quotient of 11.2 in the layer thickness
Goal: `native_column.wgsl` forms ln(a/b) from the correctly rounded binary32 quotient q, as `richardson` does (getfields_mod.f90:1601-1605), then the series in (q-1)/(q+1).
Why: a binary32 replay of the three R2 columns gives the height within one word of the original; the present series is 0.3, 2.9 and 1.7 mm away.
Limits: WGSL gives 2.5 ULP for a quotient, so integer arithmetic has to correct it. WGSL leaves the rounding direction and fusion open, so no claim of equal words.
Scope: pressure and virtual-temperature quotient in the thickness of `pbl_derivation.wgsl`. The density preparation shares the file: decide first whether it changes too.
Proof: rule registered before the first device value; quotient against exact integers for all tested pairs on MX150 and software WGSL; #667 cases and 275 real columns again (bounds unchanged, number of different sublevels before and after); #625 again if density changes; cost per preparation.
Stop: no benefit in sublevels of the 83 real columns with several results, or a cost above a limit that the issue names before the measurement: keep the series, record the result.
Not in scope: `log` of WGSL near 1 (allowed error 0.13 to 0.37 m in these columns), power and exponential functions.
