# Review of PR 834 (#151, rules for surface values and wind of the R2 cases)
Reviewed: head eadf6b7f against origin/main fd197cb8. Merged combination: eadf6b7f + 6b751cbf (scratch merge 73d1c75f, removed). PR 830 is on main since 936e9702.
Reviewer: claude-opus-5-6. Scratch: D:/Dev/FLEXPART-GPU/Target/m3-qualification/logs/151-rule-review/

## Verdict: MERGE AFTER FIXES (finding 1: one documented limit and one test). No squash.

## Findings
1. MEDIUM. Neutral case: a wrong limit of the Obukhov length passes as "registered rounding".
   surface-registration.json, path [18,3,1], bound of 1/L 5.754e-08; docs/input-field-evidence.md, list "What these cases cannot show".
   L before its limit is 597,980 m with an error of 5.7 m (limit.log), so both programs certainly store 1/9999. Rounding of that quotient is about 4e-11.
   The bound is the error of the UNLIMITED length: `calcpar_device.larger/smaller` pass it through. For the height limit the same replay does treat this case ("certainly outside").
   Through the gate: limits of 9994, 10000 and 10004 m give `equivalent` with the rules and were refused by equal words. 9990 and 10010 m are refused.
   The number is the one of #667 and its size (5.8e-4) is in `not_visible`, but no text says that it is not rounding or that a wrong limit passes.
   Physical effect here: none known, h/|L| = 0.15 stays neutral.
   Correction: name it in the list of the document and record it in a test (limit 10000 m passes). Do not edit the registration. A stricter rule (same number at the limit) needs its own
   registration before the first export; it would be useful, both readbacks already have the same number.
2. LOW. field_evidence.py `vertical_coordinate`: only required heights are judged. wind-registration.json says "every level and every sample of both programs".
   A candidate with an additional sample U = 99, W = 9 at 0.777 m is `equivalent` in both fields (attack.log). Equal words did not look at such samples either.
   Correction: give all samples to `wind_by_rounding`, or say "required heights" in the document. Test: this sample.
3. LOW. The registration demands "Binary32 values without further rounding", nothing checks it. h with 2 decimals and u* with 6 digits pass; equal words refused them.
   Correction: refuse a value that is not its own binary32 value when a rule is named, or state in the document that it is not checked. Test: h = 484.12.
4. LOW. test_surface_wind_rule.py `test_wind_and_density_kernels_have_the_same_operations` compares the two samplers with each other, not with the counted form.
   Not seen (shader-mutations.log): the same change in both samplers, a blended end level in shared_height_uv.wgsl, an operation after the sample in `sample_component`.
   Seen: reciprocal weight, division in time, reciprocal in the remap. So the handoff sentence "a change of either sampler makes this test fail" is too strong.
   Correction: also pin the expected expressions of `stencil`, `horizontal`, `spatial` and the end-level branch.
5. LOW. Wrong source lines: `richardson` 1570-1578 is the head of the iteration. The thickness is at 1601-1605 (1602 and 1604 have the logarithm).
   New places: convective-pbl-63.md:192, test_surface_wind_rule.py:116, issue draft in the handoff. native_column.wgsl:10 has the same older error; leave that file (separate change).
6. LOW. convective-pbl-63.md: "The logarithm itself is 0.0025 to 0.04 for the layers of these columns". Up to the mixing height it is 0.0025 to 0.025, over all layers up to 1.10 (logs.log).
7. LOW, older than this PR. `candidate_transformation` does not read `cells`: a document with cells = 1 passes this field and the vertical one. `domain_grid` refuses it, so INPUT_EQUIVALENT is safe.
   The surface rule says "in all cells and both analyses". Correction: name the dependence on domain_grid, or call `uniform`.

## Points of the task
1. Wind counts, own count from the source:
   - Original level (verttransform_mod.f90:591-595): difference, product, sum, sum dz, quotient; 3.0 for one path, 3.5 with both differences. Registered 3.5.
   - Device level (shared_height_uv.wgsl): 3 + 2 + 2.5 = 7.5.
   - Original sample: horizontal 7, vertical 6, time 5 = 18 operations of 0.5 = 9, +1 for products. Registered 10.
   - Device sample: 7 + 6.5 + 4 = 17.5, +0.5. Registered 18.
   U, V, W, rho and drhodz share one loop and the same weights (775-801, 909-924); the observer calls exactly these routines.
   End levels: assignments in both programs (526-529; first and last branch of the shader). W: products and sums of zeros. Both follow from the operations, not from results.
2. Surface: table derived again, all digits equal. Next height 48.8, 51.9 and 22.8 bounds away: the claim is true. Exactly one path fits each case; none or two paths fail.
   Passes follow from the flux sign only (stated). No number of #667 is changed; calcpar_real.py and calcpar_device.py are unchanged.
