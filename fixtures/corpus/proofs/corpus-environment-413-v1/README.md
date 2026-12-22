# Modern corpus environment admission (#413)

The executable and pristine parent are admitted by the versioned
[environment admission](../../../../docs/corpus-stochastic-environment-admission-11.2-v1.json).
The #323 contract, patch, case and fixture admissions remain the original inputs.
The [#360 receipt](../../../../docs/environment-impact-360/probes.json) supplies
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
byte for byte. NetCDF logical comparison reuses the #360 checker and permits
only the recorded `history`, `lat_av` and `lon_av` differences (at most one
float32 step for the latter two in the particle averages).

Reproduce the finite experiment using a fresh log directory and the existing
shared Oracle cache and retained #335 outputs:

```bash
python scripts/check_corpus_environment_413.py --logs target/issue-413-new
python scripts/check_environment_impact.py
```

On Windows, pass `--bash` with the Git Bash executable path. The runner stops
on a failed execution, a changed native byte or an unqualified NetCDF change.
The comparison and admission are original-execution evidence.
