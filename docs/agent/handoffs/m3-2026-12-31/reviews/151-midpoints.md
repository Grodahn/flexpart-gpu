# Review of PR 833 (#151 slice: the original at all heights of the vertical check)

Reviewed head `3be91b0ddb0787cb6ff207341c49e35ee039fab8`, base `285971a5`. Reviewer model: claude-opus-5-6. Read-only.

**Verdict: MERGE, with a merge commit (no squash, no rebase).** No BLOCKER, HIGH or MEDIUM finding. Two LOW findings, neither blocks.

The merge form matters: the receipt binds the new tool only through revision `9eccda09`. This commit has to stay in the history of `main`. The repository
also allows squash and rebase merges, and the PR text does not say this (only the handoff does).

## Findings

### LOW 1: `check` does not require the identity that the new receipt adds
- Place: `scripts/corpus/original_resolved_heights.py:104-112`.
- Evidence (`second.log`): `check` accepts a receipt with `revision` all zero, a receipt without `revision`, and a `trace_sha256` of zeros
  (line 111 drops this key without a look at it). Line 106 compares only keys that the first receipt has.
- Consequence: `revision` is the only binding of the new tool, and its loss would not be noticed by this check. The stored data are not affected: the real
  revision is right (see point 3), and a committed edit fails in CI, because `reference_inventory.py` locks the family hash (`third.log`). The #52 gate
  does not read the receipt. The gap counts mainly for a next observation made with the documented procedure.
- Smallest correction: require `revision` as 40 hexadecimal digits and `trace_sha256` as 64 before the comparison, in `check`.
- Test: two more rows in `test_changed_exports_are_refused` (revision removed, trace hash removed or malformed).
- A format check cannot prove that a revision is the right one. That needs the raw data or the Git history.

### LOW 2: `check` does not judge the values at the added heights
- Place: `original_resolved_heights.py:118-120`; the values come from `first_check`, which tests the wind only.
- Evidence: density +1 % in the added stable sample passes `check`, also with a changed raw trace and a recomputed receipt. The registration says openly that the
  rule of #760 decides nothing here, so this is no broken criterion.
- Consequence: small. The error cannot give a false `equivalent`: the gate refuses the changed file with equal bits and with the #760 rule, and
  `test_original_resolved_heights.py` fails on it. The inventory lock sees any committed edit. An error inside the rounding bound would only be seen by the lock.
- Smallest correction: none needed for this PR. Optional: name in the docstring of `check` that the density at the added heights is tested by the gate test.

### Accepted mutations that are not findings
- Changed `sample_spread`: a description without a criterion, and the registration exempts it. The stored one is reproduced from the raw data.
- Inert height replacement: this needs an edit of the new tool itself (I made `registered_heights` return the old list). Its own tests then fail. The unedited tool refuses the
  same documents.

## The seven points

1. **Heights: complete.** My own decoder (`independent.py`, imports nothing of the repository) takes stored heights and highest particle from the raw trace and the release height from the case.
   It gives 21/39/43 required and 1/3/4 missing heights, equal to the registration as binary32 values. No candidate value is an input. The old and the new form of the rule agree in 20000 of 20000 random cases.
   For higher particles (480.123, 1600.7, 2300.3 m) the documented procedure also covers what the gate needs. The hash of the old `field_evidence.py` is bound nowhere.
2. **Registration and exports: correct.** Commit `9eccda09` 10:35:45, first run file 10:36:10. It was amended once before the run; only two lines of the tool changed (revision read before the run, not after).
   v1 files and the first tool have no difference to `origin/main`. Every exported sample equals the raw words in all three cases. A repeated `report` from `heights-a` gives all five files without any difference.
3. **Provenance: sufficient**, if the commit stays reachable. `observe` refuses a tree that is not clean and stores the revision before the run. Tool, gate and registration are the same at `9eccda09` and at the head.
   The observer drivers are bound by hash as in v1; one added comment in the first tool makes its test fail. The replacement cannot fail silently: a missing name raises, and a run with other heights is refused.
   After every call and after an exception inside the block the three names were the original ones. It is not safe for threads, but nothing uses it that way.
4. **Controls: real.** I hashed the files myself: concentrations of all six runs, 12 restart files of both control runs, observer executable and four sources. Without the added samples each trace has the v1 hash.
   Refused on changed stable traces: earlier sample (exported, and at another position or time), removed sample, particle record, each also with a recomputed receipt. A changed *added* sample passes, see LOW 2.
5. **Synthetic candidate: safe.** It has the revision `SYNTHETIC-TEST-CANDIDATE`, is written to temporary folders only, and exists in no fixture. A bound report compares revision, executable and adapter with the scored run, and
   scoring refuses an evidence record without a #53 binding (`input_equivalence.py:1672`).
6. **Refusals: confirmed.** The tests refuse each removed height, swapped case, stale hash and a higher particle. I added mixtures: v2 exports with the v1 receipt (stops with a `KeyError`, not a clear message), v1 exports with the v2 receipt,
   one v1 file among v2 files for each case, and v2 files in the first tool. All are refused.
7. **Documents: no claim about the candidate.** All three cases stay `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`. The statement about `adv_above_pbl` and `interpol_wind` is right (`advance_mod.f90:338-372`).

## Remark for the open maintainer decision
At the required heights the original itself has another wind word than the case at 2 of 21, 12 of 39 and 3 of 43 heights. The gate allows this for the original by the registered rule, and demands equal words from the candidate.

## Checks and limits
- Tests in a scratch clone: heights 10, inputs 8, field evidence 36, density pair 12, release distribution 19, inventory 12, CI coverage 23, all passed. Offline suites 103 of 103, also in CI. All seven CI jobs are green.
- Changed raw traces were tried for the stable case only.
- Not done: a new run of the original, the device, Cargo, and an own comparison of the stored heights of the canonical route with those of the original (taken from #831).
- Two scripts of mine first stopped on their own errors. The logs `independent-1.log` and `checks-1.log` keep that; `second.log` holds the complete repeat.
- In `third.log` the first block (hash binding) is void: the scratch clone has another `origin/main`. I repeated that check in the real checkout.

Scripts and logs: `D:/Dev/FLEXPART-GPU/Target/m3-qualification/logs/151-midpoints-review/` (`independent.py`, `mutate.py`, `job*.sh`, `checks.log`, `second.log`, `third.log`).
