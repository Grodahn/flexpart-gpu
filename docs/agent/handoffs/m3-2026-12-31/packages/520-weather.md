# 520-weather: regional native weather of the three R2 cases

- PR 831 (`Part of #520`, `Part of #151`), branch `feat/520-r2-regional-weather`, head `61d28354bde9a9d5a0cc9d1543aff9e49c1b32d5`. Contains main 94955812 (PR 829 merged).
- Device evidence is on `af30fcbd` (clean); later commits change only the comparison tool, its tests and documents.
- Worker model: claude-opus-5-6.

## Files
`scripts/corpus/pbl_regional_weather.py`, its test, `fixtures/corpus/regional-weather-520-v1/` (registration 39318186, datasets 519049f4), `tests/corpus_regional_weather_520.rs`,
one step in `era5-etex-decoder.yml` and its hash in `docs/ci-contract.json`, refusal text of `src/bin/corpus-run.rs` and its test, docs (`docs/research/regional-weather-520.md` owns decision and result).
No production physics, driver, kernel, M1-bound file or `inventory.rs` changed.

## Result (production loading, preparation, adoption, readback; no step, no particle)
- Met on MX150 and WARP, all cases: grid, uniform fields, 38 stored heights with the words of the original, density pair rule of #760 (levels, samples, release height).
- FAILED on both adapters: criterion `surface` (equal words of u*, 1/L, w*, h) and `wind` (equal words of U, V, W). Not relaxed.
- Diagnoses chosen after the failure: #667 for the surface fields (max 4.2 % of the bound), policy of #80 for the wind (max 1.9 %). Exit 0 with `--open` needs both.
- Verdicts unchanged: INPUT_EQUIVALENCE_NOT_DEMONSTRATED.

## Logs (logs/520-weather/)
mx150-5, warp-5, compare-mx150-5.json, compare-warp-5.json, check-5 (locked image), prepare-1, prepare-2 (equal files), integration, corpus-run-bin, prepared-weather-5, clippy.
Failed and kept: mx150-1/-2 (test set-up), mx150-3/warp-3 (equal words asserted: the real result), offline-5 (101/102; test_check_original_fixtures.py fails in a CRLF checkout, 10/10 in an LF export).
Readbacks: data/520/readback-{mx150,warp}-5; preparations: data/520/run-1, run-2; scripts: data/520/*.sh.

## Open
1. Maintainer decision: rounding rules in #52 for surface fields (method of #667) and wind (operation counts). Without them candidate_transformation and vertical_coordinate cannot pass.
2. Export slice: table "Next slice" in the report. Density pair: element 4 of `TurbulenceInputs::bindings()` in `download_pbl_observation`; new fields in `ForwardPblLaneObservation`.
   Superseded for the gate: it needs fixed heights, so use one more pass of the wind sampler (`SharedWindKernels::encode_sample`, or `StartWindLanes::encode` after #830) and of `SharedDensitySampler` at prescribed lanes. No bound file changes. The start wind of #830 cannot be read after a step.
3. corpus-run must open the datasets; particle positions; release state #650; #630; missing midpoints of the original.

## Risks for the reviewer
- CI passes with `--open surface wind`; the report itself keeps FAIL. Check that this is acceptable.
- The Rust test does not assert the two failed criteria, it records them.
- Lavapipe was not run locally; the CI step passed there on 62054294, before the stricter exit rule.
- Control wrong_flux_sign is judged by the #667 diagnosis, because equal words fail for the right input too.
- Corrected after the first push: the report named shared_wind.rs as the bound owner of the wind samples.

## Review of 62054294 (reviews/520-weather.md), corrected in 61d28354
- F1 fixed: wind diagnosis with the policy of #80, finite values only, all levels and samples. `--open` takes only surface and wind; all criteria must be evaluated. All reviewer mutations: exit 1, unchanged control and the h + 0.05 m case: exit 0.
- F2, F3, F4, F5, F7: documented. F6: record 152 is named, every other rest is an error.
- Logs: check-6 (locked image: 11 tests, 392 records per case, CI command on readback-mx150-5 and readback-warp-5).
