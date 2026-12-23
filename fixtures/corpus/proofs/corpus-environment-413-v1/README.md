# Modern corpus environment admission (#413)

The executable and pristine parent are admitted by the versioned
[environment admission](../../../../docs/corpus-stochastic-environment-admission-11.2-v1.json).
The #323 contract, patch, case and fixture admissions remain the original inputs.
The [#360 receipt](../environment-probes-360-v1.json) supplies
numerical equivalence across the broader stochastic campaign.

The compact [report](report.json) records precisely 28 original runs and five
invalid-identity rejections through `scripts/run-corpus.sh`. Each directory is
relative to `FLEXPART_DATA_ROOT` and contains the corresponding evidence in
`oracle/<case>/run_manifest.json` or `oracle/<case>/rejection.json`. Receipt
hashes, run identities, native file-set hashes and per-file NetCDF comparison
results bind these retained executions. No native fixture bytes are copied.

The original comparison uses the #335 report and the committed #324
ADV-ANA-001-FP112 raw files. Repetitions of identity 3 use the retained identity
3 realization as their reference. Native files other than NetCDF must match
byte for byte. NetCDF logical comparison permits
only the recorded `history`, `lat_av` and `lon_av` differences (at most one
float32 step for the latter two in the particle averages).

The runner of the finite experiment is [`check_corpus_environment_413.py`](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/scripts/check_corpus_environment_413.py)
at revision `9634d1b0`; `python scripts/check_corpus_stochastic_11_2.py` checks the retained executions.
The comparison and admission are original-execution evidence.
