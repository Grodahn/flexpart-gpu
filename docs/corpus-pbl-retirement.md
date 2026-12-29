# PBL corpus selection and historical replay (#684)

Corpus index version 2 selects `PBL-STABLE-004-R2`, `PBL-NEUTRAL-005-R2`
and `PBL-UNSTABLE-006-R2` as the active cases for requirement 3.
The [revision registry](../fixtures/corpus/case-revisions.json) links each R2
case to its predecessor. The R1 IDs and their R1-derived `-FP112` IDs are
rejected by current execution and comparison selectors.

Run `cargo run --bin corpus-run -- --list` or `scripts/run-corpus.sh list candidate`
to inspect candidate default and all-mode selection. Use `scripts/run-corpus.sh list oracle`
or `python scripts/agent_validation.py --list` for the synthetic oracle cases.
The candidate-only repeatability case keeps its independent fixture and seed contract.
`scripts/run-corpus.sh all` runs those two diagnostic selections. The default focused
paired comparison remains the independently admitted analytic advection case.
The Fortran fixture generator defaults to the current synthetic oracle cases.
The blocked RESTART-010 illustration can still be regenerated explicitly from
its pinned historical neutral manifest.

The R2 cases keep `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`. The observed regime,
heat-flux sign and level orientation are covered by the [#151 input evidence](research/pbl-input-equivalence-151.md).
Current scientific pairing requires the [evidence that is still missing](input-field-evidence.md#state-of-the-pbl-cases). The seed instrument
admissions and the #630/#64 registrations describe their original runs and do
not carry over to R2. #682 owns any future common candidate physics profile
and its case identity.

## Verify the historical inputs

[The machine-readable registry](../fixtures/corpus/pbl-r1-history.json) gives
full Git revisions and SHA-256 digests for the v1 indexes, manifests, Fortran
decks, verification sources and #630 traces. The registry also specifies the
exact CRLF checkout hashes used by older Windows producer receipts. Verification
starts from the Git blob and checks the declared representation before accepting
a receipt hash.

| Historical identity | Retrieval revision | SHA-256 of `fixtures/corpus/corpus.json` |
| --- | --- | --- |
| Corpus at retirement, including the #56/#57/#564 index identity | `3f718187f416272eb6096ba59a671e85674a3789` | `d5f81cae846b0d7eff76942cdea54554650d2e6bab3b6b1434e8689fad317d80` |
| #324 deterministic producer index | `12ab0449f304dc077ca9f9dd4a2b63584df9eb0a` | `ea2529980683059d23665a87d74c679fc869d1b087a1553dc804dee6c309dc4d` |
| #335 stochastic producer index | `5c1f5606acee7350eb682c4c668e26e6ebe0b393` | `72955ad1863ad4d2dc50e27f19cbf8d542170634a00399a78607a3013977aed3` |

The registry also records the #56 candidate source revision
`f9b27f71f37c6b7ff5c5d863cf77efeb62014cc2` and the candidate research
base named by #630, `dda921cbb5e51a737f89dfd530d99f1254765fb7`.
The original is FLEXPART 11.2 at `d511c8cf8877a7fd1e57c48308706d0930687a62`.

From the current checkout:

```bash
git fetch --no-tags origin $(python scripts/corpus/pbl_history.py --list-revisions)
python scripts/corpus/pbl_history.py
python scripts/corpus/test_pbl_history.py
python scripts/corpus/native_mass_closure.py verify
python scripts/corpus/test_candidate_ensemble.py RetainedEnsembleTest
```

These checks reject missing Git objects, altered bytes, and unknown historical
index hashes. The retained #335 receipt identities and the #564 mass-closure
results are checked without generating an ensemble.

For the full #324/#335 audit with the originally consumed shared native
outputs, verify the registry and run the historical scripts in the pinned
retirement checkout:

```bash
git worktree add --detach ../flexpart-pbl-r1 3f718187f416272eb6096ba59a671e85674a3789
cd ../flexpart-pbl-r1
python scripts/check_corpus_reference_11_2.py --shared-root "$FLEXPART_DATA_ROOT"
python scripts/check_corpus_stochastic_11_2.py --shared-root "$FLEXPART_DATA_ROOT"
```

The existing native-output and Docker prerequisites still apply. The
[#630 historical method](research/turbulence-timestep-630.md) describes how
to replay its observer with the original archived inputs and build.
