# FLEXPART 11.2 original corpus handoff (#324)

The producer corpus and full replay for the retired PBL cases are pinned by [#684](corpus-pbl-retirement.md).

The [versioned handoff](corpus-reference-11.2-v1.json) covers all eleven #324
families from the #319 inventory; the [current inventory](reference-inventory.json)
locks their files. It is the original-only input list for paired comparisons.

## Executed references

- [ADV-ANA-001-FP112](../fixtures/corpus/cases/ADV-ANA-001-FP112.json) is a
  registered successor of ADV-ANA-001. Its #51 physical fields are identical,
  and only the case identity and explicitly selected execution profile change.
  The original consumes the existing normalized Fortran options and the same
  synthetic GRIB cache. The [#53 receipt](../fixtures/corpus/proofs/corpus-11.2-v1/ADV-ANA-001-FP112/run_manifest.json)
  binds the case, pristine source/build, inputs, runtime, native output and
  decoder. The original process completed with exit 0; the decoder emitted
  two concentration slices at 00:30 and 01:00 UTC. The resolved COMMAND records
  turbulence and convection disabled, release mass 1024 kg and 1024
  particles. The original logged that dry and wet removal were disabled.
  The existing RECEPTORS warning applies to optional receptor output; the
  required gridded native outputs are present.
- The [forward-mass-v2 proof](../fixtures/corpus/proofs/forward-mass-v2/report.json)
  replays the two #259 controls, confirming native kg and 1 versus 1000 kg
  per particle, with exact aggregate masses of 1024 and 1024000 kg.
- The [11.2 species source identities](../reference/species-physics/flexpart-11.2-sources-v2.json)
  record changed upstream bytes, and the original retained historical
  SPECIES_024 input was accepted with inactive deposition. The upstream
  aerosol example changes its species name and shape-length representation;
  no depositing input is newly admitted on that basis.
- The [early-11.2 original-only series](../fixtures/benchmarks/early-11.2-oracle-v1-receipts/report.json)
  completed all five processes for each of the existing 100000 and 1000000
  particle counts. The only physical overrides are PARTS and MASS, at one kg
  per particle. Each receipt includes actual spawned/alive/terminated counts,
  native and decoded hashes and the qualified executable. The timing was
  recorded by the existing full-executable worker; local verification tasks
  also ran during the campaign, so the recorded timings are diagnostic.
  Historical timing series are preserved. No paired speedup is reported.

The shared directory names are relative to FLEXPART_DATA_ROOT in the
handoff. The benchmark native and decoded products remain under that shared
root, with compact source-bound receipts tracked in Git. Deterministic
native and decoded products and mass-control native output are also tracked.
The upstream source tree and meteorology cache are reused rather than copied. The exact captured output and execution-receipt directories have a byte-preserving Git policy; normalized case and workload definitions retain the canonical LF policy.

## Stochastic and blocked references

The handoff enumerates each blocked case and its historical input hashes.
#335 has registered and generated all seven Wind/PBL/deposition
successors under the #323 instrument. See the [case admission, original
run receipts and #326 handoff](corpus-stochastic-11.2.md).

One family remains BLOCKED. Each blocked row names a separate open owner, so
closing #324 does not leave an unsupported path without an owner. The
checker rejects a blocked row that has no owner, that #324 owns itself,
or whose owners differ from the inventory blockers.

- **CORPUS-RESTART-010 (`OUT_OF_ADMITTED_SCOPE`).** #364 decided from the
  pinned source that RESTART-010 is not admitted as an original-only
  reference. The [decision record](corpus-restart-admission-11.2-v1.json) quotes
  the source line behind each reason:
  - The retained inputs are only the IPIN=0 first stage and write no restart
    file. The second stage is undefined.
  - Restart files hold no RNG state. A continuation replays the start of the
    same index sequence.
  - The reflection flag `icbt` is neither stored nor reset, although it scales
    the first vertical turbulent step after the restart.
  - The partial output grid is stored, but its sample count is written as 0,
    and the sample at the restart time is taken twice. For a restart at 900 s,
    the first window sums 7.0 sample weights and divides by 3.5.
  - No open issue needs a restarted original. #19 needs the state inventory,
    which the record contains.

  The case stays BLOCKED under #19, which decides the restart scope. No
  follow-up issue is needed now. The record lists the conditions to reopen the
  decision. This is source tracing; no restart was executed.

### ETEX-MINI-013-FP112 (#363)

The registered successor binds the corrected ETEX mini case to FLEXPART 11.2 in
`resolute-eccodes-2.34.1`. The
[report](../fixtures/corpus/proofs/etex-original-11.2-v1/report.json) covers 16 original
runs, each in a fresh directory: one pristine control, the instrument default, the
identities 1-10, and four more repetitions of identity 3. The seed contract prescribes this
set. Every instrumented run first passed the
[#444 admission](corpus-stochastic-11.2.md#etex-release-admitted-with-version-2-444) of
instrument version 2, and its log shows the release seed -(7+N).

| Fact | Declared case | Resolved by the original |
| --- | --- | --- |
| Release | 1994-10-23 16:00 to 1994-10-24 03:40 UTC, 5-15 m above ground | until 03:45 UTC, 48 steps of 900 s |
| Inventory | 340 kg, 10,000 particles | 340 kg, 10,000 particles |
| Concentration | mean over 3 h, samples every 900 s | `grid_conc` in ng/m3, windows end 19, 22, 01 and 04 UTC |

The grid mass of every window equals the mean released mass within the 1e-3 closure of
[#392](science/forward-release-mass.md). All runs repeat the native values of the #444
campaign, which used the predecessor case.

```bash
# Generate again: Docker, the verified build and a clean checkout. No candidate runs.
scripts/run-corpus.sh oracle ETEX-MINI-013-FP112 --jobs 4
# Derive every result again, offline; --shared-root also checks the complete native output.
python scripts/etex/original_reference.py verify --shared-root "$FLEXPART_DATA_ROOT"
```

The committed archive omits the 16 particle files. Their hashes are bound, and the files
stay in the `shared_directory` of the handoff.

This is an original-only reference. It has no paired verdict and no observation metric, and
it does not show that the identities are statistically independent. The candidate inputs are
still not equivalent, so the paired work stays open in #44.

The independent ETEX observation data and analytical synthetic GRIB profile
remain unchanged. M1 belongs to #320, REPEAT-009 to #323, and the legacy
unexecuted large workloads to #116.

## Handoff

The `completion` block of the [handoff](corpus-reference-11.2-v1.json) is
finite. The checker requires it to match the family
states exactly.

| State | Families | Treatment |
| --- | --- | --- |
| GENERATED | CORPUS-ADV-001, CORPUS-MASS-PROOF, CORPUS-SPECIES, BENCH-EARLY-V2, CORPUS-WIND-002-003, CORPUS-PBL-004-006, CORPUS-DEPO-007-008, CORPUS-ETEX-MINI-013 | Bind the listed successor cases, #53 receipts and raw/decoded hashes; obtain its own candidate/device and input-equivalence evidence |
| UNCHANGED | CORPUS-SYNTH-GRIB, ETEX-OBS | Keep the existing analytical/independent references |
| BLOCKED | CORPUS-RESTART-010 (#19, deferred by #364) | Record as BLOCKED with this owner; never PASS |

The outside-scope rows (M1 #320, REPEAT-009 #323, DECAY-011/CONV-012,
#116 workloads) are listed with their owners. Benchmark timing is
diagnostic and supports no speedup claim. This handoff establishes no
paired verdict, threshold or input-equivalence result.

## Reproduction and integrity

Run from the repository root with the shared data root set:

```bash
bash scripts/run-corpus.sh oracle ADV-ANA-001-FP112
python scripts/check_corpus_reference_11_2.py --shared-root "$FLEXPART_DATA_ROOT"
python scripts/test_check_corpus_reference_11_2.py
python scripts/check_corpus_restart_admission_11_2.py --checkout PATH/TO/flexpart-11.2
python scripts/reference_inventory.py
```

The integrity
check includes the shared original options, weather, native/decode hashes,
receipt identities and finite case coverage, with missing or wrong revision,
missing metadata and stale or missing native/decoded output rejected.
A successful integrity check establishes the retained reference set only;
the historical threshold contracts and future paired verdicts are untouched.