3. Gate: about 55 changed documents for each case, compared with the gate without the two rules (attack.log).
   Refused: wrong sample at 50 m or elsewhere, min or max alone, NaN, infinity, W = 1e-45, other end level, 14 words in a level, other stored height, other sublevel, sign of 1/L.
   Rule files: one rule only leaves the other part at equal words; stale hash, exchanged files and a foreign file give `integrity_error`; a rule without a field that uses it is refused.
   Wrong but smaller than the bound: ln(a/b) = 2(a-b)/(a+b) without the series changes h by 3, 23 and 48 mm and passes (formula.log). Covered by `not_visible` (2.2e-4 of the height).
   Copy of the original: passes and cannot be detected from the values. The binding to executable, revision and adapter (`producers`) proves which program wrote the file,
   not that the values are a readback. The review of the export (#520) has to show that. The documents say that copied values prove nothing.
4. Registration: first commit (13:53), both files unchanged since; code in the third commit (14:02). Git shows the order of the commits, not when the code was written.
   Every bound equals #667, #625 or #760. The knowledge of the readbacks is stated. No number comes from them.
5. 64 lines (3 reports, 60 gate results, one header) are equal on fd197cb8 and eadf6b7f after the folder name is replaced (gate-main.txt, gate-head.txt).
   input_equivalence.py and all historical fixtures and reports are untouched. Committed cases stay INPUT_EQUIVALENCE_NOT_DEMONSTRATED.
6. Merged with PR 830: clean merge, sampler shader unchanged, start_wind.rs uses the same shader through the pipeline of shared_wind.rs. The text test passes and keeps its meaning (limits: finding 4).
   Offline suites on the merge: 103 of 104 with autocrlf=false; test_check_original_fixtures.py fails there and passes with the default (10 tests). Known line-end trap.
   After PR 830 three samples of the wind exist. The export has to say which one it reads.
7. Logarithm: the WGSL text says absolute error 2^-21 for log in [0.5, 2], 2.5 ULP for a quotient, reassociation and fusion allowed. The statement is right.
   All numbers of the table derived again; kernel closer to the exact formula by 4.3, 15.8 and 5.6. No unproven claim except findings 5 and 6.

Also checked: original-wind-samples.json and readbacks-831.json rebuilt from the archives, identical. Shares of the bounds in the document derived again, equal. 24 tests pass on the head.

## Not checked
No device run, no original run, no Cargo test (no Rust or WGSL change in the PR). CI job gpu-transport-physics was still running; the other five jobs had passed.
Compiler flags of the original build ("no contraction") are taken from #625.

---

# Second review: corrections since eadf6b7f
Reviewed: head af4b8b2c385884be4d32fbad75c6b4479673b308 (main 936e9702 merged in). Reviewer: claude-opus-5-6. Logs: attack2.log, extra.log, shader-mutations2.log, gate-head2.txt.

## Verdict: MERGE when CI is green. No squash. No BLOCKER, HIGH or MEDIUM left.

## Finding 1 (limit of L): closed
- Counts: original, getfields_mod.f90:1455-1456 assigns the constant 9999 and calcpar 1007 forms 1./ol: one quotient, 0.5. Candidate, pbl_derivation.wgsl `inverse_obukhov_length`:
  1.0 / clamp(length, -9999, 9999): one quotient, 2.5 ULP in WGSL. Both correct. Epsilon as unit is not smaller than one ULP, so the bound holds; here 2.5 epsilon are 4.1 steps.
- "Certain": abs(L) - error > 9999 m. The error of the replay covers both programs, so then neither can be below the limit. L and error derived again: 597,979.916 and 5.743 m (registered 5.744).
- No way around it: the branch depends only on the case and the registered file, on no value of a document. `surface_rule` alone is refused ("the record has no surface_limit_rule").
  The limit file alone leaves equal words. Stale, exchanged or foreign file: `integrity_error`. 1/10000 is refused with all, one or no surface rule named.
- The two first registrations have the same bytes as in 17157ebb (sha256 04408257..., 03fb5103...). The new one is a commit before its code (14:25:28 and 14:28:45) and is unchanged since.
- 2.5 + 0.5 = 3 is the entry `division` of #667. No number comes from a readback; the knowledge of them and of this review is stated. The rule only narrows.

## Findings 2 to 6: closed
2. Every sample of both programs is judged in U, V and W, in both fields; a sample outside the stored heights is refused.
3. Values that are not binary32 are refused for surface, wind and sample heights.
4. Sampler and remap are bound by hash. The three mutations that passed before now fail; a changed comment passes.
5., 6. Lines and range are right. The old line number in native_column.wgsl:10 stays (named as open).

## Remaining, all LOW, none blocks the merge
a. A later change of a shader fails with two hashes and the name `wind_sample` or `uv` only. What to do is a comment in the test, not in the message. Put that sentence into `msg`.
b. An export that writes binary32 as shortest text (1476.4392, as a plain f32 field in serde_json does) is refused as "not binary32". This fails closed, but the document should say:
   write the exact value, for example f32 converted to f64. It belongs to the export (#520).
   The check sees no rounding that was made before the conversion: f32(1476.44) passes, inside the bound.
c. "every sample in the files is judged" is true for the wind only. A wrong density in a sample at a height that is not required passes (extra.log). Say "every wind sample".
d. Finding 7 stays open and older than this PR: `cells`.

## What the attack script still accepts: no reason against the merge
- Copy of the original: no rule on values can see it. Now documented. The review of the export has to prove the readback.
- `cells = 1`: `domain_grid` refuses it, and INPUT_EQUIVALENT needs that field.
- Negative zero: the same number; registered as free for W, and the bound 0 of w* demands the same number.
- 13 steps in a level: 11 epsilon of 5 m/s are 13.75 steps. This is the registered bound, 6e-6 m/s; 14 steps are refused.

## Checked again
27, 38 and 12 tests pass (surface and wind, field evidence, density pair). Without named rules all 64 lines are equal to main. No change in src, tests or input_equivalence.py against main.
Offline suites of the handoff: 103 of 104, the failure is the known line-end trap (log read, not repeated). CI: navigation passed, five jobs were running. No device, original or Cargo run.
