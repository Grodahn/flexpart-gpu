# #151 slice: the original at all heights of the vertical check
Model: claude-opus-5-6. Branch feat/151-original-midpoints, head 3be91b0d, PR https://github.com/Grodahn/flexpart-gpu/pull/833.
Contains PR 831 (61d28354). Own commits: 2dd5f245 (gate function), 9eccda09 (registration and tool, before the run), 3be91b0d (exports, tests, documents).
Do not squash or rebase: the receipt names revision 9eccda09.

## Files
scripts/corpus/original_resolved_heights.py (new) and its test; scripts/corpus/field_evidence.py (required_heights extracted, same results);
scripts/corpus/test_original_resolved_inputs.py (helpers as functions); fixtures/corpus/original-resolved-151-v2/ (5 files, 76 KB);
docs: input-field-evidence, pbl-input-equivalence-151 (#further-sample-heights with the procedure), regional-weather-520 (R1), corpus-runner-520, repo-map, test-map, reference-inventory.json.

## Proven (observation of the original and offline checks; no device)
- Missing heights 1/3/4 of 21/39/43 confirmed. Origin: gate function, first export, release height. No candidate value.
- Run with the pinned original: same observer executable 43371f70..., same concentrations, particle states and particle records as v1.
  Trace without the added samples has the v1 trace hash in all three cases.
- Gate with a SYNTHETIC candidate: original complete (equal bits and #760 rule); removed height, swapped case, stale hash, higher particle refused.
- Real verdicts of the three cases: INPUT_EQUIVALENCE_NOT_DEMONSTRATED (real-verdicts.log).
Logs: logs/151-midpoints/ (observe-a, report-a, negative-old-run [expected exit 1], offline-suites, decoder-checks, lf-export, real-verdicts). Data: data/151/heights-a.

## Failed or not run
- offline-suites.log: 102 of 103. test_decoder_checks.py fails with core.autocrlf=true (known trap), passes with false (decoder-checks.log).
- Cargo, clippy, device: not run, no Rust or WGSL change against 831. Second independent run of the whole tool: not done; "repeat" is inside the run.

## Open
Candidate export; rounding rules for surface fields and wind (maintainer); new observation if a candidate particle rises above 468.12 / 1470.78 / 2054.84 m.

## Look at
- original_resolved_inputs.py is bound by the v1 receipt, so the new tool replaces three of its names during a call (registered()).
- v2 receipt binds registration and revision, not the hash of the new tool, so that the tool can still be corrected. The observer drivers are bound as in v1.
- The original has another wind number than the case at some added heights too (for example v = -2.9999998 at 83.13 m, stable). The gate allows this for the original.
- Above the mixing height the original does not read this density pair; the procedure asks the registration to say it.
